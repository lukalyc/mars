import { serverErrorResponse, withSecurityHeaders, type Env } from "./auth";

interface DriveItem {
  id: string;
  name: string;
  mimeType: string;
  size?: string;
  modifiedTime?: string;
}

export interface PortalFileEntry {
  relative_path: string;
  category: string;
  original_filename: string;
  size_bytes: number;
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

const FOLDER_MIME = "application/vnd.google-apps.folder";
const INLINE_VIDEO_TYPES: Record<string, string> = {
  ".mp4": "video/mp4",
  ".m4v": "video/mp4",
  ".mov": "video/quicktime",
  ".webm": "video/webm",
};
let cachedToken: { token: string; expiresAtMs: number } | null = null;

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
  const nowMs = Date.now();
  if (cachedToken && cachedToken.expiresAtMs - 60_000 > nowMs) {
    return cachedToken.token;
  }
  if (!hasDriveConfig(env)) {
    throw new Error("Google Shared Drive environment variables are not configured");
  }

  const nowSec = Math.floor(nowMs / 1000);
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
  cachedToken = {
    token: tokenJson.access_token,
    expiresAtMs: nowMs + tokenJson.expires_in * 1000,
  };
  return cachedToken.token;
}

function escapeDriveQuery(val: string): string {
  return val.replace(/\\/g, "\\\\").replace(/'/g, "\\'");
}

async function driveQuery(env: Env, token: string, q: string): Promise<DriveItem[]> {
  const driveId = env.GOOGLE_SHARED_DRIVE_ID!.trim();
  const items: DriveItem[] = [];
  let pageToken = "";

  do {
    const params = new URLSearchParams({
      q,
      corpora: "drive",
      driveId,
      supportsAllDrives: "true",
      includeItemsFromAllDrives: "true",
      fields: "nextPageToken,files(id,name,mimeType,size,modifiedTime)",
      pageSize: "1000",
    });
    if (pageToken) params.set("pageToken", pageToken);

    const resp = await fetch(`https://www.googleapis.com/drive/v3/files?${params.toString()}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!resp.ok) {
      throw new Error(`Google Drive query failed: ${resp.status} ${await resp.text()}`);
    }
    const body = (await resp.json()) as { files?: DriveItem[]; nextPageToken?: string };
    if (body.files) items.push(...body.files);
    pageToken = body.nextPageToken ?? "";
  } while (pageToken);

  return items;
}

export async function getRootFolderId(env: Env, token: string): Promise<string> {
  const driveId = env.GOOGLE_SHARED_DRIVE_ID!.trim();
  const rootName = (env.GOOGLE_ROOT_FOLDER_NAME ?? "FRC_MatchData").trim();
  // Never fall back to the whole Shared Drive, even if GOOGLE_ROOT_FOLDER_NAME is empty/whitespace
  if (!rootName) {
    throw new Error("GOOGLE_ROOT_FOLDER_NAME must not be empty");
  }

  const hits = await driveQuery(
    env,
    token,
    `'${escapeDriveQuery(driveId)}' in parents and name = '${escapeDriveQuery(
      rootName
    )}' and mimeType = '${FOLDER_MIME}' and trashed = false`
  );
  // Never fall back to the whole Shared Drive: only the match archive folder is published
  if (!hits[0]) {
    throw new Error(`Root folder '${rootName}' not found in the Shared Drive`);
  }
  return hits[0].id;
}

export async function resolvePathToItem(
  env: Env,
  token: string,
  segments: string[]
): Promise<DriveItem | null> {
  let parentId = await getRootFolderId(env, token);
  let current: DriveItem | null = null;

  for (const seg of segments) {
    if (!seg) continue;
    const hits = await driveQuery(
      env,
      token,
      `'${escapeDriveQuery(parentId)}' in parents and name = '${escapeDriveQuery(
        seg
      )}' and trashed = false`
    );
    if (!hits[0]) return null;
    current = hits[0];
    parentId = current.id;
  }
  return current;
}

export async function listEvents(env: Env): Promise<string[]> {
  const token = await getAccessToken(env);
  const rootId = await getRootFolderId(env, token);
  const children = await driveQuery(
    env,
    token,
    `'${escapeDriveQuery(rootId)}' in parents and mimeType = '${FOLDER_MIME}' and trashed = false`
  );
  return children
    .map((c) => c.name)
    .filter((name) => !name.startsWith("_") && !name.startsWith("."))
    .sort()
    .reverse();
}

async function listFolderTreeFiles(
  env: Env,
  token: string,
  folderId: string,
  prefix = ""
): Promise<PortalFileEntry[]> {
  const children = await driveQuery(
    env,
    token,
    `'${escapeDriveQuery(folderId)}' in parents and trashed = false`
  );
  const results: PortalFileEntry[] = [];
  for (const child of children) {
    const rel = prefix ? `${prefix}/${child.name}` : child.name;
    if (child.mimeType === FOLDER_MIME) {
      results.push(...(await listFolderTreeFiles(env, token, child.id, rel)));
    } else if (child.name !== "manifest.json" && !child.name.startsWith(".")) {
      let category = "other";
      const lower = child.name.toLowerCase();
      if (lower.endsWith(".wpilog")) category = "robot_log";
      else if (lower.endsWith(".hoot")) category = "hoot_log";
      else if (rel.startsWith("ds/") || lower.endsWith(".dslog") || lower.endsWith(".dsevents"))
        category = "ds_log";
      else if (rel.startsWith("robot/")) category = "robot_log";
      else if (rel.startsWith("video/")) category = "field_video";
      else if (rel.startsWith("limelight/") && (lower.endsWith(".mp4") || lower.endsWith(".avi")))
        category = "limelight_video";
      results.push({
        relative_path: rel,
        category,
        original_filename: child.name,
        size_bytes: Number(child.size ?? 0),
      });
    }
  }
  return results;
}

const MATCH_ORDER: Record<string, number> = { P: 1, Q: 2, E: 3 };

export async function listMatchesForEvent(
  env: Env,
  eventDir: string
): Promise<PortalMatchSummary[]> {
  const token = await getAccessToken(env);
  const eventFolder = await resolvePathToItem(env, token, [eventDir]);
  if (!eventFolder) return [];

  const matchFolders = await driveQuery(
    env,
    token,
    `'${escapeDriveQuery(eventFolder.id)}' in parents and mimeType = '${FOLDER_MIME}' and trashed = false`
  );

  const summaries: PortalMatchSummary[] = [];
  await Promise.all(
    matchFolders
      .filter((mf) => !mf.name.startsWith("_") && !mf.name.startsWith("."))
      .map(async (mf) => {
      const topChildren = await driveQuery(
        env,
        token,
        `'${escapeDriveQuery(mf.id)}' in parents and trashed = false`
      );
      const manifestItem = topChildren.find((c) => c.name === "manifest.json");
      if (manifestItem) {
        const resp = await fetch(
          `https://www.googleapis.com/drive/v3/files/${manifestItem.id}?alt=media&supportsAllDrives=true`,
          { headers: { Authorization: `Bearer ${token}` } }
        );
        if (resp.ok) {
          const parsed = (await resp.json()) as PortalMatchSummary & { bundle_kind?: string };
          if (parsed.bundle_kind === "staged" || parsed.bundle_kind === "unsorted") return;
          if (!parsed.files?.length) return;
          parsed.event_dir = parsed.event_dir || eventDir;
          parsed.match_dir = parsed.match_dir || mf.name;
          parsed.files = parsed.files.map((f) => {
            const lower = f.original_filename.toLowerCase();
            if (lower.endsWith(".hoot")) return { ...f, category: "hoot_log" };
            if (lower.endsWith(".dslog") || lower.endsWith(".dsevents")) return { ...f, category: "ds_log" };
            return f;
          });
          summaries.push(parsed);
          return;
        }
      }

      const files = await listFolderTreeFiles(env, token, mf.id);
      const m = /^(P|Q|E)(\d+)$/.exec(mf.name);
      summaries.push({
        bundle_id: `${eventDir}_${mf.name}`,
        event_code: eventDir.includes("_") ? eventDir.split("_").slice(1).join("_") : eventDir,
        event_dir: eventDir,
        match_dir: mf.name,
        display_name: mf.name,
        match_type: m ? (m[1] as "P" | "Q" | "E") : null,
        match_number: m ? Number(m[2]) : null,
        updated_at: mf.modifiedTime ?? new Date().toISOString(),
        files,
      });
    })
  );

  summaries.sort((a, b) => {
    const ta = MATCH_ORDER[a.match_type ?? ""] ?? 0;
    const tb = MATCH_ORDER[b.match_type ?? ""] ?? 0;
    if (ta !== tb) return tb - ta;
    return (b.match_number ?? 0) - (a.match_number ?? 0);
  });

  return summaries;
}

export async function listAllWpilogPaths(env: Env, folderFilter?: string): Promise<string[]> {
  const events = folderFilter ? [folderFilter] : await listEvents(env);
  const paths: string[] = [];
  for (const ev of events) {
    const matches = await listMatchesForEvent(env, ev);
    for (const m of matches) {
      for (const f of m.files) {
        if (
        f.original_filename.toLowerCase().endsWith(".wpilog") ||
        (f.category === "robot_log" && !f.original_filename.toLowerCase().endsWith(".hoot"))
      ) {
          paths.push(`${m.event_dir}/${m.match_dir}/${f.relative_path}`);
        }
      }
    }
  }
  return paths;
}

export async function streamDriveFileByPath(
  env: Env,
  segments: string[],
  request: Request
): Promise<Response> {
  const token = await getAccessToken(env);
  const item = await resolvePathToItem(env, token, segments);
  if (!item || item.mimeType === FOLDER_MIME) {
    return new Response("File not found", { status: 404, headers: withSecurityHeaders() });
  }

  const upstreamHeaders = new Headers({ Authorization: `Bearer ${token}` });
  const rangeHdr = request.headers.get("range");
  if (rangeHdr) {
    upstreamHeaders.set("Range", rangeHdr);
  }

  const upstream = await fetch(
    `https://www.googleapis.com/drive/v3/files/${item.id}?alt=media&supportsAllDrives=true`,
    { headers: upstreamHeaders }
  );

  if (!upstream.ok && upstream.status !== 206) {
    if (upstream.status === 404) {
      return new Response("File not found", { status: 404, headers: withSecurityHeaders() });
    }
    if (upstream.status === 416) {
      return new Response("Range not satisfiable", { status: 416, headers: withSecurityHeaders() });
    }
    const errText = await upstream.text().catch(() => "");
    return serverErrorResponse(
      new Error(`Google Drive media fetch failed (${upstream.status}): ${errText.slice(0, 200)}`),
      "Failed to load file"
    );
  }

  const respHeaders = withSecurityHeaders({ "Cache-Control": "private, max-age=300" });
  for (const key of ["content-length", "content-range", "accept-ranges"]) {
    const val = upstream.headers.get(key);
    if (val) respHeaders.set(key, val);
  }
  if (!respHeaders.has("accept-ranges")) {
    respHeaders.set("accept-ranges", "bytes");
  }
  // Never trust Drive's content type: match files come from USB drives, phones and cameras, and
  // an uploaded .html/.svg must not run as a page on the portal origin.
  const lower = item.name.toLowerCase();
  const ext = lower.includes(".") ? lower.slice(lower.lastIndexOf(".")) : "";
  const videoType = INLINE_VIDEO_TYPES[ext];
  respHeaders.set("content-type", videoType ?? "application/octet-stream");
  respHeaders.set(
    "content-disposition",
    `${videoType ? "inline" : "attachment"}; filename*=UTF-8''${encodeURIComponent(item.name)}`
  );
  respHeaders.set("content-security-policy", "default-src 'none'; sandbox");

  return new Response(upstream.body, {
    status: upstream.status,
    headers: respHeaders,
  });
}
