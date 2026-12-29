import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import { before, beforeEach, afterEach, describe, it } from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";

const TEST_DIR = path.dirname(fileURLToPath(import.meta.url));
const PORTAL_ROOT = path.resolve(TEST_DIR, "..");

const BUILD_DIR = process.env.WEB_PORTAL_API_BUILD_DIR;
if (!BUILD_DIR) {
  throw new Error("WEB_PORTAL_API_BUILD_DIR is not set; run via `npm run test:api`.");
}

function importBuilt(relJsPath) {
  return import(pathToFileURL(path.join(BUILD_DIR, relJsPath)).href);
}

const [
  authLib,
  gdriveLib,
  authRoute,
  eventsRoute,
  matchesRoute,
  logsIndexRoute,
  logsFileRoute,
  mediaFileRoute,
] = await Promise.all([
  importBuilt("functions/api/_lib/auth.js"),
  importBuilt("functions/api/_lib/gdrive.js"),
  importBuilt("functions/api/auth.js"),
  importBuilt("functions/api/events.js"),
  importBuilt("functions/api/matches.js"),
  importBuilt("functions/api/logs/index.js"),
  importBuilt("functions/api/logs/[[path]].js"),
  importBuilt("functions/api/media/[[path]].js"),
]);

const FOLDER_MIME = "application/vnd.google-apps.folder";
const DRIVE_ID = "0ADriveTeam118Test";
const ROOT_NAME = "FRC_MatchData";
const ROOT_ID = "folder-root-frc";

let rsaPrivatePem = "";
let rsaPublicKey = null;

function arrayBufferToPem(buf) {
  const b64 = Buffer.from(buf).toString("base64");
  const lines = b64.match(/.{1,64}/g) ?? [];
  return `-----BEGIN PRIVATE KEY-----\n${lines.join("\n")}\n-----END PRIVATE KEY-----`;
}

function base64UrlToBuffer(str) {
  const padded = str.replace(/-/g, "+").replace(/_/g, "/") + "===".slice((str.length + 3) % 4);
  return Buffer.from(padded, "base64");
}

function makeEnv(overrides = {}) {
  return {
    GOOGLE_SERVICE_ACCOUNT_EMAIL: "portal-reader@team118-test.iam.gserviceaccount.com",
    GOOGLE_PRIVATE_KEY: rsaPrivatePem,
    GOOGLE_SHARED_DRIVE_ID: DRIVE_ID,
    GOOGLE_ROOT_FOLDER_NAME: ROOT_NAME,
    PORTAL_PUBLIC: "true",
    ...overrides,
  };
}

function makeCtx(request, env, params = {}) {
  return { request, env, params };
}

/**
 * In-memory Google Drive v3 + OAuth2 fetch mock supporting:
 * - parent-OR batched queries: `('id1' in parents or 'id2' in parents) and name = 'manifest.json' and trashed = false`
 * - single parent queries with optional `name = '...'` and `mimeType = '...'`
 * - pagination via `nextPageToken` (configurable page size)
 * - metadata-only GET (`?fields=size`) and media download (`?alt=media`) with Range headers
 * - concurrency tracking (`maxConcurrentFetches`) & call categorization counters
 * - configurable 401 injection for token invalidation tests
 */
function createMockDrive(options = {}) {
  const items = new Map();
  const contents = new Map();
  const delayMs = options.delayMs ?? 0;
  const maxPageSize = options.maxPageSize ?? 1000;
  const oauthDelayMs = options.oauthDelayMs ?? 0;

  // Root folder inside Shared Drive
  items.set(ROOT_ID, {
    id: ROOT_ID,
    name: ROOT_NAME,
    mimeType: FOLDER_MIME,
    parents: [DRIVE_ID],
    modifiedTime: "2026-03-01T00:00:00.000Z",
  });

  let nextId = 1;
  let tokenCounter = 0;
  let activeFetches = 0;
  let maxConcurrentFetches = 0;
  const rejectedTokens = new Set();

  const stats = {
    oauthPosts: 0,
    driveQueries: 0,
    batchedManifestQueries: 0,
    altMediaFetches: 0,
    metadataFetches: 0,
    totalFetches: 0,
    lastJwtAssertion: null,
    get maxConcurrentFetches() {
      return maxConcurrentFetches;
    },
    resetCounters() {
      this.oauthPosts = 0;
      this.driveQueries = 0;
      this.batchedManifestQueries = 0;
      this.altMediaFetches = 0;
      this.metadataFetches = 0;
      this.totalFetches = 0;
      maxConcurrentFetches = 0;
    },
  };

  function addFolder(parentId, name, opts = {}) {
    const id = opts.id ?? `folder-${nextId++}`;
    items.set(id, {
      id,
      name,
      mimeType: FOLDER_MIME,
      parents: [parentId],
      modifiedTime: opts.modifiedTime ?? "2026-03-20T12:00:00.000Z",
    });
    return id;
  }

  function addFile(parentId, name, body, opts = {}) {
    const id = opts.id ?? `file-${nextId++}`;
    const buf = Buffer.isBuffer(body) ? body : Buffer.from(String(body), "utf-8");
    const item = {
      id,
      name,
      mimeType: opts.mimeType ?? "application/octet-stream",
      parents: [parentId],
    };
    if (opts.omitSize !== true) {
      item.size = String(opts.size ?? buf.length);
    }
    if (opts.omitModifiedTime !== true) {
      item.modifiedTime = opts.modifiedTime ?? "2026-03-20T12:00:00.000Z";
    }
    items.set(id, item);
    contents.set(id, buf);
    return id;
  }

  function deleteItem(id) {
    items.delete(id);
    contents.delete(id);
  }

  function updateFile(id, body, modifiedTime) {
    const existing = items.get(id);
    if (!existing) throw new Error(`Unknown mock Drive file ${id}`);
    const buf = Buffer.isBuffer(body) ? body : Buffer.from(String(body), "utf-8");
    existing.size = String(buf.length);
    if (modifiedTime !== undefined) {
      existing.modifiedTime = modifiedTime;
    }
    contents.set(id, buf);
  }

  function rejectToken(tok) {
    rejectedTokens.add(tok);
  }

  async function sleep(ms) {
    if (ms > 0) await new Promise((resolve) => setTimeout(resolve, ms));
  }

  function matchDriveQuery(q) {
    const parentMatches = [...q.matchAll(/'([^']+)' in parents/g)].map((m) => m[1]);
    const nameMatch = /name = '((?:\\'|[^'])*)'/.exec(q);
    const expectedName = nameMatch ? nameMatch[1].replace(/\\'/g, "'").replace(/\\\\/g, "\\") : null;
    const mimeMatch = /mimeType = '([^']+)'/.exec(q);
    const expectedMime = mimeMatch ? mimeMatch[1] : null;

    const matched = [];
    for (const item of items.values()) {
      if (parentMatches.length > 0) {
        const hasParent = (item.parents ?? []).some((p) => parentMatches.includes(p));
        if (!hasParent) continue;
      }
      if (expectedName !== null && item.name !== expectedName) continue;
      if (expectedMime !== null && item.mimeType !== expectedMime) continue;
      matched.push({ ...item });
    }
    return { matched, parentCount: parentMatches.length, expectedName };
  }

  async function mockFetch(input, init = {}) {
    const urlStr = typeof input === "string" ? input : input.url;
    const url = new URL(urlStr);

    stats.totalFetches += 1;
    activeFetches += 1;
    if (activeFetches > maxConcurrentFetches) {
      maxConcurrentFetches = activeFetches;
    }

    try {
      // 1. OAuth2 token endpoint
      if (url.origin === "https://oauth2.googleapis.com" && url.pathname === "/token") {
        stats.oauthPosts += 1;
        await sleep(oauthDelayMs);
        const bodyParams = new URLSearchParams(String(init.body ?? ""));
        stats.lastJwtAssertion = bodyParams.get("assertion");
        tokenCounter += 1;
        return new Response(
          JSON.stringify({ access_token: `mock-access-token-${tokenCounter}`, expires_in: 3600 }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }

      // 2. Google Drive v3 API
      if (url.origin === "https://www.googleapis.com" && url.pathname.startsWith("/drive/v3/files")) {
        await sleep(delayMs);

        const headers = new Headers(init.headers);
        const authHdr = headers.get("authorization") ?? "";
        const bearer = authHdr.startsWith("Bearer ") ? authHdr.slice(7) : "";
        if (!bearer || rejectedTokens.has(bearer)) {
          return new Response(JSON.stringify({ error: { code: 401, message: "Invalid Credentials" } }), {
            status: 401,
            headers: { "Content-Type": "application/json" },
          });
        }

        // File query: GET /drive/v3/files?q=...
        if (url.pathname === "/drive/v3/files") {
          stats.driveQueries += 1;
          const q = url.searchParams.get("q") ?? "";
          const { matched, parentCount, expectedName } = matchDriveQuery(q);
          if (expectedName === "manifest.json" && parentCount > 1) {
            stats.batchedManifestQueries += 1;
          }

          const offset = Number(url.searchParams.get("pageToken") ?? "0") || 0;
          const slice = matched.slice(offset, offset + maxPageSize);
          const nextPageToken = offset + maxPageSize < matched.length ? String(offset + maxPageSize) : undefined;
          const includeParents = (url.searchParams.get("fields") ?? "").includes("parents");
          const files = slice.map((item) => {
            const out = {
              id: item.id,
              name: item.name,
              mimeType: item.mimeType,
              size: item.size,
              modifiedTime: item.modifiedTime,
            };
            if (includeParents) out.parents = item.parents;
            return out;
          });
          return new Response(JSON.stringify({ files, nextPageToken }), {
            status: 200,
            headers: { "Content-Type": "application/json" },
          });
        }

        // File metadata or alt=media: GET /drive/v3/files/:id
        const fileId = decodeURIComponent(url.pathname.slice("/drive/v3/files/".length));
        const item = items.get(fileId);
        if (!item) {
          return new Response("Not Found", { status: 404 });
        }

        if (url.searchParams.get("alt") === "media") {
          stats.altMediaFetches += 1;
          const buf = contents.get(fileId) ?? Buffer.alloc(0);
          const rangeHdr = headers.get("range");
          if (rangeHdr && rangeHdr.startsWith("bytes=")) {
            const spec = rangeHdr.slice(6);
            if (spec.includes(",")) {
              // Simulate real Drive returning multipart/byteranges if a multi-range header is ever forwarded!
              const multipartBody = `--BOUNDARY_118\r\nContent-Type: video/mp4\r\nContent-Range: bytes 0-1/${buf.length}\r\n\r\n${buf.subarray(0, 2).toString("latin1")}\r\n--BOUNDARY_118--\r\n`;
              return new Response(multipartBody, {
                status: 206,
                headers: {
                  "Accept-Ranges": "bytes",
                  "Content-Type": "multipart/byteranges; boundary=BOUNDARY_118",
                  "Content-Length": String(Buffer.byteLength(multipartBody, "latin1")),
                },
              });
            }
            const [sStr, eStr] = spec.split("-");
            const start = Number(sStr) || 0;
            const end = eStr ? Math.min(Number(eStr), buf.length - 1) : buf.length - 1;
            if (start >= buf.length || end < start) {
              return new Response("Range Not Satisfiable", {
                status: 416,
                headers: { "Content-Range": `bytes */${buf.length}` },
              });
            }
            const chunk = buf.subarray(start, end + 1);
            return new Response(chunk, {
              status: 206,
              headers: {
                "Accept-Ranges": "bytes",
                "Content-Range": `bytes ${start}-${end}/${buf.length}`,
                "Content-Length": String(chunk.length),
              },
            });
          }
          return new Response(buf, {
            status: 200,
            headers: {
              "Accept-Ranges": "bytes",
              "Content-Length": String(buf.length),
            },
          });
        }

        stats.metadataFetches += 1;
        return new Response(
          JSON.stringify({
            id: item.id,
            name: item.name,
            mimeType: item.mimeType,
            size: item.size,
            modifiedTime: item.modifiedTime,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } }
        );
      }

      throw new Error(`Unexpected fetch URL in test: ${urlStr}`);
    } finally {
      activeFetches -= 1;
    }
  }

  return { addFolder, addFile, deleteItem, updateFile, rejectToken, fetch: mockFetch, stats };
}

before(async () => {
  // Generate a real ephemeral 2048-bit RSA keypair via WebCrypto (zero mocks of crypto.subtle).
  const keyPair = await crypto.subtle.generateKey(
    {
      name: "RSASSA-PKCS1-v1_5",
      modulusLength: 2048,
      publicExponent: new Uint8Array([1, 0, 1]),
      hash: "SHA-256",
    },
    true,
    ["sign", "verify"]
  );
  const pkcs8 = await crypto.subtle.exportKey("pkcs8", keyPair.privateKey);
  rsaPrivatePem = arrayBufferToPem(pkcs8);
  rsaPublicKey = keyPair.publicKey;
});

const originalFetch = globalThis.fetch;

beforeEach(() => {
  gdriveLib.clearDriveCaches();
});

afterEach(() => {
  globalThis.fetch = originalFetch;
  gdriveLib.clearDriveCaches();
});

describe("Web Portal API — 60+ matches batching, concurrency, TTL cache & ?refresh=1", () => {
  it("batches manifest lookups (<=2 queries for 60 matches), caps concurrency <=6, hits TTL cache, and reuses unchanged manifests on ?refresh=1", async () => {
    const drive = createMockDrive({ delayMs: 4, maxPageSize: 20 });
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");
    const manifestIds = new Map();

    for (let i = 1; i <= 60; i++) {
      const mId = drive.addFolder(evId, `Q${i}`, {
        modifiedTime: `2026-03-20T10:${String(i % 60).padStart(2, "0")}:00.000Z`,
      });
      const mfId = drive.addFile(
        mId,
        "manifest.json",
        JSON.stringify({
          bundle_id: `2026_TXMAN_Q${i}`,
          event_code: "TXMAN",
          event_dir: "2026_TXMAN",
          match_dir: `Q${i}`,
          display_name: `Q${i}`,
          match_type: "Q",
          match_number: i,
          updated_at: `2026-03-20T10:${String(i % 60).padStart(2, "0")}:00.000Z`,
          files: [
            {
              relative_path: `robot/FRC_20260320_TXMAN_Q${i}.wpilog`,
              category: "robot_log",
              original_filename: `FRC_20260320_TXMAN_Q${i}.wpilog`,
              size_bytes: 1024 * i,
            },
          ],
        }),
        { modifiedTime: "2026-03-20T12:00:00.000Z" }
      );
      manifestIds.set(i, mfId);
    }

    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    // Cold call: 60 matches
    const resp1 = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), env)
    );
    assert.equal(resp1.status, 200);
    assert.equal(resp1.headers.get("cache-control"), "private, no-store");
    const data1 = await resp1.json();
    assert.equal(data1.matches.length, 60);
    assert.equal(data1.matches[0].match_dir, "Q60");
    assert.equal(data1.matches[59].match_dir, "Q1");

    // Batched manifest queries: 60 folders / 30 per chunk = 2 batched queries (pagination uses multiple pages inside those 2 logical chunks;
    // even with maxPageSize=20 each 30-folder chunk takes 2 pages => 4 HTTP queries, far below 60!)
    assert.ok(
      drive.stats.batchedManifestQueries <= 4,
      `Expected batched manifest queries <= 4 with pagination, got ${drive.stats.batchedManifestQueries}`
    );
    assert.equal(drive.stats.altMediaFetches, 60, "Cold load should fetch all 60 manifests once");
    assert.ok(
      drive.stats.maxConcurrentFetches <= 6,
      `Max concurrent fetches must be <= 6, saw ${drive.stats.maxConcurrentFetches}`
    );
    assert.ok(
      drive.stats.maxConcurrentFetches >= 2,
      `Expected bounded concurrency pool to overlap fetches, saw max ${drive.stats.maxConcurrentFetches}`
    );

    // Verify with realistic Drive pageSize (1000) that 60 matches take <= 2 batched manifest queries
    gdriveLib.clearDriveCaches();
    const fastDrive = createMockDrive({ delayMs: 2, maxPageSize: 1000 });
    const fastEvId = fastDrive.addFolder(ROOT_ID, "2026_TXMAN");
    const fastManifestIds = new Map();
    for (let i = 1; i <= 60; i++) {
      const mId = fastDrive.addFolder(fastEvId, `Q${i}`);
      const mfId = fastDrive.addFile(
        mId,
        "manifest.json",
        JSON.stringify({
          event_code: "TXMAN",
          event_dir: "2026_TXMAN",
          match_dir: `Q${i}`,
          display_name: `Q${i}`,
          match_type: "Q",
          match_number: i,
          updated_at: "2026-03-20T12:00:00.000Z",
          files: [
            {
              relative_path: `robot/q${i}.wpilog`,
              category: "robot_log",
              original_filename: `q${i}.wpilog`,
              size_bytes: 512,
            },
          ],
        }),
        { modifiedTime: "2026-03-20T12:00:00.000Z" }
      );
      fastManifestIds.set(i, mfId);
    }
    globalThis.fetch = fastDrive.fetch;

    const coldResp = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), env)
    );
    assert.equal(coldResp.status, 200);
    assert.equal((await coldResp.json()).matches.length, 60);
    assert.equal(
      fastDrive.stats.batchedManifestQueries,
      2,
      "60 matches with chunk size 30 must issue exactly 2 batched manifest queries"
    );
    assert.ok(fastDrive.stats.maxConcurrentFetches <= 6);

    // 2nd call hits isolate TTL cache: 0 Drive fetches!
    fastDrive.stats.resetCounters();
    const cachedResp = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), env)
    );
    assert.equal(cachedResp.status, 200);
    assert.equal((await cachedResp.json()).matches.length, 60);
    assert.equal(fastDrive.stats.totalFetches, 0, "Cached 2nd call must make 0 Drive fetches");

    // Mutate ONLY Q42's manifest.json modifiedTime, then call with ?refresh=1
    fastDrive.updateFile(
      fastManifestIds.get(42),
      JSON.stringify({
        event_code: "TXMAN",
        event_dir: "2026_TXMAN",
        match_dir: "Q42",
        display_name: "Q42",
        match_type: "Q",
        match_number: 42,
        updated_at: "2026-03-20T14:00:00.000Z",
        files: [
          {
            relative_path: "robot/q42.wpilog",
            category: "robot_log",
            original_filename: "q42.wpilog",
            size_bytes: 512,
          },
          {
            relative_path: "video/q42_field.mp4",
            category: "field_video",
            original_filename: "q42_field.mp4",
            size_bytes: 99999,
          },
        ],
      }),
      "2026-03-20T14:00:00.000Z"
    );

    fastDrive.stats.resetCounters();
    const refreshResp = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN&refresh=1"), env)
    );
    assert.equal(refreshResp.status, 200);
    const refreshed = await refreshResp.json();
    assert.equal(refreshed.matches.length, 60);
    const q42 = refreshed.matches.find((m) => m.match_dir === "Q42");
    assert.equal(q42.files.length, 2, "Refreshed Q42 should include newly added video");
    assert.equal(
      fastDrive.stats.altMediaFetches,
      1,
      "?refresh=1 must only refetch alt=media for the 1 manifest whose modifiedTime changed"
    );
    assert.equal(fastDrive.stats.batchedManifestQueries, 2);
  });

  it("caches GET /api/events and bypasses cache on ?refresh=1", async () => {
    const drive = createMockDrive();
    drive.addFolder(ROOT_ID, "2026_TXMAN");
    drive.addFolder(ROOT_ID, "_UNSORTED");
    drive.addFolder(ROOT_ID, "_STAGING");
    drive.addFolder(ROOT_ID, ".hidden");
    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    const r1 = await eventsRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/events"), env)
    );
    assert.equal(r1.status, 200);
    assert.deepEqual((await r1.json()).events, ["2026_TXMAN"]);

    drive.stats.resetCounters();
    const r2 = await eventsRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/events"), env)
    );
    assert.equal(r2.status, 200);
    assert.deepEqual((await r2.json()).events, ["2026_TXMAN"]);
    assert.equal(drive.stats.totalFetches, 0, "Cached events list must issue 0 fetches");

    drive.addFolder(ROOT_ID, "2026_TXHOU");
    const r3 = await eventsRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/events?refresh=1"), env)
    );
    assert.equal(r3.status, 200);
    assert.deepEqual((await r3.json()).events, ["2026_TXMAN", "2026_TXHOU"]);
    assert.ok(drive.stats.driveQueries >= 1);
  });
});

describe("Web Portal API — strict path & extension security", () => {
  it("rejects forbidden segments across /api/matches, /api/logs, /api/logs/*, /api/media/* (GET & HEAD) with 0 Drive calls", async () => {
    const drive = createMockDrive();
    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    const badSegments = [
      "_UNSORTED",
      "_STAGING",
      ".hidden",
      ".frc-event.json",
      "..",
      ".",
      "",
      "2026_TXMAN%2F..%2F_UNSORTED",
      "2026_TXMAN%5Csecret",
      "manifest.json",
      "Manifest.JSON",
      "bad\x00seg",
    ];

    for (const bad of badSegments) {
      // GET /api/matches?event=<bad>
      const mResp = await matchesRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/matches?event=${encodeURIComponent(bad)}`), env)
      );
      assert.equal(mResp.status, 400, `GET /api/matches must reject '${bad}'`);

      // GET /api/logs?folder=<bad> (skip empty string because ?folder= means all events in AdvantageScope Lite)
      if (bad !== "") {
        const lIdxResp = await logsIndexRoute.onRequestGet(
          makeCtx(new Request(`https://portal.test/api/logs?folder=${encodeURIComponent(bad)}`), env)
        );
        assert.equal(lIdxResp.status, 400, `GET /api/logs?folder must reject '${bad}'`);
      }

      // GET & HEAD /api/logs/[[path]]
      const logUrl =
        bad.includes("%2F") || bad.includes("%5C")
          ? `https://portal.test/api/logs/${bad}/Q1/robot/a.wpilog`
          : `https://portal.test/api/logs/${encodeURIComponent(bad)}/Q1/robot/a.wpilog`;
      const logParams = { path: [bad, "Q1", "robot", "a.wpilog"] };

      const lgResp = await logsFileRoute.onRequestGet(makeCtx(new Request(logUrl), env, logParams));
      assert.equal(lgResp.status, 400, `GET /api/logs/* must reject segment '${bad}'`);

      const lhResp = await logsFileRoute.onRequestHead(
        makeCtx(new Request(logUrl, { method: "HEAD" }), env, logParams)
      );
      assert.equal(lhResp.status, 400, `HEAD /api/logs/* must reject segment '${bad}'`);
      assert.equal(await lhResp.text(), "");

      // GET & HEAD /api/media/[[path]]
      const mediaUrl =
        bad.includes("%2F") || bad.includes("%5C")
          ? `https://portal.test/api/media/${bad}/Q1/video/a.mp4`
          : `https://portal.test/api/media/${encodeURIComponent(bad)}/Q1/video/a.mp4`;
      const mediaParams = { path: [bad, "Q1", "video", "a.mp4"] };

      const mgResp = await mediaFileRoute.onRequestGet(
        makeCtx(new Request(mediaUrl), env, mediaParams)
      );
      assert.equal(mgResp.status, 400, `GET /api/media/* must reject segment '${bad}'`);

      const mhResp = await mediaFileRoute.onRequestHead(
        makeCtx(new Request(mediaUrl, { method: "HEAD" }), env, mediaParams)
      );
      assert.equal(mhResp.status, 400, `HEAD /api/media/* must reject segment '${bad}'`);
      assert.equal(await mhResp.text(), "");
    }

    // Explicit direct manifest.json access as leaf filename
    for (const manifestName of ["manifest.json", "Manifest.JSON"]) {
      const rLog = await logsFileRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/logs/2026_TXMAN/Q1/${manifestName}`), env, {
          path: ["2026_TXMAN", "Q1", manifestName],
        })
      );
      assert.equal(rLog.status, 400);

      const rMedia = await mediaFileRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/media/2026_TXMAN/Q1/${manifestName}`), env, {
          path: ["2026_TXMAN", "Q1", manifestName],
        })
      );
      assert.equal(rMedia.status, 400);
    }

    assert.equal(drive.stats.totalFetches, 0, "Invalid paths must be rejected BEFORE querying Drive");
  });

  it("enforces route-level extension allowlists on /api/logs/* and /api/media/* BEFORE touching Drive", async () => {
    const drive = createMockDrive();
    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    for (const badLog of ["evil.html", "xss.svg", "payload.js", "dropper.exe", "config.json", "clip.mp4"]) {
      const rGet = await logsFileRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/logs/2026_TXMAN/Q1/robot/${badLog}`), env, {
          path: ["2026_TXMAN", "Q1", "robot", badLog],
        })
      );
      assert.equal(rGet.status, 403, `GET /api/logs/* must reject ${badLog}`);

      const rHead = await logsFileRoute.onRequestHead(
        makeCtx(
          new Request(`https://portal.test/api/logs/2026_TXMAN/Q1/robot/${badLog}`, { method: "HEAD" }),
          env,
          { path: ["2026_TXMAN", "Q1", "robot", badLog] }
        )
      );
      assert.equal(rHead.status, 403, `HEAD /api/logs/* must reject ${badLog}`);
      assert.equal(await rHead.text(), "");
    }

    for (const badMedia of ["evil.html", "xss.svg", "payload.js", "dropper.exe", "meta.json", "run.wpilog"]) {
      const rGet = await mediaFileRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/media/2026_TXMAN/Q1/video/${badMedia}`), env, {
          path: ["2026_TXMAN", "Q1", "video", badMedia],
        })
      );
      assert.equal(rGet.status, 403, `GET /api/media/* must reject ${badMedia}`);

      const rHead = await mediaFileRoute.onRequestHead(
        makeCtx(
          new Request(`https://portal.test/api/media/2026_TXMAN/Q1/video/${badMedia}`, { method: "HEAD" }),
          env,
          { path: ["2026_TXMAN", "Q1", "video", badMedia] }
        )
      );
      assert.equal(rHead.status, 403, `HEAD /api/media/* must reject ${badMedia}`);
      assert.equal(await rHead.text(), "");
    }

    assert.equal(drive.stats.totalFetches, 0, "Disallowed extensions must be blocked BEFORE querying Drive");
  });
});

describe("Web Portal API — projection, resilience, authoritative names, driverstation/, sorting", () => {
  it("strips all internal manifest fields, skips staged/unsorted bundles, and filters unsafe file entries", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");

    const q1Id = drive.addFolder(evId, "Q1");
    drive.addFile(
      q1Id,
      "manifest.json",
      JSON.stringify({
        schema_version: 1,
        bundle_id: "2026_TXMAN_Q1",
        event_code: "TXMAN",
        season_year: 2026,
        event_dir: "2026_TXMAN",
        match_dir: "Q1",
        display_name: "Q1",
        match_type: "Q",
        match_number: 1,
        created_at: "2026-03-20T09:00:00Z",
        updated_at: "2026-03-20T10:00:00Z",
        bundle_kind: "match",
        drive_approval: "approved",
        custom_label: "internal-note",
        sync_state: { cart_nvme: "complete", pit_pc: "complete", google_drive: "complete" },
        files: [
          {
            relative_path: "robot/FRC_20260320_TXMAN_Q1.wpilog",
            category: "robot_log",
            original_filename: "FRC_20260320_TXMAN_Q1.wpilog",
            size_bytes: 2048,
            sha256: "deadbeef1234",
            source_device: "roborio-118",
            sort_confidence: "verified",
            sort_reason: "fms_match",
            wpilog_was_enabled: true,
            wpilog_enabled_seconds: 150.2,
            ingested_at: "2026-03-20T09:05:00Z",
          },
          {
            relative_path: "../_UNSORTED/leak.wpilog",
            category: "robot_log",
            original_filename: "leak.wpilog",
            size_bytes: 100,
          },
          {
            relative_path: "manifest.json",
            category: "other",
            original_filename: "manifest.json",
            size_bytes: 500,
          },
        ],
      })
    );

    const stagedId = drive.addFolder(evId, "StagedRun");
    drive.addFile(
      stagedId,
      "manifest.json",
      JSON.stringify({
        bundle_kind: "staged",
        files: [{ relative_path: "robot/s.wpilog", category: "robot_log", original_filename: "s.wpilog", size_bytes: 10 }],
      })
    );

    const unsortedId = drive.addFolder(evId, "UnsortedRun");
    drive.addFile(
      unsortedId,
      "manifest.json",
      JSON.stringify({
        bundle_kind: "unsorted",
        files: [{ relative_path: "robot/u.wpilog", category: "robot_log", original_filename: "u.wpilog", size_bytes: 10 }],
      })
    );

    globalThis.fetch = drive.fetch;
    const resp = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), makeEnv())
    );
    assert.equal(resp.status, 200);
    const { matches } = await resp.json();

    assert.equal(matches.length, 1, "Staged and unsorted bundles must be excluded");
    const m = matches[0];
    assert.deepEqual(
      Object.keys(m).sort(),
      [
        "bundle_id",
        "display_name",
        "event_code",
        "event_dir",
        "files",
        "match_dir",
        "match_number",
        "match_type",
        "updated_at",
      ],
      "Only public PortalMatchSummary fields may be emitted"
    );
    assert.equal(m.sync_state, undefined);
    assert.equal(m.drive_approval, undefined);
    assert.equal(m.custom_label, undefined);

    assert.equal(m.files.length, 1, "Unsafe relative_path and manifest.json entries must be filtered out");
    const f = m.files[0];
    assert.deepEqual(
      Object.keys(f).sort(),
      ["category", "original_filename", "relative_path", "size_bytes"],
      "Only public PortalFileEntry fields may be emitted"
    );
    assert.equal(f.sha256, undefined);
    assert.equal(f.source_device, undefined);
    assert.equal(f.sort_confidence, undefined);
    assert.equal(f.sort_reason, undefined);
    assert.equal(f.wpilog_was_enabled, undefined);
  });

  it("isolates corrupt manifest.json without crashing sibling matches and falls back to folder scan", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");

    const q1 = drive.addFolder(evId, "Q1");
    drive.addFile(
      q1,
      "manifest.json",
      JSON.stringify({
        event_code: "TXMAN",
        display_name: "Q1",
        match_type: "Q",
        match_number: 1,
        updated_at: "2026-03-20T10:00:00Z",
        files: [{ relative_path: "robot/q1.wpilog", category: "robot_log", original_filename: "q1.wpilog", size_bytes: 123 }],
      })
    );

    const q2 = drive.addFolder(evId, "Q2");
    drive.addFile(q2, "manifest.json", "{ this is definitely NOT valid JSON !!!");
    const q2Robot = drive.addFolder(q2, "robot");
    drive.addFile(q2Robot, "q2_recovered.wpilog", "binary-wpilog-data");

    const q3 = drive.addFolder(evId, "Q3");
    drive.addFile(
      q3,
      "manifest.json",
      JSON.stringify({
        event_code: "TXMAN",
        display_name: "Q3",
        match_type: "Q",
        match_number: 3,
        updated_at: "2026-03-20T11:00:00Z",
        files: [{ relative_path: "robot/q3.wpilog", category: "robot_log", original_filename: "q3.wpilog", size_bytes: 456 }],
      })
    );

    globalThis.fetch = drive.fetch;
    const resp = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), makeEnv())
    );
    assert.equal(resp.status, 200);
    const { matches } = await resp.json();
    assert.deepEqual(
      matches.map((m) => m.match_dir),
      ["Q3", "Q2", "Q1"]
    );
    const recoveredQ2 = matches.find((m) => m.match_dir === "Q2");
    assert.equal(recoveredQ2.files.length, 1);
    assert.equal(recoveredQ2.files[0].relative_path, "robot/q2_recovered.wpilog");
    assert.equal(recoveredQ2.files[0].category, "robot_log");
  });

  it("uses authoritative Drive eventDir and match folder name over stale manifest fields", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");
    const q42 = drive.addFolder(evId, "Q42");
    drive.addFile(
      q42,
      "manifest.json",
      JSON.stringify({
        bundle_id: "2025_STALE_Q1",
        event_code: "STALE",
        event_dir: "2025_STALE",
        match_dir: "Q1",
        display_name: "Q1",
        match_type: "Q",
        match_number: 1,
        updated_at: "2026-03-20T15:00:00Z",
        files: [{ relative_path: "robot/log.wpilog", category: "robot_log", original_filename: "log.wpilog", size_bytes: 50 }],
      })
    );

    globalThis.fetch = drive.fetch;
    const resp = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), makeEnv())
    );
    assert.equal(resp.status, 200);
    const { matches } = await resp.json();
    assert.equal(matches.length, 1);
    assert.equal(matches[0].event_dir, "2026_TXMAN");
    assert.equal(matches[0].match_dir, "Q42");
    assert.equal(matches[0].bundle_id, "2026_TXMAN/Q42");
    assert.equal(matches[0].event_code, "TXMAN");
    assert.equal(matches[0].display_name, "Q42");
    assert.equal(matches[0].match_type, "Q");
    assert.equal(matches[0].match_number, 42);
  });

  it("maps driverstation/ and ds/ paths to ds_log in fallback folder tree scans and excludes hidden/_ folders", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");
    const q5 = drive.addFolder(evId, "Q5");

    const dsNew = drive.addFolder(q5, "driverstation");
    drive.addFile(dsNew, "2026_03_20_10_00.dslog", "ds-bytes");
    drive.addFile(dsNew, "2026_03_20_10_00.dsevents", "dsevents-bytes");
    drive.addFile(dsNew, "FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.wpilog", "ds-wpilog-bytes");
    drive.addFile(dsNew, "FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.wpilogxz", "ds-wpilogxz-bytes");
    drive.addFile(dsNew, "inside_ds.hoot", "hoot-in-ds");
    const dsSub = drive.addFolder(dsNew, "sub");
    drive.addFile(dsSub, "a.wpilog", "nested-ds-wpilog");

    const dsUpper = drive.addFolder(q5, "DriverStation");
    drive.addFile(dsUpper, "UPPER.WPILOG", "upper-ds-wpilog");

    const dsLegacy = drive.addFolder(q5, "ds");
    drive.addFile(dsLegacy, "legacy.dslog", "legacy-bytes");
    drive.addFile(dsLegacy, "legacy.wpilog", "legacy-wpilog-bytes");

    const dsLegacyUpper = drive.addFolder(q5, "DS");
    drive.addFile(dsLegacyUpper, "UPPER.WPILOGXZ", "upper-ds-wpilogxz");

    const logsDir = drive.addFolder(q5, "logs");
    const logsDsDir = drive.addFolder(logsDir, "driverstation");
    drive.addFile(logsDsDir, "a.wpilog", "logs-nested-robot-wpilog");

    const robotDir = drive.addFolder(q5, "robot");
    drive.addFile(robotDir, "run.wpilog", "wpilog-bytes");
    drive.addFile(robotDir, "ctre.hoot", "hoot-bytes");

    const hiddenDir = drive.addFolder(q5, ".hidden");
    drive.addFile(hiddenDir, "secret.wpilog", "nope");
    const underscoreDir = drive.addFolder(q5, "_internal");
    drive.addFile(underscoreDir, "skip.wpilog", "nope");

    const q6 = drive.addFolder(evId, "Q6");
    drive.addFile(
      q6,
      "manifest.json",
      JSON.stringify({
        event_code: "TXMAN",
        event_dir: "2026_TXMAN",
        match_dir: "Q6",
        display_name: "Q6",
        match_type: "Q",
        match_number: 6,
        updated_at: "2026-03-20T12:30:00Z",
        files: [
          {
            relative_path: "logs/custom_ds.wpilog",
            category: "ds_log",
            original_filename: "custom_ds.wpilog",
            size_bytes: 256,
          },
          {
            relative_path: "logs/custom_ds.wpilogxz",
            category: "ds_log",
            original_filename: "custom_ds.wpilogxz",
            size_bytes: 128,
          },
          {
            relative_path: "logs/driverstation/a.wpilog",
            category: "robot_log",
            original_filename: "a.wpilog",
            size_bytes: 512,
          },
          {
            relative_path: "driverstation/inside_ds.hoot",
            category: "ds_log",
            original_filename: "inside_ds.hoot",
            size_bytes: 64,
          },
          {
            relative_path: "logs/other_cat.wpilog",
            category: "other",
            original_filename: "other_cat.wpilog",
            size_bytes: 32,
          },
        ],
      })
    );

    globalThis.fetch = drive.fetch;
    const resp = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), makeEnv())
    );
    assert.equal(resp.status, 200);
    const { matches } = await resp.json();
    assert.equal(matches.length, 2);

    const q5Match = matches.find((m) => m.match_dir === "Q5");
    const byRel = new Map(q5Match.files.map((f) => [f.relative_path, f]));
    assert.equal(byRel.get("driverstation/2026_03_20_10_00.dslog")?.category, "ds_log");
    assert.equal(byRel.get("driverstation/2026_03_20_10_00.dsevents")?.category, "ds_log");
    assert.equal(
      byRel.get("driverstation/FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.wpilog")?.category,
      "ds_log"
    );
    assert.equal(
      byRel.get("driverstation/FIRST_DS_20270320_140215_FMS_TXHOU_Q_42.wpilogxz")?.category,
      "ds_log"
    );
    assert.equal(byRel.get("driverstation/inside_ds.hoot")?.category, "hoot_log");
    assert.equal(byRel.get("driverstation/sub/a.wpilog")?.category, "ds_log");
    assert.equal(byRel.get("DriverStation/UPPER.WPILOG")?.category, "ds_log");
    assert.equal(byRel.get("ds/legacy.dslog")?.category, "ds_log");
    assert.equal(byRel.get("ds/legacy.wpilog")?.category, "ds_log");
    assert.equal(byRel.get("DS/UPPER.WPILOGXZ")?.category, "ds_log");
    assert.equal(byRel.get("logs/driverstation/a.wpilog")?.category, "robot_log");
    assert.equal(byRel.get("robot/run.wpilog")?.category, "robot_log");
    assert.equal(byRel.get("robot/ctre.hoot")?.category, "hoot_log");
    assert.equal(byRel.has(".hidden/secret.wpilog"), false);
    assert.equal(byRel.has("_internal/skip.wpilog"), false);

    const q6Match = matches.find((m) => m.match_dir === "Q6");
    const q6ByRel = new Map(q6Match.files.map((f) => [f.relative_path, f]));
    assert.equal(q6ByRel.get("logs/custom_ds.wpilog")?.category, "ds_log");
    assert.equal(q6ByRel.get("logs/custom_ds.wpilogxz")?.category, "ds_log");
    assert.equal(q6ByRel.get("logs/driverstation/a.wpilog")?.category, "robot_log");
    assert.equal(q6ByRel.get("driverstation/inside_ds.hoot")?.category, "hoot_log");
    assert.equal(q6ByRel.get("logs/other_cat.wpilog")?.category, "robot_log");
  });

  it("sorts Test runs and tied matches by updated_at descending", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");

    const addMatch = (dir, type, num, updatedAt) => {
      const mId = drive.addFolder(evId, dir);
      drive.addFile(
        mId,
        "manifest.json",
        JSON.stringify({
          event_code: "TXMAN",
          event_dir: "2026_TXMAN",
          match_dir: dir,
          display_name: dir,
          match_type: type,
          match_number: num,
          updated_at: updatedAt,
          files: [{ relative_path: "robot/run.wpilog", category: "robot_log", original_filename: "run.wpilog", size_bytes: 10 }],
        })
      );
    };

    addMatch("Test_20260320_100000", null, null, "2026-03-20T10:00:00.000Z");
    addMatch("Test_20260320_130000", null, null, "2026-03-20T13:00:00.000Z");
    addMatch("Test_20260320_113000", null, null, "2026-03-20T11:30:00.000Z");
    addMatch("P1", "P", 1, "2026-03-20T08:00:00.000Z");
    addMatch("Q5", "Q", 5, "2026-03-20T09:00:00.000Z");
    addMatch("E1", "E", 1, "2026-03-20T16:00:00.000Z");

    globalThis.fetch = drive.fetch;
    const resp = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), makeEnv())
    );
    assert.equal(resp.status, 200);
    const { matches } = await resp.json();
    assert.deepEqual(
      matches.map((m) => m.match_dir),
      ["E1", "Q5", "P1", "Test_20260320_130000", "Test_20260320_113000", "Test_20260320_100000"]
    );
  });
});

describe("Web Portal API — OAuth token deduplication, WebCrypto RSA signing & 401 cache invalidation", () => {
  it("deduplicates concurrent getAccessToken calls to 1 OAuth POST with valid RS256 signature", async () => {
    const drive = createMockDrive({ oauthDelayMs: 15 });
    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    const tokens = await Promise.all(Array.from({ length: 8 }, () => gdriveLib.getAccessToken(env)));
    assert.equal(drive.stats.oauthPosts, 1, "8 concurrent cold calls must issue only 1 OAuth POST");
    assert.equal(new Set(tokens).size, 1);
    assert.equal(tokens[0], "mock-access-token-1");

    // Verify the JWT assertion actually signed by crypto.subtle matches our ephemeral RSA public key
    assert.ok(drive.stats.lastJwtAssertion, "Expected JWT assertion sent to OAuth endpoint");
    const [hdrB64, payloadB64, sigB64] = drive.stats.lastJwtAssertion.split(".");
    const verified = await crypto.subtle.verify(
      "RSASSA-PKCS1-v1_5",
      rsaPublicKey,
      base64UrlToBuffer(sigB64),
      new TextEncoder().encode(`${hdrB64}.${payloadB64}`)
    );
    assert.equal(verified, true, "JWT signature must verify against real RSA public key");
  });

  it("invalidates cached token on Drive 401 and retries once with a fresh token", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");
    const q1 = drive.addFolder(evId, "Q1");
    const robot = drive.addFolder(q1, "robot");
    drive.addFile(robot, "match.wpilog", "WPILOG-DATA-BYTES");
    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    // Prime token cache with mock-access-token-1
    const t1 = await gdriveLib.getAccessToken(env);
    assert.equal(t1, "mock-access-token-1");
    assert.equal(drive.stats.oauthPosts, 1);

    // Revoke token-1 on Drive side; listEvents should see 401, invalidate cache, fetch token-2, and succeed
    drive.rejectToken(t1);
    const eventsResp = await eventsRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/events"), env)
    );
    assert.equal(eventsResp.status, 200);
    assert.deepEqual((await eventsResp.json()).events, ["2026_TXMAN"]);
    assert.equal(drive.stats.oauthPosts, 2, "Drive 401 must trigger a fresh OAuth token exchange");

    // Now revoke token-2 and verify streamDriveFileByPath (alt=media) also recovers transparently on 401
    drive.rejectToken("mock-access-token-2");
    const fileResp = await logsFileRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/logs/2026_TXMAN/Q1/robot/match.wpilog"), env, {
        path: ["2026_TXMAN", "Q1", "robot", "match.wpilog"],
      })
    );
    assert.equal(fileResp.status, 200);
    assert.equal(await fileResp.text(), "WPILOG-DATA-BYTES");
    assert.equal(drive.stats.oauthPosts, 3, "Media 401 must invalidate token and retry once");
  });
});

describe("Web Portal API — HEAD /api/logs/*, HEAD /api/media/* & DELETE /api/auth", () => {
  it("handles HEAD /api/logs/* and HEAD /api/media/* with 200, 206, 416 and empty body without alt=media download", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");
    const q1 = drive.addFolder(evId, "Q1");
    const robot = drive.addFolder(q1, "robot");
    const video = drive.addFolder(q1, "video");
    drive.addFile(robot, "match.wpilog", Buffer.alloc(4096, 0x41));
    drive.addFile(video, "field.mp4", Buffer.alloc(10000, 0x42));
    drive.addFile(video, "raw.avi", Buffer.alloc(2048, 0x43));

    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    // 1. HEAD /api/logs/* — 200 OK
    const logHead200 = await logsFileRoute.onRequestHead(
      makeCtx(
        new Request("https://portal.test/api/logs/2026_TXMAN/Q1/robot/match.wpilog", { method: "HEAD" }),
        env,
        { path: ["2026_TXMAN", "Q1", "robot", "match.wpilog"] }
      )
    );
    assert.equal(logHead200.status, 200);
    assert.equal(logHead200.headers.get("accept-ranges"), "bytes");
    assert.equal(logHead200.headers.get("content-length"), "4096");
    assert.equal(logHead200.headers.get("content-type"), "application/octet-stream");
    assert.equal(logHead200.headers.get("x-content-type-options"), "nosniff");
    assert.equal(logHead200.headers.get("cache-control"), "private, max-age=300");
    assert.equal(await logHead200.text(), "");

    // 2. HEAD /api/logs/* — 206 Partial Content
    const logHead206 = await logsFileRoute.onRequestHead(
      makeCtx(
        new Request("https://portal.test/api/logs/2026_TXMAN/Q1/robot/match.wpilog", {
          method: "HEAD",
          headers: { Range: "bytes=0-99" },
        }),
        env,
        { path: ["2026_TXMAN", "Q1", "robot", "match.wpilog"] }
      )
    );
    assert.equal(logHead206.status, 206);
    assert.equal(logHead206.headers.get("accept-ranges"), "bytes");
    assert.equal(logHead206.headers.get("content-range"), "bytes 0-99/4096");
    assert.equal(logHead206.headers.get("content-length"), "100");
    assert.equal(logHead206.headers.get("content-type"), "application/octet-stream");
    assert.equal(logHead206.headers.get("x-content-type-options"), "nosniff");
    assert.equal(await logHead206.text(), "");

    // 3. HEAD /api/media/* (.mp4) — 200 OK
    const mediaHead200 = await mediaFileRoute.onRequestHead(
      makeCtx(
        new Request("https://portal.test/api/media/2026_TXMAN/Q1/video/field.mp4", { method: "HEAD" }),
        env,
        { path: ["2026_TXMAN", "Q1", "video", "field.mp4"] }
      )
    );
    assert.equal(mediaHead200.status, 200);
    assert.equal(mediaHead200.headers.get("accept-ranges"), "bytes");
    assert.equal(mediaHead200.headers.get("content-length"), "10000");
    assert.equal(mediaHead200.headers.get("content-type"), "video/mp4");
    assert.equal(mediaHead200.headers.get("x-content-type-options"), "nosniff");
    assert.equal(mediaHead200.headers.get("cache-control"), "private, max-age=300");
    assert.equal(await mediaHead200.text(), "");

    // 4. HEAD /api/media/* (.mp4) — 206 Partial Content
    const mediaHead206 = await mediaFileRoute.onRequestHead(
      makeCtx(
        new Request("https://portal.test/api/media/2026_TXMAN/Q1/video/field.mp4", {
          method: "HEAD",
          headers: { Range: "bytes=0-99" },
        }),
        env,
        { path: ["2026_TXMAN", "Q1", "video", "field.mp4"] }
      )
    );
    assert.equal(mediaHead206.status, 206);
    assert.equal(mediaHead206.headers.get("accept-ranges"), "bytes");
    assert.equal(mediaHead206.headers.get("content-range"), "bytes 0-99/10000");
    assert.equal(mediaHead206.headers.get("content-length"), "100");
    assert.equal(mediaHead206.headers.get("content-type"), "video/mp4");
    assert.equal(mediaHead206.headers.get("x-content-type-options"), "nosniff");
    assert.equal(await mediaHead206.text(), "");

    // 5. HEAD /api/media/* (.mp4) — 416 Range Not Satisfiable
    const mediaHead416 = await mediaFileRoute.onRequestHead(
      makeCtx(
        new Request("https://portal.test/api/media/2026_TXMAN/Q1/video/field.mp4", {
          method: "HEAD",
          headers: { Range: "bytes=50000-60000" },
        }),
        env,
        { path: ["2026_TXMAN", "Q1", "video", "field.mp4"] }
      )
    );
    assert.equal(mediaHead416.status, 416);
    assert.equal(mediaHead416.headers.get("content-range"), "bytes */10000");
    assert.equal(await mediaHead416.text(), "");

    // 6. HEAD /api/media/* (.avi) — video/x-msvideo + attachment
    const aviHead = await mediaFileRoute.onRequestHead(
      makeCtx(
        new Request("https://portal.test/api/media/2026_TXMAN/Q1/video/raw.avi", { method: "HEAD" }),
        env,
        { path: ["2026_TXMAN", "Q1", "video", "raw.avi"] }
      )
    );
    assert.equal(aviHead.status, 200);
    assert.equal(aviHead.headers.get("content-type"), "video/x-msvideo");
    assert.ok((aviHead.headers.get("content-disposition") ?? "").startsWith("attachment;"));
    assert.equal(await aviHead.text(), "");

    // Confirm NONE of the HEAD requests downloaded file bytes via ?alt=media
    assert.equal(drive.stats.altMediaFetches, 0, "HEAD requests must never trigger alt=media downloads");
  });

  it("DELETE /api/auth clears the session cookie with Max-Age=0", async () => {
    const env = makeEnv({ PORTAL_PUBLIC: undefined, PORTAL_ACCESS_CODE: "team118-super-secret-code" });

    // Login first to confirm normal auth cycle works
    const loginResp = await authRoute.onRequestPost(
      makeCtx(
        new Request("https://portal.test/api/auth", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ code: "team118-super-secret-code" }),
        }),
        env
      )
    );
    assert.equal(loginResp.status, 200);
    const issuedCookie = loginResp.headers.get("set-cookie") ?? "";
    assert.ok(issuedCookie.includes("portal_session="));
    assert.ok(issuedCookie.includes("HttpOnly"));
    assert.ok(issuedCookie.includes("Secure"));

    const cookiePair = issuedCookie.split(";")[0];
    const checkResp = await authRoute.onRequestGet(
      makeCtx(
        new Request("https://portal.test/api/auth", { headers: { Cookie: cookiePair } }),
        env
      )
    );
    assert.deepEqual(await checkResp.json(), { authRequired: true, authorized: true });

    // Logout via DELETE /api/auth (HTTPS)
    const delHttps = await authRoute.onRequestDelete(
      makeCtx(new Request("https://portal.test/api/auth", { method: "DELETE" }), env)
    );
    assert.equal(delHttps.status, 200);
    assert.deepEqual(await delHttps.json(), { authorized: false, authRequired: true });
    assert.equal(delHttps.headers.get("x-content-type-options"), "nosniff");
    assert.equal(delHttps.headers.get("cache-control"), "private, no-store");
    const clearCookieHttps = delHttps.headers.get("set-cookie") ?? "";
    assert.ok(clearCookieHttps.startsWith("portal_session=;"), `Expected empty value in ${clearCookieHttps}`);
    assert.ok(clearCookieHttps.includes("Max-Age=0"), `Expected Max-Age=0 in ${clearCookieHttps}`);
    assert.ok(clearCookieHttps.includes("Path=/"));
    assert.ok(clearCookieHttps.includes("HttpOnly"));
    assert.ok(clearCookieHttps.includes("SameSite=Lax"));
    assert.ok(clearCookieHttps.includes("Secure"));

    // Logout via DELETE /api/auth (plain HTTP localhost) omits Secure
    const delHttp = await authRoute.onRequestDelete(
      makeCtx(new Request("http://localhost:8788/api/auth", { method: "DELETE" }), env)
    );
    const clearCookieHttp = delHttp.headers.get("set-cookie") ?? "";
    assert.ok(clearCookieHttp.includes("Max-Age=0"));
    assert.ok(!clearCookieHttp.includes("Secure"));

    // Verify cleared cookie value is rejected by isAuthorized
    const authorizedAfterClear = await authLib.isAuthorized(
      new Request("https://portal.test/api/events", { headers: { Cookie: "portal_session=" } }),
      env
    );
    assert.equal(authorizedAfterClear, false);

    // HEAD on protected log/media routes without auth returns 401 with empty body
    const unauthHeadLog = await logsFileRoute.onRequestHead(
      makeCtx(
        new Request("https://portal.test/api/logs/2026_TXMAN/Q1/robot/match.wpilog", { method: "HEAD" }),
        env,
        { path: ["2026_TXMAN", "Q1", "robot", "match.wpilog"] }
      )
    );
    assert.equal(unauthHeadLog.status, 401);
    assert.equal(await unauthHeadLog.text(), "");

    const unauthHeadMedia = await mediaFileRoute.onRequestHead(
      makeCtx(
        new Request("https://portal.test/api/media/2026_TXMAN/Q1/video/field.mp4", { method: "HEAD" }),
        env,
        { path: ["2026_TXMAN", "Q1", "video", "field.mp4"] }
      )
    );
    assert.equal(unauthHeadMedia.status, 401);
    assert.equal(await unauthHeadMedia.text(), "");
  });

  it("supports GET /api/logs?folder= filtering, GET Range streaming, MIME types, double-encoding rejection, and path cache reuse", async () => {
    const drive = createMockDrive();
    const ev1 = drive.addFolder(ROOT_ID, "2026_TXMAN");
    const q1 = drive.addFolder(ev1, "Q1");
    const r1 = drive.addFolder(q1, "robot");
    const v1 = drive.addFolder(q1, "video");
    drive.addFile(r1, "run1.wpilog", "0123456789ABCDEF");
    drive.addFile(r1, "drive.hoot", "HOOT-DATA");
    drive.addFile(v1, "clip.mov", "MOV-BYTES-0123456789");
    drive.addFile(v1, "clip.webm", "WEBM-BYTES");

    const ev2 = drive.addFolder(ROOT_ID, "2026_TXHOU");
    const q2 = drive.addFolder(ev2, "Q2");
    const r2 = drive.addFolder(q2, "robot");
    drive.addFile(r2, "run2.wpilog", "WPILOG2");

    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    // GET /api/logs?folder=2026_TXMAN returns only TXMAN .wpilog (excludes .hoot and TXHOU)
    const filteredLogsResp = await logsIndexRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/logs?folder=2026_TXMAN"), env)
    );
    assert.equal(filteredLogsResp.status, 200);
    assert.deepEqual(await filteredLogsResp.json(), ["2026_TXMAN/Q1/robot/run1.wpilog"]);

    // Double-encoded %252F and %255C rejected before touching Drive
    drive.stats.resetCounters();
    for (const dbl of ["2026_TXMAN%252F..%252F_UNSORTED", "2026_TXMAN%255Csecret"]) {
      const r = await logsFileRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/logs/${dbl}/Q1/robot/run1.wpilog`), env, {
          path: [dbl, "Q1", "robot", "run1.wpilog"],
        })
      );
      assert.equal(r.status, 400, `Double-encoded segment '${dbl}' must be rejected`);
    }
    assert.equal(drive.stats.totalFetches, 0);

    // HEAD followed by GET Range reuses resolved path cache (0 extra Drive queries on GET)
    const headMov = await mediaFileRoute.onRequestHead(
      makeCtx(
        new Request("https://portal.test/api/media/2026_TXMAN/Q1/video/clip.mov", { method: "HEAD" }),
        env,
        { path: ["2026_TXMAN", "Q1", "video", "clip.mov"] }
      )
    );
    assert.equal(headMov.status, 200);
    assert.equal(headMov.headers.get("content-type"), "video/quicktime");

    drive.stats.resetCounters();
    const getRangeMov = await mediaFileRoute.onRequestGet(
      makeCtx(
        new Request("https://portal.test/api/media/2026_TXMAN/Q1/video/clip.mov", {
          headers: { Range: "bytes=0-8" },
        }),
        env,
        { path: ["2026_TXMAN", "Q1", "video", "clip.mov"] }
      )
    );
    assert.equal(getRangeMov.status, 206);
    assert.equal(getRangeMov.headers.get("content-type"), "video/quicktime");
    assert.equal(getRangeMov.headers.get("x-content-type-options"), "nosniff");
    assert.equal(getRangeMov.headers.get("accept-ranges"), "bytes");
    assert.equal(await getRangeMov.text(), "MOV-BYTES");
    assert.equal(drive.stats.driveQueries, 0, "GET after HEAD should reuse cached Drive path item");
    assert.equal(drive.stats.altMediaFetches, 1);

    // .webm MIME type & .hoot download allowed on /api/logs/*
    const webmResp = await mediaFileRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/media/2026_TXMAN/Q1/video/clip.webm"), env, {
        path: ["2026_TXMAN", "Q1", "video", "clip.webm"],
      })
    );
    assert.equal(webmResp.status, 200);
    assert.equal(webmResp.headers.get("content-type"), "video/webm");

    const hootResp = await logsFileRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/logs/2026_TXMAN/Q1/robot/drive.hoot"), env, {
        path: ["2026_TXMAN", "Q1", "robot", "drive.hoot"],
      })
    );
    assert.equal(hootResp.status, 200);
    assert.equal(hootResp.headers.get("content-type"), "application/octet-stream");
    assert.equal(await hootResp.text(), "HOOT-DATA");
  });
});

describe("Web Portal API — Iteration 2 Range parity, error body cancel, manifest fallback, query/path hardening & CSP", () => {
  it("enforces 100% RFC 9110 HEAD/GET Range parity, avoids multipart/byteranges corruption, and sets private, no-store on 416", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");
    const q1 = drive.addFolder(evId, "Q1");
    const video = drive.addFolder(q1, "video");
    const payload = Buffer.from(Array.from({ length: 100 }, (_, i) => i));
    drive.addFile(video, "data.mp4", payload);
    drive.addFile(video, "empty.mp4", Buffer.alloc(0));

    globalThis.fetch = drive.fetch;
    const env = makeEnv();
    const url = "https://portal.test/api/media/2026_TXMAN/Q1/video/data.mp4";
    const params = { path: ["2026_TXMAN", "Q1", "video", "data.mp4"] };

    // 1. Multi-range GET returns clean 200 (never corrupted multipart/byteranges with video/mp4 Content-Type)
    const mrHead = await mediaFileRoute.onRequestHead(
      makeCtx(new Request(url, { method: "HEAD", headers: { Range: "bytes=0-1, 2-3" } }), env, params)
    );
    const mrGet = await mediaFileRoute.onRequestGet(
      makeCtx(new Request(url, { headers: { Range: "bytes=0-1, 2-3" } }), env, params)
    );
    assert.equal(mrHead.status, 200);
    assert.equal(mrGet.status, 200);
    assert.equal(mrHead.headers.get("content-length"), "100");
    assert.equal(mrGet.headers.get("content-length"), "100");
    assert.equal(mrGet.headers.get("content-type"), "video/mp4");
    assert.deepEqual(Buffer.from(await mrGet.arrayBuffer()), payload);

    // 2. Inverted & malformed ranges ignored cleanly on BOTH HEAD and GET (-> 200)
    for (const badRange of [
      "bytes=20-10",
      "bytes=abc",
      "bytes=-",
      "bytes=+0-5",
      "bytes=0-1-2",
      "bytes= 0 - 5 ",
      "items=0-5",
    ]) {
      const h = await mediaFileRoute.onRequestHead(
        makeCtx(new Request(url, { method: "HEAD", headers: { Range: badRange } }), env, params)
      );
      const g = await mediaFileRoute.onRequestGet(
        makeCtx(new Request(url, { headers: { Range: badRange } }), env, params)
      );
      assert.equal(h.status, 200, `HEAD with Range '${badRange}' must return 200`);
      assert.equal(g.status, 200, `GET with Range '${badRange}' must return 200`);
      assert.equal(h.headers.get("content-length"), "100");
      assert.equal(Buffer.from(await g.arrayBuffer()).length, 100);
    }

    // 3. >MAX_SAFE_INTEGER end clamps cleanly to totalSize - 1 -> 206 on BOTH HEAD and GET
    const bigRange = "bytes=0-99999999999999999999";
    const bigHead = await mediaFileRoute.onRequestHead(
      makeCtx(new Request(url, { method: "HEAD", headers: { Range: bigRange } }), env, params)
    );
    const bigGet = await mediaFileRoute.onRequestGet(
      makeCtx(new Request(url, { headers: { Range: bigRange } }), env, params)
    );
    assert.equal(bigHead.status, 206);
    assert.equal(bigGet.status, 206);
    assert.equal(bigHead.headers.get("content-range"), "bytes 0-99/100");
    assert.equal(bigGet.headers.get("content-range"), "bytes 0-99/100");
    assert.equal(bigHead.headers.get("content-length"), "100");
    assert.equal(Buffer.from(await bigGet.arrayBuffer()).length, 100);

    // 4. Unsatisfiable ranges (including bytes=-0 and 0-byte file ranges) -> 416 with private, no-store, Accept-Ranges: bytes, and 0 alt=media calls
    drive.stats.resetCounters();
    for (const unsat of ["bytes=100-100", "bytes=99999999999999999999-99999999999999999999", "bytes=-0"]) {
      const h416 = await mediaFileRoute.onRequestHead(
        makeCtx(new Request(url, { method: "HEAD", headers: { Range: unsat } }), env, params)
      );
      const g416 = await mediaFileRoute.onRequestGet(
        makeCtx(new Request(url, { headers: { Range: unsat } }), env, params)
      );
      assert.equal(h416.status, 416, `HEAD '${unsat}' must be 416`);
      assert.equal(g416.status, 416, `GET '${unsat}' must be 416`);
      assert.equal(h416.headers.get("cache-control"), "private, no-store");
      assert.equal(g416.headers.get("cache-control"), "private, no-store");
      assert.equal(h416.headers.get("accept-ranges"), "bytes");
      assert.equal(g416.headers.get("accept-ranges"), "bytes");
      assert.equal(h416.headers.get("content-range"), "bytes */100");
      assert.equal(g416.headers.get("content-range"), "bytes */100");
      assert.equal(await h416.text(), "");
    }
    assert.equal(drive.stats.altMediaFetches, 0, "Locally rejected 416 must not invoke alt=media");

    // 5. 0-byte file: no Range -> 200 CL=0; valid range -> 416 CR=bytes */0
    const emptyUrl = "https://portal.test/api/media/2026_TXMAN/Q1/video/empty.mp4";
    const emptyParams = { path: ["2026_TXMAN", "Q1", "video", "empty.mp4"] };
    const emptyOk = await mediaFileRoute.onRequestHead(
      makeCtx(new Request(emptyUrl, { method: "HEAD" }), env, emptyParams)
    );
    assert.equal(emptyOk.status, 200);
    assert.equal(emptyOk.headers.get("content-length"), "0");
    for (const r of ["bytes=0-0", "bytes=0-", "bytes=-10"]) {
      const eh = await mediaFileRoute.onRequestHead(
        makeCtx(new Request(emptyUrl, { method: "HEAD", headers: { Range: r } }), env, emptyParams)
      );
      const eg = await mediaFileRoute.onRequestGet(
        makeCtx(new Request(emptyUrl, { headers: { Range: r } }), env, emptyParams)
      );
      assert.equal(eh.status, 416);
      assert.equal(eg.status, 416);
      assert.equal(eh.headers.get("content-range"), "bytes */0");
      assert.equal(eg.headers.get("content-range"), "bytes */0");
    }
  });

  it("cancels upstream body on GET 404/416, evicts stale pathItemCache on 404, and includes Accept-Ranges on 416", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");
    const q1 = drive.addFolder(evId, "Q1");
    const video = drive.addFolder(q1, "video");
    const fileId = drive.addFile(video, "vanishing.mp4", Buffer.alloc(100, 0x41));

    let cancel404Count = 0;
    let cancel416Count = 0;
    let injectUpstreamStatus = null;

    globalThis.fetch = async (input, init) => {
      const urlStr = typeof input === "string" ? input : input.url;
      if (injectUpstreamStatus !== null && urlStr.includes("alt=media")) {
        const status = injectUpstreamStatus;
        const stream = new ReadableStream({
          start(controller) {
            controller.enqueue(new TextEncoder().encode("upstream error body"));
          },
          cancel() {
            if (status === 404) cancel404Count += 1;
            if (status === 416) cancel416Count += 1;
          },
        });
        return new Response(stream, {
          status,
          headers: status === 416 ? { "Content-Range": "bytes */100" } : {},
        });
      }
      return drive.fetch(input, init);
    };

    const env = makeEnv();
    const url = "https://portal.test/api/media/2026_TXMAN/Q1/video/vanishing.mp4";
    const params = { path: ["2026_TXMAN", "Q1", "video", "vanishing.mp4"] };

    // Prime pathItemCache
    const headOk = await mediaFileRoute.onRequestHead(
      makeCtx(new Request(url, { method: "HEAD" }), env, params)
    );
    assert.equal(headOk.status, 200);

    // Simulate upstream 416 (e.g. file shrunk concurrently on Drive)
    injectUpstreamStatus = 416;
    const r416 = await mediaFileRoute.onRequestGet(
      makeCtx(new Request(url, { headers: { Range: "bytes=0-10" } }), env, params)
    );
    assert.equal(r416.status, 416);
    assert.equal(r416.headers.get("accept-ranges"), "bytes");
    assert.equal(r416.headers.get("cache-control"), "private, no-store");
    assert.equal(r416.headers.get("content-range"), "bytes */100");
    assert.equal(cancel416Count, 1, "Upstream 416 response body must be cancelled");

    // Verify 416 evicted stale pathItemCache so subsequent requests re-resolve Drive file size
    drive.stats.resetCounters();
    injectUpstreamStatus = null;
    const rePrime = await mediaFileRoute.onRequestHead(
      makeCtx(new Request(url, { method: "HEAD" }), env, params)
    );
    assert.equal(rePrime.status, 200);
    assert.ok(drive.stats.driveQueries >= 1, "416 must evict stale pathItemCache entry");

    // Simulate upstream 404 (file deleted on Drive after pathItemCache prime)
    drive.deleteItem(fileId);
    injectUpstreamStatus = 404;
    const r404 = await mediaFileRoute.onRequestGet(makeCtx(new Request(url), env, params));
    assert.equal(r404.status, 404);
    assert.equal(cancel404Count, 1, "Upstream 404 response body must be cancelled");

    // Verify stale pathItemCache entry was evicted: next GET re-queries Drive and returns 404 with 0 alt=media calls
    injectUpstreamStatus = null;
    drive.stats.resetCounters();
    const afterEvict = await mediaFileRoute.onRequestGet(makeCtx(new Request(url), env, params));
    assert.equal(afterEvict.status, 404);
    assert.equal(drive.stats.altMediaFetches, 0, "Evicted cache must not retry deleted fileId alt=media");
    assert.ok(drive.stats.driveQueries >= 1, "Evicted cache must re-query Drive path");
  });

  it("falls back to folder scan for corrupt manifest.json with missing, non-array, or all-malformed files, and gates parsedManifestCache on modifiedTime", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");

    // Q7: missing `files` field -> fallback!
    const q7 = drive.addFolder(evId, "Q7");
    drive.addFile(q7, "manifest.json", JSON.stringify({ match_dir: "Q7", display_name: "Qual 7" }));
    const q7Robot = drive.addFolder(q7, "robot");
    drive.addFile(q7Robot, "q7_fallback.wpilog", "Q7-DATA");

    // Q8: non-array `files` field -> fallback!
    const q8 = drive.addFolder(evId, "Q8");
    drive.addFile(q8, "manifest.json", JSON.stringify({ match_dir: "Q8", files: "not-an-array" }));
    const q8Robot = drive.addFolder(q8, "robot");
    drive.addFile(q8Robot, "q8_fallback.wpilog", "Q8-DATA");

    // Q10: non-empty `files` array where NO entry is a valid file object -> fallback!
    const q10 = drive.addFolder(evId, "Q10");
    drive.addFile(q10, "manifest.json", JSON.stringify({ match_dir: "Q10", files: [null, 42, "bad", [], {}] }));
    const q10Robot = drive.addFolder(q10, "robot");
    drive.addFile(q10Robot, "q10_fallback.wpilog", "Q10-DATA");

    // Q11: legitimately empty `files: []` -> skipped cleanly (not rescued)
    const q11 = drive.addFolder(evId, "Q11");
    drive.addFile(q11, "manifest.json", JSON.stringify({ match_dir: "Q11", files: [] }));
    const q11Robot = drive.addFolder(q11, "robot");
    drive.addFile(q11Robot, "ignored.wpilog", "EMPTY-MANIFEST");

    // Q12: unsafe-only file entries -> skipped cleanly (not rescued into leaking)
    const q12 = drive.addFolder(evId, "Q12");
    drive.addFile(
      q12,
      "manifest.json",
      JSON.stringify({ match_dir: "Q12", files: [{ relative_path: "../_UNSORTED/secret.wpilog" }] })
    );

    // Q13: manifest lacking modifiedTime must NOT be cached forever across ?refresh=1
    const q13 = drive.addFolder(evId, "Q13");
    const q13Mf = drive.addFile(
      q13,
      "manifest.json",
      JSON.stringify({
        match_dir: "Q13",
        match_type: "Q",
        match_number: 13,
        files: [{ relative_path: "robot/v1.wpilog", category: "robot_log", original_filename: "v1.wpilog", size_bytes: 10 }],
      }),
      { omitModifiedTime: true }
    );

    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    const r1 = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), env)
    );
    assert.equal(r1.status, 200);
    const m1 = (await r1.json()).matches;
    assert.deepEqual(
      m1.map((m) => m.match_dir),
      ["Q13", "Q10", "Q8", "Q7"],
      "Q7, Q8, Q10 must survive via folder-scan fallback; Q11 (empty) and Q12 (unsafe-only) must stay skipped"
    );
    assert.equal(m1.find((m) => m.match_dir === "Q7").files[0].relative_path, "robot/q7_fallback.wpilog");
    assert.equal(m1.find((m) => m.match_dir === "Q8").files[0].relative_path, "robot/q8_fallback.wpilog");
    assert.equal(m1.find((m) => m.match_dir === "Q10").files[0].relative_path, "robot/q10_fallback.wpilog");

    // Mutate Q13 manifest (still no modifiedTime) and ?refresh=1: must see v2.wpilog!
    drive.updateFile(
      q13Mf,
      JSON.stringify({
        match_dir: "Q13",
        match_type: "Q",
        match_number: 13,
        files: [{ relative_path: "robot/v2.wpilog", category: "robot_log", original_filename: "v2.wpilog", size_bytes: 20 }],
      })
    );
    const r2 = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN&refresh=1"), env)
    );
    const m2 = (await r2.json()).matches;
    assert.equal(
      m2.find((m) => m.match_dir === "Q13").files[0].relative_path,
      "robot/v2.wpilog",
      "Manifest lacking modifiedTime must not stay pinned in parsedManifestCache"
    );
  });

  it("rejects control chars before trim, raw // and trailing /, nested encodings, overlong segments, and deep paths with 400 and 0 Drive calls", async () => {
    const drive = createMockDrive();
    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    // 1. Trailing/leading control chars on ?event= and ?folder=
    for (const rawQuery of ["2026_TXMAN%0a", "%0d%0a2026_TXMAN", "2026_TXMAN%09", "%0a", "%09"]) {
      const mResp = await matchesRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/matches?event=${rawQuery}`), env)
      );
      assert.equal(mResp.status, 400, `GET /api/matches?event=${rawQuery} must return 400`);

      const lResp = await logsIndexRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/logs?folder=${rawQuery}`), env)
      );
      assert.equal(lResp.status, 400, `GET /api/logs?folder=${rawQuery} must return 400`);
    }

    // 2. Multi-encoded smuggling (%252e%252e, %255fUNSORTED, %25252F, 5x over-encoded)
    for (const encoded of ["%252e%252e", "%255fUNSORTED", "%25252F", "%25252525252F"]) {
      const mResp = await matchesRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/matches?event=${encoded}`), env)
      );
      assert.equal(mResp.status, 400, `GET /api/matches?event=${encoded} must return 400`);

      const fResp = await logsIndexRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/logs?folder=${encoded}`), env)
      );
      assert.equal(fResp.status, 400, `GET /api/logs?folder=${encoded} must return 400`);

      const lResp = await logsFileRoute.onRequestGet(
        makeCtx(new Request(`https://portal.test/api/logs/${encoded}/Q1/robot/a.wpilog`), env, {
          path: [encoded, "Q1", "robot", "a.wpilog"],
        })
      );
      assert.equal(lResp.status, 400, `GET /api/logs/${encoded}/... must return 400`);

      const medResp = await mediaFileRoute.onRequestHead(
        makeCtx(new Request(`https://portal.test/api/media/${encoded}/Q1/video/a.mp4`, { method: "HEAD" }), env, {
          path: [encoded, "Q1", "video", "a.mp4"],
        })
      );
      assert.equal(medResp.status, 400, `HEAD /api/media/${encoded}/... must return 400`);
    }

    // 3. Raw URL double-slash and trailing-slash rejected even when router strips empty segments from params.path
    const strippedParams = { path: ["2026_TXMAN", "Q1", "robot", "a.wpilog"] };
    for (const badUrl of [
      "https://portal.test/api/logs/2026_TXMAN//Q1/robot/a.wpilog",
      "https://portal.test/api/logs//2026_TXMAN/Q1/robot/a.wpilog",
      "https://portal.test/api/logs/2026_TXMAN/Q1/robot/a.wpilog/",
    ]) {
      const g = await logsFileRoute.onRequestGet(makeCtx(new Request(badUrl), env, strippedParams));
      const h = await logsFileRoute.onRequestHead(
        makeCtx(new Request(badUrl, { method: "HEAD" }), env, strippedParams)
      );
      assert.equal(g.status, 400, `GET ${badUrl} must return 400`);
      assert.equal(h.status, 400, `HEAD ${badUrl} must return 400`);
    }

    // 4. Overlong segment (>255 chars) and deep path (>16 segments)
    const longSeg = "A".repeat(256);
    assert.equal(
      (
        await matchesRoute.onRequestGet(
          makeCtx(new Request(`https://portal.test/api/matches?event=${longSeg}`), env)
        )
      ).status,
      400
    );
    assert.equal(
      (
        await logsFileRoute.onRequestGet(
          makeCtx(new Request(`https://portal.test/api/logs/${longSeg}/Q1/a.wpilog`), env, {
            path: [longSeg, "Q1", "a.wpilog"],
          })
        )
      ).status,
      400
    );

    const deepPath = [...Array.from({ length: 16 }, (_, i) => `d${i}`), "a.wpilog"];
    assert.equal(
      (
        await logsFileRoute.onRequestGet(
          makeCtx(new Request(`https://portal.test/api/logs/${deepPath.join("/")}`), env, {
            path: deepPath,
          })
        )
      ).status,
      400
    );

    assert.equal(drive.stats.totalFetches, 0, "All rejected inputs must trigger 0 Drive API calls");
  });

  it("handles Drive single-quote escaping, gates listAllWpilogPaths on .wpilog, evicts eventMatchesCache on ?refresh=1, and returns 503 when Drive is unconfigured", async () => {
    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");
    const q1 = drive.addFolder(evId, "Q1");
    const video = drive.addFolder(q1, "video");
    drive.addFile(video, "Driver's Cam.mp4", "QUOTED-MP4-BYTES");
    drive.addFile(
      q1,
      "manifest.json",
      JSON.stringify({
        match_dir: "Q1",
        match_type: "Q",
        match_number: 1,
        files: [
          { relative_path: "robot/real.wpilog", category: "robot_log", original_filename: "real.wpilog", size_bytes: 10 },
          { relative_path: "robot/evil.html", category: "robot_log", original_filename: "evil.html", size_bytes: 10 },
          { relative_path: "robot/fake.html", category: "robot_log", original_filename: "fake.wpilog", size_bytes: 10 },
        ],
      })
    );

    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    // 1. Single-quote filename works cleanly through escapeDriveQuery
    const quotedResp = await mediaFileRoute.onRequestGet(
      makeCtx(
        new Request("https://portal.test/api/media/2026_TXMAN/Q1/video/Driver's%20Cam.mp4"),
        env,
        { path: ["2026_TXMAN", "Q1", "video", "Driver's%20Cam.mp4"] }
      )
    );
    assert.equal(quotedResp.status, 200);
    assert.equal(await quotedResp.text(), "QUOTED-MP4-BYTES");

    // 2. listAllWpilogPaths excludes non-.wpilog relative_path entries even if category=robot_log or original_filename=.wpilog
    const logListResp = await logsIndexRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/logs?folder=2026_TXMAN"), env)
    );
    assert.equal(logListResp.status, 200);
    assert.deepEqual(await logListResp.json(), ["2026_TXMAN/Q1/robot/real.wpilog"]);

    // 3. ?refresh=1 evicts eventMatchesCache when event folder disappears from Drive
    const beforeDelete = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), env)
    );
    assert.equal((await beforeDelete.json()).matches.length, 1);

    drive.deleteItem(evId);
    const refreshAfterDelete = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN&refresh=1"), env)
    );
    assert.equal(refreshAfterDelete.status, 200);
    assert.deepEqual((await refreshAfterDelete.json()).matches, []);

    const nonRefreshAfterDelete = await matchesRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/matches?event=2026_TXMAN"), env)
    );
    assert.equal(nonRefreshAfterDelete.status, 200);
    assert.deepEqual(
      (await nonRefreshAfterDelete.json()).matches,
      [],
      "Evicted eventMatchesCache must not serve stale matches on subsequent non-refresh request"
    );

    // 4. Unconfigured Drive on /api/logs/* and /api/media/* returns clean 503 (no TypeError -> 500)
    const unconfiguredEnv = makeEnv({ GOOGLE_SHARED_DRIVE_ID: undefined });
    const get503 = await logsFileRoute.onRequestGet(
      makeCtx(new Request("https://portal.test/api/logs/2026_TXMAN/Q1/robot/real.wpilog"), unconfiguredEnv, {
        path: ["2026_TXMAN", "Q1", "robot", "real.wpilog"],
      })
    );
    assert.equal(get503.status, 503);
    assert.equal(get503.headers.get("x-content-type-options"), "nosniff");
    assert.equal(get503.headers.get("cache-control"), "private, no-store");
    assert.ok((await get503.json()).error);

    const head503 = await mediaFileRoute.onRequestHead(
      makeCtx(
        new Request("https://portal.test/api/media/2026_TXMAN/Q1/video/a.mp4", { method: "HEAD" }),
        unconfiguredEnv,
        { path: ["2026_TXMAN", "Q1", "video", "a.mp4"] }
      )
    );
    assert.equal(head503.status, 503);
    assert.equal(await head503.text(), "");
  });

  it("public/_headers allows https://doglog.studio in frame-src with no /ascope/* block or wasm-unsafe-eval", () => {
    const raw = fs.readFileSync(path.join(PORTAL_ROOT, "public", "_headers"), "utf-8");
    const blocks = new Map();
    let currentPattern = null;

    for (const rawLine of raw.split(/\r?\n/)) {
      const trimmed = rawLine.trim();
      if (!trimmed || trimmed.startsWith("#")) continue;
      if (!/^\s/.test(rawLine)) {
        currentPattern = trimmed;
        blocks.set(currentPattern, []);
      } else {
        assert.ok(currentPattern, `Header directive '${trimmed}' appeared before any path pattern`);
        blocks.get(currentPattern).push(trimmed);
      }
    }

    assert.ok(blocks.has("/*"), "_headers must define a /* rule");
    assert.ok(!blocks.has("/ascope/*"), "_headers must NOT define a legacy /ascope/* rule");

    function evalHeaders(matchedPatterns) {
      const headers = new Map();
      for (const pat of matchedPatterns) {
        for (const line of blocks.get(pat) ?? []) {
          if (line.startsWith("!")) {
            headers.delete(line.slice(1).trim().toLowerCase());
          } else {
            const colon = line.indexOf(":");
            assert.ok(colon > 0, `Invalid header line: ${line}`);
            const name = line.slice(0, colon).trim().toLowerCase();
            const val = line.slice(colon + 1).trim();
            const prev = headers.get(name) ?? [];
            prev.push(val);
            headers.set(name, prev);
          }
        }
      }
      return headers;
    }

    const rootHeaders = evalHeaders(["/*"]);
    assert.deepEqual(rootHeaders.get("x-content-type-options"), ["nosniff"]);
    assert.deepEqual(rootHeaders.get("x-frame-options"), ["SAMEORIGIN"]);
    assert.equal(rootHeaders.get("content-security-policy")?.length, 1);
    const rootCsp = rootHeaders.get("content-security-policy")[0];
    assert.ok(!rootCsp.includes("wasm-unsafe-eval"), "/* CSP must NOT allow wasm-unsafe-eval");
    assert.ok(rootCsp.includes("frame-src 'self' https://doglog.studio"), "/* CSP must allow doglog.studio iframe");
    assert.ok(rootCsp.includes("object-src 'none'"));
    assert.ok(rootCsp.includes("frame-ancestors 'self'"));
  });

  it("supports .wpilogxz robot logs in listing, manifest title_card_seconds, and /api/logs downloads", async () => {
    assert.ok(gdriveLib.ALLOWED_LOG_EXTENSIONS.has(".wpilogxz"));

    const drive = createMockDrive();
    const evId = drive.addFolder(ROOT_ID, "2026_TXMAN");
    const e14 = drive.addFolder(evId, "E14");
    const robotDir = drive.addFolder(e14, "robot");
    const videoDir = drive.addFolder(e14, "video");
    drive.addFile(robotDir, "match.wpilogxz", "WPILOGXZDATA");
    drive.addFile(videoDir, "field.mp4", "MP4DATA");
    drive.addFile(
      e14,
      "manifest.json",
      JSON.stringify({
        bundle_kind: "match",
        event_code: "TXMAN",
        event_dir: "2026_TXMAN",
        match_dir: "E14",
        display_name: "E14",
        match_type: "E",
        match_number: 14,
        updated_at: "2026-03-01T12:00:00Z",
        files: [
          {
            relative_path: "robot/match.wpilogxz",
            category: "robot_log",
            original_filename: "match.wpilogxz",
            size_bytes: 12,
          },
          {
            relative_path: "video/field.mp4",
            category: "field_video",
            original_filename: "field.mp4",
            size_bytes: 7,
            title_card_seconds: 1.5,
          },
        ],
      })
    );

    globalThis.fetch = drive.fetch;
    const env = makeEnv();

    const matches = await gdriveLib.listMatchesForEvent(env, "2026_TXMAN", { refresh: true });
    assert.equal(matches.length, 1);
    assert.equal(matches[0].files[0].category, "robot_log");
    assert.equal("title_card_seconds" in matches[0].files[0], false);
    assert.equal(matches[0].files[1].title_card_seconds, 1.5);

    const paths = await gdriveLib.listAllWpilogPaths(env, "2026_TXMAN");
    assert.deepEqual(paths, ["2026_TXMAN/E14/robot/match.wpilogxz"]);

    const dlResp = await logsFileRoute.onRequestGet(
      makeCtx(
        new Request("https://portal.test/api/logs/2026_TXMAN/E14/robot/match.wpilogxz"),
        env,
        { path: ["2026_TXMAN", "E14", "robot", "match.wpilogxz"] }
      )
    );
    assert.equal(dlResp.status, 200);
    assert.equal(await dlResp.text(), "WPILOGXZDATA");
  });
});
