import { expect, test, type Locator, type Page } from "@playwright/test";
import { startE2EServers, type E2EServerContext } from "../helpers/servers";

test.use({ viewport: { width: 1280, height: 854 } });

async function expectMinHeight(locator: Locator, minPx: number): Promise<void> {
  const box = await locator.boundingBox();
  expect(box).not.toBeNull();
  expect(box!.height).toBeGreaterThanOrEqual(minPx);
}

async function openDebriefBrowser(page: Page, debriefUrl: string): Promise<void> {
  const healthPromise = page.waitForResponse(
    (resp) => resp.request().method() === "GET" && resp.url().includes("/api/health")
  );
  const eventsPromise = page.waitForResponse(
    (resp) => resp.request().method() === "GET" && resp.url().includes("/api/events")
  );
  await page.goto(debriefUrl, { waitUntil: "domcontentloaded" });
  const [healthResp, eventsResp] = await Promise.all([healthPromise, eventsPromise]);
  expect(healthResp.status()).toBe(200);
  expect(eventsResp.status()).toBe(200);
  await expect(page.getByTestId("folder-browser")).toBeVisible();
}

test.describe("Debrief Video Browser (ThinkPad X12 Touchscreen)", () => {
  let ctx: E2EServerContext;

  test.beforeAll(async () => {
    ctx = await startE2EServers();
  });

  test.afterAll(async () => {
    if (ctx) {
      await ctx.stop();
    }
  });

  test("opens to Events folder without auto-loading video, navigates folders, and excludes Test_/.wpilog/.avi", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await openDebriefBrowser(page, ctx.debriefUrl);

    // 1. Non-forcing behavior: never auto-open video or a specific match on initial load.
    await expect(page.getByTestId("debrief-video-element")).toHaveCount(0);
    await expect(page.getByTestId("video-player-view")).toHaveCount(0);

    const activeEventCard = page.getByTestId("event-folder-2026_Manor");
    const pastEventCard = page.getByTestId("event-folder-2026_TXHOU");
    await expect(activeEventCard).toBeVisible();
    await expect(activeEventCard).toContainText("Active");
    await expect(pastEventCard).toBeVisible();
    await expectMinHeight(activeEventCard, 48);

    // Verify past event matches are retained and browsable.
    await pastEventCard.click();
    await expect(page.getByTestId("match-folder-Q1")).toBeVisible();
    await expect(page.getByTestId("debrief-video-element")).toHaveCount(0);

    await page.getByTestId("crumb-root").click();
    await expect(activeEventCard).toBeVisible();

    // 2. Active event matches: newest first by default (E5 before Q42), toggle to Match Order (Q42 before E5).
    await activeEventCard.click();
    await expect(page.getByTestId("match-folder-E5")).toBeVisible();
    await expect(page.getByTestId("match-folder-Q42")).toBeVisible();
    await expect(page.locator('[data-testid^="match-folder-Test"]')).toHaveCount(0);
    await expectMinHeight(page.getByTestId("match-folder-Q42"), 48);

    const firstNewest = page.locator('[data-testid^="match-folder-"]').first();
    await expect(firstNewest).toHaveAttribute("data-testid", "match-folder-E5");

    await page.getByTestId("sort-toggle-btn").click();
    await expect(page.getByTestId("sort-toggle-btn")).toContainText("Match Order");
    await expect(page.locator('[data-testid^="match-folder-"]').first()).toHaveAttribute(
      "data-testid",
      "match-folder-Q42"
    );

    // 3. Match sources view groups Field / Limelight / Other and hides .wpilog and superseded .avi.
    await page.getByTestId("match-folder-Q42").click();
    await expect(page.getByRole("heading", { name: "Field Video" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Limelight Video" })).toBeVisible();
    await expect(page.getByRole("heading", { name: "Other Video" })).toBeVisible();

    const sourceCards = page.getByTestId("video-source-card");
    await expect(sourceCards).toHaveCount(4);
    await expectMinHeight(sourceCards.first(), 48);

    const labels = await sourceCards.evaluateAll((els) =>
      els.map((el) => el.getAttribute("data-source-label") ?? "")
    );
    expect(labels).toEqual([
      "Field Video",
      "Limelight Intake",
      "Limelight Shooter",
      "Other Video",
    ]);
    const allCardTexts = await sourceCards.allTextContents();
    expect(allCardTexts.join("\n")).not.toContain(".wpilog");
    expect(allCardTexts.join("\n")).not.toContain(".avi");

    // Passive AdvantageScope path hint shown calmly without opening external tools.
    await expect(page.getByText(/AdvantageScope/i)).toBeVisible();
    await expect(page.getByText(/2026_Manor\\Q42/)).toBeVisible();
    await expect(page.getByTestId("debrief-video-element")).toHaveCount(0);
    expect(pageErrors).toEqual([]);
  });

  test("renders client-side JPEG thumbnails on match and source cards without opening the player", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    await openDebriefBrowser(page, ctx.debriefUrl);
    await page.getByTestId("event-folder-2026_Manor").click();

    const matchThumb = page.getByTestId("match-video-thumbnail").first();
    await expect(matchThumb).toBeVisible({ timeout: 10_000 });
    await expect
      .poll(async () => (await matchThumb.getAttribute("src")) ?? "")
      .toMatch(/^data:image\/jpeg;base64,/);
    await expect(page.getByTestId("debrief-video-element")).toHaveCount(0);

    await page.getByTestId("match-folder-Q42").click();
    const sourceThumbs = page.getByTestId("source-video-thumbnail");
    // Q42 seeds 3 real decodable WebM clips (field, intake, pit_cam) + 1 stub 28-byte shooter MP4.
    await expect(sourceThumbs).toHaveCount(3, { timeout: 10_000 });
    const thumbSrcs = await sourceThumbs.evaluateAll((imgs) =>
      imgs.map((img) => img.getAttribute("src") ?? "")
    );
    for (const src of thumbSrcs) {
      expect(src).toMatch(/^data:image\/jpeg;base64,/);
    }
    const shooterCard = page.locator(
      '[data-testid="video-source-card"][data-source-label="Limelight Shooter"]'
    );
    await expect(shooterCard).toBeVisible();
    await expect(shooterCard.getByTestId("source-video-thumbnail")).toHaveCount(0);
    await expect(page.getByTestId("debrief-video-element")).toHaveCount(0);
    expect(pageErrors).toEqual([]);
  });

  test("plays real WebM video with Range headers, skip +/-5s, speed toggle, zoomable timeline scrub, and camera switching", async ({
    page,
  }) => {
    const pageErrors: string[] = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));

    const videoResponses: { url: string; status: number; acceptRanges: string | undefined }[] = [];
    page.on("response", (resp) => {
      if (resp.url().includes("/api/video/")) {
        videoResponses.push({
          url: resp.url(),
          status: resp.status(),
          acceptRanges: resp.headers()["accept-ranges"],
        });
      }
    });

    await openDebriefBrowser(page, ctx.debriefUrl);
    await page.getByTestId("event-folder-2026_Manor").click();
    await page.getByTestId("match-folder-Q42").click();
    await page.locator('[data-testid="video-source-card"][data-source-label="Field Video"]').click();

    await expect(page.getByTestId("video-player-view")).toBeVisible();
    const videoEl = page.getByTestId("debrief-video-element");
    await expect(videoEl).toBeVisible();

    await expect
      .poll(async () =>
        videoEl.evaluate((v: HTMLVideoElement) => ({
          readyState: v.readyState,
          duration: v.duration,
          hasError: Boolean(v.error),
        }))
      )
      .toMatchObject({
        hasError: false,
      });

    await expect
      .poll(async () =>
        videoEl.evaluate((v: HTMLVideoElement) =>
          v.readyState >= 1 && Number.isFinite(v.duration) ? v.duration : 0
        )
      )
      .toBeGreaterThanOrEqual(58);

    expect(videoResponses.some((r) => r.status === 200 || r.status === 206)).toBe(true);
    expect(videoResponses.some((r) => r.acceptRanges === "bytes")).toBe(true);

    // Touch target verification on transport controls and compact header/zoom pills.
    for (const id of [
      "player-back-btn",
      "play-pause-btn",
      "skip-back-5",
      "skip-fwd-5",
      "speed-toggle-btn",
      "mute-toggle-btn",
    ]) {
      await expectMinHeight(page.getByTestId(id), 48);
    }
    await expectMinHeight(page.getByTestId("timeline-zoom-toggle"), 44);
    await expectMinHeight(page.getByTestId("angle-pill").first(), 44);

    // Play / Pause toggle.
    await page.getByTestId("play-pause-btn").click();
    await expect.poll(() => videoEl.evaluate((v: HTMLVideoElement) => v.paused)).toBe(false);
    await page.getByTestId("play-pause-btn").click();
    await expect.poll(() => videoEl.evaluate((v: HTMLVideoElement) => v.paused)).toBe(true);

    // +5s / -5s transport controls and clamp at 0.
    await page.getByTestId("skip-fwd-5").click();
    await page.getByTestId("skip-fwd-5").click();
    await expect
      .poll(() => videoEl.evaluate((v: HTMLVideoElement) => v.currentTime))
      .toBeGreaterThanOrEqual(9.5);

    await page.getByTestId("skip-back-5").click();
    const afterBackOne = await videoEl.evaluate((v: HTMLVideoElement) => v.currentTime);
    expect(afterBackOne).toBeGreaterThanOrEqual(4.0);
    expect(afterBackOne).toBeLessThanOrEqual(7.0);

    await page.getByTestId("skip-back-5").click();
    await page.getByTestId("skip-back-5").click();
    await expect
      .poll(() => videoEl.evaluate((v: HTMLVideoElement) => v.currentTime))
      .toBeLessThan(0.5);

    // Speed toggle cycles 1x -> 0.5x -> 0.25x -> 2x -> 1x.
    const speedBtn = page.getByTestId("speed-toggle-btn");
    await expect(speedBtn).toContainText("1×");
    await speedBtn.click();
    await expect(speedBtn).toContainText("0.5×");
    expect(await videoEl.evaluate((v: HTMLVideoElement) => v.playbackRate)).toBeCloseTo(0.5, 2);
    await speedBtn.click();
    await expect(speedBtn).toContainText("0.25×");
    await speedBtn.click();
    await expect(speedBtn).toContainText("2×");
    await speedBtn.click();
    await expect(speedBtn).toContainText("1×");

    // Position around ~25s before zooming timeline so precision window centers cleanly inside video.
    for (let i = 0; i < 5; i += 1) {
      await page.getByTestId("skip-fwd-5").click();
    }
    await expect
      .poll(() => videoEl.evaluate((v: HTMLVideoElement) => v.currentTime))
      .toBeGreaterThanOrEqual(24.0);

    // iPhone Photos-style Expandable/Zoomable Timeline Scrubber: 1x -> 4x -> 10x -> scrub -> 1x.
    const track = page.getByTestId("timeline-track");
    const zoomBtn = page.getByTestId("timeline-zoom-toggle");
    await expect(track).toHaveAttribute("data-zoom-level", "1");

    await zoomBtn.click();
    await expect(track).toHaveAttribute("data-zoom-level", "4");
    await expect(page.getByTestId("timeline-zoom-ruler")).toBeVisible();
    await expect(page.getByTestId("timeline-window-range")).toBeVisible();
    const span4Text = (await page.getByTestId("timeline-window-range").textContent()) ?? "";
    expect(span4Text).toMatch(/0:\d{2}\.\d\s*[–-]\s*0:\d{2}\.\d/);

    await zoomBtn.click();
    await expect(track).toHaveAttribute("data-zoom-level", "10");

    // Parse zoomed 10x window endpoints and drag horizontally inside timeline-track.
    const range10Text = (await page.getByTestId("timeline-window-range").textContent()) ?? "";
    const timeMatches = range10Text.match(/\d+:\d{2}\.\d/g) ?? [];
    expect(timeMatches.length).toBe(2);
    const parseSec = (s: string) => {
      const [m, sec] = s.split(":");
      return Number(m) * 60 + Number(sec);
    };
    const winStart = parseSec(timeMatches[0]);
    const winEnd = parseSec(timeMatches[1]);
    expect(winEnd - winStart).toBeLessThanOrEqual(10);

    const trackBox = await track.boundingBox();
    expect(trackBox).not.toBeNull();
    const midY = trackBox!.y + trackBox!.height / 2;
    await page.mouse.move(trackBox!.x + trackBox!.width * 0.25, midY);
    await page.mouse.down();
    await page.mouse.move(trackBox!.x + trackBox!.width * 0.85, midY, { steps: 6 });
    await page.mouse.up();

    await expect
      .poll(() => videoEl.evaluate((v: HTMLVideoElement) => v.currentTime))
      .toBeGreaterThanOrEqual(winStart + (winEnd - winStart) * 0.55);

    // Cycle back to 1x, then verify non-center drag-up gesture (at 80% width) promotes
    // 1x -> 4x WITHOUT jumping the playhead to center.
    await zoomBtn.click();
    await expect(track).toHaveAttribute("data-zoom-level", "1");

    const box1x = await track.boundingBox();
    expect(box1x).not.toBeNull();
    const startX = box1x!.x + box1x!.width * 0.8;
    const cy = box1x!.y + box1x!.height * 0.5;
    await page.mouse.move(startX, cy);
    await page.mouse.down();
    await expect
      .poll(() => videoEl.evaluate((v: HTMLVideoElement) => v.currentTime))
      .toBeGreaterThan(0);
    const beforeZoomTime = await videoEl.evaluate((v: HTMLVideoElement) => v.currentTime);
    await page.mouse.move(startX, cy - 44, { steps: 8 });
    await expect(track).toHaveAttribute("data-zoom-level", "4");
    const afterZoomTime = await videoEl.evaluate((v: HTMLVideoElement) => v.currentTime);
    expect(Math.abs(afterZoomTime - beforeZoomTime)).toBeLessThan(1.0);
    await page.mouse.up();

    // 1-tap camera angle switching within Q42 MUST reset timeline zoom back to 1x.
    await page.getByTestId("angle-pill").filter({ hasText: "Limelight Intake" }).click();
    await expect(videoEl).toHaveAttribute("src", /clip_intake\.webm/);
    await expect(page.getByTestId("timeline-track")).toHaveAttribute("data-zoom-level", "1");
    await expect
      .poll(() =>
        videoEl.evaluate((v: HTMLVideoElement) => v.readyState >= 1 && v.error === null)
      )
      .toBe(true);

    // Back returns to Q42 sources list with video unmounted.
    await page.getByTestId("player-back-btn").click();
    await expect(page.getByTestId("folder-browser")).toBeVisible();
    await expect(page.getByTestId("crumb-match")).toContainText("Q42");
    await expect(page.getByTestId("debrief-video-element")).toHaveCount(0);
    expect(pageErrors).toEqual([]);
  });

  test("receives new Cart matches over live SSE without auto-opening video and excludes Test_* runs", async ({
    page,
  }) => {
    await openDebriefBrowser(page, ctx.debriefUrl);
    await page.getByTestId("event-folder-2026_Manor").click();
    await expect(page.getByTestId("match-folder-Q42")).toBeVisible();
    await expect(page.getByTestId("match-folder-Q43")).toHaveCount(0);

    // Trigger Cart -> Debrief sync via Sync Now; UI updates in place without full page reload.
    await expect(page.getByTestId("sync-now-btn")).toBeVisible();
    await page.getByTestId("sync-now-btn").click();

    await expect(page.getByTestId("match-folder-Q43")).toBeVisible();
    // Never auto-open newly arrived match videos.
    await expect(page.getByTestId("debrief-video-element")).toHaveCount(0);
    await expect(page.locator('[data-testid^="match-folder-Test"]')).toHaveCount(0);

    const matchesResp = await page.request.get(`${ctx.debriefUrl}/api/events/2026_Manor/matches`);
    expect(matchesResp.status()).toBe(200);
    const matchesJson = (await matchesResp.json()) as {
      matches: { display_name: string; bundle_id: string }[];
    };
    const names = matchesJson.matches.map((m) => m.display_name);
    expect(names).toContain("Q43");
    expect(names.some((n) => n.toLowerCase().includes("test"))).toBe(false);

    // Confirm Cart Hub received Debrief laptop heartbeat + disk telemetry.
    const cartStatusResp = await page.request.get(`${ctx.debriefCartUrl}/api/status`);
    expect(cartStatusResp.status()).toBe(200);
    const cartStatus = (await cartStatusResp.json()) as {
      debrief_devices: {
        device_id: string;
        disk_free_bytes: number | null;
        synced_display_name: string | null;
      }[];
    };
    const debriefClient = cartStatus.debrief_devices.find((d) => d.device_id === "debrief-1");
    expect(debriefClient).toBeDefined();
    expect(debriefClient!.disk_free_bytes ?? 0).toBeGreaterThan(0);
    expect(debriefClient!.synced_display_name).toBe("Q43");
  });

  test("surfaces sync error pill and last_error banner when debrief health reports an error", async ({
    page,
  }) => {
    await page.route("**/api/health", async (route) => {
      const resp = await route.fetch();
      const json = (await resp.json()) as Record<string, unknown>;
      json.link_state = "error";
      json.last_error = "Low disk space (12.0 GB free) for Q44";
      await route.fulfill({ response: resp, json });
    });

    await openDebriefBrowser(page, ctx.debriefUrl);
    await expect(page.getByTestId("link-status-pill")).toContainText("Sync Error");
    await expect(page.getByTestId("sync-error-banner")).toContainText("Low disk space");
  });

  async function openQ42FieldVideo(page: Page): Promise<Locator> {
    await openDebriefBrowser(page, ctx.debriefUrl);
    await page.getByTestId("event-folder-2026_Manor").click();
    await page.getByTestId("match-folder-Q42").click();
    await page.locator('[data-testid="video-source-card"][data-source-label="Field Video"]').click();
    const videoEl = page.getByTestId("debrief-video-element");
    await expect
      .poll(() => videoEl.evaluate((v: HTMLVideoElement) => v.readyState))
      .toBeGreaterThanOrEqual(2);
    return videoEl;
  }

  const timeOf = (videoEl: Locator) => videoEl.evaluate((v: HTMLVideoElement) => v.currentTime);
  const tap = async (page: Page, testId: string, times = 1) => {
    for (let i = 0; i < times; i += 1) await page.getByTestId(testId).click();
  };
  const switchCamera = (page: Page, label: string) =>
    page.getByTestId("angle-pill").filter({ hasText: label }).click();

  test("frame buttons step while paused, pause playback, and repeat while held", async ({ page }) => {
    const videoEl = await openQ42FieldVideo(page);
    await expectMinHeight(page.getByTestId("frame-fwd"), 48);
    await expectMinHeight(page.getByTestId("frame-back"), 48);

    // Before anything has played, a step falls back to 1/30 s.
    await tap(page, "skip-fwd-5");
    await tap(page, "frame-fwd");
    await expect.poll(() => timeOf(videoEl)).toBeGreaterThan(5.01);
    expect(await timeOf(videoEl)).toBeLessThan(5.1);
    await tap(page, "frame-back", 2);
    await expect.poll(() => timeOf(videoEl)).toBeLessThan(5);
    expect(await timeOf(videoEl)).toBeGreaterThan(4.9);

    // Holding keeps stepping, and releasing stops.
    const before = await timeOf(videoEl);
    await page.getByTestId("frame-fwd").hover();
    await page.mouse.down();
    await expect.poll(() => timeOf(videoEl)).toBeGreaterThan(before + 0.12);
    await page.mouse.up();
    await page.waitForTimeout(200);
    const released = await timeOf(videoEl);
    await page.waitForTimeout(400);
    expect(await timeOf(videoEl)).toBe(released);

    // The seeded clip has one frame per second, so playback teaches the player a 1 s step.
    await tap(page, "play-pause-btn");
    await expect.poll(() => timeOf(videoEl), { timeout: 10_000 }).toBeGreaterThan(released + 4.5);
    // The controls hide themselves during playback; tapping the video brings them back.
    await expect(page.locator(".hud.bottom-0")).toHaveClass(/hud-hidden/);
    await page.getByTestId("video-player-view").click({ position: { x: 640, y: 300 } });
    await tap(page, "frame-fwd");
    await expect.poll(() => videoEl.evaluate((v: HTMLVideoElement) => v.paused)).toBe(true);
    const first = await timeOf(videoEl);
    await tap(page, "frame-fwd");
    await expect.poll(() => timeOf(videoEl)).toBeGreaterThan(first + 0.9);
    expect(await timeOf(videoEl)).toBeLessThan(first + 1.1);
  });

  test("switching cameras keeps the moment, speed, and play state", async ({ page }) => {
    const videoEl = await openQ42FieldVideo(page);
    await tap(page, "skip-fwd-5", 4);
    await tap(page, "speed-toggle-btn");

    await switchCamera(page, "Limelight Intake");
    await expect(videoEl).toHaveAttribute("src", /clip_intake\.webm/);
    await expect.poll(() => timeOf(videoEl)).toBeCloseTo(20, 1);
    expect(await videoEl.evaluate((v: HTMLVideoElement) => [v.paused, v.playbackRate])).toEqual([
      true,
      0.5,
    ]);

    // A camera that cannot be decoded must not lose the place.
    await switchCamera(page, "Limelight Shooter");
    await expect(page.getByTestId("video-error-overlay")).toBeVisible();
    await switchCamera(page, "Field Video");
    await expect.poll(() => timeOf(videoEl)).toBeCloseTo(20, 1);

    await tap(page, "play-pause-btn");
    await switchCamera(page, "Other Video");
    await expect(videoEl).toHaveAttribute("src", /pit_cam\.webm/);
    await expect.poll(() => timeOf(videoEl)).toBeGreaterThan(20.2);
    expect(await videoEl.evaluate((v: HTMLVideoElement) => v.paused)).toBe(false);
  });

  test("match start marks line up cameras, survive a reload, and can be cleared", async ({ page }) => {
    let videoEl = await openQ42FieldVideo(page);

    // Auto starts at 0:10 in the field video and 0:15 in the intake Limelight.
    await expectMinHeight(page.getByTestId("set-start-btn"), 48);
    await tap(page, "skip-fwd-5", 2);
    await tap(page, "set-start-btn");
    await expect(page.getByTestId("jump-start-btn")).toContainText("0:10.0");
    await expect(page.getByTestId("timeline-start-mark")).toBeVisible();

    await switchCamera(page, "Limelight Intake");
    await expect.poll(() => timeOf(videoEl)).toBeCloseTo(10, 1);
    await tap(page, "skip-fwd-5");
    await tap(page, "set-start-btn");
    await tap(page, "skip-fwd-5");
    await switchCamera(page, "Field Video");
    await expect.poll(() => timeOf(videoEl)).toBeCloseTo(15, 1);

    await page.reload();
    videoEl = await openQ42FieldVideo(page);
    await tap(page, "jump-start-btn");
    await expect.poll(() => timeOf(videoEl)).toBeCloseTo(10, 1);
    await switchCamera(page, "Limelight Intake");
    await expect.poll(() => timeOf(videoEl)).toBeCloseTo(15, 1);

    // The undecodable shooter camera has no mark; passing through it keeps the alignment.
    await switchCamera(page, "Limelight Shooter");
    await expect(page.getByTestId("video-error-overlay")).toBeVisible();
    await switchCamera(page, "Field Video");
    await expect.poll(() => timeOf(videoEl)).toBeCloseTo(10, 1);

    await tap(page, "clear-start-btn");
    await expect(page.getByTestId("set-start-btn")).toBeVisible();
    await expect(page.getByTestId("timeline-start-mark")).toHaveCount(0);
  });

  test("match phases from the season schedule appear once the match start is set", async ({ page }) => {
    // Made-up lengths: the real ones come from each season's game manual.
    await page.route("**/match-schedule.json", (route) =>
      route.fulfill({
        json: {
          "2026": [
            { name: "Auto", seconds: 10 },
            { name: "Shift 1", seconds: 15 },
            { name: "Endgame", seconds: 12 },
          ],
        },
      })
    );
    const videoEl = await openQ42FieldVideo(page);
    const readout = page.getByTestId("phase-readout");
    await tap(page, "skip-fwd-5");
    await expect(readout).toHaveCount(0);
    await tap(page, "set-start-btn");

    await expect(page.getByTestId("timeline-phase")).toHaveText(["Auto", "Shift 1", "Endgame"]);
    await expect(readout).toContainText("Auto");
    await expect(readout).toContainText("0:10.0 left");
    await expectMinHeight(page.getByTestId("phase-next"), 48);

    // Phases start at 5, 15 and 30 s in the video, and the match ends at 42 s.
    await tap(page, "phase-next");
    await expect.poll(() => timeOf(videoEl)).toBeCloseTo(15, 1);
    await expect(readout).toContainText("Shift 1");
    await tap(page, "skip-fwd-5");
    await expect(readout).toContainText("0:10.0 left");
    await expect(page.locator('[data-testid="timeline-phase"][data-current="true"]')).toHaveText("Shift 1");

    // Back goes to the start of this phase first, then to the one before it.
    await tap(page, "phase-prev");
    await expect.poll(() => timeOf(videoEl)).toBeCloseTo(15, 1);
    await tap(page, "phase-prev");
    await expect.poll(() => timeOf(videoEl)).toBeCloseTo(5, 1);
    await tap(page, "skip-back-5");
    await expect(readout).toContainText("Before match");
    await tap(page, "skip-fwd-5", 9);
    await expect(readout).toContainText("After match");

    await tap(page, "clear-start-btn");
    await expect(page.getByTestId("timeline-phase")).toHaveCount(0);
  });

  test("a season without a schedule, or a broken schedule file, shows no phases", async ({ page }) => {
    await page.route("**/match-schedule.json", (route) =>
      route.fulfill({ json: { "2026": [{ name: "Auto", seconds: "soon" }], "2027": [] } })
    );
    await openQ42FieldVideo(page);
    await tap(page, "set-start-btn");
    await expect(page.getByTestId("jump-start-btn")).toBeVisible();
    await expect(page.getByTestId("phase-readout")).toHaveCount(0);
    await expect(page.getByTestId("timeline-phase")).toHaveCount(0);
  });
});
