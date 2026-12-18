import { expect, test, type Page, type Request } from "@playwright/test";
import { startE2EServers, type E2EServerContext } from "../helpers/servers";

function trackConsoleErrors(page: Page): string[] {
  const consoleErrors: string[] = [];
  page.on("console", (msg) => {
    if (msg.type() === "error") {
      consoleErrors.push(msg.text());
    }
  });
  return consoleErrors;
}

async function waitForCartHydration(
  page: Page,
  navigate: () => Promise<unknown>
): Promise<void> {
  const initialConfig = page.waitForResponse(
    (resp) => resp.request().method() === "GET" && resp.url().includes("/api/config")
  );
  const initialDiag = page.waitForResponse(
    (resp) => resp.request().method() === "GET" && resp.url().includes("/api/diagnostics")
  );
  const initialStatus = page.waitForResponse(
    (resp) => resp.request().method() === "GET" && resp.url().includes("/api/status")
  );
  const initialBundles = page.waitForResponse(
    (resp) => resp.request().method() === "GET" && resp.url().includes("/api/bundles")
  );

  const pendingStatusReqs = new Set<Request>();
  const onReq = (req: Request) => {
    if (req.method() === "GET" && req.url().includes("/api/status")) {
      pendingStatusReqs.add(req);
    }
  };
  const onReqDone = (req: Request) => {
    pendingStatusReqs.delete(req);
  };
  page.on("request", onReq);
  page.on("requestfinished", onReqDone);
  page.on("requestfailed", onReqDone);

  try {
    const [, configResp, diagResp, statusResp, bundlesResp] = await Promise.all([
      navigate(),
      initialConfig,
      initialDiag,
      initialStatus,
      initialBundles,
    ]);
    await Promise.all([
      configResp.finished(),
      diagResp.finished(),
      statusResp.finished(),
      bundlesResp.finished(),
    ]);
    await expect.poll(() => pendingStatusReqs.size).toBe(0);
  } finally {
    page.off("request", onReq);
    page.off("requestfinished", onReqDone);
    page.off("requestfailed", onReqDone);
  }

  await expect(page.getByTestId("switch-match-btn")).toBeVisible();
  // Drain App.tsx refreshConfigAndDiag() post-fetch .json() + handleNewStatus() microtasks.
  await page.evaluate(() => new Promise<void>((resolve) => setTimeout(resolve, 25)));
}

async function openCartKiosk(page: Page, cartUrl: string): Promise<void> {
  await waitForCartHydration(page, () =>
    page.goto(cartUrl, { waitUntil: "domcontentloaded" })
  );
}

function getStagedTriageModal(page: Page) {
  return page.locator(".hig-modal-sheet", {
    has: page.getByRole("heading", { name: /Sort downloaded runs/i }),
  });
}

async function dismissAutoOpenedTriageModal(page: Page): Promise<void> {
  const triageModal = getStagedTriageModal(page);
  await expect(triageModal).toBeVisible();
  await triageModal.getByRole("button", { name: /Decide Later/i }).click();
  await expect(triageModal).toBeHidden();
}

test.describe("Cart Hub Kiosk E2E", () => {
  let ctx: E2EServerContext;

  test.beforeEach(async () => {
    ctx = await startE2EServers();
  });

  test.afterEach(async ({ page }) => {
    try {
      await page.unrouteAll({ behavior: "ignoreErrors" }).catch(() => {});
    } finally {
      await ctx?.stop();
    }
  });

  test("cold-start staged triage, event picker, and 110+ match archive with bundle detail modal", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);
    await openCartKiosk(page, ctx.cartUrl);

    // 1. Cold-start UNSET state (no legacy "Start New Session" button).
    await expect(page.getByTestId("switch-match-btn")).toContainText("SET MATCH");
    await expect(page.getByRole("button", { name: /Start New Session/i })).toHaveCount(0);

    // 2. StagedTriageModal auto-opens deterministically with >= 2 seeded run cards.
    const triageModal = getStagedTriageModal(page);
    await expect(triageModal).toBeVisible();
    const runCards = triageModal.locator('[data-testid^="staged-run-card-"]');
    await expect(runCards.first()).toBeVisible();
    const initialCount = await runCards.count();
    expect(initialCount).toBeGreaterThanOrEqual(2);

    // Assign first staged run via primary action button (e.g. Switch to Q40 & Save).
    await runCards.first().locator("button.hig-btn-primary").first().click();
    await expect(runCards).toHaveCount(initialCount - 1);

    // Park remaining staged run(s) into _UNSORTED and close triage modal.
    await triageModal.getByRole("button", { name: /Park Remaining in Unsorted/i }).click();
    await expect(triageModal).toBeHidden();
    await expect(page.locator('[data-testid^="staged-run-card-"]')).toHaveCount(0);

    // 3. Event Picker modal shows Pit inheritance copy.
    await page.getByTestId("top-event-btn").click();
    const eventModal = page.locator(".hig-modal-sheet", {
      has: page.getByText("Inherited from Pit PC when connected."),
    });
    await expect(eventModal).toBeVisible();
    await eventModal.getByLabel("Close event picker").click();
    await expect(eventModal).toBeHidden();

    // 4. Archive tab renders 110+ matches inside a viewport-locked split pane without document overflow.
    await page.getByTestId("nav-tab-archive").click();
    const archiveRows = page.locator('[data-testid^="match-row-"]');
    await expect(archiveRows.first()).toBeVisible();
    expect(await archiveRows.count()).toBeGreaterThanOrEqual(110);

    const noDocOverflow = await page.evaluate(
      () => document.documentElement.scrollHeight <= window.innerHeight + 2
    );
    expect(noDocOverflow).toBe(true);

    // Scroll to last match row, select it, and open the file detail modal.
    await archiveRows.last().scrollIntoViewIfNeeded();
    await archiveRows.last().click();
    const openFilesBtn = page.getByTestId("open-match-files-btn");
    await expect(openFilesBtn).toBeVisible();
    await openFilesBtn.click();

    const detailModal = page.locator(".hig-modal-sheet", {
      has: page.getByLabel("Close bundle details"),
    });
    await expect(detailModal).toBeVisible();
    await expect(detailModal.getByText(/\.wpilog/i).first()).toBeVisible();
    await detailModal.getByLabel("Close bundle details").click();
    await expect(detailModal).toBeHidden();

    expect(consoleErrors).toEqual([]);
  });

  test("MatchKeypadModal touch interaction, overflow scrollability, and Active Match switch persistence", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);
    await openCartKiosk(page, ctx.cartUrl);
    await dismissAutoOpenedTriageModal(page);

    await page.getByTestId("switch-match-btn").click();
    const keypadModal = page.locator(".hig-modal-sheet", {
      has: page.getByRole("heading", { name: /Switch active match/i }),
    });
    await expect(keypadModal).toBeVisible();

    // Verify modal sheet is vertically scrollable (overflow-y-auto).
    const overflowY = await keypadModal.evaluate(
      (el) => window.getComputedStyle(el).overflowY
    );
    expect(["auto", "scroll"]).toContain(overflowY);

    // Event field is associated via wrapping <label>.
    const eventInput = keypadModal.getByLabel("Event");
    await expect(eventInput).toHaveValue("Manor");

    // Switch across all three match-type pills (P Practice / Q Quals / E Elims).
    await keypadModal.getByRole("button", { name: "P Practice", exact: true }).click();
    await keypadModal.getByRole("button", { name: "CLR", exact: true }).click();
    await keypadModal.getByRole("button", { name: "3", exact: true }).click();
    await expect(
      keypadModal.getByRole("button", { name: "Save match P3", exact: true })
    ).toBeVisible();

    await keypadModal.getByRole("button", { name: "E Elims", exact: true }).click();
    await expect(
      keypadModal.getByRole("button", { name: "Save match E3", exact: true })
    ).toBeVisible();

    await keypadModal.getByRole("button", { name: "Q Quals", exact: true }).click();
    await keypadModal.getByRole("button", { name: "CLR", exact: true }).click();

    // Tap digits 4, 2, 9 -> delete trailing 9 with icon-only DEL button -> clear -> re-enter 42.
    await keypadModal.getByRole("button", { name: "4", exact: true }).click();
    await keypadModal.getByRole("button", { name: "2", exact: true }).click();
    await keypadModal.getByRole("button", { name: "9", exact: true }).click();
    await expect(
      keypadModal.getByRole("button", { name: "Save match Q429", exact: true })
    ).toBeVisible();

    const delBtn = keypadModal
      .getByRole("button", { name: /del|backspace/i })
      .or(keypadModal.locator("button:has(svg.lucide-delete)"))
      .first();
    await delBtn.click();
    await expect(
      keypadModal.getByRole("button", { name: "Save match Q42", exact: true })
    ).toBeVisible();

    await keypadModal.getByRole("button", { name: "CLR", exact: true }).click();
    await expect(
      keypadModal.getByRole("button", { name: /^Save match/i })
    ).toBeDisabled();

    // Close without saving keeps Active Match UNSET.
    await keypadModal.getByLabel("Close match picker").click();
    await expect(keypadModal).toBeHidden();
    await expect(page.getByTestId("switch-match-btn")).toContainText("SET MATCH");

    // Re-open, enter Q42, submit, and verify persistence across reload.
    await page.getByTestId("switch-match-btn").click();
    await expect(keypadModal).toBeVisible();
    await keypadModal.getByRole("button", { name: "Q Quals", exact: true }).click();
    await keypadModal.getByRole("button", { name: "CLR", exact: true }).click();
    await keypadModal.getByRole("button", { name: "4", exact: true }).click();
    await keypadModal.getByRole("button", { name: "2", exact: true }).click();
    const saveQ42Btn = keypadModal.getByRole("button", { name: "Save match Q42", exact: true });
    await expect(saveQ42Btn).toBeEnabled();
    await saveQ42Btn.click();

    await expect(keypadModal).toBeHidden();
    await expect(page.getByTestId("switch-match-btn")).toContainText("Q42");

    await waitForCartHydration(page, () =>
      page.reload({ waitUntil: "domcontentloaded" })
    );
    await dismissAutoOpenedTriageModal(page);
    await expect(page.getByTestId("switch-match-btn")).toContainText("Q42");

    expect(consoleErrors).toEqual([]);
  });

  test("_UNSORTED vault recovery to match and 2-step delete confirmation (cancel + confirm)", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);
    const deleteRequests: string[] = [];
    page.on("request", (req) => {
      if (req.method() === "DELETE" && req.url().includes("/api/bundles/")) {
        deleteRequests.push(req.url());
      }
    });

    await openCartKiosk(page, ctx.cartUrl);
    await dismissAutoOpenedTriageModal(page);

    // Navigate to System tab and open Unsorted vault.
    await page.getByTestId("system-cog-default").click();
    const systemUnsortedBtn = page.getByTestId("system-open-unsorted");
    await expect(systemUnsortedBtn).toBeVisible();
    await systemUnsortedBtn.click();

    const vault = page.locator(".hig-modal-sheet", {
      has: page.getByRole("heading", { name: /^Unsorted vault$/i }),
    });
    await expect(vault).toBeVisible();
    await expect(vault.getByText(/FRC_UNSORTED_CART_01\.wpilog/)).toBeVisible();
    await expect(vault.getByText(/FRC_UNSORTED_CART_02\.wpilog/)).toBeVisible();

    // 1. Recover UNSORTED_CART_01 by assigning it to P9 via MatchKeypadModal.
    const card1 = vault.locator("div.rounded-hig-tile.bg-hig-surface-raised", {
      hasText: "UNSORTED_CART_01",
    });
    await card1.getByRole("button", { name: /^Assign/i }).click();

    const moveModal = page.locator(".hig-modal-sheet", {
      has: page.getByRole("heading", { name: /Move/i }),
    });
    await expect(moveModal).toBeVisible();
    await moveModal.getByRole("button", { name: "P Practice", exact: true }).click();
    await moveModal.getByRole("button", { name: "CLR", exact: true }).click();
    await moveModal.getByRole("button", { name: "9", exact: true }).click();
    await moveModal.getByRole("button", { name: "Save match P9", exact: true }).click();
    await expect(moveModal).toBeHidden();

    // Re-open Unsorted vault and verify UNSORTED_CART_01 is gone while UNSORTED_CART_02 remains.
    await systemUnsortedBtn.click();
    await expect(vault).toBeVisible();
    await expect(vault.getByText(/FRC_UNSORTED_CART_01\.wpilog/)).toHaveCount(0);

    // 2. Verify 2-step delete confirmation on UNSORTED_CART_02 + touch target height >= 48px.
    const card2 = vault.locator("div.rounded-hig-tile.bg-hig-surface-raised", {
      hasText: "UNSORTED_CART_02",
    });
    await expect(card2).toBeVisible();

    const deleteTrigger = card2
      .getByRole("button", { name: /^(?!.*cancel).*delete/i })
      .first();
    await expect(deleteTrigger).toBeVisible();
    const delBox = await deleteTrigger.boundingBox();
    expect(delBox).not.toBeNull();
    expect(Math.round(delBox?.height ?? 0)).toBeGreaterThanOrEqual(48);

    // First click opens inline confirmation without firing DELETE.
    await deleteTrigger.click();
    const cancelBtn = card2.getByRole("button", { name: /Cancel/i });
    await expect(cancelBtn).toBeVisible();
    await expect(card2).toBeVisible();
    expect(deleteRequests).toEqual([]);

    // Cancel aborts deletion and keeps the bundle intact.
    await cancelBtn.click();
    await expect(cancelBtn).toBeHidden();
    await expect(card2).toBeVisible();
    expect(deleteRequests).toEqual([]);

    // Second click + Confirm fires real DELETE /api/bundles/* and removes the card.
    await deleteTrigger.click();
    await expect(cancelBtn).toBeVisible();
    const confirmBtn = card2
      .getByRole("button", { name: /^(?!.*cancel).*(confirm|delete)/i })
      .last();
    await expect(confirmBtn).toBeVisible();

    const [delResponse] = await Promise.all([
      page.waitForResponse(
        (resp) => resp.request().method() === "DELETE" && resp.url().includes("/api/bundles/")
      ),
      confirmBtn.click(),
    ]);
    expect(delResponse.status()).toBe(200);
    await expect(card2).toHaveCount(0);
    await expect(vault.getByText(/FRC_UNSORTED_CART_02\.wpilog/)).toHaveCount(0);

    await vault.getByLabel("Close unsorted vault").click();
    await expect(vault).toBeHidden();

    // Verify recovered P9 bundle now appears in Cart Archive.
    await page.getByTestId("nav-tab-archive").click();
    await expect(page.getByTestId("match-row-p9")).toBeVisible();

    expect(consoleErrors).toEqual([]);
  });

  test("robot safety signal guard blocks triage auto-open and safe-to-power-off copy while transferring", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);

    // Override only transient live transfer flags on top of real Cart backend payloads.
    await page.route("**/api/status", async (route) => {
      try {
        const response = await route.fetch();
        const payload = await response.json();
        payload.robot_card_status = "transferring";
        payload.robot_safe_to_power_off = false;
        await route.fulfill({ response, json: payload });
      } catch {
        await route.abort().catch(() => {});
      }
    });

    await page.routeWebSocket("**/ws/status", (ws) => {
      const server = ws.connectToServer();
      server.onMessage((message) => {
        if (typeof message === "string") {
          try {
            const parsed = JSON.parse(message);
            if (parsed && typeof parsed === "object" && "robot_card_status" in parsed) {
              parsed.robot_card_status = "transferring";
              parsed.robot_safe_to_power_off = false;
              ws.send(JSON.stringify(parsed));
              return;
            }
          } catch {
            // Pass non-JSON heartbeat frames (e.g. "pong") straight through.
          }
        }
        try {
          ws.send(message);
        } catch {
          // Ignore send errors if page/socket closed during teardown.
        }
      });
      ws.onMessage((message) => {
        try {
          server.send(message);
        } catch {
          // Ignore send errors if server/socket closed during teardown.
        }
      });
    });

    await openCartKiosk(page, ctx.cartUrl);

    // Wait for transferring verdict and staged triage banner to render from live payload.
    await expect(page.getByRole("heading", { name: /Hold robot power/i })).toBeVisible();
    const banner = page.getByTestId("staged-triage-banner");
    await expect(banner).toBeVisible();

    // StagedTriageModal MUST NOT auto-open while robot_card_status === "transferring".
    const triageModal = getStagedTriageModal(page);
    await expect(triageModal).toHaveCount(0);

    // Staged triage banner MUST NOT claim robot is safe to power off.
    await expect(banner).not.toContainText(/safe to power off/i);

    // Manually opening StagedTriageModal also MUST NOT claim robot is safe to power off.
    await page.getByTestId("open-staged-triage-btn").click();
    await expect(triageModal).toBeVisible();
    await expect(triageModal).not.toContainText(/safe to power off/i);

    expect(consoleErrors).toEqual([]);
  });

  test("/ds Driver Station view scrolling, text selection, status display, filtering, and .dslog upload feedback", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await page.goto(`${ctx.cartUrl}/ds`, { waitUntil: "domcontentloaded" });
    await expect(page.getByRole("heading", { name: "Driver Station Hub" })).toBeVisible();
    await expect(page.getByText("Loading cached matches...")).toBeHidden();

    // 1. Scrollable container (h-screen overflow-y-auto) with selectable text (select-text).
    const scrollRoot = page.locator(".stars").first();
    await expect(scrollRoot).toBeVisible();
    const scrollMetrics = await scrollRoot.evaluate((el) => {
      const style = window.getComputedStyle(el);
      const beforeTop = el.scrollTop;
      el.scrollTop = 600;
      return {
        userSelect: style.userSelect,
        scrollHeight: el.scrollHeight,
        clientHeight: el.clientHeight,
        beforeTop,
        afterTop: el.scrollTop,
      };
    });
    expect(scrollMetrics.userSelect).not.toBe("none");
    expect(scrollMetrics.scrollHeight).toBeGreaterThan(scrollMetrics.clientHeight);
    expect(scrollMetrics.afterTop).toBeGreaterThan(0);

    // Reset scroll back to top for header/filter/upload assertions.
    await scrollRoot.evaluate((el) => {
      el.scrollTop = 0;
    });

    // 2. Active Event & UNSET Active Match displayed in the /ds header card from /api/status,
    // plus loopback Back to kiosk link (scoped so it never matches the 110 seeded match cards below).
    const headerCard = page.locator(".rounded-hig-card", {
      has: page.getByRole("heading", { name: "Driver Station Hub" }),
    });
    await expect(headerCard).toBeVisible();
    await expect(headerCard.getByText(/Manor/).first()).toBeVisible();
    await expect(headerCard).not.toContainText(/Q42/);
    await expect(headerCard.getByRole("link", { name: /Back to kiosk/i })).toBeVisible();

    // 3. Match/event filter narrows visible cards and restores when cleared.
    const filterInput = page.getByRole("searchbox").or(page.getByRole("textbox")).first();
    await expect(filterInput).toBeVisible();
    const downloadLinks = page.getByRole("link", { name: /Download log/i });
    await expect(downloadLinks.first()).toBeVisible();
    const totalBeforeFilter = await downloadLinks.count();
    expect(totalBeforeFilter).toBeGreaterThanOrEqual(110);

    await filterInput.fill("Q99");
    await expect(page.getByText("Q99", { exact: true }).first()).toBeVisible();
    await expect
      .poll(async () => downloadLinks.count())
      .toBeLessThan(10);

    await filterInput.fill("");
    await expect
      .poll(async () => downloadLinks.count())
      .toBeGreaterThanOrEqual(110);

    // 4. Upload a .dslog while Active Match is UNSET -> reports staging/inbox target (not active match).
    const fileInput = page.locator('input[type="file"]');
    const [stagedUploadResp] = await Promise.all([
      page.waitForResponse(
        (resp) => resp.request().method() === "POST" && resp.url().includes("/api/ds/upload")
      ),
      fileInput.setInputFiles({
        name: "2026_04_01_14_00_00.dslog",
        mimeType: "application/octet-stream",
        buffer: Buffer.from("DSLOG_E2E_STAGING_CONTENT"),
      }),
    ]);
    expect(stagedUploadResp.status()).toBe(200);
    const stagedUploadJson = await stagedUploadResp.json();
    expect(stagedUploadJson.bundle_id).toBe("_STAGING_INBOX");
    await expect(headerCard.getByText(/Uploaded.*(stag|inbox|triage)/i).first()).toBeVisible();
    await expect(headerCard.getByText(/to active match/i)).toHaveCount(0);

    // 5. Park pending staged runs and set Active Match to Q42 on real Cart backend, then reload /ds.
    const parkResp = await page.request.post(`${ctx.cartUrl}/api/staging/park-remaining`);
    expect(parkResp.status()).toBe(200);
    const setMatchResp = await page.request.post(`${ctx.cartUrl}/api/session/match`, {
      data: { match_label: "Q42", event_code: "Manor" },
    });
    expect(setMatchResp.status()).toBe(200);

    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page.getByRole("heading", { name: "Driver Station Hub" })).toBeVisible();
    await expect(page.getByText("Loading cached matches...")).toBeHidden();
    // Active Event Manor and Active Match Q42 must be surfaced inside the /ds top header card.
    await expect(headerCard).toBeVisible();
    await expect(headerCard.getByText(/Manor/).first()).toBeVisible();
    await expect(headerCard.getByText(/Q42/).first()).toBeVisible();

    const [activeUploadResp] = await Promise.all([
      page.waitForResponse(
        (resp) => resp.request().method() === "POST" && resp.url().includes("/api/ds/upload")
      ),
      fileInput.setInputFiles({
        name: "2026_04_01_14_15_00.dslog",
        mimeType: "application/octet-stream",
        buffer: Buffer.from("DSLOG_E2E_ACTIVE_MATCH_CONTENT"),
      }),
    ]);
    expect(activeUploadResp.status()).toBe(200);
    const activeUploadJson = await activeUploadResp.json();
    expect(activeUploadJson.bundle_id).toBe("2026_Manor_Q42");
    await expect(headerCard.getByText(/Uploaded.*(Q42|active match)/i).first()).toBeVisible();

    // Assert zero console errors across all happy-path interactions before testing 4xx rejection UX.
    expect(consoleErrors).toEqual([]);

    // 6. Invalid non-.dslog upload must fail on backend and surface error feedback (never claim success).
    const [badUploadResp] = await Promise.all([
      page.waitForResponse(
        (resp) => resp.request().method() === "POST" && resp.url().includes("/api/ds/upload")
      ),
      fileInput.setInputFiles({
        name: "not_a_dslog.txt",
        mimeType: "text/plain",
        buffer: Buffer.from("invalid driver station payload"),
      }),
    ]);
    expect(badUploadResp.status()).toBeGreaterThanOrEqual(400);
    await expect(page.getByText(/fail|error|invalid|unsupported|rejected/i).first()).toBeVisible();
    expect(pageErrors).toEqual([]);
  });
});
