"""Two seamless parallax star layers (far/near), each larger than a 1440x900 screen and a different size,
so the tile repeat never shows as columns. Every star twinkles on its own timer."""
import math
import random
import sys
from pathlib import Path

PAD = 18
MIN_GAP = 62
random.seed(118)

# name: (tile width, tile height, star kinds, dot radius range); same density as the old 600x500 tiles
LAYERS = {
    "far": (1720, 1180, ["dot"] * 200, (0.7, 1.3)),
    "near": (1560, 1060, ["sparkle"] * 50 + ["dot"] * 38, (1.4, 2.2)),
}

STYLE = (
    "<style>"
    "circle,path{fill:#fff}.g{fill:#D4A017}.b{fill:#0066B3}"
    ".d,.s{animation-name:tw;animation-timing-function:ease-in-out;animation-iteration-count:infinite;"
    "animation-direction:alternate}"
    ".s{animation-name:glint;transform-box:fill-box;transform-origin:center}"
    "@keyframes tw{0%{opacity:1}100%{opacity:.1}}"
    "@keyframes glint{0%{opacity:1;transform:scale(1.15)}100%{opacity:.12;transform:scale(.55)}}"
    "@media (prefers-reduced-motion:reduce){.d,.s{animation:none}}"
    "</style>"
)


# Slight softening for the four-point stars only
DEFS = ('<defs><filter id="soft" x="-50%" y="-50%" width="200%" height="200%">'
        '<feGaussianBlur stdDeviation="0.8"/></filter></defs>')


def place(n, W, H):
    pts, tries = [], 0
    while len(pts) < n:
        tries += 1
        if tries > 300000:
            raise SystemExit("could not place stars")
        x, y = random.uniform(PAD, W - PAD), random.uniform(PAD, H - PAD)
        if all(math.hypot(min(abs(x - px), W - abs(x - px)), min(abs(y - py), H - abs(y - py))) >= MIN_GAP
               for px, py in pts):
            pts.append((x, y))
    return pts


def sparkle_path(x, y, r):
    k = r * 0.16
    return (f"M{x:.1f} {y - r:.1f} Q{x + k:.1f} {y - k:.1f} {x + r:.1f} {y:.1f} "
            f"Q{x + k:.1f} {y + k:.1f} {x:.1f} {y + r:.1f} Q{x - k:.1f} {y + k:.1f} {x - r:.1f} {y:.1f} "
            f"Q{x - k:.1f} {y - k:.1f} {x:.1f} {y - r:.1f}Z")


def timing():
    return f"animation-duration:{random.uniform(1.6, 4.2):.2f}s;animation-delay:-{random.uniform(0, 4):.2f}s"


for name, (W, H, kinds, (rmin, rmax)) in LAYERS.items():
    pts = place(len(kinds), W, H)
    random.shuffle(kinds)
    parts = []
    for (x, y), kind in zip(pts, kinds):
        # Each star: 1 in 20 gold, 1 in 40 FIRST blue-banner blue, otherwise white
        roll = random.random()
        tint = " g" if roll < 1 / 20 else " b" if roll < 1 / 20 + 1 / 40 else ""
        if kind == "sparkle":
            parts.append(f'<path class="s{tint}" filter="url(#soft)" style="{timing()}" d="{sparkle_path(x, y, random.uniform(5.5, 9) * (1.3 if tint == " b" else 1))}"/>')
        else:
            # coloured dots a touch larger so the hue reads; the darker banner blue gets extra
            r = random.uniform(rmin, rmax) + (1.0 if tint == " b" else 0.4 if tint else 0)
            parts.append(f'<circle class="d{tint}" style="{timing()}" cx="{x:.1f}" cy="{y:.1f}" r="{r:.2f}"/>')
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" viewBox="0 0 {W} {H}">'
           + STYLE + DEFS + "".join(parts) + "</svg>\n")
    for d in sys.argv[1:]:
        (Path(d) / f"stars-{name}.svg").write_text(svg, encoding="utf-8")
    print(name, f"{W}x{H}", len(parts), "stars,", svg.count(' g"'), "gold,", svg.count(' b"'), "blue,", len(svg), "bytes")
