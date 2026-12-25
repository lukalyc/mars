import { spawn } from "node:child_process";
import fs from "node:fs";
import http from "node:http";
import os from "node:os";
import path from "node:path";
import { expect, test, type Page } from "@playwright/test";

const RECORDER_ENTRY = path.resolve(__dirname, "../../field-recorder/recorder.mjs");
const READY_RE = /Robonauts Camera Recorder (http:\/\/127\.0\.0\.1:\d+)\r?\n/;
const STARTUP_TIMEOUT_MS = 15_000;
const STOP_TIMEOUT_MS = 5_000;

interface RecorderInstance {
  url: string;
  tempDir: string;
  stop: () => Promise<void>;
}

interface MockCartHub {
  url: string;
  close: () => Promise<void>;
}

function trackPageErrors(page: Page): string[] {
  const pageErrors: string[] = [];
  page.on("pageerror", (err) => {
    pageErrors.push(err.message);
  });
  return pageErrors;
}

async function startMockCartHub(): Promise<MockCartHub> {
  const server = http.createServer((req, res) => {
    const pathname = new URL(req.url || "/", "http://127.0.0.1").pathname;
    if (req.method === "GET" && pathname === "/api/health") {
      res.writeHead(200, { "Content-Type": "application/json" }).end(
        JSON.stringify({
          status: "ok",
          team_number: 118,
          version: "1.4.0",
          pairing_required: false,
          active_event_code: "TXHOU",
          active_event_year: 2026,
          active_match_label: "Q17",
          media_push_supported: true,
        })
      );
      return;
    }
    if (req.method === "POST" && pathname === "/api/media/push") {
      req.on("data", () => {});
      req.on("end", () => {
        if (!res.headersSent) {
          // Placeholder ACK; return the uploaded clip's real SHA-256 if tests push media later.
          res
            .writeHead(200, { "Content-Type": "application/json" })
            .end(JSON.stringify({ sha256: "" }));
        }
      });
      req.on("error", () => {
        if (!res.headersSent) {
          res.writeHead(400, { "Content-Type": "application/json" }).end(
            JSON.stringify({ error: "Request stream error" })
          );
        }
      });
      return;
    }
    res.writeHead(404, { "Content-Type": "application/json" }).end(
      JSON.stringify({ error: "Not found" })
    );
  });

  await new Promise<void>((resolve, reject) => {
    server.once("error", reject);
    server.listen(0, "127.0.0.1", () => {
      server.off("error", reject);
      resolve();
    });
  });

  const addr = server.address();
  if (!addr || typeof addr === "string") {
    server.closeAllConnections?.();
    await new Promise<void>((resolve) => server.close(() => resolve()));
    throw new Error("Mock Cart Hub failed to bind to an ephemeral TCP port");
  }

  return {
    url: `http://127.0.0.1:${addr.port}`,
    close: async () => {
      server.closeAllConnections?.();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    },
  };
}

async function startRecorder(cartUrl: string): Promise<RecorderInstance> {
  let tempDir = "";
  let child: ReturnType<typeof spawn>;
  try {
    tempDir = fs.mkdtempSync(path.join(os.tmpdir(), "mars_e2e_fr_"));
    const dataDir = path.join(tempDir, "data");
    const configPath = path.join(tempDir, "config.json");
    fs.writeFileSync(
      configPath,
      JSON.stringify(
        {
          cartUrl,
          deviceId: "field-recorder-e2e",
          autoPushToCart: false,
          dataDir,
          port: 0,
        },
        null,
        2
      ),
      "utf8"
    );

    child = spawn(process.execPath, [RECORDER_ENTRY], {
      env: {
        ...process.env,
        RECORDER_CONFIG: configPath,
        RECORDER_DATA: dataDir,
        RECORDER_CART_URL: cartUrl,
        RECORDER_DEVICE_ID: "field-recorder-e2e",
        RECORDER_PAIRING_TOKEN: "",
        RECORDER_PORT: "0",
      },
      stdio: ["ignore", "pipe", "pipe"],
    });
  } catch (err) {
    if (tempDir) {
      fs.rmSync(tempDir, { recursive: true, force: true });
    }
    throw err;
  }

  let stdoutBuf = "";
  let stderrBuf = "";
  const appendLog = (current: string, chunk: Buffer | string): string => {
    const next = current + String(chunk);
    return next.length > 16_384 ? next.slice(-16_384) : next;
  };
  const formatDiagnostics = (): string =>
    `stdout:\n${stdoutBuf || "<empty>"}\nstderr:\n${stderrBuf || "<empty>"}`;

  let stopPromise: Promise<void> | null = null;
  const stop = (): Promise<void> => {
    if (stopPromise) return stopPromise;
    stopPromise = (async () => {
      if (child.exitCode === null && child.signalCode === null) {
        await new Promise<void>((resolve) => {
          let killTimer: ReturnType<typeof setTimeout> | undefined;
          const onExit = () => {
            clearTimeout(termTimer);
            if (killTimer) clearTimeout(killTimer);
            resolve();
          };
          child.once("exit", onExit);

          const termTimer = setTimeout(() => {
            if (child.exitCode === null && child.signalCode === null) {
              try {
                child.kill("SIGKILL");
              } catch {
                // Ignore if process already exited.
              }
              killTimer = setTimeout(() => {
                child.off("exit", onExit);
                resolve();
              }, 1_000);
            } else {
              child.off("exit", onExit);
              resolve();
            }
          }, STOP_TIMEOUT_MS);

          try {
            child.kill("SIGTERM");
          } catch {
            clearTimeout(termTimer);
            child.off("exit", onExit);
            resolve();
          }
        });
      }
      fs.rmSync(tempDir, { recursive: true, force: true });
    })();
    return stopPromise;
  };

  let url: string;
  try {
    url = await new Promise<string>((resolve, reject) => {
      let settled = false;
      const cleanup = () => {
        clearTimeout(timer);
        child.off("error", onError);
        child.off("close", onClose);
      };
      const finishResolve = (readyUrl: string) => {
        if (settled) return;
        settled = true;
        cleanup();
        resolve(readyUrl);
      };
      const finishReject = (err: Error) => {
        if (settled) return;
        settled = true;
        cleanup();
        reject(err);
      };

      const timer = setTimeout(() => {
        finishReject(
          new Error(
            `Timed out waiting ${STARTUP_TIMEOUT_MS}ms for Field Recorder startup.\n${formatDiagnostics()}`
          )
        );
      }, STARTUP_TIMEOUT_MS);

      const onError = (err: Error) => {
        finishReject(
          new Error(`Failed to spawn Field Recorder: ${err.message}\n${formatDiagnostics()}`)
        );
      };
      const onClose = (code: number | null, signal: NodeJS.Signals | null) => {
        finishReject(
          new Error(
            `Field Recorder exited before becoming ready (code=${code}, signal=${signal}).\n${formatDiagnostics()}`
          )
        );
      };

      let pendingLine = "";
      child.stdout?.setEncoding("utf8");
      child.stdout?.on("data", (chunk: string) => {
        stdoutBuf = appendLog(stdoutBuf, chunk);
        if (!settled) {
          pendingLine += chunk;
          let nlIndex = pendingLine.indexOf("\n");
          while (nlIndex !== -1) {
            const completeLine = pendingLine.slice(0, nlIndex + 1);
            pendingLine = pendingLine.slice(nlIndex + 1);
            const match = READY_RE.exec(completeLine);
            if (match) {
              finishResolve(match[1]);
              break;
            }
            nlIndex = pendingLine.indexOf("\n");
          }
          if (pendingLine.length > 16_384) {
            pendingLine = pendingLine.slice(-16_384);
          }
        }
      });
      child.stderr?.on("data", (chunk) => {
        stderrBuf = appendLog(stderrBuf, chunk);
      });
      child.once("error", onError);
      child.once("close", onClose);
    });
  } catch (err) {
    await stop();
    throw err;
  }

  return { url, tempDir, stop };
}

test.describe("Field Recorder", () => {
  let mockCart: MockCartHub | null = null;
  let recorder: RecorderInstance | null = null;

  test.beforeAll(async () => {
    mockCart = await startMockCartHub();
    try {
      recorder = await startRecorder(mockCart.url);
    } catch (err) {
      await mockCart.close();
      mockCart = null;
      throw err;
    }
  });

  test.afterAll(async () => {
    try {
      await recorder?.stop();
    } finally {
      recorder = null;
      await mockCart?.close();
      mockCart = null;
    }
  });

  test("page render, Cart online hint & Fill from Cart", async ({ page }) => {
    const pageErrors = trackPageErrors(page);
    await page.goto(recorder!.url, { waitUntil: "domcontentloaded" });

    await expect(
      page.getByRole("heading", { name: "ROBONAUTS MATCH RECORDER" })
    ).toBeVisible();
    await expect(page.locator("#connect")).toHaveText("Enable camera");
    await expect(page.locator("#connect")).toBeEnabled();
    await expect(page.locator("#start")).toHaveText("Start recording");
    await expect(page.locator("#start")).toBeDisabled();

    await expect(page.locator("#cart-status")).toHaveAttribute("data-state", "connected");
    await expect(page.locator("#cart-status")).toHaveText("Cart online");
    await expect(page.locator("#cart-hint")).toBeVisible();
    await expect(page.locator("#cart-hint")).toContainText("2026 TXHOU · Q17");

    await expect(page.locator("#fill-from-cart")).toHaveText("Fill from Cart");
    await page.locator("#fill-from-cart").click();
    await expect(page.locator("#event")).toHaveValue("TXHOU");
    await expect(page.locator("#year")).toHaveValue("2026");
    await expect(page.locator("#match")).toHaveValue("Q17");

    expect(pageErrors).toEqual([]);
  });

  test("settings drawer toggle, manual Sync to Cart & API contracts", async ({
    page,
    request,
  }) => {
    const pageErrors = trackPageErrors(page);
    await page.goto(recorder!.url, { waitUntil: "domcontentloaded" });

    const settingsTab = page.locator("#settings-tab");
    const settingsPanel = page.locator("#settings-panel");
    await settingsTab.click();
    await expect(settingsTab).toHaveAttribute("aria-expanded", "true");
    await expect(settingsPanel).toBeVisible();
    await expect(page.getByRole("heading", { name: "Insta360 X3" })).toBeVisible();

    await settingsTab.click();
    await expect(settingsTab).toHaveAttribute("aria-expanded", "false");
    await expect(settingsPanel).toBeHidden();

    const cartSyncBtn = page.locator("#cart-sync");
    await expect(cartSyncBtn).toBeVisible();
    await expect(cartSyncBtn).toBeEnabled();

    const [syncResp] = await Promise.all([
      page.waitForResponse(
        (resp) =>
          resp.request().method() === "POST" &&
          new URL(resp.url()).pathname === "/api/cart/sync"
      ),
      cartSyncBtn.click(),
    ]);
    expect(syncResp.status()).toBe(200);
    const syncBody = await syncResp.json();
    expect(syncBody.connected).toBe(true);
    expect(syncBody.lastError).toBeNull();
    await expect(page.locator("#cart-status")).toHaveAttribute("data-state", "connected");
    await expect(page.locator("#cart-status")).toHaveText("Cart online");
    await expect(cartSyncBtn).toBeEnabled();
    await expect(page.locator("#error")).toBeHidden();

    const healthResp = await request.get(`${recorder!.url}/api/health`);
    expect(healthResp.status()).toBe(200);
    const health = await healthResp.json();
    expect(health.status).toBe("ok");
    expect(health.service).toBe("field-recorder");
    expect(Object.hasOwn(health, "disk")).toBe(true);
    expect(
      health.disk === null ||
        (typeof health.disk === "object" && !Array.isArray(health.disk))
    ).toBe(true);

    const libResp = await request.get(`${recorder!.url}/api/library`);
    expect(libResp.status()).toBe(200);
    const lib = await libResp.json();
    expect(Array.isArray(lib)).toBe(true);

    expect(pageErrors).toEqual([]);
  });

  test("standalone offline mode resilience", async ({ page, request }) => {
    const offline = await startRecorder("");
    try {
      const pageErrors = trackPageErrors(page);
      await page.goto(offline.url, { waitUntil: "domcontentloaded" });

      await expect(page.locator("#cart-status")).toHaveAttribute(
        "data-state",
        "disabled"
      );
      await expect(page.locator("#cart-status")).toHaveText("Cart sync off");
      await expect(page.locator("#cart-sync")).toBeHidden();
      await expect(page.locator("#cart-hint")).toBeHidden();

      const offlineHealthResp = await request.get(`${offline.url}/api/health`);
      expect(offlineHealthResp.status()).toBe(200);
      const offlineHealth = await offlineHealthResp.json();
      expect(offlineHealth.cart?.configured).toBe(false);

      await page.locator("#event").fill("TXMAN");
      await page.locator("#year").fill("2026");
      await page.locator("#match").fill("Q5");
      await expect(page.locator("#event")).toHaveValue("TXMAN");
      await expect(page.locator("#year")).toHaveValue("2026");
      await expect(page.locator("#match")).toHaveValue("Q5");

      expect(pageErrors).toEqual([]);
    } finally {
      await offline.stop();
    }
  });
});
