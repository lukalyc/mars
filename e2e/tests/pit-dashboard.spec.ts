import { expect, test, type Page } from "@playwright/test";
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

async function openPitDashboard(page: Page, pitUrl: string): Promise<void> {
  await page.goto(pitUrl, { waitUntil: "domcontentloaded" });
  await expect(page.getByTestId("pit-nav-matches")).toBeVisible();
  await expect(page.getByRole("listbox", { name: "Pit synced matches" })).toBeVisible();
}

test.describe("Pit Agent Dashboard E2E", () => {
  let ctx: E2EServerContext;

  test.beforeEach(async () => {
    ctx = await startE2EServers();
  });

  test.afterEach(async () => {
    await ctx?.stop();
  });

  test("core split-pane 135+ matches viewport fit, AdvantageScope config, settings reload persistence, and Active Event switch", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);
    await openPitDashboard(page, ctx.pitUrl);

    // 1. Matches view loads 135+ seeded matches inside a viewport-locked split pane.
    const matchRows = page.locator('[data-testid^="pit-match-"]');
    await expect(matchRows.first()).toBeVisible();
    expect(await matchRows.count()).toBeGreaterThanOrEqual(135);

    const noDocOverflow = await page.evaluate(
      () => document.documentElement.scrollHeight <= window.innerHeight + 2
    );
    expect(noDocOverflow).toBe(true);

    // Scroll to last match and verify right inspector action stays inside viewport.
    await matchRows.last().scrollIntoViewIfNeeded();
    await matchRows.last().click();

    const ascopeBtn = page.getByTestId("pit-open-advantagescope");
    await expect(ascopeBtn).toBeVisible();
    const box = await ascopeBtn.boundingBox();
    expect(box).not.toBeNull();
    expect((box?.y ?? 0) + (box?.height ?? 0)).toBeLessThanOrEqual(802);

    // 2. AdvantageScope disabled when unset, then re-enabled via Pit Settings.
    await expect(ascopeBtn).toBeDisabled();
    await expect(page.getByText(/AdvantageScope not found/i)).toBeVisible();

    await page.getByTestId("pit-open-settings").click();
    const settingsDialog = page.getByRole("dialog", { name: "Pit Settings" });
    await expect(settingsDialog).toBeVisible();

    await settingsDialog
      .getByPlaceholder("Path to AdvantageScope.exe (leave blank to auto-detect)")
      .fill(ctx.dummyAscopePath);
    await settingsDialog.getByRole("button", { name: "Save", exact: true }).click();
    await expect(settingsDialog.getByText("Detected")).toBeVisible();

    // 3. Toggle parallax & sky events and verify persistence across reload (without networkidle).
    const parallaxSwitch = settingsDialog.getByTestId("pit-toggle-parallax");
    const skyEventsSwitch = settingsDialog.getByTestId("pit-toggle-sky-events");
    const prevParallax = await parallaxSwitch.getAttribute("aria-checked");
    const prevSky = await skyEventsSwitch.getAttribute("aria-checked");

    await parallaxSwitch.click();
    await skyEventsSwitch.click();

    const expectedParallax = prevParallax === "true" ? "false" : "true";
    const expectedSky = prevSky === "true" ? "false" : "true";
    await expect(parallaxSwitch).toHaveAttribute("aria-checked", expectedParallax);
    await expect(skyEventsSwitch).toHaveAttribute("aria-checked", expectedSky);

    await settingsDialog.getByLabel("Close settings").click();
    await expect(settingsDialog).toBeHidden();
    await expect(ascopeBtn).toBeEnabled();

    await page.reload({ waitUntil: "domcontentloaded" });
    await expect(page.getByTestId("pit-nav-matches")).toBeVisible();
    await expect(page.getByRole("listbox", { name: "Pit synced matches" })).toBeVisible();

    await page.getByTestId("pit-open-settings").click();
    await expect(settingsDialog).toBeVisible();
    await expect(settingsDialog.getByTestId("pit-toggle-parallax")).toHaveAttribute(
      "aria-checked",
      expectedParallax
    );
    await expect(settingsDialog.getByTestId("pit-toggle-sky-events")).toHaveAttribute(
      "aria-checked",
      expectedSky
    );
    await settingsDialog.getByLabel("Close settings").click();

    // 4. Switch Active Event Manor -> TXCLE.
    await page.getByTestId("pit-top-event-btn").click();
    const eventModal = page.locator(".hig-modal-sheet", {
      has: page.getByText("Synced automatically down to the Cart Hub & Shuttle SSD."),
    });
    await expect(eventModal).toBeVisible();
    await eventModal.getByPlaceholder("e.g. Manor").fill("TXCLE");
    await eventModal.getByRole("button", { name: "Set Event" }).click();
    await expect(eventModal).toBeHidden();
    await expect(page.getByTestId("pit-top-event-btn")).toContainText("TXCLE");

    expect(consoleErrors).toEqual([]);
  });

  test("MatchesView UX: search, sort toggle, listbox keyboard nav, bulk Approve all Needs Review, and neutral Local-only Test Run styling", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);
    await openPitDashboard(page, ctx.pitUrl);

    // Filter to 2026_Manor so match labels (Q1..Q72 + Test Run) are unique.
    await page.getByTestId("pit-event-filter").selectOption("2026_Manor");
    const listbox = page.getByRole("listbox", { name: "Pit synced matches" });
    const options = listbox.getByRole("option");
    await expect(options.first()).toBeVisible();

    // 1. Search input narrows visible matches and restores full list when cleared.
    const searchInput = page
      .locator("main")
      .getByRole("searchbox")
      .or(page.locator("main").getByRole("textbox"))
      .first();
    await expect(searchInput).toBeVisible();
    const countBeforeSearch = await options.count();
    expect(countBeforeSearch).toBeGreaterThanOrEqual(70);

    await searchInput.fill("Q71");
    await expect(options).toHaveCount(1);
    await expect(options.first()).toContainText("Q71");

    await searchInput.fill("");
    await expect.poll(async () => options.count()).toBeGreaterThanOrEqual(70);

    // 2. Sort toggle reverses list order.
    const firstBeforeSort = (await options.first().innerText()).trim();
    const sortControl = page
      .locator("main")
      .getByRole("button", { name: /sort|newest|oldest|match|asc|desc|order/i })
      .or(page.locator("main").getByRole("combobox", { name: /sort/i }))
      .first();
    await expect(sortControl).toBeVisible();

    const sortTag = await sortControl.evaluate((el) => el.tagName.toLowerCase());
    if (sortTag === "select") {
      const altValue = await sortControl.evaluate((el) => {
        const select = el as HTMLSelectElement;
        const alt = Array.from(select.options).find((o) => o.value !== select.value);
        return alt?.value ?? select.value;
      });
      await sortControl.selectOption(altValue);
    } else {
      await sortControl.click();
    }
    await expect
      .poll(async () => (await options.first().innerText()).trim())
      .not.toBe(firstBeforeSort);

    // 3. Keyboard navigation (ArrowDown / ArrowUp / Enter) updates aria-selected and Inspector heading.
    await options.first().click();
    const selectedOption = listbox.locator('[role="option"][aria-selected="true"]');
    const inspector = page.locator('section[aria-label="Selected match pit inspector"]');
    const inspectorHeading = inspector.locator("h2").first();

    const firstHeading = (await inspectorHeading.innerText()).trim();
    await listbox.evaluate((el) => {
      if (el.hasAttribute("tabindex")) {
        (el as HTMLElement).focus();
      }
    });
    await page.keyboard.press("ArrowDown");

    await expect
      .poll(async () => (await inspectorHeading.innerText()).trim())
      .not.toBe(firstHeading);
    const secondSelectedText = (await selectedOption.innerText()).trim();
    expect(secondSelectedText.length).toBeGreaterThan(0);

    await page.keyboard.press("ArrowUp");
    await expect
      .poll(async () => (await inspectorHeading.innerText()).trim())
      .toBe(firstHeading);

    await page.keyboard.press("Enter");
    await expect(inspectorHeading).toHaveText(firstHeading);

    // 4. Bulk "Approve all Needs Review" approves both seeded Needs Review bundles (Q71 & Q72).
    const needsReviewPill = page.getByRole("button", { name: /Needs Review \(2\)/i });
    await expect(needsReviewPill).toBeVisible();
    await needsReviewPill.click();

    const approveAllBtn = page.getByRole("button", { name: /Approve all.*Needs Review/i });
    await expect(approveAllBtn).toBeVisible();
    await approveAllBtn.click();

    await expect(page.getByRole("button", { name: /Needs Review \(0\)/i })).toBeVisible();

    // 5. "Local only" Test Run displays neutral non-warning styling (no AlertTriangle or warning classes).
    await page.getByRole("button", { name: /Test Runs/i }).click();
    const testRunOption = listbox.getByRole("option", { name: /Test 04-01 14:30/i }).first();
    await expect(testRunOption).toBeVisible();
    await testRunOption.click();

    await expect(inspectorHeading).toContainText("Test 04-01 14:30");
    await expect(testRunOption).toContainText(/Local only/i);
    await expect(inspector).toContainText(/Local only/i);

    const rowNeutralCheck = await testRunOption.evaluate((el) => {
      const hasWarnIcon = el.querySelector("svg.lucide-triangle-alert") !== null;
      const hasWarnClass =
        el.innerHTML.includes("text-hig-warn-text") ||
        el.innerHTML.includes("border-hig-warn-border") ||
        el.innerHTML.includes("bg-hig-warn-surface");
      return { hasWarnIcon, hasWarnClass };
    });
    expect(rowNeutralCheck).toEqual({ hasWarnIcon: false, hasWarnClass: false });

    const driveCapsule = inspector.locator("div", { hasText: /Google Drive/i }).filter({
      hasText: /Local only/i,
    }).last();
    const capsuleNeutralCheck = await driveCapsule.evaluate((el) => {
      const hasWarnIcon = el.querySelector("svg.lucide-triangle-alert") !== null;
      const cls = `${el.className} ${el.innerHTML}`;
      const hasWarnClass =
        cls.includes("text-hig-warn-text") ||
        cls.includes("border-hig-warn-border") ||
        cls.includes("bg-hig-warn-surface");
      return { hasWarnIcon, hasWarnClass };
    });
    expect(capsuleNeutralCheck).toEqual({ hasWarnIcon: false, hasWarnClass: false });

    expect(consoleErrors).toEqual([]);
  });

  test("PitMatchPickerModal physical keyboard input (digits, Backspace, Escape, Enter) and overflow scrollability", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);
    await openPitDashboard(page, ctx.pitUrl);

    await page.getByTestId("pit-event-filter").selectOption("2026_Manor");
    const listbox = page.getByRole("listbox", { name: "Pit synced matches" });
    const q10Option = listbox.getByTestId("pit-match-q10");
    await q10Option.scrollIntoViewIfNeeded();
    await q10Option.click();

    const inspector = page.locator('section[aria-label="Selected match pit inspector"]');
    await expect(inspector.locator("h2").first()).toContainText("Q10");

    // Open PitMatchPickerModal via "Change match".
    await inspector.getByRole("button", { name: "Change match", exact: true }).click();
    const pickerModal = page.locator(".hig-modal-sheet", {
      has: page.getByRole("heading", { name: /Reassign bundle/i }),
    });
    await expect(pickerModal).toBeVisible();

    // Verify modal sheet has overflow-y-auto.
    const overflowY = await pickerModal.evaluate(
      (el) => window.getComputedStyle(el).overflowY
    );
    expect(["auto", "scroll"]).toContain(overflowY);

    // Clear initial digits and ensure Event <input> is NOT focused before physical keyboard typing.
    await pickerModal.getByRole("button", { name: "CLR", exact: true }).click();
    await pickerModal.getByRole("heading", { name: /Reassign bundle/i }).click();
    const activeTag = await page.evaluate(() => document.activeElement?.tagName ?? "");
    expect(activeTag).not.toBe("INPUT");

    // Press physical keyboard 7, 3, Backspace -> submit button updates to "Save Q7".
    await page.keyboard.press("7");
    await page.keyboard.press("3");
    await page.keyboard.press("Backspace");
    await expect(
      pickerModal.getByRole("button", { name: "Save Q7", exact: true })
    ).toBeVisible();

    // Escape closes modal without mutating Q10.
    await page.keyboard.press("Escape");
    await expect(pickerModal).toBeHidden();
    await expect(inspector.locator("h2").first()).toContainText("Q10");
    await expect(listbox.getByTestId("pit-match-q10")).toBeVisible();

    // Re-open, clear digits, type 5, 8 + Enter -> submits real reassignment to Pit backend.
    await inspector.getByRole("button", { name: "Change match", exact: true }).click();
    await expect(pickerModal).toBeVisible();
    await pickerModal.getByRole("button", { name: "CLR", exact: true }).click();
    await pickerModal.getByRole("heading", { name: /Reassign bundle/i }).click();

    await page.keyboard.press("5");
    await page.keyboard.press("8");
    await expect(
      pickerModal.getByRole("button", { name: "Save Q58", exact: true })
    ).toBeVisible();

    const [reassignResp] = await Promise.all([
      page.waitForResponse(
        (resp) =>
          resp.request().method() === "POST" &&
          resp.url().includes("/api/matches/") &&
          resp.url().includes("/reassign")
      ),
      page.keyboard.press("Enter"),
    ]);
    expect(reassignResp.status()).toBe(200);
    await expect(pickerModal).toBeHidden();
    await expect(listbox.getByTestId("pit-match-q10")).toHaveCount(0);

    expect(consoleErrors).toEqual([]);
  });

  test("Pit _UNSORTED recovery and 2-step delete confirmation (cancel + confirm)", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);
    const deleteRequests: string[] = [];
    page.on("request", (req) => {
      if (req.method() === "DELETE" && req.url().includes("/api/matches/")) {
        deleteRequests.push(req.url());
      }
    });

    await openPitDashboard(page, ctx.pitUrl);
    await page.getByTestId("pit-nav-pipeline").click();

    const unsortedBtn = page.getByTestId("pit-open-unsorted");
    await expect(unsortedBtn).toBeVisible();
    await unsortedBtn.click();

    const vault = page.locator(".hig-modal-sheet", {
      has: page.getByRole("heading", { name: /^Unsorted vault$/i }),
    });
    await expect(vault).toBeVisible();
    await expect(vault.getByText(/FRC_UNSORTED_PIT_01\.wpilog/)).toBeVisible();
    await expect(vault.getByText(/FRC_UNSORTED_PIT_02\.wpilog/)).toBeVisible();

    // 1. Recover UNSORTED_PIT_01 by assigning to E3 via PitMatchPickerModal.
    const card1 = vault.locator("div.rounded-hig-tile", { hasText: "UNSORTED_PIT_01" }).first();
    await card1.getByRole("button", { name: /^Assign/i }).click();

    const moveModal = page.locator(".hig-modal-sheet", {
      has: page.getByRole("heading", { name: /Move/i }),
    });
    await expect(moveModal).toBeVisible();
    await moveModal.getByRole("button", { name: "E Elims", exact: true }).click();
    await moveModal.getByRole("button", { name: "CLR", exact: true }).click();
    await moveModal.getByRole("button", { name: "3", exact: true }).click();
    await moveModal.getByRole("button", { name: "Save E3", exact: true }).click();
    await expect(moveModal).toBeHidden();

    // Re-open Unsorted vault and verify UNSORTED_PIT_01 is removed while UNSORTED_PIT_02 remains.
    await unsortedBtn.click();
    await expect(vault).toBeVisible();
    await expect(vault.getByText(/FRC_UNSORTED_PIT_01\.wpilog/)).toHaveCount(0);

    // 2. Verify 2-step delete confirmation on UNSORTED_PIT_02.
    const card2 = vault.locator("div.rounded-hig-tile", { hasText: "UNSORTED_PIT_02" }).first();
    await expect(card2).toBeVisible();

    const deleteTrigger = card2
      .getByRole("button", { name: /Delete.*UNSORTED_PIT_02|^Delete$/i })
      .first();
    await expect(deleteTrigger).toBeVisible();
    const delBox = await deleteTrigger.boundingBox();
    expect(delBox).not.toBeNull();
    expect(delBox?.height ?? 0).toBeGreaterThanOrEqual(44);

    // Step 1: initial click reveals Cancel and fires ZERO DELETE requests.
    await deleteTrigger.click();
    const cancelBtn = card2.getByRole("button", { name: /Cancel/i });
    await expect(cancelBtn).toBeVisible();
    await expect(card2).toBeVisible();
    expect(deleteRequests).toEqual([]);

    // Step 2a: Cancel keeps bundle in vault with ZERO DELETE requests.
    await cancelBtn.click();
    await expect(cancelBtn).toBeHidden();
    await expect(card2).toBeVisible();
    expect(deleteRequests).toEqual([]);

    // Step 2b: Re-click delete + Confirm executes real DELETE /api/matches/* and removes card.
    await deleteTrigger.click();
    await expect(cancelBtn).toBeVisible();
    const confirmBtn = card2
      .getByRole("button", { name: /Confirm|Delete/i })
      .filter({ hasNotText: /Cancel/i })
      .first();
    await expect(confirmBtn).toBeVisible();

    const [delResp] = await Promise.all([
      page.waitForResponse(
        (resp) => resp.request().method() === "DELETE" && resp.url().includes("/api/matches/")
      ),
      confirmBtn.click(),
    ]);
    expect(delResp.status()).toBe(200);
    await expect(vault.getByText(/FRC_UNSORTED_PIT_02\.wpilog/)).toHaveCount(0);

    await vault.getByLabel("Close unsorted vault").click();
    await expect(vault).toBeHidden();

    // Verify recovered E3 match appears on Matches tab.
    await page.getByTestId("pit-nav-matches").click();
    await expect(page.getByTestId("pit-match-e3")).toBeVisible();

    expect(consoleErrors).toEqual([]);
  });

  test("Pit OTA Cart config overrides (missing-key defaults + integer coercion) and transient OTA busy states", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);
    await openPitDashboard(page, ctx.pitUrl);
    await page.getByTestId("pit-nav-pipeline").click();

    const otaSection = page.locator('section[aria-label="Software and OTA updates"]');
    await expect(otaSection).toBeVisible();

    // Pre-configure Cart settings panel auto-expands because 2 required_if_missing keys are absent.
    await expect(
      otaSection.getByRole("button", { name: /Pre-configure Cart settings for update/i })
    ).toBeVisible();

    const fieldRow = (label: string) =>
      otaSection.locator("div.rounded-hig-sm", { hasText: label }).first();

    const boolRow = fieldRow("Auto-pull Non-FMS Logs");
    const intRow = fieldRow("Media Recency Window (min)");
    await expect(boolRow).toBeVisible();
    await expect(boolRow).toContainText("(new)");
    await expect(intRow).toBeVisible();
    await expect(intRow).toContainText("(new)");

    // Change ONLY the integer input to "60" without touching the boolean toggle.
    const intInput = intRow.locator("input");
    await expect(intInput).toBeVisible();
    await intInput.fill("60");

    const saveOverridesBtn = otaSection.getByRole("button", {
      name: /Save Cart settings for update/i,
    });
    const [overrideReq, overrideResp] = await Promise.all([
      page.waitForRequest(
        (req) =>
          req.method() === "POST" && req.url().includes("/api/updates/cart-config-overrides")
      ),
      page.waitForResponse(
        (resp) =>
          resp.request().method() === "POST" &&
          resp.url().includes("/api/updates/cart-config-overrides")
      ),
      saveOverridesBtn.click(),
    ]);

    const postedBody = overrideReq.postDataJSON() as { overrides: Record<string, unknown> };
    // Untouched missing boolean default MUST be submitted alongside integer-coerced value.
    expect(postedBody.overrides.auto_pull_non_fms_logs).toBe(true);
    expect(postedBody.overrides.media_recency_minutes).toBe(60);
    expect(typeof postedBody.overrides.media_recency_minutes).toBe("number");

    expect(overrideResp.status()).toBe(200);
    const updatedSnapshot = (await overrideResp.json()) as {
      cart_config_missing_keys: string[];
    };
    expect(updatedSnapshot.cart_config_missing_keys).toEqual([]);

    // Transient busy state 1: updates.state = "transferring" renders PitUpdateSteps stepper.
    let updatesMode: "pit_transferring" | "cart_transferring" = "pit_transferring";
    await page.route("**/api/updates", async (route) => {
      if (route.request().method() !== "GET") {
        await route.continue();
        return;
      }
      const response = await route.fetch();
      const payload = await response.json();
      if (updatesMode === "pit_transferring") {
        payload.state = "transferring";
        payload.cart_update_state = "available";
        payload.progress_pct = 42;
        payload.detail = "Pushing verified package to Cart Hub";
      } else {
        payload.state = "available";
        payload.cart_update_state = "transferring";
        payload.progress_pct = 55;
        payload.detail = "Transferring update package to Cart Hub";
      }
      await route.fulfill({ response, json: payload });
    });

    await page.goto(`${ctx.pitUrl}/?tab=pipeline`, { waitUntil: "domcontentloaded" });
    await expect(otaSection).toBeVisible();
    await expect(otaSection.getByText(/Download package/i)).toBeVisible();
    await expect(otaSection.getByText(/42%/)).toBeVisible();

    // Transient busy state 2: cart_update_state = "transferring" disables actions in Software updates dialog.
    updatesMode = "cart_transferring";
    await page.goto(`${ctx.pitUrl}/?tab=pipeline`, { waitUntil: "domcontentloaded" });
    const headerUpdateBtn = page.locator("header").locator('[data-testid^="pit-update-"]').first();
    await expect(headerUpdateBtn).toBeVisible();
    await headerUpdateBtn.click();

    const updatesDialog = page.getByRole("dialog", { name: "Software updates" });
    await expect(updatesDialog).toBeVisible();
    for (const btnName of ["Check", "Update Pit", "Update Cart", "Update Cart & Pit"]) {
      const btn = updatesDialog.getByRole("button", { name: btnName, exact: true });
      await expect(btn).toBeVisible();
      await expect(btn).toBeDisabled();
    }

    expect(consoleErrors).toEqual([]);
  });

  test("Pit Shuttle overlay states: disconnected, syncing (hold warning), and safe_to_remove", async ({
    page,
  }) => {
    const consoleErrors = trackConsoleErrors(page);

    // 1. Disconnected (real backend state): clicking header shuttle button MUST NOT say "Safe to remove".
    await openPitDashboard(page, ctx.pitUrl);
    const headerShuttleBtn = page
      .locator("header")
      .locator('[data-testid^="pit-shuttle-"]')
      .first();
    await expect(headerShuttleBtn).toBeVisible();
    await headerShuttleBtn.click();

    const overlay = page.locator(".hig-popover-top-right").first();
    await expect(overlay).toBeVisible();
    await expect(overlay).not.toContainText(/Safe to remove/i);
    await page.keyboard.press("Escape");
    await expect(overlay).toBeHidden();

    // Configure transient shuttle override over real /api/status + /ws/status responses.
    let shuttleOverride: {
      shuttle_connected: boolean;
      shuttle_syncing: boolean;
      shuttle_safe_to_remove: boolean;
    } = {
      shuttle_connected: true,
      shuttle_syncing: true,
      shuttle_safe_to_remove: false,
    };

    await page.route("**/api/status", async (route) => {
      const response = await route.fetch();
      const payload = await response.json();
      Object.assign(payload, shuttleOverride);
      await route.fulfill({ response, json: payload });
    });

    await page.routeWebSocket("**/ws/status", (ws) => {
      const server = ws.connectToServer();
      server.onMessage((message) => {
        if (typeof message === "string") {
          try {
            const parsed = JSON.parse(message);
            if (parsed && typeof parsed === "object" && "shuttle_connected" in parsed) {
              Object.assign(parsed, shuttleOverride);
              ws.send(JSON.stringify(parsed));
              return;
            }
          } catch {
            // Pass non-JSON frames straight through.
          }
        }
        ws.send(message);
      });
      ws.onMessage((message) => {
        server.send(message);
      });
    });

    // 2. Syncing state: header shows pit-shuttle-syncing, overlay warns to hold/copying and NOT safe to remove.
    await page.reload({ waitUntil: "domcontentloaded" });
    const syncingBtn = page.locator("header").getByTestId("pit-shuttle-syncing");
    await expect(syncingBtn).toBeVisible();
    await syncingBtn.click();

    await expect(overlay).toBeVisible();
    await expect(overlay).toContainText(/copy|sync|hold|do not remove/i);
    await expect(overlay).not.toContainText(/Safe to remove/i);
    await page.keyboard.press("Escape");

    // 3. Safe to remove state: header shows pit-shuttle-safe_to_remove, overlay confirms "Safe to remove".
    shuttleOverride = {
      shuttle_connected: true,
      shuttle_syncing: false,
      shuttle_safe_to_remove: true,
    };
    await page.reload({ waitUntil: "domcontentloaded" });
    const safeBtn = page.locator("header").getByTestId("pit-shuttle-safe_to_remove");
    await expect(safeBtn).toBeVisible();
    await safeBtn.click();

    await expect(overlay).toBeVisible();
    await expect(overlay).toContainText(/Safe to remove/i);

    expect(consoleErrors).toEqual([]);
  });
});
