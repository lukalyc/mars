import { expect, test } from "@playwright/test";
import { startE2EServers, type E2EServerContext } from "../helpers/servers";

let ctx: E2EServerContext;

test.beforeAll(async () => {
  ctx = await startE2EServers();
});

test.afterAll(async () => {
  await ctx?.stop();
});

test.describe("Pit Agent Dashboard E2E", () => {
  test("split-pane matches scrolling, AdvantageScope grey-out & live re-enable, settings persistence, event picker, and unsorted vault", async ({
    page,
  }) => {
    const consoleErrors: string[] = [];
    page.on("console", (msg) => {
      if (msg.type() === "error") consoleErrors.push(msg.text());
    });

    await page.goto(ctx.pitUrl, { waitUntil: "networkidle" });

    // 1. Matches view loads 135 seeded matches in a viewport-locked split pane
    const firstMatchBtn = page.locator('[data-testid^="pit-match-"]').first();
    await expect(firstMatchBtn).toBeVisible();
    expect(await page.locator('[data-testid^="pit-match-"]').count()).toBeGreaterThanOrEqual(135);

    const noDocOverflow = await page.evaluate(
      () => document.documentElement.scrollHeight <= window.innerHeight + 2
    );
    expect(noDocOverflow).toBe(true);

    // Select a match near the bottom of the scrollable list and verify right pane stays in viewport
    const lastMatchBtn = page.locator('[data-testid^="pit-match-"]').last();
    await lastMatchBtn.scrollIntoViewIfNeeded();
    await lastMatchBtn.click();

    const ascopeBtn = page.getByTestId("pit-open-advantagescope");
    await expect(ascopeBtn).toBeVisible();
    const box = await ascopeBtn.boundingBox();
    expect(box).not.toBeNull();
    expect((box?.y ?? 0) + (box?.height ?? 0)).toBeLessThanOrEqual(802);

    // 2. AdvantageScope button is greyed out/disabled when unset, then re-enables via Pit Settings
    await expect(ascopeBtn).toBeDisabled();
    await expect(page.getByText(/AdvantageScope not found/i)).toBeVisible();

    await page.getByTestId("pit-open-settings").click();
    await expect(page.getByRole("dialog", { name: "Pit Settings" })).toBeVisible();

    const pathInput = page.getByPlaceholder("Path to AdvantageScope.exe (leave blank to auto-detect)");
    await pathInput.fill(ctx.dummyAscopePath);
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect(page.getByText("Detected")).toBeVisible();

    // 3. Toggle parallax & sky-events and verify persistence across reload
    const parallaxSwitch = page.getByTestId("pit-toggle-parallax");
    const skyEventsSwitch = page.getByTestId("pit-toggle-sky-events");
    const prevParallax = await parallaxSwitch.getAttribute("aria-checked");
    const prevSky = await skyEventsSwitch.getAttribute("aria-checked");

    await parallaxSwitch.click();
    await skyEventsSwitch.click();

    const expectedParallax = prevParallax === "true" ? "false" : "true";
    const expectedSky = prevSky === "true" ? "false" : "true";
    await expect(parallaxSwitch).toHaveAttribute("aria-checked", expectedParallax);
    await expect(skyEventsSwitch).toHaveAttribute("aria-checked", expectedSky);

    await page.getByLabel("Close settings").click();
    await expect(ascopeBtn).toBeEnabled();

    await page.reload({ waitUntil: "networkidle" });
    await page.getByTestId("pit-open-settings").click();
    await expect(page.getByTestId("pit-toggle-parallax")).toHaveAttribute(
      "aria-checked",
      expectedParallax
    );
    await expect(page.getByTestId("pit-toggle-sky-events")).toHaveAttribute(
      "aria-checked",
      expectedSky
    );
    await page.getByLabel("Close settings").click();

    // 4. Event Picker modal copy and event switching
    await page.getByTestId("pit-top-event-btn").click();
    await expect(
      page.getByText("Synced automatically down to the Cart Hub & Shuttle SSD.")
    ).toBeVisible();
    await page.getByPlaceholder("e.g. Manor").fill("TXCLE");
    await page.getByRole("button", { name: "Set Event" }).click();
    await expect(page.getByTestId("pit-top-event-btn")).toContainText("TXCLE");

    // 5. Pipeline tab renders cleanly & Unsorted Vault opens with seeded file
    await page.getByTestId("pit-nav-pipeline").click();
    const unsortedBtn = page.getByTestId("pit-open-unsorted");
    await expect(unsortedBtn).toBeVisible();
    await unsortedBtn.click();
    await expect(page.getByRole("heading", { name: "Unsorted vault" })).toBeVisible();
    await expect(page.getByText(/FRC_UNSORTED_PIT_01\.wpilog/)).toBeVisible();
    await page.getByLabel("Close unsorted vault").click();

    expect(consoleErrors).toEqual([]);
  });
});
