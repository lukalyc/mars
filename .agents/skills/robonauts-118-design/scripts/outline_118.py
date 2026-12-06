"""Render a string from an OTF as outlined SVG paths (static artwork, no font file shipped)."""
import sys
from fontTools.ttLib import TTFont
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.pens.transformPen import TransformPen
from fontTools.pens.boundsPen import BoundsPen

font_path, text, out = sys.argv[1], sys.argv[2], sys.argv[3]
font = TTFont(font_path)
gs = font.getGlyphSet()
cmap = font.getBestCmap()
hmtx = font["hmtx"]
upm = font["head"].unitsPerEm

# Lay out glyphs (with kerning ignored: digits are tabular in most fonts)
x = 0
placed = []
for ch in text:
    name = cmap[ord(ch)]
    placed.append((name, x))
    x += hmtx[name][0]

# Bounds of the actual ink so the viewBox hugs the lettering
bp = BoundsPen(gs)
for name, dx in placed:
    gs[name].draw(TransformPen(bp, (1, 0, 0, 1, dx, 0)))
xmin, ymin, xmax, ymax = bp.bounds

pen = SVGPathPen(gs)
for name, dx in placed:
    # flip Y (font units are y-up) and shift ink to the origin
    gs[name].draw(TransformPen(pen, (1, 0, 0, -1, dx - xmin, ymax)))
w, h = xmax - xmin, ymax - ymin
svg = (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" role="img" aria-label="{text}">'
       f'<path fill="#FFFFFF" d="{pen.getCommands()}"/></svg>\n')
open(out, "w", encoding="utf-8").write(svg)
print(f"{text}: {w:.0f}x{h:.0f} units (upm {upm}), {len(svg)} bytes")
