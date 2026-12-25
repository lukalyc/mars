import fs from "node:fs";
import http from "node:http";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

test.use({ viewport: { width: 1280, height: 800 } });

interface MockState {
  authRequired: boolean;
  authorized: boolean;
  eventsStatus: number;
}

interface MockFileEntry {
  relative_path: string;
  category: string;
  original_filename: string;
  size_bytes: number;
  title_card_seconds?: number;
}

interface MockMatchSummary {
  bundle_id: string;
  event_code: string;
  event_dir: string;
  match_dir: string;
  display_name: string;
  match_type: "P" | "Q" | "E" | null;
  match_number: number | null;
  updated_at: string;
  files: MockFileEntry[];
}

const DIST_DIR = path.resolve(__dirname, "../../web-portal/dist");
const MIME_TYPES: Record<string, string> = {
  ".html": "text/html; charset=utf-8",
  ".js": "application/javascript; charset=utf-8",
  ".mjs": "application/javascript; charset=utf-8",
  ".css": "text/css; charset=utf-8",
  ".svg": "image/svg+xml",
  ".png": "image/png",
  ".json": "application/json; charset=utf-8",
  ".woff2": "font/woff2",
  ".wasm": "application/wasm",
};

const STUB_MP4_BYTES = Buffer.from(
  "AAAAIGZ0eXBpc29tAAACAGlzb21pc28yYXZjMW1wNDEAAAN3bW9vdgAAAGxtdmhkAAAAAAAAAAAAAAAAAAAD6AAAAMgAAQAAAQAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAgAAAqF0cmFrAAAAXHRraGQAAAADAAAAAAAAAAAAAAABAAAAAAAAAMgAAAAAAAAAAAAAAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAABAAAAAAAAAAAAAAAAAABAAAAAAEAAAAAkAAAAAAAkZWR0cwAAABxlbHN0AAAAAAAAAAEAAADIAAAEAAABAAAAAAIZbWRpYQAAACBtZGhkAAAAAAAAAAAAAAAAAAAyAAAACgBVxAAAAAAALWhkbHIAAAAAAAAAAHZpZGUAAAAAAAAAAAAAAABWaWRlb0hhbmRsZXIAAAABxG1pbmYAAAAUdm1oZAAAAAEAAAAAAAAAAAAAACRkaW5mAAAAHGRyZWYAAAAAAAAAAQAAAAx1cmwgAAAAAQAAAYRzdGJsAAAAwHN0c2QAAAAAAAAAAQAAALBhdmMxAAAAAAAAAAEAAAAAAAAAAAAAAAAAAAAAAEAAJABIAAAASAAAAAAAAAABFUxhdmM2MC4zMS4xMDIgbGlieDI2NAAAAAAAAAAAAAAAGP//AAAANmF2Y0MBZAAK/+EAGWdkAAqs2UR/nwEQAAADABAAAAMDIPEiWWABAAZo6+PLIsD9+PgAAAAAEHBhc3AAAAABAAAAAQAAABRidHJ0AAAAAAAAeKAAAHigAAAAGHN0dHMAAAAAAAAAAQAAAAUAAAIAAAAAFHN0c3MAAAAAAAAAAQAAAAEAAAA4Y3R0cwAAAAAAAAAFAAAAAQAABAAAAAABAAAKAAAAAAEAAAQAAAAAAQAAAAAAAAABAAACAAAAABxzdHNjAAAAAAAAAAEAAAABAAAABQAAAAEAAAAoc3RzegAAAAAAAAAAAAAABQAAAtMAAAANAAAADAAAAAwAAAAMAAAAFHN0Y28AAAAAAAAAAQAAA6cAAABidWR0YQAAAFptZXRhAAAAAAAAACFoZGxyAAAAAAAAAABtZGlyYXBwbAAAAAAAAAAAAAAAAC1pbHN0AAAAJal0b28AAAAdZGF0YQAAAAEAAAAATGF2ZjYwLjE2LjEwMAAAAAhmcmVlAAADDG1kYXQAAAKuBgX//6rcRem95tlIt5Ys2CDZI+7veDI2NCAtIGNvcmUgMTY0IHIzMTA4IDMxZTE5ZjkgLSBILjI2NC9NUEVHLTQgQVZDIGNvZGVjIC0gQ29weWxlZnQgMjAwMy0yMDIzIC0gaHR0cDovL3d3dy52aWRlb2xhbi5vcmcveDI2NC5odG1sIC0gb3B0aW9uczogY2FiYWM9MSByZWY9MyBkZWJsb2NrPTE6MDowIGFuYWx5c2U9MHgzOjB4MTEzIG1lPWhleCBzdWJtZT03IHBzeT0xIHBzeV9yZD0xLjAwOjAuMDAgbWl4ZWRfcmVmPTEgbWVfcmFuZ2U9MTYgY2hyb21hX21lPTEgdHJlbGxpcz0xIDh4OGRjdD0xIGNxbT0wIGRlYWR6b25lPTIxLDExIGZhc3RfcHNraXA9MSBjaHJvbWFfcXBfb2Zmc2V0PS0yIHRocmVhZHM9MSBsb29rYWhlYWRfdGhyZWFkcz0xIHNsaWNlZF90aHJlYWRzPTAgbnI9MCBkZWNpbWF0ZT0xIGludGVybGFjZWQ9MCBibHVyYXlfY29tcGF0PTAgY29uc3RyYWluZWRfaW50cmE9MCBiZnJhbWVzPTMgYl9weXJhbWlkPTIgYl9hZGFwdD0xIGJfYmlhcz0wIGRpcmVjdD0xIHdlaWdodGI9MSBvcGVuX2dvcD0wIHdlaWdodHA9MiBrZXlpbnQ9MjUwIGtleWludF9taW49MjUgc2NlbmVjdXQ9NDAgaW50cmFfcmVmcmVzaD0wIHJjX2xvb2thaGVhZD00MCByYz1jcmYgbWJ0cmVlPTEgY3JmPTIzLjAgcWNvbXA9MC42MCBxcG1pbj0wIHFwbWF4PTY5IHFwc3RlcD00IGlwX3JhdGlvPTEuNDAgYXE9MToxLjAwAIAAAAAdZYiEADP//vbsvgU2FMhQlxEsxaZ+/eRA2RUgkmEAAAAJQZokbEK//jpSAAAACEGeQniF/xExAAAACAGeYXRCvxSwAAAACAGeY2pCvxSx",
  "base64"
);
const STUB_MEDIA_BYTES = Buffer.from("MARS_MOCK_MEDIA_PAYLOAD_0123456789abcdef");
const STUB_LOG_BYTES = Buffer.from("MARS_MOCK_WPILOG_PAYLOAD");

const MOCK_MATCHES_BY_EVENT: Record<string, MockMatchSummary[]> = {
  "2026_TXHOU": [
    {
      bundle_id: "2026_TXHOU_Q42",
      event_code: "TXHOU",
      event_dir: "2026_TXHOU",
      match_dir: "Q42",
      display_name: "Q42",
      match_type: "Q",
      match_number: 42,
      updated_at: "2026-03-21T16:00:00Z",
      files: [
        {
          relative_path: "logs/q42.wpilog",
          category: "robot_log",
          original_filename: "q42.wpilog",
          size_bytes: 1024,
        },
        {
          relative_path: "logs/q42.hoot",
          category: "hoot_log",
          original_filename: "q42.hoot",
          size_bytes: 2048,
        },
        {
          relative_path: "driverstation/q42.dslog",
          category: "ds_log",
          original_filename: "q42.dslog",
          size_bytes: 512,
        },
        {
          relative_path: "video/q42_field.mp4",
          category: "field_video",
          original_filename: "q42_field.mp4",
          size_bytes: 4096,
          title_card_seconds: 2.0,
        },
        {
          relative_path: "limelight/ll1/q42.mp4",
          category: "limelight_video",
          original_filename: "q42.mp4",
          size_bytes: 1024,
        },
        {
          relative_path: "limelight/ll1/q42.avi",
          category: "limelight_video",
          original_filename: "q42.avi",
          size_bytes: 2048,
        },
      ],
    },
    {
      bundle_id: "2026_TXHOU_E14",
      event_code: "TXHOU",
      event_dir: "2026_TXHOU",
      match_dir: "E14",
      display_name: "E14",
      match_type: "E",
      match_number: 14,
      updated_at: "2026-03-21T17:00:00Z",
      files: [
        {
          relative_path: "logs/e14.wpilog",
          category: "robot_log",
          original_filename: "e14.wpilog",
          size_bytes: 1024,
        },
      ],
    },
  ],
  "2026_Manor": [
    {
      bundle_id: "2026_Manor_Q1",
      event_code: "Manor",
      event_dir: "2026_Manor",
      match_dir: "Q1",
      display_name: "Q1",
      match_type: "Q",
      match_number: 1,
      updated_at: "2026-03-15T15:00:00Z",
      files: [
        {
          relative_path: "logs/q1.wpilog",
          category: "robot_log",
          original_filename: "q1.wpilog",
          size_bytes: 1024,
        },
        {
          relative_path: "video/q1_field.mp4",
          category: "field_video",
          original_filename: "q1_field.mp4",
          size_bytes: 4096,
        },
      ],
    },
  ],
};

function isInsideDir(parentDir: string, candidate: string): boolean {
  const rel = path.relative(parentDir, candidate);
  return rel === "" || (!rel.startsWith("..") && !path.isAbsolute(rel));
}

function sendJson(res: http.ServerResponse, status: number, payload: unknown): void {
  const body = JSON.stringify(payload);
  res.writeHead(status, {
    "Content-Type": "application/json; charset=utf-8",
    "Content-Length": Buffer.byteLength(body),
  });
  res.end(body);
}

function readRequestBody(req: http.IncomingMessage): Promise<string> {
  return new Promise((resolve, reject) => {
    const chunks: Buffer[] = [];
    req.on("data", (chunk: Buffer | string) => {
      chunks.push(typeof chunk === "string" ? Buffer.from(chunk) : chunk);
    });
    req.on("end", () => resolve(Buffer.concat(chunks).toString("utf-8")));
    req.on("error", reject);
  });
}

function mediaContentType(pathname: string): string {
  const ext = path.extname(pathname).toLowerCase();
  if (ext === ".mp4") return "video/mp4";
  if (ext === ".avi") return "video/x-msvideo";
  return "application/octet-stream";
}

function serveMediaWithRanges(
  req: http.IncomingMessage,
  res: http.ServerResponse,
  pathname: string
): void {
  const payload =
    path.extname(pathname).toLowerCase() === ".mp4" ? STUB_MP4_BYTES : STUB_MEDIA_BYTES;
  const total = payload.length;
  const contentType = mediaContentType(pathname);
  const rangeHeader = req.headers.range;

  const trimmedRange = typeof rangeHeader === "string" ? rangeHeader.trim() : "";
  const isMultiRange = /^bytes=/i.test(trimmedRange) && trimmedRange.includes(",");

  if (trimmedRange !== "" && !isMultiRange) {
    const match = /^bytes=(\d*)-(\d*)$/i.exec(trimmedRange);
    if (!match || (match[1] === "" && match[2] === "")) {
      res.writeHead(416, {
        "Accept-Ranges": "bytes",
        "Content-Range": `bytes */${total}`,
      });
      res.end();
      return;
    }

    let start: number;
    let end: number;
    if (match[1] === "") {
      const suffixLength = Number(match[2]);
      if (!Number.isSafeInteger(suffixLength) || suffixLength <= 0) {
        res.writeHead(416, {
          "Accept-Ranges": "bytes",
          "Content-Range": `bytes */${total}`,
        });
        res.end();
        return;
      }
      start = Math.max(0, total - suffixLength);
      end = total - 1;
    } else if (match[2] === "") {
      start = Number(match[1]);
      end = total - 1;
    } else {
      start = Number(match[1]);
      end = Math.min(Number(match[2]), total - 1);
    }

    if (
      !Number.isSafeInteger(start) ||
      !Number.isSafeInteger(end) ||
      start < 0 ||
      start >= total ||
      start > end
    ) {
      res.writeHead(416, {
        "Accept-Ranges": "bytes",
        "Content-Range": `bytes */${total}`,
      });
      res.end();
      return;
    }

    const slice = payload.subarray(start, end + 1);
    res.writeHead(206, {
      "Content-Type": contentType,
      "Accept-Ranges": "bytes",
      "Content-Range": `bytes ${start}-${end}/${total}`,
      "Content-Length": slice.length,
    });
    res.end(slice);
    return;
  }

  res.writeHead(200, {
    "Content-Type": contentType,
    "Accept-Ranges": "bytes",
    "Content-Length": total,
  });
  res.end(payload);
}

function serveStaticAsset(res: http.ServerResponse, decodedPathname: string): void {
  if (decodedPathname.includes("\0")) {
    res.writeHead(400, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("Bad Request");
    return;
  }

  const relPath = decodedPathname.replace(/^\/+/, "");
  const resolved = path.resolve(DIST_DIR, relPath);
  if (!isInsideDir(DIST_DIR, resolved)) {
    res.writeHead(403, { "Content-Type": "text/plain; charset=utf-8" });
    res.end("Forbidden");
    return;
  }

  if (fs.existsSync(resolved) && fs.statSync(resolved).isFile()) {
    const ext = path.extname(resolved).toLowerCase();
    const content = fs.readFileSync(resolved);
    res.writeHead(200, {
      "Content-Type": MIME_TYPES[ext] ?? "application/octet-stream",
      "Content-Length": content.length,
    });
    res.end(content);
    return;
  }

  if (!path.extname(decodedPathname)) {
    const indexPath = path.join(DIST_DIR, "index.html");
    const content = fs.readFileSync(indexPath);
    res.writeHead(200, {
      "Content-Type": MIME_TYPES[".html"],
      "Content-Length": content.length,
    });
    res.end(content);
    return;
  }

  res.writeHead(404, { "Content-Type": "text/plain; charset=utf-8" });
  res.end("Not Found");
}

async function mockExternalOrigins(page: Page): Promise<void> {
  await page.route(/^https?:\/\/(?!127\.0\.0\.1(?::|\/|$)|localhost(?::|\/|$))/, (route) => {
    const resourceType = route.request().resourceType();
    if (resourceType === "stylesheet") {
      return route.fulfill({
        status: 200,
        contentType: "text/css",
        body: "",
      });
    }
    if (resourceType === "document") {
      return route.fulfill({
        status: 200,
        contentType: "text/html",
        body: "<!doctype html><html><body>Mock Studio</body></html>",
      });
    }
    return route.fulfill({
      status: 204,
    });
  });
}

test.describe("Web Portal (Match Archive & DogLog Embed)", () => {
  const state: MockState = {
    authRequired: false,
    authorized: true,
    eventsStatus: 200,
  };

  let server: http.Server;
  const openSockets = new Set<{ destroy: () => void }>();
  let baseUrl = "";

  test.beforeAll(async () => {
    const indexHtmlPath = path.join(DIST_DIR, "index.html");
    if (!fs.existsSync(indexHtmlPath)) {
      throw new Error(
        `Built web-portal output missing at ${indexHtmlPath}. Run "npm --prefix web-portal run build" first.`
      );
    }

    server = http.createServer(async (req, res) => {
      try {
        const reqUrl = new URL(req.url ?? "/", "http://127.0.0.1");
        const method = (req.method ?? "GET").toUpperCase();
        const pathname = reqUrl.pathname;

        if (pathname === "/api/auth") {
          if (method === "GET") {
            sendJson(res, 200, {
              authRequired: state.authRequired,
              authorized: state.authorized,
            });
            return;
          }
          if (method === "POST") {
            const rawBody = await readRequestBody(req);
            let parsed: { code?: unknown } = {};
            try {
              parsed = JSON.parse(rawBody) as { code?: unknown };
            } catch {
              sendJson(res, 400, { error: "Invalid JSON body" });
              return;
            }
            if (parsed.code === "team118") {
              state.authorized = true;
              sendJson(res, 200, { authorized: true });
            } else {
              sendJson(res, 401, { authorized: false, error: "Invalid access code" });
            }
            return;
          }
          if (method === "DELETE") {
            state.authorized = false;
            sendJson(res, 200, { authorized: false, authRequired: state.authRequired });
            return;
          }
        }

        if (pathname === "/api/events" && method === "GET") {
          if (state.eventsStatus !== 200) {
            sendJson(res, state.eventsStatus, { error: "Injected error" });
            return;
          }
          sendJson(res, 200, { events: ["2026_TXHOU", "2026_Manor"] });
          return;
        }

        if (pathname === "/api/matches" && method === "GET") {
          const eventDir = reqUrl.searchParams.get("event") ?? "";
          sendJson(res, 200, { matches: MOCK_MATCHES_BY_EVENT[eventDir] ?? [] });
          return;
        }

        if (pathname.startsWith("/api/media/") && method === "GET") {
          serveMediaWithRanges(req, res, pathname);
          return;
        }

        if (pathname.startsWith("/api/logs/") && method === "GET") {
          res.writeHead(200, {
            "Content-Type": "application/octet-stream",
            "Content-Length": STUB_LOG_BYTES.length,
          });
          res.end(STUB_LOG_BYTES);
          return;
        }

        if (pathname.startsWith("/api/")) {
          sendJson(res, 404, { error: "Not found" });
          return;
        }

        let decodedPathname: string;
        try {
          decodedPathname = decodeURIComponent(pathname);
        } catch {
          res.writeHead(400, { "Content-Type": "text/plain; charset=utf-8" });
          res.end("Bad Request");
          return;
        }
        serveStaticAsset(res, decodedPathname);
      } catch (err) {
        if (!res.headersSent) {
          sendJson(res, 500, {
            error: err instanceof Error ? err.message : "Internal mock server error",
          });
        } else {
          res.end();
        }
      }
    });

    server.on("connection", (socket) => {
      openSockets.add(socket);
      socket.on("close", () => {
        openSockets.delete(socket);
      });
    });

    await new Promise<void>((resolve, reject) => {
      server.once("error", reject);
      server.listen(0, "127.0.0.1", () => {
        server.off("error", reject);
        resolve();
      });
    });

    const address = server.address();
    if (!address || typeof address === "string") {
      throw new Error("Failed to bind mock web-portal server to 127.0.0.1:0");
    }
    baseUrl = `http://127.0.0.1:${address.port}`;
  });

  test.beforeEach(() => {
    state.authRequired = false;
    state.authorized = true;
    state.eventsStatus = 200;
  });

  test.afterAll(async () => {
    if (!server) return;
    await new Promise<void>((resolve, reject) => {
      server.close((err) => (err ? reject(err) : resolve()));
      server.closeAllConnections?.();
      for (const socket of openSockets) {
        socket.destroy();
      }
    });
  });

  test("gates access with team access code, unlocks on valid code, and signs out cleanly", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));
    await mockExternalOrigins(page);

    state.authRequired = true;
    state.authorized = false;

    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
    await expect(page.getByRole("heading", { name: "MARS Match Portal" })).toBeVisible();
    await expect(page.getByText("Team access code", { exact: true })).toBeVisible();

    const codeInput = page.locator('input[type="password"]');
    await codeInput.fill("wrong");
    await page.getByRole("button", { name: "Unlock portal" }).click();
    await expect(page.getByText("Invalid access code")).toBeVisible();

    await codeInput.fill("team118");
    await page.getByRole("button", { name: "Unlock portal" }).click();

    await expect(page.getByLabel("Select FRC event")).toHaveValue("2026_TXHOU");
    const sidebar = page.locator("aside");
    await expect(sidebar.getByRole("button", { name: /\bQ42\b/ })).toBeVisible();

    await page.getByRole("button", { name: "Sign out" }).click();
    await expect(page.getByRole("button", { name: "Unlock portal" })).toBeVisible();
    expect(pageErrors).toEqual([]);
  });

  test("switches events, filters matches, formats E14 as F1, switches tabs, and toggles Split view", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));
    await mockExternalOrigins(page);

    state.authRequired = false;
    state.authorized = true;

    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });

    const sidebar = page.locator("aside");
    const f1Card = sidebar.getByRole("button", { name: /\bF1\b/ });
    const q42Card = sidebar.getByRole("button", { name: /\bQ42\b/ });
    await expect(f1Card).toBeVisible();
    await expect(q42Card).toBeVisible();

    const searchInput = page.getByPlaceholder("Filter matches (Q42, F1, E14…)");
    await searchInput.fill("F1");
    await expect(f1Card).toBeVisible();
    await expect(q42Card).toBeHidden();

    await searchInput.fill("E14");
    await expect(f1Card).toBeVisible();
    await expect(q42Card).toBeHidden();

    await searchInput.fill("");
    await expect(f1Card).toBeVisible();
    await expect(q42Card).toBeVisible();

    await q42Card.click();

    await page.getByRole("button", { name: "Field Video (1)" }).click();
    const fieldVideo = page.locator("main video");
    await expect(fieldVideo).toBeVisible();
    await expect(fieldVideo).toHaveAttribute("src", /q42_field\.mp4/);

    await page.getByRole("button", { name: "Limelight (2)" }).click();
    await expect(page.locator("main").getByText("limelight/ll1/q42.mp4")).toBeVisible();
    const limelightVideo = page.locator("main video");
    await expect(limelightVideo).toBeVisible();
    await expect(limelightVideo).toHaveAttribute("src", /limelight\/ll1\/q42\.mp4/);
    await expect(page.locator("main").getByText("limelight/ll1/q42.avi")).toBeVisible();
    await expect(
      page
        .locator("main")
        .getByText(
          "Raw MJPEG `.avi` clip — download to view locally, or wait for Cart Hub FFmpeg `.mp4` transcode."
        )
    ).toBeVisible();

    await page.getByRole("button", { name: "Files (6)" }).click();
    await expect(page.locator('main a[download="q42.wpilog"]')).toBeVisible();
    await expect(page.locator('main a[download="q42.hoot"]')).toBeVisible();
    await expect(page.locator('main a[download="q42.dslog"]')).toBeVisible();
    await expect(page.locator("main").getByText("logs/q42.wpilog")).toBeVisible();
    await expect(page.locator("main").getByText("logs/q42.hoot")).toBeVisible();
    await expect(page.locator("main").getByText("driverstation/q42.dslog")).toBeVisible();

    await page.getByRole("button", { name: "Telemetry (DogLog)" }).click();
    const telemetryIframe = page.locator('iframe[title="DogLog Studio"]');
    await expect(telemetryIframe).toBeVisible();

    const splitViewBtn = page.getByRole("button", { name: "Split view" });
    await splitViewBtn.click();
    await expect(splitViewBtn).toHaveAttribute("aria-pressed", "true");
    await expect(page.getByRole("heading", { name: "Field & Limelight Video" })).toBeVisible();
    await expect(page.locator("main video").first()).toBeVisible();
    await expect(page.getByRole("button", { name: "Sync video ↔ telemetry" })).toBeVisible();
    await expect(telemetryIframe).toBeVisible();

    await splitViewBtn.click();
    await expect(splitViewBtn).toHaveAttribute("aria-pressed", "false");

    await page.getByLabel("Select FRC event").selectOption("2026_Manor");
    await expect(sidebar.getByRole("button", { name: /\bQ1\b/ })).toBeVisible();
    expect(pageErrors).toEqual([]);
  });

  test("shows an error alert when events API fails and recovers on Retry", async ({ page }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));
    await mockExternalOrigins(page);

    state.authRequired = false;
    state.authorized = true;
    state.eventsStatus = 500;

    await page.goto(baseUrl, { waitUntil: "domcontentloaded" });
    await expect(page.getByRole("alert")).toContainText("Failed to load events (HTTP 500).");

    state.eventsStatus = 200;
    await page.locator("aside").getByRole("button", { name: "Retry" }).click();

    await expect(page.getByLabel("Select FRC event")).toHaveValue("2026_TXHOU");
    await expect(page.locator("aside").getByRole("button", { name: /\bQ42\b/ })).toBeVisible();
    await expect(page.getByRole("alert")).toHaveCount(0);
    expect(pageErrors).toEqual([]);
  });
});
