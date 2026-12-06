// Starfield events: satellites cross the whole screen; shooting stars arc a short way and burn out in a twinkle.
// Elements are spawned into the `.stars` root (behind the glass UI) and removed when their animation ends.

const rand = (min: number, max: number) => min + Math.random() * (max - min);

function skyRoot(): HTMLElement | null {
  return document.hidden ? null : document.querySelector<HTMLElement>(".stars");
}

function spawnSatellite() {
  const root = skyRoot();
  if (!root) return;
  const w = window.innerWidth;
  const h = window.innerHeight;
  // Enter on one side, leave on the opposite side, on a shallow random line
  const leftToRight = Math.random() < 0.5;
  const y0 = rand(0.05, 0.75) * h;
  const y1 = Math.min(h * 0.95, Math.max(h * 0.05, y0 + rand(-0.35, 0.35) * h));
  const [x0, x1] = leftToRight ? [-12, w + 12] : [w + 12, -12];
  const speed = rand(170, 260); // px/s
  const duration = (Math.hypot(x1 - x0, y1 - y0) / speed) * 1000;

  const el = document.createElement("span");
  el.className = "sky-satellite";
  root.appendChild(el);
  const peak = rand(0.55, 0.85);
  el.animate(
    [
      { transform: `translate(${x0}px, ${y0}px)`, opacity: 0 },
      { opacity: peak, offset: 0.06 },
      { opacity: peak, offset: 0.94 },
      { transform: `translate(${x1}px, ${y1}px)`, opacity: 0 },
    ],
    { duration, easing: "linear" }
  ).onfinish = () => el.remove();
}

function spawnShootingStar() {
  const root = skyRoot();
  if (!root) return;
  const w = window.innerWidth;
  const h = window.innerHeight;
  const length = rand(80, 160); // tail length, px
  const travel = rand(160, 340); // short flight, px
  // Mostly downward diagonals, either direction
  const goingRight = Math.random() < 0.5;
  const angle = (goingRight ? rand(18, 45) : rand(135, 162)) * (Math.PI / 180);
  const x0 = rand(0.1, 0.9) * w;
  const y0 = rand(0.05, 0.55) * h;
  const x2 = x0 + Math.cos(angle) * travel;
  const y2 = y0 + Math.sin(angle) * travel;
  // Arc: bend the path downward (gravity-like) via a quadratic control point off the chord's midpoint
  const bend = travel * rand(0.04, 0.08); // gentle: keeps the straight tail in line with the path
  // Perpendicular to the chord, flipped so it points up the screen (path bulges up, then falls)
  let px = Math.sin(angle);
  let py = -Math.cos(angle);
  if (py > 0) {
    px = -px;
    py = -py;
  }
  const cx = (x0 + x2) / 2 + px * bend;
  const cy = (y0 + y2) / 2 + py * bend;

  const el = document.createElement("span");
  el.className = "sky-meteor";
  el.style.width = `${length}px`;
  root.appendChild(el);

  // Sample the curve so the head follows the arc and the tail stays aimed along its tangent
  const steps = 14;
  const frames: Keyframe[] = [];
  for (let k = 0; k <= steps; k++) {
    const t = k / steps;
    const u = 1 - t;
    const x = u * u * x0 + 2 * u * t * cx + t * t * x2;
    const y = u * u * y0 + 2 * u * t * cy + t * t * y2;
    const tx = 2 * u * (cx - x0) + 2 * t * (x2 - cx);
    const ty = 2 * u * (cy - y0) + 2 * t * (y2 - cy);
    const deg = (Math.atan2(ty, tx) * 180) / Math.PI;
    const scale = t < 0.3 ? 0.2 + (t / 0.3) * 0.8 : 1 - ((t - 0.3) / 0.7) * 0.75;
    const opacity = t < 0.15 ? t / 0.15 : t > 0.8 ? (1 - t) / 0.2 : 1;
    frames.push({
      transform: `translate(${x - length}px, ${y}px) rotate(${deg}deg) scaleX(${scale.toFixed(3)})`,
      opacity: Number(opacity.toFixed(3)),
      offset: t,
    });
  }
  const duration = rand(1000, 1500);
  el.animate(frames, { duration, easing: "cubic-bezier(0.25, 0, 0.6, 1)" }).onfinish = () => el.remove();

  // Burn out in a twinkle where the head stops
  window.setTimeout(() => {
    const spark = document.createElement("span");
    spark.className = "sky-twinkle";
    root.appendChild(spark);
    const at = `translate(${x2 - 9}px, ${y2 - 9}px)`;
    spark.animate(
      [
        { transform: `${at} scale(0.2) rotate(0deg)`, opacity: 0 },
        { transform: `${at} scale(1.15) rotate(25deg)`, opacity: 1, offset: 0.35 },
        { transform: `${at} scale(0.6) rotate(45deg)`, opacity: 0.6, offset: 0.65 },
        { transform: `${at} scale(0.1) rotate(60deg)`, opacity: 0 },
      ],
      { duration: 650, easing: "ease-out" }
    ).onfinish = () => spark.remove();
  }, duration * 0.82);
}

function every(minMs: number, maxMs: number, fn: () => void) {
  const tick = () => {
    fn();
    window.setTimeout(tick, rand(minMs, maxMs));
  };
  window.setTimeout(tick, rand(minMs * 0.3, maxMs));
}

export function startSkyEvents() {
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  every(9000, 22000, spawnSatellite);
  every(3500, 9000, spawnShootingStar);
}
