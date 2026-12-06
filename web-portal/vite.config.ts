import fs from "node:fs";
import path from "node:path";
import { defineConfig, type Plugin } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

const WPILOG_RE =
  /^FRC_(\d{8})_(\d{6})(?:_([A-Za-z0-9]+)_([PQE])(\d+))?\.wpilog$/;

interface LocalMatch {
  bundle_id: string;
  event_code: string;
  event_dir: string;
  match_dir: string;
  display_name: string;
  match_type: "P" | "Q" | "E" | null;
  match_number: number | null;
  updated_at: string;
  files: {
    relative_path: string;
    category: string;
    original_filename: string;
    size_bytes: number;
  }[];
}

function scanLocalArchive(rootDir: string): Map<string, LocalMatch[]> {
  const events = new Map<string, LocalMatch[]>();
  if (!rootDir || !fs.existsSync(rootDir)) return events;

  // Mode 1: Canonical <event_dir>/<match_dir>/manifest.json archive
  for (const evEntry of fs.readdirSync(rootDir, { withFileTypes: true })) {
    if (!evEntry.isDirectory()) continue;
    const evPath = path.join(rootDir, evEntry.name);
    for (const mEntry of fs.readdirSync(evPath, { withFileTypes: true })) {
      if (!mEntry.isDirectory()) continue;
      const manifestFile = path.join(evPath, mEntry.name, "manifest.json");
      if (fs.existsSync(manifestFile)) {
        try {
          const parsed = JSON.parse(fs.readFileSync(manifestFile, "utf-8")) as LocalMatch;
          const list = events.get(parsed.event_dir) ?? [];
          list.push(parsed);
          events.set(parsed.event_dir, list);
        } catch {
          // ignore invalid manifest
        }
      }
    }
  }

  // Mode 2: Flat directory of raw .wpilog files (e.g., ../match-logs)
  if (events.size === 0) {
    for (const entry of fs.readdirSync(rootDir, { withFileTypes: true })) {
      if (!entry.isFile()) continue;
      const m = WPILOG_RE.exec(entry.name);
      if (!m) continue;
      const [, dateStr, timeStr, evCode, mType, mNum] = m;
      const year = dateStr.slice(0, 4);
      const eventDir = evCode ? `${year}_${evCode.toUpperCase()}` : "UNMATCHED";
      const matchDir = mType && mNum ? `${mType.toUpperCase()}${mNum}` : `${dateStr}_${timeStr}`;
      const list = events.get(eventDir) ?? [];
      let bundle = list.find((b) => b.match_dir === matchDir);
      if (!bundle) {
        bundle = {
          bundle_id: `${eventDir}_${matchDir}`,
          event_code: evCode ? evCode.toUpperCase() : "UNMATCHED",
          event_dir: eventDir,
          match_dir: matchDir,
          display_name: mType && mNum ? matchDir : `LOG_${timeStr}`,
          match_type: (mType?.toUpperCase() as "P" | "Q" | "E") ?? null,
          match_number: mNum ? Number(mNum) : null,
          updated_at: fs.statSync(path.join(rootDir, entry.name)).mtime.toISOString(),
          files: [],
        };
        list.push(bundle);
        events.set(eventDir, list);
      }
      bundle.files.push({
        relative_path: `robot/${entry.name}`,
        category: "robot_log",
        original_filename: entry.name,
        size_bytes: fs.statSync(path.join(rootDir, entry.name)).size,
      });
    }
  }

  return events;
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
        const url = new URL(req.url, "http://localhost");
        const pathname = url.pathname;

        if (pathname === "/api/auth") {
          res.setHeader("Content-Type", "application/json");
          res.end(JSON.stringify({ authRequired: false, authorized: true }));
          return;
        }

        const archive = scanLocalArchive(archiveRoot);

        if (pathname === "/api/events") {
          res.setHeader("Content-Type", "application/json");
          res.end(
            JSON.stringify({
              events: Array.from(archive.keys()).sort().reverse(),
              configured: true,
            })
          );
          return;
        }

        if (pathname === "/api/matches") {
          const ev = url.searchParams.get("event") ?? "";
          const matches = archive.get(ev) ?? [];
          res.setHeader("Content-Type", "application/json");
          res.end(JSON.stringify({ event: ev, matches }));
          return;
        }

        if (pathname === "/api/logs") {
          const all: string[] = [];
          for (const list of archive.values()) {
            for (const m of list) {
              for (const f of m.files) {
                if (f.category === "robot_log") {
                  all.push(`${m.event_dir}/${m.match_dir}/${f.relative_path}`);
                }
              }
            }
          }
          res.setHeader("Content-Type", "application/json");
          res.end(JSON.stringify(all));
          return;
        }

        if (pathname.startsWith("/api/logs/") || pathname.startsWith("/api/media/")) {
          const prefix = pathname.startsWith("/api/logs/") ? "/api/logs/" : "/api/media/";
          const rel = decodeURIComponent(pathname.slice(prefix.length));
          const rootResolved = path.resolve(archiveRoot);
          const inside = (p: string) => p === rootResolved || p.startsWith(rootResolved + path.sep);
          const canonicalCandidate = path.resolve(archiveRoot, rel);
          const flatCandidate = path.resolve(archiveRoot, path.basename(rel));
          if (!inside(canonicalCandidate) || !inside(flatCandidate)) {
            res.statusCode = 404;
            res.end("Not found");
            return;
          }
          const target = fs.existsSync(canonicalCandidate)
            ? canonicalCandidate
            : fs.existsSync(flatCandidate)
              ? flatCandidate
              : null;

          if (!target || !fs.statSync(target).isFile()) {
            res.statusCode = 404;
            res.end("Not found");
            return;
          }

          const size = fs.statSync(target).size;
          const range = req.headers.range;
          res.setHeader("Accept-Ranges", "bytes");
          if (target.endsWith(".mp4")) res.setHeader("Content-Type", "video/mp4");
          else res.setHeader("Content-Type", "application/octet-stream");

          if (range && range.startsWith("bytes=")) {
            const [sStr, eStr] = range.slice(6).split("-");
            const start = Number(sStr) || 0;
            const end = eStr ? Math.min(Number(eStr), size - 1) : size - 1;
            res.statusCode = 206;
            res.setHeader("Content-Range", `bytes ${start}-${end}/${size}`);
            res.setHeader("Content-Length", String(end - start + 1));
            fs.createReadStream(target, { start, end }).pipe(res);
          } else {
            res.setHeader("Content-Length", String(size));
            fs.createReadStream(target).pipe(res);
          }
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
