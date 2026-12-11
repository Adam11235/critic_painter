"""A 200x200 RGB digital canvas backed by Pillow.

The canvas is the shared "world" of the Painter/Critic system: the Painter's
tools mutate it, the callbacks render it to PNG bytes so both agents can see
it through the model's vision input, and a PNG is saved after every round.
"""

from __future__ import annotations

import io
import math
import random
from pathlib import Path

from PIL import Image, ImageColor, ImageDraw, ImageFont

CANVAS_SIZE = 200
DEFAULT_BACKGROUND = "white"


def parse_color(color: str) -> tuple[int, int, int]:
    """Accepts '#RRGGBB', '#RGB', 'rgb(r,g,b)' or a CSS colour name."""
    if not isinstance(color, str) or not color.strip():
        raise ValueError("colour must be a non-empty string such as '#3a7bd5' or 'forestgreen'")
    rgb = ImageColor.getrgb(color.strip())
    return tuple(rgb[:3])  # drop alpha if given


def clamp(v: int) -> int:
    return max(0, min(CANVAS_SIZE - 1, int(v)))


class Canvas:
    """Mutable canvas with a short undo history."""

    def __init__(self, size: int = CANVAS_SIZE, background: str = DEFAULT_BACKGROUND):
        self.size = size
        self.image = Image.new("RGB", (size, size), parse_color(background))
        self._history: list[Image.Image] = []

    # ------------------------------------------------------------------ state
    def checkpoint(self) -> None:
        """Remember the current image so the next operation can be undone."""
        self._history.append(self.image.copy())
        if len(self._history) > 30:
            self._history.pop(0)

    def undo(self) -> bool:
        if not self._history:
            return False
        self.image = self._history.pop()
        return True

    @property
    def draw(self) -> ImageDraw.ImageDraw:
        return ImageDraw.Draw(self.image)

    # ---------------------------------------------------------- primitives
    def fill(self, color) -> None:
        self.draw.rectangle([0, 0, self.size - 1, self.size - 1], fill=color)

    def rectangle(self, x1, y1, x2, y2, fill=None, outline=None, width=1) -> None:
        x1, x2 = sorted((clamp(x1), clamp(x2)))
        y1, y2 = sorted((clamp(y1), clamp(y2)))
        self.draw.rectangle([x1, y1, x2, y2], fill=fill, outline=outline, width=width)

    def ellipse(self, cx, cy, rx, ry, fill=None, outline=None, width=1) -> None:
        self.draw.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], fill=fill, outline=outline, width=width)

    def line(self, points, color, width=1) -> None:
        self.draw.line(points, fill=color, width=width, joint="curve")

    def polygon(self, points, fill=None, outline=None, width=1) -> None:
        self.draw.polygon(points, fill=fill, outline=outline, width=width)

    def flood_fill(self, x, y, color, tolerance=0) -> None:
        ImageDraw.floodfill(self.image, (clamp(x), clamp(y)), color, thresh=tolerance)

    def spray(self, cx, cy, radius, color, density, seed=None) -> int:
        """Scatter small dots in a disc; good for foliage, stars, texture."""
        rng = random.Random(seed)
        n = int(max(1, density) * radius * radius * 3.14159 / 10)
        n = min(n, 4000)
        px = self.image.load()
        painted = 0
        for _ in range(n):
            # uniform in a disc
            r = radius * rng.random() ** 0.5
            a = rng.random() * 6.283185
            x = int(cx + r * math.cos(a))
            y = int(cy + r * math.sin(a))
            if 0 <= x < self.size and 0 <= y < self.size:
                px[x, y] = color
                painted += 1
        return painted

    def gradient(self, x1, y1, x2, y2, top_color, bottom_color) -> None:
        x1, x2 = sorted((clamp(x1), clamp(x2)))
        y1, y2 = sorted((clamp(y1), clamp(y2)))
        h = max(1, y2 - y1)
        d = self.draw
        for i in range(y2 - y1 + 1):
            t = i / h
            c = tuple(int(top_color[k] * (1 - t) + bottom_color[k] * t) for k in range(3))
            d.line([(x1, y1 + i), (x2, y1 + i)], fill=c)

    # ------------------------------------------------------------- output
    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self.image.save(path, format="PNG")

    def png_bytes(self) -> bytes:
        buf = io.BytesIO()
        self.image.save(buf, format="PNG")
        return buf.getvalue()

    def gridded_png_bytes(self, scale: int = 3, step: int = 20) -> bytes:
        """Upscaled copy with a labelled coordinate grid.

        The Painter receives this view so it can locate things precisely
        instead of guessing coordinates. The grid is NOT part of the drawing.
        """
        big = self.image.resize((self.size * scale, self.size * scale), Image.NEAREST)
        margin = 22
        out = Image.new("RGB", (big.width + margin, big.height + margin), "white")
        out.paste(big, (margin, margin))
        d = ImageDraw.Draw(out)
        font = ImageFont.load_default()
        for v in range(0, self.size + 1, step):
            p = margin + v * scale
            d.line([(p, margin), (p, out.height)], fill=(255, 0, 255), width=1)
            d.line([(margin, p), (out.width, p)], fill=(255, 0, 255), width=1)
            if v < self.size:
                d.text((p + 2, 4), str(v), fill="black", font=font)
                d.text((2, p + 2), str(v), fill="black", font=font)
        buf = io.BytesIO()
        out.save(buf, format="PNG")
        return buf.getvalue()
