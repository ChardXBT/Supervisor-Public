"""Render the monitor-only screen to assets/monitor-only.png.

Deterministic: it draws the text from ``render_monitor()`` directly instead
of capturing a window, so nothing else on the desktop can end up in the
image.  Requires Pillow (``pip install pillow``); the package itself has no
dependencies.
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from supervisor_public.monitor import render_monitor  # noqa: E402

FONT_CANDIDATES = ("consola.ttf", "DejaVuSansMono.ttf", "Menlo.ttc", "LiberationMono-Regular.ttf")
FONT_SIZE = 18
PADDING = 24
BACKGROUND = (12, 12, 12)
FOREGROUND = (204, 204, 204)
ACCENT = (97, 214, 214)


def _font() -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for name in FONT_CANDIDATES:
        try:
            return ImageFont.truetype(name, FONT_SIZE)
        except OSError:
            continue
    return ImageFont.load_default(size=FONT_SIZE)


def main() -> None:
    lines = render_monitor().splitlines()
    font = _font()
    left, top, right, bottom = font.getbbox("M" * len(lines[0]))
    line_height = int((bottom - top) * 1.6)
    width = (right - left) + 2 * PADDING
    height = line_height * len(lines) + 2 * PADDING
    image = Image.new("RGB", (width, height), BACKGROUND)
    draw = ImageDraw.Draw(image)
    for index, line in enumerate(lines):
        colour = ACCENT if line.startswith("+ ") or "SUPERVISOR PUBLIC" in line else FOREGROUND
        draw.text((PADDING, PADDING + index * line_height), line, font=font, fill=colour)
    output = ROOT / "assets" / "monitor-only.png"
    image.save(output, optimize=True)
    print(f"wrote {output.relative_to(ROOT).as_posix()} ({width}x{height})")


if __name__ == "__main__":
    main()
