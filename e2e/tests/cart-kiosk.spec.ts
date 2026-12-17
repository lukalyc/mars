import { expect, test } from "@playwright/test";
import { startE2EServers, type E2EServerContext } from "../helpers/servers";

let ctx: E2EServerContext;

test.beforeAll(async () => {
  ctx = await startE2EServers();
});

test.afterAll(async () => {
  await ctx?.stop();
});

test.describe("Cart Hub Kiosk E2E", () => {
  test("cold-start UNSET state, event picker copy, staged triage assign + park, 110+ Archive split-pane, and System Unsorted Vault", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });

    await page.goto(ctx.cartUrl, { waitUntil: "networkidle" });

    // 1. Cold-start UNSET state (no "Start New Session" button)
    await expect(page.getByTestId("switch-match-btn")).toContainText("SET MATCH");
    await expect(page.getByRole("button", { name: /Start New Session/i })).toHaveCount(0);

    // 2. StagedTriageModal opens automatically when staged runs exist on load; assign one & park remaining
    const runCards = page.locator('[data-testid^="staged-run-card-"]');
    if (!(await runCards.first().isVisible())) {
      await page.getByTestId("open-staged-triage-btn").click();
    }
    await expect(runCards.first()).toBeVisible();
    expect(await runCards.count()).toBeGreaterThanOrEqual(2);

    // Assign first run (e.g. Switch to Q40 & Save)
    await runCards.first().locator("button.hig-btn-primary").first().click();

    // Park remaining run(s) in Unsorted & Close
    await page.getByRole("button", { name: /Park Remaining in Unsorted/i }).click();
    await expect(runCards).toHaveCount(0);

    // 3. Event Picker modal copy reflects Pit inheritance
    await page.getByTestId("top-event-btn").click();
    await expect(page.getByText("Inherited from Pit PC when connected.")).toBeVisible();
    await page.getByLabel("Close event picker").click();

    // 4. Archive tab with 110+ matches uses split-pane scrolling without overflowing document
    await page.getByTestId("nav-tab-archive").click();
    const archiveRows = page.locator('[data-testid^="match-row-"]');
    await expect(archiveRows.first()).toBeVisible();
    expect(await archiveRows.count()).toBeGreaterThanOrEqual(110);

    const noDocOverflow = await page.evaluate(
      () => document.documentElement.scrollHeight <= window.innerHeight + 2
    );
    expect(noDocOverflow).toBe(true);

    // Scroll to bottom match row and click it
    await archiveRows.last().scrollIntoViewIfNeeded();
    await archiveRows.last().click();
    await expect(page.getByTestId("open-match-files-btn")).toBeVisible();

    // 5. System tab -> Unsorted Vault displays seeded + parked _UNSORTED files
    await page.getByTestId("system-cog-default").click();
    const systemUnsortedBtn = page.getByTestId("system-open-unsorted");
    await expect(systemUnsortedBtn).toBeVisible();
    await systemUnsortedBtn.click();

    await expect(page.getByRole("heading", { name: "Unsorted vault" })).toBeVisible();
    await expect(page.getByText(/FRC_UNSORTED_CART_01\.wpilog/)).toBeVisible();
    await page.getByLabel("Close unsorted vault").click();

    expect(consoleErrors).toEqual([]);
  });
});
