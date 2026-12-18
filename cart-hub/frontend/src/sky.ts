// Starfield renderer & sky events:
// - Two parallax star layers (far dots + near sparkles/dots) rendered onto a single
//   viewport-sized <canvas class="sky-canvas"> inside `.stars`.
// - Replaces animated SVG CSS backgrounds (which force Firefox to CPU re-rasterize
//   giant 1720x1180 + 1560x1060 SVGs + 50 Gaussian blurs at 60 FPS).
// - Pauses completely when `document.hidden`; under `prefers-reduced-motion: reduce`
//   draws one still frame. Paces idle animation at ~20 FPS (ramping to 60 FPS only
//   during mouse parallax).
// - Spawns occasional satellites and arcing shooting stars into `.stars` behind the UI.

const rand = (min: number, max: number) => min + Math.random() * (max - min);

// ---- Deterministic starfield data ----

interface Star {
  x: number;
  y: number;
  r: number;
  kind: "dot" | "sparkle";
  tint: 0 | 1 | 2; // 0 = white, 1 = gold, 2 = blue
  omega: number; // 2*PI / duration
  phase: number;
}

interface StarLayer {
  tileW: number;
  tileH: number;
  offsetX: number;
  offsetY: number;
  driftSpeed: number; // px/s upward
  parallaxX: number;
  parallaxY: number;
  stars: Star[];
}

const COLORS = ["#ffffff", "#D4A017", "#0066B3"] as const;

function mulberry32(seed: number): () => number {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = Math.imul(a ^ (a >>> 15), 1 | a);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}

function placeToroidal(
  rng: () => number,
  count: number,
  tileW: number,
  tileH: number,
  pad: number,
  minGap: number
): Array<[number, number]> {
  const pts: Array<[number, number]> = [];
  const minGapSq = minGap * minGap;
  let tries = 0;
  while (pts.length < count && tries < 250000) {
    tries++;
    const x = pad + rng() * (tileW - pad * 2);
    const y = pad + rng() * (tileH - pad * 2);
    let ok = true;
    for (let i = 0; i < pts.length; i++) {
      const dx0 = Math.abs(x - pts[i][0]);
      const dy0 = Math.abs(y - pts[i][1]);
      const dx = Math.min(dx0, tileW - dx0);
      const dy = Math.min(dy0, tileH - dy0);
      if (dx * dx + dy * dy < minGapSq) {
        ok = false;
        break;
      }
    }
    if (ok) pts.push([x, y]);
  }
  return pts;
}

function buildLayers(): StarLayer[] {
  const rng = mulberry32(118);

  const makeStars = (
    tileW: number,
    tileH: number,
    kinds: Array<"dot" | "sparkle">,
    rMin: number,
    rMax: number
  ): Star[] => {
    const pts = placeToroidal(rng, kinds.length, tileW, tileH, 18, 62);
    // Fisher-Yates shuffle on kinds
    for (let i = kinds.length - 1; i > 0; i--) {
      const j = Math.floor(rng() * (i + 1));
      const tmp = kinds[i];
      kinds[i] = kinds[j];
      kinds[j] = tmp;
    }
    const stars: Star[] = [];
    for (let i = 0; i < pts.length; i++) {
      const [x, y] = pts[i];
      const kind = kinds[i];
      // 1 in 20 gold, 1 in 40 FIRST blue-banner blue, rest white
      const roll = rng();
      const tint: 0 | 1 | 2 = roll < 1 / 20 ? 1 : roll < 1 / 20 + 1 / 40 ? 2 : 0;
      const dur = 1.6 + rng() * 2.6;
      const phase = rng() * Math.PI * 2;
      let r: number;
      if (kind === "sparkle") {
        r = (5.5 + rng() * 3.5) * (tint === 2 ? 1.3 : 1);
      } else {
        r = rMin + rng() * (rMax - rMin) + (tint === 2 ? 1.0 : tint === 1 ? 0.4 : 0);
      }
      stars.push({ x, y, r, kind, tint, omega: (Math.PI * 2) / dur, phase });
    }
    return stars;
  };

  const farKinds: Array<"dot" | "sparkle"> = Array.from({ length: 200 }, () => "dot");
  const nearKinds: Array<"dot" | "sparkle"> = [
    ...Array.from({ length: 50 }, () => "sparkle" as const),
    ...Array.from({ length: 38 }, () => "dot" as const),
  ];

  return [
    {
      tileW: 1720,
      tileH: 1180,
      offsetX: 0,
      offsetY: 0,
      driftSpeed: 1180 / 568, // ~2.08 px/s
      parallaxX: 14,
      parallaxY: 10,
      stars: makeStars(1720, 1180, farKinds, 0.7, 1.3),
    },
    {
      tileW: 1560,
      tileH: 1060,
      offsetX: 170,
      offsetY: 90,
      driftSpeed: 1060 / 233, // ~4.55 px/s
      parallaxX: 36,
      parallaxY: 26,
      stars: makeStars(1560, 1060, nearKinds, 1.4, 2.2),
    },
  ];
}

// Pre-rendered offscreen sprites (3 dot + 3 softly feathered 4-point sparkle)
interface SpriteBank {
  dots: HTMLCanvasElement[];
  sparkles: HTMLCanvasElement[];
  dotPad: number;
  sparklePad: number;
}

function createSpriteBank(dpr: number): SpriteBank {
  const dotSize = Math.ceil(12 * dpr);
  const sparkleSize = Math.ceil(36 * dpr);

  const dots = COLORS.map((color) => {
    const c = document.createElement("canvas");
    c.width = dotSize;
    c.height = dotSize;
    const g = c.getContext("2d")!;
    const mid = dotSize / 2;
    g.fillStyle = color;
    g.beginPath();
    g.arc(mid, mid, mid * 0.65, 0, Math.PI * 2);
    g.fill();
    return c;
  });

  const sparkles = COLORS.map((color) => {
    const c = document.createElement("canvas");
    c.width = sparkleSize;
    c.height = sparkleSize;
    const g = c.getContext("2d")!;
    const mid = sparkleSize / 2;
    const r = mid * 0.72;
    const k = r * 0.16;
    g.fillStyle = color;
    // Soft ~0.8px feathering baked once into the sprite (zero per-frame blur cost)
    g.shadowColor = color;
    g.shadowBlur = 1.6 * dpr;
    g.beginPath();
    g.moveTo(mid, mid - r);
    g.quadraticCurveTo(mid + k, mid - k, mid + r, mid);
    g.quadraticCurveTo(mid + k, mid + k, mid, mid + r);
    g.quadraticCurveTo(mid - k, mid + k, mid - r, mid);
    g.quadraticCurveTo(mid - k, mid - k, mid, mid - r);
    g.closePath();
    g.fill();
    return c;
  });

  return { dots, sparkles, dotPad: 1 / 0.65, sparklePad: 1 / 0.72 };
}

const PARALLAX_STORAGE_KEY = "team118.sky.parallax";
const PARALLAX_EVENT = "team118:parallax-change";
const SKY_EVENTS_STORAGE_KEY = "team118.sky.events";
const SKY_EVENTS_EVENT = "team118:sky-events-change";

export function getParallaxEnabled(): boolean {
  try {
    const raw = window.localStorage.getItem(PARALLAX_STORAGE_KEY);
    return raw !== "false" && raw !== "0";
  } catch {
    return true;
  }
}

export function setParallaxEnabled(enabled: boolean): void {
  try {
    window.localStorage.setItem(PARALLAX_STORAGE_KEY, enabled ? "true" : "false");
  } catch {
    // Ignore storage quota / privacy mode errors
  }
  window.dispatchEvent(new CustomEvent<boolean>(PARALLAX_EVENT, { detail: enabled }));
}

export function getSkyEventsEnabled(): boolean {
  try {
    const raw = window.localStorage.getItem(SKY_EVENTS_STORAGE_KEY);
    return raw !== "false" && raw !== "0";
  } catch {
    return true;
  }
}

export function setSkyEventsEnabled(enabled: boolean): void {
  try {
    window.localStorage.setItem(SKY_EVENTS_STORAGE_KEY, enabled ? "true" : "false");
  } catch {
    // Ignore storage quota / privacy mode errors
  }
  window.dispatchEvent(new CustomEvent<boolean>(SKY_EVENTS_EVENT, { detail: enabled }));
}

type SatelliteEvent = {
  startMs: number;
  durationMs: number;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
  peak: number;
};

type MeteorEvent = {
  startMs: number;
  durationMs: number;
  x0: number;
  y0: number;
  cx: number;
  cy: number;
  x2: number;
  y2: number;
  length: number;
  twinkled: boolean;
};

type TwinkleEvent = {
  startMs: number;
  durationMs: number;
  x: number;
  y: number;
};

function mountStarfieldCanvas() {
  const layers = buildLayers();
  const canvas = document.createElement("canvas");
  canvas.className = "sky-canvas";
  canvas.setAttribute("aria-hidden", "true");
  const ctx = canvas.getContext("2d", { alpha: false });
  if (!ctx) return null;

  const reduceMotionMq = window.matchMedia("(prefers-reduced-motion: reduce)");
  let reducedMotion = reduceMotionMq.matches;
  let parallaxEnabled = getParallaxEnabled();
  let skyEventsEnabled = getSkyEventsEnabled();
  let width = 0;
  let height = 0;
  let dpr = 1;
  let sprites: SpriteBank | null = null;

  let targetPx = 0;
  let targetPy = 0;
  let curPx = 0;
  let curPy = 0;

  let rafId = 0;
  let timerId = 0;
  let attachObserver: MutationObserver | null = null;
  let lastNow = performance.now();
  const startTime = lastNow;
  const IDLE_FRAME_MS = 100; // ~10 FPS when idle (stars drift 2-4.5 px/s)
  const lifecycleListeners = new Set<() => void>();

  const notifyLifecycle = () => {
    for (const cb of lifecycleListeners) cb();
  };

  const satellites: SatelliteEvent[] = [];
  const meteors: MeteorEvent[] = [];
  const twinkles: TwinkleEvent[] = [];

  const isAttached = (): boolean =>
    canvas.isConnected && Boolean(canvas.parentElement?.classList.contains("stars"));

  const disconnectAttachObserver = () => {
    if (attachObserver) {
      attachObserver.disconnect();
      attachObserver = null;
    }
  };

  const ensureAttached = (): boolean => {
    if (isAttached()) {
      return true;
    }
    const root = document.querySelector<HTMLElement>(".stars");
    if (!root) return false;
    root.prepend(canvas);
    return true;
  };

  const watchForAttach = () => {
    if (attachObserver) return;
    attachObserver = new MutationObserver(() => {
      if (ensureAttached()) {
        disconnectAttachObserver();
        startLoop();
        notifyLifecycle();
      }
    });
    attachObserver.observe(document.documentElement, { childList: true, subtree: true });
  };

  const resize = () => {
    const nextW = window.innerWidth;
    const nextH = window.innerHeight;
    const nextDpr = Math.min(window.devicePixelRatio || 1, 1.5);
    if (nextW === width && nextH === height && nextDpr === dpr && sprites) return;
    width = nextW;
    height = nextH;
    dpr = nextDpr;
    canvas.width = Math.max(1, Math.round(width * dpr));
    canvas.height = Math.max(1, Math.round(height * dpr));
    sprites = createSpriteBank(dpr);
    drawFrame(performance.now(), 0);
  };

  const drawSkyEvents = (now: number) => {
    if (reducedMotion || !skyEventsEnabled) {
      satellites.length = 0;
      meteors.length = 0;
      twinkles.length = 0;
      return;
    }

    for (let i = satellites.length - 1; i >= 0; i--) {
      const s = satellites[i];
      const p = (now - s.startMs) / s.durationMs;
      if (p >= 1) {
        satellites.splice(i, 1);
        continue;
      }
      if (p < 0) continue;
      const x = s.x0 + (s.x1 - s.x0) * p;
      const y = s.y0 + (s.y1 - s.y0) * p;
      const alpha = p < 0.06 ? (p / 0.06) * s.peak : p > 0.94 ? ((1 - p) / 0.06) * s.peak : s.peak;
      ctx.globalAlpha = Math.max(0, alpha);
      ctx.fillStyle = "#ffffff";
      ctx.beginPath();
      ctx.arc(x, y, 1.5, 0, Math.PI * 2);
      ctx.fill();
    }

    for (let i = meteors.length - 1; i >= 0; i--) {
      const m = meteors[i];
      const p = (now - m.startMs) / m.durationMs;
      if (p >= 1) {
        meteors.splice(i, 1);
        continue;
      }
      if (p < 0) continue;
      if (!m.twinkled && p >= 0.82) {
        m.twinkled = true;
        twinkles.push({ startMs: now, durationMs: 650, x: m.x2, y: m.y2 });
      }
      const u = 1 - p;
      const x = u * u * m.x0 + 2 * u * p * m.cx + p * p * m.x2;
      const y = u * u * m.y0 + 2 * u * p * m.cy + p * p * m.y2;
      const tx = 2 * u * (m.cx - m.x0) + 2 * p * (m.x2 - m.cx);
      const ty = 2 * u * (m.cy - m.y0) + 2 * p * (m.y2 - m.cy);
      const lenInv = 1 / Math.max(1e-5, Math.hypot(tx, ty));
      const dx = tx * lenInv;
      const dy = ty * lenInv;
      const scale = p < 0.3 ? 0.2 + (p / 0.3) * 0.8 : 1 - ((p - 0.3) / 0.7) * 0.75;
      const alpha = p < 0.15 ? p / 0.15 : p > 0.8 ? (1 - p) / 0.2 : 1;
      const tailLen = m.length * scale;
      const tailX = x - dx * tailLen;
      const tailY = y - dy * tailLen;

      ctx.globalAlpha = Math.max(0, alpha);
      const grad = ctx.createLinearGradient(tailX, tailY, x, y);
      grad.addColorStop(0, "rgba(255, 255, 255, 0)");
      grad.addColorStop(0.6, "rgba(255, 255, 255, 0.55)");
      grad.addColorStop(1, "#ffffff");
      ctx.strokeStyle = grad;
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      ctx.moveTo(tailX, tailY);
      ctx.lineTo(x, y);
      ctx.stroke();

      ctx.fillStyle = "#ffffff";
      ctx.beginPath();
      ctx.arc(x, y, 1.5, 0, Math.PI * 2);
      ctx.fill();
    }

    const sparkle = sprites?.sparkles[0];
    for (let i = twinkles.length - 1; i >= 0; i--) {
      const tw = twinkles[i];
      const p = (now - tw.startMs) / tw.durationMs;
      if (p >= 1) {
        twinkles.splice(i, 1);
        continue;
      }
      if (p < 0 || !sparkle) continue;
      let scale = 0.2;
      let alpha = 0;
      if (p < 0.35) {
        const k = p / 0.35;
        scale = 0.2 + k * 0.95;
        alpha = k;
      } else if (p < 0.65) {
        const k = (p - 0.35) / 0.3;
        scale = 1.15 - k * 0.55;
        alpha = 1 - k * 0.4;
      } else {
        const k = (p - 0.65) / 0.35;
        scale = 0.6 - k * 0.5;
        alpha = 0.6 * (1 - k);
      }
      const size = 18 * scale;
      ctx.globalAlpha = Math.max(0, alpha);
      ctx.drawImage(sparkle, tw.x - size * 0.5, tw.y - size * 0.5, size, size);
    }
    ctx.globalAlpha = 1;
  };

  const drawFrame = (now: number, dtSec: number) => {
    if (!sprites || width === 0 || height === 0) return;
    if (!reducedMotion && dtSec > 0) {
      // Smooth ~600ms exponential ease toward mouse target
      const alpha = 1 - Math.exp(-Math.min(dtSec, 0.1) / 0.16);
      curPx += (targetPx - curPx) * alpha;
      curPy += (targetPy - curPy) * alpha;
      if (Math.abs(targetPx - curPx) < 0.001) curPx = targetPx;
      if (Math.abs(targetPy - curPy) < 0.001) curPy = targetPy;
    }

    const t = reducedMotion ? 0 : (now - startTime) * 0.001;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.globalAlpha = 1;
    ctx.fillStyle = "#0a0a0a";
    ctx.fillRect(0, 0, width, height);

    const { dots, sparkles, dotPad, sparklePad } = sprites;

    for (let li = 0; li < layers.length; li++) {
      const layer = layers[li];
      const { tileW, tileH, stars } = layer;
      const shiftX = layer.offsetX + curPx * layer.parallaxX;
      const shiftY = layer.offsetY + curPy * layer.parallaxY - t * layer.driftSpeed;

      for (let i = 0; i < stars.length; i++) {
        const s = stars[i];
        const baseX = (((s.x + shiftX) % tileW) + tileW) % tileW;
        const baseY = (((s.y + shiftY) % tileH) + tileH) % tileH;

        let alpha = 1;
        let scale = 1;
        if (!reducedMotion) {
          const wave = 0.5 + 0.5 * Math.sin(t * s.omega + s.phase);
          if (s.kind === "sparkle") {
            alpha = 0.12 + 0.88 * wave;
            scale = 0.55 + 0.6 * wave;
          } else {
            alpha = 0.1 + 0.9 * wave;
          }
        }

        const sprite = s.kind === "sparkle" ? sparkles[s.tint] : dots[s.tint];
        const half = s.r * scale * (s.kind === "sparkle" ? sparklePad : dotPad);
        const size = half * 2;
        ctx.globalAlpha = alpha;

        // Repeat across viewports larger than one tile (e.g. 4K / ultrawide)
        for (let y = baseY - tileH; y < height + half; y += tileH) {
          if (y + half < 0) continue;
          for (let x = baseX - tileW; x < width + half; x += tileW) {
            if (x + half < 0) continue;
            ctx.drawImage(sprite, x - half, y - half, size, size);
          }
        }
      }
    }
    drawSkyEvents(now);
  };

  const stopLoop = () => {
    if (rafId) {
      cancelAnimationFrame(rafId);
      rafId = 0;
    }
    if (timerId) {
      window.clearTimeout(timerId);
      timerId = 0;
    }
  };

  const scheduleNext = () => {
    if (reducedMotion || document.hidden) return;
    if (!ensureAttached()) {
      stopLoop();
      watchForAttach();
      notifyLifecycle();
      return;
    }
    const parallaxActive =
      Math.abs(targetPx - curPx) > 0.002 || Math.abs(targetPy - curPy) > 0.002;
    const eventsActive = satellites.length > 0 || meteors.length > 0 || twinkles.length > 0;
    if (parallaxActive || eventsActive) {
      if (!rafId) rafId = requestAnimationFrame(tick);
    } else if (!timerId && !rafId) {
      timerId = window.setTimeout(() => {
        timerId = 0;
        if (!reducedMotion && !document.hidden) {
          if (!ensureAttached()) {
            stopLoop();
            watchForAttach();
            notifyLifecycle();
            return;
          }
          lastNow = performance.now();
          rafId = requestAnimationFrame(tick);
        }
      }, IDLE_FRAME_MS);
    }
  };

  const tick = (now: number) => {
    rafId = 0;
    if (reducedMotion || document.hidden) return;
    if (!ensureAttached()) {
      stopLoop();
      watchForAttach();
      notifyLifecycle();
      return;
    }
    const dtSec = Math.max(0, (now - lastNow) * 0.001);
    lastNow = now;
    drawFrame(now, dtSec);
    scheduleNext();
  };

  const wakeLoop = () => {
    if (reducedMotion || document.hidden || rafId) return;
    if (!ensureAttached()) {
      stopLoop();
      watchForAttach();
      notifyLifecycle();
      return;
    }
    if (timerId) {
      window.clearTimeout(timerId);
      timerId = 0;
    }
    lastNow = performance.now();
    rafId = requestAnimationFrame(tick);
  };

  const startLoop = () => {
    stopLoop();
    if (!ensureAttached()) {
      watchForAttach();
      notifyLifecycle();
      return;
    }
    disconnectAttachObserver();
    resize();
    if (reducedMotion) {
      drawFrame(performance.now(), 0);
      return;
    }
    if (document.hidden) return;
    lastNow = performance.now();
    rafId = requestAnimationFrame(tick);
  };

  // Mouse parallax (mouse only — touch kiosks unaffected; zero DOM style mutations)
  window.addEventListener(
    "pointermove",
    (e) => {
      if (reducedMotion || !parallaxEnabled || e.pointerType !== "mouse") return;
      targetPx = (e.clientX / Math.max(1, window.innerWidth)) * 2 - 1;
      targetPy = (e.clientY / Math.max(1, window.innerHeight)) * 2 - 1;
      wakeLoop();
    },
    { passive: true }
  );

  const applyParallaxPref = (enabled: boolean) => {
    parallaxEnabled = enabled;
    if (!parallaxEnabled) {
      targetPx = 0;
      targetPy = 0;
      wakeLoop();
    }
  };

  window.addEventListener(PARALLAX_EVENT, (e) => {
    const detail = (e as CustomEvent<boolean>).detail;
    applyParallaxPref(typeof detail === "boolean" ? detail : getParallaxEnabled());
  });

  window.addEventListener("storage", (e) => {
    if (e.key === PARALLAX_STORAGE_KEY) {
      applyParallaxPref(getParallaxEnabled());
    } else if (e.key === SKY_EVENTS_STORAGE_KEY) {
      skyEventsEnabled = getSkyEventsEnabled();
      if (!skyEventsEnabled) {
        satellites.length = 0;
        meteors.length = 0;
        twinkles.length = 0;
        wakeLoop();
      }
      notifyLifecycle();
    }
  });

  window.addEventListener(SKY_EVENTS_EVENT, (e) => {
    const detail = (e as CustomEvent<boolean>).detail;
    skyEventsEnabled = typeof detail === "boolean" ? detail : getSkyEventsEnabled();
    if (!skyEventsEnabled) {
      satellites.length = 0;
      meteors.length = 0;
      twinkles.length = 0;
      wakeLoop();
    }
    notifyLifecycle();
  });

  window.addEventListener("resize", resize, { passive: true });

  document.addEventListener("visibilitychange", () => {
    if (document.hidden) {
      stopLoop();
    } else {
      lastNow = performance.now();
      startLoop();
    }
    notifyLifecycle();
  });

  const onMotionChange = (e: MediaQueryListEvent) => {
    reducedMotion = e.matches;
    if (reducedMotion) {
      curPx = 0;
      curPy = 0;
      targetPx = 0;
      targetPy = 0;
    }
    startLoop();
    notifyLifecycle();
  };
  reduceMotionMq.addEventListener("change", onMotionChange);

  // React renders `.stars` after `main.tsx` calls `startSkyEvents()`, so watch until it appears
  if (!ensureAttached()) {
    watchForAttach();
  } else {
    startLoop();
  }

  return {
    canSpawnEvents() {
      return !document.hidden && !reducedMotion && skyEventsEnabled && ensureAttached();
    },
    onLifecycleChange(cb: () => void) {
      lifecycleListeners.add(cb);
      return () => {
        lifecycleListeners.delete(cb);
      };
    },
    addSatellite(ev: SatelliteEvent) {
      if (reducedMotion || !skyEventsEnabled || document.hidden || !ensureAttached()) return;
      satellites.push(ev);
      wakeLoop();
    },
    addMeteor(ev: MeteorEvent) {
      if (reducedMotion || !skyEventsEnabled || document.hidden || !ensureAttached()) return;
      meteors.push(ev);
      wakeLoop();
    },
  };
}

// ---- Random sky events: satellites & shooting stars (rendered on canvas) ----

function spawnSatellite(host: ReturnType<typeof mountStarfieldCanvas>) {
  if (!host || !host.canSpawnEvents()) return;
  const w = window.innerWidth;
  const h = window.innerHeight;
  const leftToRight = Math.random() < 0.5;
  const y0 = rand(0.05, 0.75) * h;
  const y1 = Math.min(h * 0.95, Math.max(h * 0.05, y0 + rand(-0.35, 0.35) * h));
  const [x0, x1] = leftToRight ? [-12, w + 12] : [w + 12, -12];
  const speed = rand(170, 260);
  const durationMs = (Math.hypot(x1 - x0, y1 - y0) / speed) * 1000;
  host.addSatellite({
    startMs: performance.now(),
    durationMs,
    x0,
    y0,
    x1,
    y1,
    peak: rand(0.55, 0.85),
  });
}

function spawnShootingStar(host: ReturnType<typeof mountStarfieldCanvas>) {
  if (!host || !host.canSpawnEvents()) return;
  const w = window.innerWidth;
  const h = window.innerHeight;
  const length = rand(80, 160);
  const travel = rand(160, 340);
  const goingRight = Math.random() < 0.5;
  const angle = (goingRight ? rand(18, 45) : rand(135, 162)) * (Math.PI / 180);
  const x0 = rand(0.1, 0.9) * w;
  const y0 = rand(0.05, 0.55) * h;
  const x2 = x0 + Math.cos(angle) * travel;
  const y2 = y0 + Math.sin(angle) * travel;
  const bend = travel * rand(0.04, 0.08);
  let px = Math.sin(angle);
  let py = -Math.cos(angle);
  if (py > 0) {
    px = -px;
    py = -py;
  }
  const cx = (x0 + x2) / 2 + px * bend;
  const cy = (y0 + y2) / 2 + py * bend;
  host.addMeteor({
    startMs: performance.now(),
    durationMs: rand(1000, 1500),
    x0,
    y0,
    cx,
    cy,
    x2,
    y2,
    length,
    twinkled: false,
  });
}

function every(
  minMs: number,
  maxMs: number,
  canRun: () => boolean,
  fn: () => void
) {
  let id: number | null = null;

  const stop = () => {
    if (id !== null) {
      window.clearTimeout(id);
      id = null;
    }
  };

  const schedule = (initial: boolean) => {
    if (id !== null || !canRun()) return;
    const delay = initial ? rand(minMs * 0.3, maxMs) : rand(minMs, maxMs);
    id = window.setTimeout(() => {
      id = null;
      if (!canRun()) return;
      fn();
      schedule(false);
    }, delay);
  };

  const sync = (initial = false) => {
    if (canRun()) {
      schedule(initial);
    } else {
      stop();
    }
  };

  sync(true);
  return { sync, stop };
}

let started = false;

export function startSkyEvents() {
  if (started) return;
  started = true;
  const host = mountStarfieldCanvas();
  if (!host) return;
  // Checked on every lifecycle transition and spawn so background timers pause completely
  // when hidden, under prefers-reduced-motion, disabled in settings, or detached.
  const canRun = () => host.canSpawnEvents();
  const satTimer = every(9000, 22000, canRun, () => spawnSatellite(host));
  const meteorTimer = every(3500, 9000, canRun, () => spawnShootingStar(host));
  host.onLifecycleChange(() => {
    satTimer.sync();
    meteorTimer.sync();
  });
}
