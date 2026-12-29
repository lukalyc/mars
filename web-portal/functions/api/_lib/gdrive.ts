import { serverErrorResponse, withSecurityHeaders, type Env } from "./auth";

export interface DriveItem {
  id: string;
  name: string;
  mimeType: string;
  size?: string;
  modifiedTime?: string;
  parents?: string[];
}

export interface PortalFileEntry {
  relative_path: string;
  category: string;
  original_filename: string;
  size_bytes: number;
  title_card_seconds?: number;
}

export interface PortalMatchSummary {
  bundle_id: string;
  event_code: string;
  event_dir: string;
  match_dir: string;
  display_name: string;
  match_type: "P" | "Q" | "E" | null;
  match_number: number | null;
  updated_at: string;
  files: PortalFileEntry[];
}

export type DriveFileKind = "logs" | "media";

export interface ListDriveOptions {
  refresh?: boolean;
}

interface CacheEntry<T> {
  value: T;
  expiresAtMs: number;
}

interface CachedManifestContent {
  skip: boolean;
  event_code?: string;
  manifest_event_dir?: string;
  manifest_match_dir?: string;
  display_name?: string;
  match_type?: "P" | "Q" | "E" | null;
  match_number?: number | null;
  updated_at?: string;
  files?: PortalFileEntry[];
}

const FOLDER_MIME = "application/vnd.google-apps.folder";
const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/;
const ENCODED_SEP_RE = /%(?:2f|5c|00)/i;
const PERCENT_HEX_RE = /%[0-9a-f]{2}/i;
const MATCH_DIR_RE = /^(P|Q|E)(\d+)$/i;
const MAX_SEGMENT_LENGTH = 255;
const MAX_PATH_DEPTH = 16;
const MAX_DECODE_PASSES = 4;
const MAX_RANGE_HEADER_LENGTH = 128;

export const ALLOWED_LOG_EXTENSIONS = new Set([".wpilog", ".wpilogxz", ".hoot", ".dslog", ".dsevents"]);
export const ALLOWED_MEDIA_EXTENSIONS = new Set([".mp4", ".mov", ".webm", ".m4v", ".avi"]);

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

const MATCH_ORDER: Record<string, number> = { P: 1, Q: 2, E: 3 };

// Cloudflare Workers allows up to 6 simultaneous outbound connections per isolate.
const MAX_DRIVE_CONCURRENCY = 6;
const MANIFEST_QUERY_CHUNK_SIZE = 30;

// Isolate-level TTL caches (HTTP responses remain Cache-Control: private).
const ROOT_FOLDER_TTL_MS = 10 * 60_000;
const PATH_ITEM_TTL_MS = 60_000;
const EVENT_LIST_TTL_MS = 60_000;
const EVENT_MATCHES_TTL_MS = 45_000;
const PATH_CACHE_MAX_ENTRIES = 2000;
const MANIFEST_CACHE_MAX_ENTRIES = 1000;

let cachedToken: { key: string; token: string; expiresAtMs: number } | null = null;
let inFlightTokenPromise: { key: string; promise: Promise<string> } | null = null;

const rootFolderCache = new Map<string, CacheEntry<string>>();
const pathItemCache = new Map<string, CacheEntry<DriveItem>>();
const eventListCache = new Map<string, CacheEntry<string[]>>();
const eventMatchesCache = new Map<string, CacheEntry<PortalMatchSummary[]>>();
const parsedManifestCache = new Map<string, CachedManifestContent>();

export function clearDriveCaches(): void {
  cachedToken = null;
  inFlightTokenPromise = null;
  rootFolderCache.clear();
  pathItemCache.clear();
  eventListCache.clear();
  eventMatchesCache.clear();
  parsedManifestCache.clear();
}

export function invalidateAccessToken(failedToken?: string): void {
  if (!failedToken || cachedToken?.token === failedToken) {
    cachedToken = null;
  }
}

function getCache<T>(map: Map<string, CacheEntry<T>>, key: string, nowMs = Date.now()): T | undefined {
  const entry = map.get(key);
  if (!entry) return undefined;
  if (entry.expiresAtMs <= nowMs) {
    map.delete(key);
    return undefined;
  }
  return entry.value;
}

function setCache<T>(
  map: Map<string, CacheEntry<T>>,
  key: string,
  value: T,
  ttlMs: number,
  maxEntries?: number
): void {
  if (maxEntries && !map.has(key) && map.size >= maxEntries) {
    const oldestKey = map.keys().next().value;
    if (oldestKey !== undefined) map.delete(oldestKey);
  }
  map.set(key, { value, expiresAtMs: Date.now() + ttlMs });
}

function setBoundedMap<T>(map: Map<string, T>, key: string, value: T, maxEntries: number): void {
  if (!map.has(key) && map.size >= maxEntries) {
    const oldestKey = map.keys().next().value;
    if (oldestKey !== undefined) map.delete(oldestKey);
  }
  map.set(key, value);
}

function driveScopeKey(env: Env): string {
  const driveId = (env.GOOGLE_SHARED_DRIVE_ID ?? "").trim();
  const rootName = (env.GOOGLE_ROOT_FOLDER_NAME ?? "FRC_MatchData").trim();
  return `${driveId}:${rootName}`;
}

export function hasControlChars(val: string): boolean {
  return CONTROL_CHAR_RE.test(val);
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

export function isSafePathSegment(seg: string): boolean {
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

export function isSafeRelativePath(relPath: string): boolean {
  if (typeof relPath !== "string" || relPath.length === 0) return false;
  if (relPath.includes("\\")) return false;
  const parts = relPath.split("/");
  return parts.length > 0 && parts.length <= MAX_PATH_DEPTH && parts.every(isSafePathSegment);
}

export function decodeAndValidatePathSegments(
  raw: string | string[] | undefined,
  requestUrl?: string
): string[] | null {
  if (requestUrl) {
    try {
      const pathname = new URL(requestUrl).pathname;
      if (ENCODED_SEP_RE.test(pathname)) return null;
      if (pathname.includes("//") || pathname.endsWith("/")) return null;
    } catch {
      return null;
    }
  }

  const rawList = Array.isArray(raw) ? raw : typeof raw === "string" ? [raw] : [];
  if (rawList.length === 0 || rawList.length > MAX_PATH_DEPTH) return null;

  const decoded: string[] = [];
  for (const rawSeg of rawList) {
    if (typeof rawSeg !== "string" || rawSeg.length === 0 || rawSeg.length > MAX_SEGMENT_LENGTH * 3) {
      return null;
    }
    if (ENCODED_SEP_RE.test(rawSeg)) return null;
    if (rawSeg.includes("/") || rawSeg.includes("\\")) return null;
    let seg: string;
    try {
      seg = decodeURIComponent(rawSeg);
    } catch {
      return null;
    }
    if (!isSafePathSegment(seg)) return null;
    decoded.push(seg);
  }
  return decoded;
}

export function getLowerExtension(filename: string): string {
  const dot = filename.lastIndexOf(".");
  return dot > 0 ? filename.slice(dot).toLowerCase() : "";
}

export function isAllowedExtensionForKind(filename: string, kind: DriveFileKind): boolean {
  const ext = getLowerExtension(filename);
  return kind === "logs" ? ALLOWED_LOG_EXTENSIONS.has(ext) : ALLOWED_MEDIA_EXTENSIONS.has(ext);
}

type ParsedByteRange =
  | { kind: "none" }
  | { kind: "ok"; start: number; end: number }
  | { kind: "unsatisfiable" };

export function parseByteRange(rangeHeader: string | null, totalSize: number): ParsedByteRange {
  if (!rangeHeader) return { kind: "none" };
  const trimmed = rangeHeader.trim();
  if (trimmed.length === 0 || trimmed.length > MAX_RANGE_HEADER_LENGTH) return { kind: "none" };

  // Strict RFC 9110 §14.1.2 single byte-range-spec (no interior spaces, no multi-range commas).
  // Unknown units, multi-range specs, and syntactically invalid ranges are ignored (-> 200).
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
    // RFC 9110 §14.1.2: int-range with last-pos < first-pos is syntactically invalid -> ignore (200).
    if (endBig < startBig) {
      return { kind: "none" };
    }
    if (!Number.isSafeInteger(totalSize) || totalSize <= 0) {
      return { kind: "unsatisfiable" };
    }
    const totalBig = BigInt(totalSize);
    if (startBig >= totalBig) {
      return { kind: "unsatisfiable" };
    }
    const maxEndBig = totalBig - 1n;
    const end = endBig >= maxEndBig ? totalSize - 1 : Number(endBig);
    return { kind: "ok", start: Number(startBig), end };
  }

  if (!Number.isSafeInteger(totalSize) || totalSize <= 0) {
    return { kind: "unsatisfiable" };
  }
  if (startBig >= BigInt(totalSize)) {
    return { kind: "unsatisfiable" };
  }
  return { kind: "ok", start: Number(startBig), end: totalSize - 1 };
}

function base64UrlEncode(data: Uint8Array | string): string {
  const bytes = typeof data === "string" ? new TextEncoder().encode(data) : data;
  let bin = "";
  for (let i = 0; i < bytes.length; i++) {
    bin += String.fromCharCode(bytes[i]);
  }
  return btoa(bin).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function pemToArrayBuffer(pem: string): ArrayBuffer {
  const clean = pem
    .replace(/\\n/g, "\n")
    .replace(/-----BEGIN PRIVATE KEY-----/g, "")
    .replace(/-----END PRIVATE KEY-----/g, "")
    .replace(/\s+/g, "");
  const bin = atob(clean);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) {
    bytes[i] = bin.charCodeAt(i);
  }
  return bytes.buffer;
}

export function hasDriveConfig(env: Env): boolean {
  return Boolean(
    env.GOOGLE_SERVICE_ACCOUNT_EMAIL?.trim() &&
      env.GOOGLE_PRIVATE_KEY?.trim() &&
      env.GOOGLE_SHARED_DRIVE_ID?.trim()
  );
}

export async function getAccessToken(env: Env): Promise<string> {
  if (!hasDriveConfig(env)) {
    throw new Error("Google Shared Drive environment variables are not configured");
  }
  const tokenKey = `${env.GOOGLE_SERVICE_ACCOUNT_EMAIL!.trim()}:${env.GOOGLE_SHARED_DRIVE_ID!.trim()}`;
  const nowMs = Date.now();
  if (cachedToken && cachedToken.key === tokenKey && cachedToken.expiresAtMs - 60_000 > nowMs) {
    return cachedToken.token;
  }
  if (inFlightTokenPromise && inFlightTokenPromise.key === tokenKey) {
    return inFlightTokenPromise.promise;
  }

  const promise = (async () => {
    const startMs = Date.now();
    const nowSec = Math.floor(startMs / 1000);
    const header = base64UrlEncode(JSON.stringify({ alg: "RS256", typ: "JWT" }));
    const payload = base64UrlEncode(
      JSON.stringify({
        iss: env.GOOGLE_SERVICE_ACCOUNT_EMAIL!.trim(),
        scope: "https://www.googleapis.com/auth/drive.readonly",
        aud: "https://oauth2.googleapis.com/token",
        iat: nowSec,
        exp: nowSec + 3600,
      })
    );
    const signingInput = `${header}.${payload}`;

    const key = await crypto.subtle.importKey(
      "pkcs8",
      pemToArrayBuffer(env.GOOGLE_PRIVATE_KEY!),
      { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" },
      false,
      ["sign"]
    );
    const sig = await crypto.subtle.sign(
      "RSASSA-PKCS1-v1_5",
      key,
      new TextEncoder().encode(signingInput)
    );
    const jwt = `${signingInput}.${base64UrlEncode(new Uint8Array(sig))}`;

    const tokenResp = await fetch("https://oauth2.googleapis.com/token", {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: new URLSearchParams({
        grant_type: "urn:ietf:params:oauth:grant-type:jwt-bearer",
        assertion: jwt,
      }),
    });
    if (!tokenResp.ok) {
      throw new Error(`OAuth token exchange failed: ${await tokenResp.text()}`);
    }
    const tokenJson = (await tokenResp.json()) as { access_token: string; expires_in: number };
    const expiresInSec =
      typeof tokenJson.expires_in === "number" && Number.isFinite(tokenJson.expires_in)
        ? tokenJson.expires_in
        : 3600;
    cachedToken = {
      key: tokenKey,
      token: tokenJson.access_token,
      expiresAtMs: startMs + expiresInSec * 1000,
    };
    return cachedToken.token;
  })();

  const entry = { key: tokenKey, promise };
  inFlightTokenPromise = entry;
  try {
    return await promise;
  } finally {
    if (inFlightTokenPromise === entry) {
      inFlightTokenPromise = null;
    }
  }
}

async function driveFetch(
  env: Env,
  url: string,
  init?: RequestInit,
  preferredToken?: string
): Promise<Response> {
  const token = preferredToken || (await getAccessToken(env));
  const withAuth = (tok: string): Headers => {
    const headers = new Headers(init?.headers);
    headers.set("Authorization", `Bearer ${tok}`);
    return headers;
  };

  let resp = await fetch(url, { ...init, headers: withAuth(token) });
  if (resp.status === 401) {
    try {
      await resp.body?.cancel();
    } catch {
      // ignore body cancel failures
    }
    invalidateAccessToken(token);
    const freshToken = await getAccessToken(env);
    resp = await fetch(url, { ...init, headers: withAuth(freshToken) });
  }
  return resp;
}

function escapeDriveQuery(val: string): string {
  return val.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
}

async function driveQuery(
  env: Env,
  q: string,
  options?: { includeParents?: boolean; token?: string }
): Promise<DriveItem[]> {
  const driveId = env.GOOGLE_SHARED_DRIVE_ID!.trim();
  const fields = options?.includeParents
    ? "nextPageToken,files(id,name,parents,mimeType,size,modifiedTime)"
    : "nextPageToken,files(id,name,mimeType,size,modifiedTime)";
  const items: DriveItem[] = [];
  let pageToken = "";

  do {
    const params = new URLSearchParams({
      q,
      corpora: "drive",
      driveId,
      supportsAllDrives: "true",
      includeItemsFromAllDrives: "true",
      fields,
      pageSize: "1000",
    });
    if (pageToken) params.set("pageToken", pageToken);

    const resp = await driveFetch(
      env,
      `https://www.googleapis.com/drive/v3/files?${params.toString()}`,
      undefined,
      options?.token
    );
    if (!resp.ok) {
      throw new Error(`Google Drive query failed: ${resp.status} ${await resp.text()}`);
    }
    const body = (await resp.json()) as { files?: DriveItem[]; nextPageToken?: string };
    if (body.files) items.push(...body.files);
    pageToken = body.nextPageToken ?? "";
  } while (pageToken);

  return items;
}

async function mapWithConcurrency<T, R>(
  items: T[],
  limit: number,
  worker: (item: T, index: number) => Promise<R>
): Promise<R[]> {
  if (items.length === 0) return [];
  const results = new Array<R>(items.length);
  let nextIndex = 0;
  const workerCount = Math.max(1, Math.min(limit, items.length));

  const runners = Array.from({ length: workerCount }, async () => {
    while (nextIndex < items.length) {
      const idx = nextIndex++;
      results[idx] = await worker(items[idx], idx);
    }
  });
  await Promise.all(runners);
  return results;
}

export async function getRootFolderId(
  env: Env,
  token?: string,
  options?: { bypassCache?: boolean }
): Promise<string> {
  const driveId = env.GOOGLE_SHARED_DRIVE_ID!.trim();
  const rootName = (env.GOOGLE_ROOT_FOLDER_NAME ?? "FRC_MatchData").trim();
  // Never fall back to the whole Shared Drive, even if GOOGLE_ROOT_FOLDER_NAME is empty/whitespace
  if (!rootName) {
    throw new Error("GOOGLE_ROOT_FOLDER_NAME must not be empty");
  }

  const scopeKey = driveScopeKey(env);
  if (!options?.bypassCache) {
    const cached = getCache(rootFolderCache, scopeKey);
    if (cached) return cached;
  }

  const hits = await driveQuery(
    env,
    `'${escapeDriveQuery(driveId)}' in parents and name = '${escapeDriveQuery(
      rootName
    )}' and mimeType = '${FOLDER_MIME}' and trashed = false`,
    { token }
  );
  // Never fall back to the whole Shared Drive: only the match archive folder is published
  if (!hits[0]) {
    throw new Error(`Root folder '${rootName}' not found in the Shared Drive`);
  }
  setCache(rootFolderCache, scopeKey, hits[0].id, ROOT_FOLDER_TTL_MS);
  return hits[0].id;
}

function invalidatePathCacheForEvent(scopeKey: string, eventDir: string): void {
  const exactKey = `${scopeKey}:${eventDir}`;
  const prefix = `${exactKey}/`;
  for (const key of pathItemCache.keys()) {
    if (key === exactKey || key.startsWith(prefix)) {
      pathItemCache.delete(key);
    }
  }
}

export async function resolvePathToItem(
  env: Env,
  token: string | undefined,
  segments: string[],
  options?: { bypassCache?: boolean }
): Promise<DriveItem | null> {
  if (segments.length === 0 || segments.length > MAX_PATH_DEPTH || !segments.every(isSafePathSegment)) {
    return null;
  }

  const scopeKey = driveScopeKey(env);
  const fullPathKey = `${scopeKey}:${segments.join("/")}`;
  if (!options?.bypassCache) {
    const cachedFull = getCache(pathItemCache, fullPathKey);
    if (cachedFull) return cachedFull;
  }

  let parentId = await getRootFolderId(env, token, { bypassCache: options?.bypassCache });
  let current: DriveItem | null = null;
  let prefixPath = "";

  for (const seg of segments) {
    prefixPath = prefixPath ? `${prefixPath}/${seg}` : seg;
    const prefixKey = `${scopeKey}:${prefixPath}`;
    if (!options?.bypassCache) {
      const cachedStep = getCache(pathItemCache, prefixKey);
      if (cachedStep) {
        current = cachedStep;
        parentId = cachedStep.id;
        continue;
      }
    }

    const hits = await driveQuery(
      env,
      `'${escapeDriveQuery(parentId)}' in parents and name = '${escapeDriveQuery(
        seg
      )}' and trashed = false`,
      { token }
    );
    if (!hits[0]) return null;
    current = hits[0];
    parentId = current.id;
    setCache(pathItemCache, prefixKey, current, PATH_ITEM_TTL_MS, PATH_CACHE_MAX_ENTRIES);
  }
  return current;
}

export async function listEvents(env: Env, options?: ListDriveOptions): Promise<string[]> {
  const scopeKey = driveScopeKey(env);
  if (!options?.refresh) {
    const cached = getCache(eventListCache, scopeKey);
    if (cached) return [...cached];
  }

  const rootId = await getRootFolderId(env, undefined, { bypassCache: options?.refresh });
  const children = await driveQuery(
    env,
    `'${escapeDriveQuery(rootId)}' in parents and mimeType = '${FOLDER_MIME}' and trashed = false`
  );
  const events = children
    .filter((c) => isSafePathSegment(c.name))
    .map((c) => {
      setCache(pathItemCache, `${scopeKey}:${c.name}`, c, PATH_ITEM_TTL_MS, PATH_CACHE_MAX_ENTRIES);
      return c.name;
    })
    .sort()
    .reverse();

  setCache(eventListCache, scopeKey, events, EVENT_LIST_TTL_MS);
  return [...events];
}

function isWpilogPath(pathOrName: string): boolean {
  const lower = pathOrName.toLowerCase();
  return lower.endsWith(".wpilog") || lower.endsWith(".wpilogxz");
}

function classifyFolderFile(relPath: string, filename: string): string {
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

function normalizeManifestFileCategory(relPath: string, filename: string, rawCategory: unknown): string {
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
  return trimmedCategory || classifyFolderFile(relPath, filename);
}

async function listFolderTreeFiles(
  env: Env,
  folderId: string,
  prefix = ""
): Promise<PortalFileEntry[]> {
  const children = await driveQuery(
    env,
    `'${escapeDriveQuery(folderId)}' in parents and trashed = false`
  );
  const results: PortalFileEntry[] = [];
  for (const child of children) {
    if (!isSafePathSegment(child.name)) continue;
    const rel = prefix ? `${prefix}/${child.name}` : child.name;
    if (child.mimeType === FOLDER_MIME) {
      results.push(...(await listFolderTreeFiles(env, child.id, rel)));
    } else {
      const sizeNum = Number(child.size ?? 0);
      results.push({
        relative_path: rel,
        category: classifyFolderFile(rel, child.name),
        original_filename: child.name,
        size_bytes: Number.isFinite(sizeNum) && sizeNum >= 0 ? sizeNum : 0,
      });
    }
  }
  return results;
}

function extractManifestContent(raw: unknown): CachedManifestContent {
  if (!raw || typeof raw !== "object" || Array.isArray(raw)) {
    throw new Error("Manifest root must be a JSON object");
  }
  const obj = raw as Record<string, unknown>;
  const bundleKind = typeof obj.bundle_kind === "string" ? obj.bundle_kind.trim().toLowerCase() : "";
  if (bundleKind === "staged" || bundleKind === "unsorted") {
    return { skip: true };
  }

  if (!Array.isArray(obj.files)) {
    throw new Error("Manifest 'files' must be an array");
  }

  const files: PortalFileEntry[] = [];
  let structuredFileObjects = 0;
  for (const entry of obj.files) {
    if (!entry || typeof entry !== "object" || Array.isArray(entry)) continue;
    const f = entry as Record<string, unknown>;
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
    const fileEntry: PortalFileEntry = {
      relative_path: relPath,
      category: normalizeManifestFileCategory(relPath, originalFilename, f.category),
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
    return { skip: true };
  }

  const rawMatchType = typeof obj.match_type === "string" ? obj.match_type.toUpperCase() : null;
  const matchType: "P" | "Q" | "E" | null =
    rawMatchType === "P" || rawMatchType === "Q" || rawMatchType === "E" ? rawMatchType : null;
  const rawMatchNum = obj.match_number;
  const matchNumber =
    typeof rawMatchNum === "number" && Number.isFinite(rawMatchNum) ? rawMatchNum : null;

  return {
    skip: false,
    event_code: typeof obj.event_code === "string" && obj.event_code.trim() ? obj.event_code.trim() : undefined,
    manifest_event_dir: typeof obj.event_dir === "string" ? obj.event_dir : undefined,
    manifest_match_dir: typeof obj.match_dir === "string" ? obj.match_dir : undefined,
    display_name:
      typeof obj.display_name === "string" && obj.display_name.trim() ? obj.display_name.trim() : undefined,
    match_type: matchType,
    match_number: matchNumber,
    updated_at: typeof obj.updated_at === "string" && obj.updated_at.trim() ? obj.updated_at.trim() : undefined,
    files,
  };
}

function deriveEventCode(eventDir: string): string {
  return eventDir.includes("_") ? eventDir.split("_").slice(1).join("_") : eventDir;
}

function projectManifestToSummary(
  cached: CachedManifestContent,
  eventDir: string,
  matchDir: string,
  fallbackModifiedTime?: string
): PortalMatchSummary {
  const folderMatch = MATCH_DIR_RE.exec(matchDir);
  const matchDirChanged = Boolean(cached.manifest_match_dir && cached.manifest_match_dir !== matchDir);
  const eventDirChanged = Boolean(cached.manifest_event_dir && cached.manifest_event_dir !== eventDir);

  const matchType: "P" | "Q" | "E" | null = matchDirChanged
    ? folderMatch
      ? (folderMatch[1].toUpperCase() as "P" | "Q" | "E")
      : null
    : (cached.match_type ?? (folderMatch ? (folderMatch[1].toUpperCase() as "P" | "Q" | "E") : null));

  const matchNumber: number | null = matchDirChanged
    ? folderMatch
      ? Number(folderMatch[2])
      : null
    : (cached.match_number ?? (folderMatch ? Number(folderMatch[2]) : null));

  const displayName = matchDirChanged ? matchDir : (cached.display_name ?? matchDir);
  const eventCode = eventDirChanged ? deriveEventCode(eventDir) : (cached.event_code ?? deriveEventCode(eventDir));

  return {
    bundle_id: `${eventDir}/${matchDir}`,
    event_code: eventCode,
    event_dir: eventDir,
    match_dir: matchDir,
    display_name: displayName,
    match_type: matchType,
    match_number: matchNumber,
    updated_at: cached.updated_at ?? fallbackModifiedTime ?? new Date(0).toISOString(),
    files: (cached.files ?? []).map((f) => {
      const entry: PortalFileEntry = {
        relative_path: f.relative_path,
        category: f.category,
        original_filename: f.original_filename,
        size_bytes: f.size_bytes,
      };
      if (
        typeof f.title_card_seconds === "number" &&
        Number.isFinite(f.title_card_seconds) &&
        f.title_card_seconds >= 0
      ) {
        entry.title_card_seconds = f.title_card_seconds;
      }
      return entry;
    }),
  };
}

function buildFallbackMatchSummary(
  eventDir: string,
  mf: DriveItem,
  files: PortalFileEntry[]
): PortalMatchSummary {
  const m = MATCH_DIR_RE.exec(mf.name);
  return {
    bundle_id: `${eventDir}/${mf.name}`,
    event_code: deriveEventCode(eventDir),
    event_dir: eventDir,
    match_dir: mf.name,
    display_name: mf.name,
    match_type: m ? (m[1].toUpperCase() as "P" | "Q" | "E") : null,
    match_number: m ? Number(m[2]) : null,
    updated_at: mf.modifiedTime ?? new Date(0).toISOString(),
    files,
  };
}

function parseTimestampMs(iso: string | undefined): number {
  if (!iso) return 0;
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? ms : 0;
}

export function sortMatchSummaries(summaries: PortalMatchSummary[]): PortalMatchSummary[] {
  return summaries.sort((a, b) => {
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

async function fetchManifestsForFolders(
  env: Env,
  folders: DriveItem[]
): Promise<Map<string, DriveItem>> {
  const manifestByParent = new Map<string, DriveItem>();
  if (folders.length === 0) return manifestByParent;

  const validParentIds = new Set(folders.map((f) => f.id));
  const chunks: DriveItem[][] = [];
  for (let i = 0; i < folders.length; i += MANIFEST_QUERY_CHUNK_SIZE) {
    chunks.push(folders.slice(i, i + MANIFEST_QUERY_CHUNK_SIZE));
  }

  const chunkResults = await mapWithConcurrency(chunks, MAX_DRIVE_CONCURRENCY, async (chunk) => {
    const parentClause = chunk.map((f) => `'${escapeDriveQuery(f.id)}' in parents`).join(" or ");
    return driveQuery(env, `(${parentClause}) and name = 'manifest.json' and trashed = false`, {
      includeParents: true,
    });
  });

  for (const items of chunkResults) {
    for (const item of items) {
      for (const parentId of item.parents ?? []) {
        if (!validParentIds.has(parentId)) continue;
        const existing = manifestByParent.get(parentId);
        if (
          !existing ||
          parseTimestampMs(item.modifiedTime) > parseTimestampMs(existing.modifiedTime)
        ) {
          manifestByParent.set(parentId, item);
        }
      }
    }
  }
  return manifestByParent;
}

export async function listMatchesForEvent(
  env: Env,
  eventDir: string,
  options?: ListDriveOptions
): Promise<PortalMatchSummary[]> {
  if (!isSafePathSegment(eventDir)) return [];

  const scopeKey = driveScopeKey(env);
  const eventCacheKey = `${scopeKey}:${eventDir}`;
  if (!options?.refresh) {
    const cached = getCache(eventMatchesCache, eventCacheKey);
    if (cached) return cached.map((m) => ({ ...m, files: m.files.map((f) => ({ ...f })) }));
  } else {
    invalidatePathCacheForEvent(scopeKey, eventDir);
  }

  const eventFolder = await resolvePathToItem(env, undefined, [eventDir], {
    bypassCache: options?.refresh,
  });
  if (!eventFolder || eventFolder.mimeType !== FOLDER_MIME) {
    eventMatchesCache.delete(eventCacheKey);
    return [];
  }

  const allMatchFolders = await driveQuery(
    env,
    `'${escapeDriveQuery(eventFolder.id)}' in parents and mimeType = '${FOLDER_MIME}' and trashed = false`
  );
  const validMatchFolders = allMatchFolders.filter((mf) => isSafePathSegment(mf.name));
  for (const mf of validMatchFolders) {
    setCache(
      pathItemCache,
      `${scopeKey}:${eventDir}/${mf.name}`,
      mf,
      PATH_ITEM_TTL_MS,
      PATH_CACHE_MAX_ENTRIES
    );
  }

  const manifestByParent = await fetchManifestsForFolders(env, validMatchFolders);

  const resolved = await mapWithConcurrency(
    validMatchFolders,
    MAX_DRIVE_CONCURRENCY,
    async (mf): Promise<PortalMatchSummary | null> => {
      const manifestItem = manifestByParent.get(mf.id);
      if (manifestItem) {
        try {
          const modifiedTime = manifestItem.modifiedTime?.trim() ?? "";
          const manifestKey = modifiedTime ? `${scopeKey}:${manifestItem.id}:${modifiedTime}` : null;
          let cached = manifestKey ? parsedManifestCache.get(manifestKey) : undefined;
          if (!cached) {
            const resp = await driveFetch(
              env,
              `https://www.googleapis.com/drive/v3/files/${encodeURIComponent(
                manifestItem.id
              )}?alt=media&supportsAllDrives=true`
            );
            if (resp.ok) {
              const rawText = await resp.text();
              const parsed = JSON.parse(rawText) as unknown;
              cached = extractManifestContent(parsed);
              if (manifestKey) {
                setBoundedMap(parsedManifestCache, manifestKey, cached, MANIFEST_CACHE_MAX_ENTRIES);
              }
            } else {
              try {
                await resp.body?.cancel();
              } catch {
                // ignore
              }
            }
          }
          if (cached) {
            if (cached.skip) return null;
            return projectManifestToSummary(
              cached,
              eventDir,
              mf.name,
              mf.modifiedTime ?? manifestItem.modifiedTime
            );
          }
        } catch (err) {
          console.warn(
            `Corrupt or unreadable manifest.json in ${eventDir}/${mf.name}; falling back to folder listing`,
            err
          );
        }
      }

      try {
        const files = await listFolderTreeFiles(env, mf.id);
        if (files.length === 0) return null;
        return buildFallbackMatchSummary(eventDir, mf, files);
      } catch (err) {
        console.warn(`Failed to list files for ${eventDir}/${mf.name}`, err);
        return null;
      }
    }
  );

  const summaries = sortMatchSummaries(
    resolved.filter((item): item is PortalMatchSummary => item !== null)
  );
  setCache(eventMatchesCache, eventCacheKey, summaries, EVENT_MATCHES_TTL_MS);
  return summaries.map((m) => ({ ...m, files: m.files.map((f) => ({ ...f })) }));
}

export async function listAllWpilogPaths(env: Env, folderFilter?: string): Promise<string[]> {
  if (folderFilter !== undefined && !isSafePathSegment(folderFilter)) {
    return [];
  }
  const events = folderFilter ? [folderFilter] : await listEvents(env);
  const paths: string[] = [];
  for (const ev of events) {
    const matches = await listMatchesForEvent(env, ev);
    for (const m of matches) {
      for (const f of m.files) {
        if (isWpilogPath(f.relative_path)) {
          paths.push(`${m.event_dir}/${m.match_dir}/${f.relative_path}`);
        }
      }
    }
  }
  return paths;
}

function buildFileHeaders(itemName: string, kind: DriveFileKind): Headers {
  const respHeaders = withSecurityHeaders({ "Cache-Control": "private, max-age=300" });
  respHeaders.set("accept-ranges", "bytes");

  // Never trust Drive's content type: match files come from USB drives, phones and cameras, and
  // an uploaded .html/.svg must not run as a page on the portal origin.
  const ext = getLowerExtension(itemName);
  const contentType =
    kind === "media" ? (MEDIA_CONTENT_TYPES[ext] ?? "application/octet-stream") : "application/octet-stream";
  const isInline = kind === "media" && Boolean(INLINE_VIDEO_TYPES[ext]);

  respHeaders.set("content-type", contentType);
  respHeaders.set(
    "content-disposition",
    `${isInline ? "inline" : "attachment"}; filename*=UTF-8''${encodeURIComponent(itemName)}`
  );
  respHeaders.set("content-security-policy", "default-src 'none'; sandbox");
  return respHeaders;
}

async function resolveFileSize(env: Env, item: DriveItem): Promise<number | null> {
  if (item.size !== undefined && /^\d+$/.test(item.size)) {
    const parsed = Number(item.size);
    if (Number.isSafeInteger(parsed) && parsed >= 0) return parsed;
  }
  const metaResp = await driveFetch(
    env,
    `https://www.googleapis.com/drive/v3/files/${encodeURIComponent(
      item.id
    )}?fields=size&supportsAllDrives=true`
  );
  if (!metaResp.ok) {
    try {
      await metaResp.body?.cancel();
    } catch {
      // ignore
    }
    return null;
  }
  const meta = (await metaResp.json()) as { size?: string };
  if (meta.size !== undefined && /^\d+$/.test(meta.size)) {
    const parsed = Number(meta.size);
    if (Number.isSafeInteger(parsed) && parsed >= 0) return parsed;
  }
  return null;
}

export async function streamDriveFileByPath(
  env: Env,
  segments: string[],
  request: Request,
  kind: DriveFileKind
): Promise<Response> {
  const isHead = request.method.toUpperCase() === "HEAD";

  if (segments.length === 0 || segments.length > MAX_PATH_DEPTH || !segments.every(isSafePathSegment)) {
    return new Response(isHead ? null : "Invalid file path", {
      status: 400,
      headers: withSecurityHeaders(),
    });
  }
  const filename = segments[segments.length - 1];
  if (!isAllowedExtensionForKind(filename, kind)) {
    return new Response(isHead ? null : "File type not allowed", {
      status: 403,
      headers: withSecurityHeaders(),
    });
  }
  if (!hasDriveConfig(env)) {
    return new Response(
      isHead ? null : JSON.stringify({ error: "Portal Drive storage is not configured" }),
      {
        status: 503,
        headers: withSecurityHeaders({ "Content-Type": "application/json; charset=utf-8" }),
      }
    );
  }

  const item = await resolvePathToItem(env, undefined, segments);
  if (!item || item.mimeType === FOLDER_MIME) {
    return new Response(isHead ? null : "File not found", {
      status: 404,
      headers: withSecurityHeaders(),
    });
  }

  const rangeHdr = request.headers.get("range");
  let totalSize: number | null = null;
  let parsedRange: ParsedByteRange = { kind: "none" };

  if (isHead || rangeHdr !== null) {
    totalSize = await resolveFileSize(env, item);
    if (totalSize !== null) {
      parsedRange = parseByteRange(rangeHdr, totalSize);
      if (parsedRange.kind === "unsatisfiable") {
        return new Response(isHead ? null : "Range Not Satisfiable", {
          status: 416,
          headers: withSecurityHeaders({
            "Accept-Ranges": "bytes",
            "Content-Range": `bytes */${totalSize}`,
          }),
        });
      }
    }
  }

  if (isHead) {
    const respHeaders = buildFileHeaders(item.name, kind);
    if (totalSize !== null) {
      if (parsedRange.kind === "ok") {
        respHeaders.set("content-range", `bytes ${parsedRange.start}-${parsedRange.end}/${totalSize}`);
        respHeaders.set("content-length", String(parsedRange.end - parsedRange.start + 1));
        return new Response(null, { status: 206, headers: respHeaders });
      }
      respHeaders.set("content-length", String(totalSize));
    }
    return new Response(null, { status: 200, headers: respHeaders });
  }

  const upstreamHeaders = new Headers();
  if (parsedRange.kind === "ok") {
    upstreamHeaders.set("Range", `bytes=${parsedRange.start}-${parsedRange.end}`);
  }

  const upstream = await driveFetch(
    env,
    `https://www.googleapis.com/drive/v3/files/${encodeURIComponent(
      item.id
    )}?alt=media&supportsAllDrives=true`,
    { headers: upstreamHeaders }
  );

  if (!upstream.ok && upstream.status !== 206) {
    if (upstream.status === 404) {
      try {
        await upstream.body?.cancel();
      } catch {
        // ignore body cancel failures
      }
      pathItemCache.delete(`${driveScopeKey(env)}:${segments.join("/")}`);
      return new Response("File not found", { status: 404, headers: withSecurityHeaders() });
    }
    if (upstream.status === 416) {
      try {
        await upstream.body?.cancel();
      } catch {
        // ignore body cancel failures
      }
      pathItemCache.delete(`${driveScopeKey(env)}:${segments.join("/")}`);
      const errHeaders = withSecurityHeaders({ "Accept-Ranges": "bytes" });
      const contentRange = upstream.headers.get("content-range");
      if (contentRange) errHeaders.set("content-range", contentRange);
      return new Response("Range Not Satisfiable", { status: 416, headers: errHeaders });
    }
    const errText = await upstream.text().catch(() => "");
    return serverErrorResponse(
      new Error(`Google Drive media fetch failed (${upstream.status}): ${errText.slice(0, 200)}`),
      "Failed to load file"
    );
  }

  const respHeaders = buildFileHeaders(item.name, kind);
  for (const key of ["content-length", "content-range", "accept-ranges"]) {
    const val = upstream.headers.get(key);
    if (val) respHeaders.set(key, val);
  }

  return new Response(upstream.body, {
    status: upstream.status,
    headers: respHeaders,
  });
}
