import fs from "node:fs";
import type { ServerResponse } from "node:http";
import path from "node:path";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const WPILOG_RE =
  /^FRC_(\d{8})_(\d{6})(?:_([A-Za-z0-9]+)_([PQE])(\d+))?\.wpilog(?:xz)?$/;
const MATCH_DIR_RE = /^(P|Q|E)(\d+)$/i;
const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/;
const ENCODED_SEP_RE = /%(?:2f|5c|00)/i;
const PERCENT_HEX_RE = /%[0-9a-f]{2}/i;
const MAX_SEGMENT_LENGTH = 255;
const MAX_PATH_DEPTH = 16;
const MAX_DECODE_PASSES = 4;
const MAX_RANGE_HEADER_LENGTH = 128;

const MATCH_ORDER: Record<string, number> = { P: 1, Q: 2, E: 3 };
const ALLOWED_LOG_EXTENSIONS = new Set([".wpilog", ".wpilogxz", ".hoot", ".dslog", ".dsevents"]);
const ALLOWED_MEDIA_EXTENSIONS = new Set([".mp4", ".mov", ".webm", ".m4v", ".avi"]);
const INLINE_VIDEO_TYPES: Record<string, string> = {
  ".mp4": "video/mp4",
  ".m4v": "video/mp4",
  ".mov": "video/quicktime",
  ".webm": "video/webm",
};
const MEDIA_CONTENT_TYPES: Record<string, string> = {
  ...INLINE_VIDEO_TYPES,
  ".avi": "video/x-msvideo",
};

interface LocalFileEntry {
  relative_path: string;
  category: string;
  original_filename: string;
  size_bytes: number;
  title_card_seconds?: number;
}

interface LocalMatch {
  bundle_id: string;
  event_code: string;
  event_dir: string;
  match_dir: string;
  display_name: string;
  match_type: "P" | "Q" | "E" | null;
  match_number: number | null;
  updated_at: string;
  files: LocalFileEntry[];
}

function isSafeLiteralSegment(seg: string): boolean {
  if (typeof seg !== "string" || seg.length === 0 || seg.length > MAX_SEGMENT_LENGTH) return false;
  if (seg === "." || seg === "..") return false;
  if (seg.startsWith("_") || seg.startsWith(".")) return false;
  if (seg.includes("/") || seg.includes("\\")) return false;
  if (CONTROL_CHAR_RE.test(seg)) return false;
  if (ENCODED_SEP_RE.test(seg)) return false;
  if (seg.toLowerCase() === "manifest.json") return false;
  return true;
}

function isSafePathSegment(seg: string): boolean {
  if (!isSafeLiteralSegment(seg)) return false;
  let cur = seg;
  for (let pass = 0; pass < MAX_DECODE_PASSES; pass++) {
    if (!PERCENT_HEX_RE.test(cur)) return true;
    let next: string;
    try {
      next = decodeURIComponent(cur);
    } catch {
      return false;
    }
    if (!isSafeLiteralSegment(next)) return false;
    if (next === cur) return true;
    cur = next;
  }
  return !PERCENT_HEX_RE.test(cur);
}

function isSafeRelativePath(relPath: string): boolean {
  if (typeof relPath !== "string" || relPath.length === 0) return false;
  if (relPath.includes("\\")) return false;
  const parts = relPath.split("/");
  return parts.length > 0 && parts.length <= MAX_PATH_DEPTH && parts.every(isSafePathSegment);
}

function getLowerExtension(filename: string): string {
  const dot = filename.lastIndexOf(".");
  return dot > 0 ? filename.slice(dot).toLowerCase() : "";
}

function isAllowedExtension(filename: string, kind: "logs" | "media"): boolean {
  const ext = getLowerExtension(filename);
  return kind === "logs" ? ALLOWED_LOG_EXTENSIONS.has(ext) : ALLOWED_MEDIA_EXTENSIONS.has(ext);
}

function isWpilogPath(p: string): boolean {
  const l = p.toLowerCase();
  return l.endsWith(".wpilog") || l.endsWith(".wpilogxz");
}

function classifyFile(relPath: string, filename: string): string {
  const lower = filename.toLowerCase();
  const relLower = relPath.toLowerCase();
  if (lower.endsWith(".hoot")) return "hoot_log";
  if (
    relLower.startsWith("ds/") ||
    relLower.startsWith("driverstation/") ||
    lower.endsWith(".dslog") ||
    lower.endsWith(".dsevents")
  ) {
    return "ds_log";
  }
  if (isWpilogPath(lower)) return "robot_log";
  if (relLower.startsWith("robot/")) return "robot_log";
  if (relLower.startsWith("video/")) return "field_video";
  if (
    relLower.startsWith("limelight/") &&
    (lower.endsWith(".mp4") ||
      lower.endsWith(".avi") ||
      lower.endsWith(".mov") ||
      lower.endsWith(".webm") ||
      lower.endsWith(".m4v"))
  ) {
    return "limelight_video";
  }
  return "other";
}

function normalizeManifestCategory(relPath: string, filename: string, rawCategory: unknown): string {
  const lower = filename.toLowerCase();
  const relLower = relPath.toLowerCase();
  const trimmedCategory = typeof rawCategory === "string" ? rawCategory.trim() : "";
  if (lower.endsWith(".hoot")) return "hoot_log";
  if (
    lower.endsWith(".dslog") ||
    lower.endsWith(".dsevents") ||
    relLower.startsWith("ds/") ||
    relLower.startsWith("driverstation/")
  ) {
    return "ds_log";
  }
  if (isWpilogPath(lower)) {
    return trimmedCategory === "ds_log" ? "ds_log" : "robot_log";
  }
  return trimmedCategory || classifyFile(relPath, filename);
}

function deriveEventCode(eventDir: string): string {
  return eventDir.includes("_") ? eventDir.split("_").slice(1).join("_") : eventDir;
}

function parseTimestampMs(iso: string | undefined): number {
  if (!iso) return 0;
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? ms : 0;
}

function sortMatches(matches: LocalMatch[]): LocalMatch[] {
  return matches.sort((a, b) => {
    const ta = MATCH_ORDER[a.match_type ?? ""] ?? 0;
    const tb = MATCH_ORDER[b.match_type ?? ""] ?? 0;
    if (ta !== tb) return tb - ta;
    const na = a.match_number ?? 0;
    const nb = b.match_number ?? 0;
    if (na !== nb) return nb - na;
    const ua = parseTimestampMs(a.updated_at);
    const ub = parseTimestampMs(b.updated_at);
    if (ua !== ub) return ub - ua;
    if (a.updated_at !== b.updated_at) return b.updated_at.localeCompare(a.updated_at);
    return a.match_dir.localeCompare(b.match_dir);
  });
}

function scanMatchFolderTree(dirPath: string, prefix = ""): LocalFileEntry[] {
  const results: LocalFileEntry[] = [];
  for (const entry of fs.readdirSync(dirPath, { withFileTypes: true })) {
    if (!isSafePathSegment(entry.name)) continue;
    const rel = prefix ? `${prefix}/${entry.name}` : entry.name;
    const full = path.join(dirPath, entry.name);
    if (entry.isDirectory()) {
      results.push(...scanMatchFolderTree(full, rel));
    } else if (entry.isFile()) {
      results.push({
        relative_path: rel,
        category: classifyFile(rel, entry.name),
        original_filename: entry.name,
        size_bytes: fs.statSync(full).size,
      });
    }
  }
  return results;
}

function projectManifest(
  raw: unknown,
  eventDir: string,
  matchDir: string,
  fallbackMtimeIso: string
): LocalMatch | null {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    throw new Error("Manifest root must be a JSON object");
  }
  const obj = raw as Record<string, unknown>;
  const bundleKind = typeof obj.bundle_kind === "string" ? obj.bundle_kind.trim().toLowerCase() : "";
  if (bundleKind === "staged" || bundleKind === "unsorted") {
    return null;
  }

  if (!Array.isArray(obj.files)) {
    throw new Error("Manifest 'files' must be an array");
  }
  const files: LocalFileEntry[] = [];
  let structuredFileObjects = 0;
  for (const item of obj.files) {
    if (!item || typeof item !== "object" || Array.isArray(item)) continue;
    const f = item as Record<string, unknown>;
    if (typeof f.relative_path !== "string") continue;
    structuredFileObjects += 1;
    if (!isSafeRelativePath(f.relative_path)) continue;
    const relPath = f.relative_path;
    const fallbackName = relPath.split("/").pop() ?? "";
    const originalFilename =
      typeof f.original_filename === "string" && f.original_filename.trim()
        ? f.original_filename.trim()
        : fallbackName;
    if (!originalFilename || !isSafePathSegment(originalFilename)) continue;
    const rawSize = typeof f.size_bytes === "number" ? f.size_bytes : Number(f.size_bytes ?? 0);
    const fileEntry: LocalFileEntry = {
      relative_path: relPath,
      category: normalizeManifestCategory(relPath, originalFilename, f.category),
      original_filename: originalFilename,
      size_bytes: Number.isFinite(rawSize) && rawSize >= 0 ? rawSize : 0,
    };
    if (
      typeof f.title_card_seconds === "number" &&
      Number.isFinite(f.title_card_seconds) &&
      f.title_card_seconds >= 0
    ) {
      fileEntry.title_card_seconds = f.title_card_seconds;
    }
    files.push(fileEntry);
  }
  if (files.length === 0) {
    if (obj.files.length > 0 && structuredFileObjects === 0) {
      throw new Error("Manifest 'files' contains no valid file entries");
    }
    return null;
  }

  const folderMatch = MATCH_DIR_RE.exec(matchDir);
  const matchDirChanged = typeof obj.match_dir === "string" && obj.match_dir !== matchDir;
  const eventDirChanged = typeof obj.event_dir === "string" && obj.event_dir !== eventDir;
  const rawType = typeof obj.match_type === "string" ? obj.match_type.toUpperCase() : null;
  const parsedType: "P" | "Q" | "E" | null =
    rawType === "P" || rawType === "Q" || rawType === "E" ? rawType : null;
  const parsedNum =
    typeof obj.match_number === "number" && Number.isFinite(obj.match_number) ? obj.match_number : null;

  return {
    bundle_id: `${eventDir}/${matchDir}`,
    event_code:
      !eventDirChanged && typeof obj.event_code === "string" && obj.event_code.trim()
        ? obj.event_code.trim()
        : deriveEventCode(eventDir),
    event_dir: eventDir,
    match_dir: matchDir,
    display_name:
      !matchDirChanged && typeof obj.display_name === "string" && obj.display_name.trim()
        ? obj.display_name.trim()
        : matchDir,
    match_type: matchDirChanged
      ? folderMatch
        ? (folderMatch[1].toUpperCase() as "P" | "Q" | "E")
        : null
      : (parsedType ?? (folderMatch ? (folderMatch[1].toUpperCase() as "P" | "Q" | "E") : null)),
    match_number: matchDirChanged
      ? folderMatch
        ? Number(folderMatch[2])
        : null
      : (parsedNum ?? (folderMatch ? Number(folderMatch[2]) : null)),
    updated_at:
      typeof obj.updated_at === "string" && obj.updated_at.trim()
        ? obj.updated_at.trim()
        : fallbackMtimeIso,
    files,
  };
}

interface ScannedArchive {
  events: Map<string, LocalMatch[]>;
  flatFileIndex: Map<string, string>;
}

function scanLocalArchive(rootDir: string): ScannedArchive {
  const events = new Map<string, LocalMatch[]>();
  const flatFileIndex = new Map<string, string>();
  if (!rootDir || !fs.existsSync(rootDir)) return { events, flatFileIndex };

  // Mode 1: Canonical <event_dir>/<match_dir>/manifest.json (or folder tree) archive
  for (const evEntry of fs.readdirSync(rootDir, { withFileTypes: true })) {
    if (!evEntry.isDirectory() || !isSafePathSegment(evEntry.name)) continue;
    const evPath = path.join(rootDir, evEntry.name);
    for (const mEntry of fs.readdirSync(evPath, { withFileTypes: true })) {
      if (!mEntry.isDirectory() || !isSafePathSegment(mEntry.name)) continue;
      const matchPath = path.join(evPath, mEntry.name);
      const manifestFile = path.join(matchPath, "manifest.json");
      const mtimeIso = fs.statSync(matchPath).mtime.toISOString();

      let summary: LocalMatch | null = null;
      let manifestHandled = false;
      if (fs.existsSync(manifestFile)) {
        try {
          const parsed = JSON.parse(fs.readFileSync(manifestFile, "utf-8")) as unknown;
          summary = projectManifest(parsed, evEntry.name, mEntry.name, mtimeIso);
          manifestHandled = true;
        } catch {
          // Malformed manifest: fall back to folder listing without crashing sibling matches
        }
      }

      if (!manifestHandled) {
        const files = scanMatchFolderTree(matchPath);
        if (files.length > 0) {
          const m = MATCH_DIR_RE.exec(mEntry.name);
          summary = {
            bundle_id: `${evEntry.name}/${mEntry.name}`,
            event_code: deriveEventCode(evEntry.name),
            event_dir: evEntry.name,
            match_dir: mEntry.name,
            display_name: mEntry.name,
            match_type: m ? (m[1].toUpperCase() as "P" | "Q" | "E") : null,
            match_number: m ? Number(m[2]) : null,
            updated_at: mtimeIso,
            files,
          };
        }
      }

      if (summary) {
        const list = events.get(evEntry.name) ?? [];
        list.push(summary);
        events.set(evEntry.name, list);
      }
    }
  }

  // Mode 2: Flat directory of raw .wpilog files (e.g., ../match-logs)
  if (events.size === 0) {
    for (const entry of fs.readdirSync(rootDir, { withFileTypes: true })) {
      if (!entry.isFile() || !isSafePathSegment(entry.name)) continue;
      const m = WPILOG_RE.exec(entry.name);
      if (!m) continue;
      const [, dateStr, timeStr, evCode, mType, mNum] = m;
      const year = dateStr.slice(0, 4);
      const eventDir = evCode ? `${year}_${evCode.toUpperCase()}` : "UNMATCHED";
      const matchDir = mType && mNum ? `${mType.toUpperCase()}${mNum}` : `${dateStr}_${timeStr}`;
      const list = events.get(eventDir) ?? [];
      let bundle = list.find((b) => b.match_dir === matchDir);
      const fullFilePath = path.join(rootDir, entry.name);
      const stat = fs.statSync(fullFilePath);
      if (!bundle) {
        bundle = {
          bundle_id: `${eventDir}/${matchDir}`,
          event_code: evCode ? evCode.toUpperCase() : "UNMATCHED",
          event_dir: eventDir,
          match_dir: matchDir,
          display_name: mType && mNum ? matchDir : `LOG_${timeStr}`,
          match_type: (mType?.toUpperCase() as "P" | "Q" | "E") ?? null,
          match_number: mNum ? Number(mNum) : null,
          updated_at: stat.mtime.toISOString(),
          files: [],
        };
        list.push(bundle);
        events.set(eventDir, list);
      }
      const relPath = `robot/${entry.name}`;
      bundle.files.push({
        relative_path: relPath,
        category: "robot_log",
        original_filename: entry.name,
        size_bytes: stat.size,
      });
      flatFileIndex.set(`${eventDir}/${matchDir}/${relPath}`, fullFilePath);
    }
  }

  for (const list of events.values()) {
    sortMatches(list);
  }
  return { events, flatFileIndex };
}

function setBaselineSecurityHeaders(res: ServerResponse, cacheControl = "private, no-store"): void {
  res.setHeader("X-Content-Type-Options", "nosniff");
  res.setHeader("Referrer-Policy", "no-referrer");
  res.setHeader("Cache-Control", cacheControl);
}

function sendJson(res: ServerResponse, status: number, payload: unknown, isHead = false): void {
  res.statusCode = status;
  setBaselineSecurityHeaders(res, "private, no-store");
  res.setHeader("Content-Type", "application/json; charset=utf-8");
  res.end(isHead ? undefined : JSON.stringify(payload));
}

type ParsedByteRange =
  | { kind: "none" }
  | { kind: "ok"; start: number; end: number }
  | { kind: "unsatisfiable" };

function parseByteRange(rangeHeader: string | undefined, totalSize: number): ParsedByteRange {
  if (!rangeHeader) return { kind: "none" };
  const trimmed = rangeHeader.trim();
  if (trimmed.length === 0 || trimmed.length > MAX_RANGE_HEADER_LENGTH) return { kind: "none" };

  const match = /^bytes=(?:(\d+)-(\d*)|-(\d+))$/i.exec(trimmed);
  if (!match) return { kind: "none" };

  const [, startPart, endPart, suffixPart] = match;

  if (suffixPart !== undefined) {
    const suffixBig = BigInt(suffixPart);
    if (!Number.isSafeInteger(totalSize) || totalSize <= 0 || suffixBig <= 0n) {
      return { kind: "unsatisfiable" };
    }
    const totalBig = BigInt(totalSize);
    const length = suffixBig >= totalBig ? totalSize : Number(suffixBig);
    return { kind: "ok", start: totalSize - length, end: totalSize - 1 };
  }

  const startBig = BigInt(startPart);
  if (endPart !== "") {
    const endBig = BigInt(endPart);
    if (endBig < startBig) return { kind: "none" };
    if (!Number.isSafeInteger(totalSize) || totalSize <= 0) return { kind: "unsatisfiable" };
    const totalBig = BigInt(totalSize);
    if (startBig >= totalBig) return { kind: "unsatisfiable" };
    const maxEndBig = totalBig - 1n;
    const end = endBig >= maxEndBig ? totalSize - 1 : Number(endBig);
    return { kind: "ok", start: Number(startBig), end };
  }

  if (!Number.isSafeInteger(totalSize) || totalSize <= 0) return { kind: "unsatisfiable" };
  if (startBig >= BigInt(totalSize)) return { kind: "unsatisfiable" };
  return { kind: "ok", start: Number(startBig), end: totalSize - 1 };
}

function localDevArchivePlugin(): Plugin {
  return {
    name: "team118-local-archive-api",
    configureServer(server) {
      const archiveRoot =
        process.env.LOCAL_ARCHIVE_DIR ||
        (fs.existsSync(path.resolve(__dirname, "../data/pit_archive"))
          ? path.resolve(__dirname, "../data/pit_archive")
          : path.resolve(__dirname, "../../match-logs"));

      server.middlewares.use((req, res, next) => {
        if (!req.url?.startsWith("/api/")) return next();
        const method = (req.method ?? "GET").toUpperCase();
        const url = new URL(req.url, "http://localhost");
        const pathname = url.pathname;

        if (method === "OPTIONS") {
          res.statusCode = 204;
          setBaselineSecurityHeaders(res);
          res.end();
          return;
        }

        if (pathname === "/api/auth") {
          if (method === "DELETE") {
            res.setHeader("Set-Cookie", "portal_session=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax");
            sendJson(res, 200, { authRequired: false, authorized: true });
            return;
          }
          if (method === "GET" || method === "POST") {
            sendJson(res, 200, { authRequired: false, authorized: true });
            return;
          }
          res.statusCode = 405;
          setBaselineSecurityHeaders(res);
          res.end("Method not allowed");
          return;
        }

        if (pathname === "/api/events") {
          if (method !== "GET" && method !== "HEAD") {
            res.statusCode = 405;
            setBaselineSecurityHeaders(res);
            res.end("Method not allowed");
            return;
          }
          const { events } = scanLocalArchive(archiveRoot);
          sendJson(
            res,
            200,
            {
              events: Array.from(events.keys()).sort().reverse(),
              configured: true,
            },
            method === "HEAD"
          );
          return;
        }

        if (pathname === "/api/matches") {
          if (method !== "GET" && method !== "HEAD") {
            res.statusCode = 405;
            setBaselineSecurityHeaders(res);
            res.end("Method not allowed");
            return;
          }
          const isHead = method === "HEAD";
          const rawEv = url.searchParams.get("event");
          if (rawEv === null) {
            sendJson(res, 400, { error: "Missing required ?event= parameter" }, isHead);
            return;
          }
          if (CONTROL_CHAR_RE.test(rawEv)) {
            sendJson(res, 400, { error: "Invalid ?event= parameter" }, isHead);
            return;
          }
          const ev = rawEv.trim();
          if (!ev) {
            sendJson(res, 400, { error: "Missing required ?event= parameter" }, isHead);
            return;
          }
          if (!isSafePathSegment(ev)) {
            sendJson(res, 400, { error: "Invalid ?event= parameter" }, isHead);
            return;
          }
          const { events } = scanLocalArchive(archiveRoot);
          sendJson(res, 200, { event: ev, matches: events.get(ev) ?? [] }, isHead);
          return;
        }

        if (pathname === "/api/logs") {
          if (method !== "GET" && method !== "HEAD") {
            res.statusCode = 405;
            setBaselineSecurityHeaders(res);
            res.end("Method not allowed");
            return;
          }
          const isHead = method === "HEAD";
          const rawFolder = url.searchParams.get("folder");
          let folder: string | undefined;
          if (rawFolder !== null && rawFolder !== "") {
            if (CONTROL_CHAR_RE.test(rawFolder)) {
              sendJson(res, 400, { error: "Invalid ?folder= parameter" }, isHead);
              return;
            }
            const trimmed = rawFolder.trim();
            if (!isSafePathSegment(trimmed)) {
              sendJson(res, 400, { error: "Invalid ?folder= parameter" }, isHead);
              return;
            }
            folder = trimmed;
          }
          const { events } = scanLocalArchive(archiveRoot);
          const all: string[] = [];
          const eventEntries = folder
            ? [[folder, events.get(folder) ?? []] as const]
            : Array.from(events.entries());
          for (const [, list] of eventEntries) {
            for (const m of list) {
              for (const f of m.files) {
                if (isWpilogPath(f.relative_path)) {
                  all.push(`${m.event_dir}/${m.match_dir}/${f.relative_path}`);
                }
              }
            }
          }
          sendJson(res, 200, all, isHead);
          return;
        }

        if (pathname.startsWith("/api/logs/") || pathname.startsWith("/api/media/")) {
          const isHead = method === "HEAD";
          if (method !== "GET" && !isHead) {
            res.statusCode = 405;
            setBaselineSecurityHeaders(res);
            res.end();
            return;
          }

          const kind: "logs" | "media" = pathname.startsWith("/api/logs/") ? "logs" : "media";
          const prefix = kind === "logs" ? "/api/logs/" : "/api/media/";
          const rawTail = pathname.slice(prefix.length);

          if (
            !rawTail ||
            ENCODED_SEP_RE.test(pathname) ||
            pathname.includes("//") ||
            pathname.endsWith("/")
          ) {
            res.statusCode = 400;
            setBaselineSecurityHeaders(res);
            res.end(isHead ? undefined : "Invalid file path");
            return;
          }

          const rawSegments = rawTail.split("/");
          if (rawSegments.length === 0 || rawSegments.length > MAX_PATH_DEPTH) {
            res.statusCode = 400;
            setBaselineSecurityHeaders(res);
            res.end(isHead ? undefined : "Invalid file path");
            return;
          }
          const segments: string[] = [];
          for (const rawSeg of rawSegments) {
            if (!rawSeg || rawSeg.length > MAX_SEGMENT_LENGTH * 3 || ENCODED_SEP_RE.test(rawSeg)) {
              res.statusCode = 400;
              setBaselineSecurityHeaders(res);
              res.end(isHead ? undefined : "Invalid file path");
              return;
            }
            let decoded: string;
            try {
              decoded = decodeURIComponent(rawSeg);
            } catch {
              res.statusCode = 400;
              setBaselineSecurityHeaders(res);
              res.end(isHead ? undefined : "Invalid file path");
              return;
            }
            if (!isSafePathSegment(decoded)) {
              res.statusCode = 400;
              setBaselineSecurityHeaders(res);
              res.end(isHead ? undefined : "Invalid file path");
              return;
            }
            segments.push(decoded);
          }

          const filename = segments[segments.length - 1];
          if (!isAllowedExtension(filename, kind)) {
            res.statusCode = 403;
            setBaselineSecurityHeaders(res);
            res.end(isHead ? undefined : "File type not allowed");
            return;
          }

          const rootResolved = path.resolve(archiveRoot);
          let realRoot: string;
          try {
            realRoot = fs.realpathSync(rootResolved);
          } catch {
            res.statusCode = 404;
            setBaselineSecurityHeaders(res);
            res.end(isHead ? undefined : "Not found");
            return;
          }

          const resolveInsideRoot = (p: string): string | null => {
            try {
              const realTarget = fs.realpathSync(p);
              if (realTarget === realRoot || realTarget.startsWith(realRoot + path.sep)) {
                return realTarget;
              }
              return null;
            } catch {
              return null;
            }
          };

          const canonicalCandidate = path.resolve(realRoot, ...segments);
          let target: string | null = resolveInsideRoot(canonicalCandidate);
          if (!target && kind === "logs") {
            const { flatFileIndex } = scanLocalArchive(archiveRoot);
            const indexed = flatFileIndex.get(segments.join("/"));
            if (indexed) {
              target = resolveInsideRoot(path.resolve(indexed));
            }
          }

          if (!target || !fs.statSync(target).isFile()) {
            res.statusCode = 404;
            setBaselineSecurityHeaders(res);
            res.end(isHead ? undefined : "Not found");
            return;
          }

          const size = fs.statSync(target).size;
          const parsedRange = parseByteRange(req.headers.range, size);
          if (parsedRange.kind === "unsatisfiable") {
            res.statusCode = 416;
            setBaselineSecurityHeaders(res, "private, no-store");
            res.setHeader("Accept-Ranges", "bytes");
            res.setHeader("Content-Range", `bytes */${size}`);
            res.end(isHead ? undefined : "Range Not Satisfiable");
            return;
          }

          const ext = getLowerExtension(filename);
          const contentType =
            kind === "media"
              ? (MEDIA_CONTENT_TYPES[ext] ?? "application/octet-stream")
              : "application/octet-stream";
          const isInline = kind === "media" && Boolean(INLINE_VIDEO_TYPES[ext]);

          setBaselineSecurityHeaders(res, "private, max-age=300");
          res.setHeader("Accept-Ranges", "bytes");
          res.setHeader("Content-Type", contentType);
          res.setHeader(
            "Content-Disposition",
            `${isInline ? "inline" : "attachment"}; filename*=UTF-8''${encodeURIComponent(filename)}`
          );
          res.setHeader("Content-Security-Policy", "default-src 'none'; sandbox");

          if (parsedRange.kind === "ok") {
            res.statusCode = 206;
            res.setHeader("Content-Range", `bytes ${parsedRange.start}-${parsedRange.end}/${size}`);
            res.setHeader("Content-Length", String(parsedRange.end - parsedRange.start + 1));
            if (isHead) {
              res.end();
              return;
            }
            fs.createReadStream(target, { start: parsedRange.start, end: parsedRange.end }).pipe(res);
            return;
          }

          res.statusCode = 200;
          res.setHeader("Content-Length", String(size));
          if (isHead) {
            res.end();
            return;
          }
          fs.createReadStream(target).pipe(res);
          return;
        }

        next();
      });
    },
  };
}

export default defineConfig({
  plugins: [react(), tailwindcss(), localDevArchivePlugin()],
  server: {
    port: 5175,
  },
});
