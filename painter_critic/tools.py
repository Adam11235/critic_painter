"""Drawing tools for the Painter agent.

Every tool draws *many* pixels at once (shapes, strokes, fills, textures) so
progress is visible after every call. Tools are plain Python functions; ADK
wraps them as FunctionTools and derives the JSON schema from the type hints
and docstrings, so the docstrings below are what the model actually reads.

All tools:
  * validate their inputs and return {"status": "error", ...} instead of
    raising, so the model can correct itself;
  * count against a per-round operation budget (keeps each round focused and
    bounded in cost);
  * report how many operations are left this round.
"""

from __future__ import annotations

from google.adk.tools.tool_context import ToolContext

from .canvas import CANVAS_SIZE, Canvas, parse_color

# The single canvas shared by all tools and callbacks of one run.
CANVAS = Canvas()

OPS_PER_ROUND = 30
STATE_OPS = "ops_this_round"


def _begin(tool_context: ToolContext) -> dict | None:
    used = tool_context.state.get(STATE_OPS, 0)
    if used >= OPS_PER_ROUND:
        return {
            "status": "error",
            "message": (
                f"Operation budget for this round ({OPS_PER_ROUND}) is used up. "
                "Stop calling tools and write your short round summary now."
            ),
        }
    CANVAS.checkpoint()
    return None


def _ok(tool_context: ToolContext, what: str) -> dict:
    used = tool_context.state.get(STATE_OPS, 0) + 1
    tool_context.state[STATE_OPS] = used
    return {
        "status": "ok",
        "result": what,
        "operations_left_this_round": OPS_PER_ROUND - used,
    }


def _err(e: Exception) -> dict:
    CANVAS.undo()  # drop the checkpoint taken in _begin
    return {"status": "error", "message": str(e)}


def _parse_points(points: str) -> list[tuple[int, int]]:
    """'10,20 30,40 50,60' -> [(10,20),(30,40),(50,60)]"""
    pts = []
    for tok in points.replace(";", " ").split():
        x, y = tok.split(",")
        pts.append((int(float(x)), int(float(y))))
    return pts


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
def fill_background(color: str, tool_context: ToolContext) -> dict:
    """Fills the WHOLE 200x200 canvas with one colour (erases everything).

    Use only at the very start, or to restart from scratch.

    Args:
      color: Colour as hex ('#87ceeb') or CSS name ('skyblue').
    """
    if (b := _begin(tool_context)) is not None:
        return b
    try:
        CANVAS.fill(parse_color(color))
    except Exception as e:  # noqa: BLE001
        return _err(e)
    return _ok(tool_context, f"canvas filled with {color}")


def draw_gradient(
    x1: int, y1: int, x2: int, y2: int, top_color: str, bottom_color: str,
    tool_context: ToolContext,
) -> dict:
    """Fills a rectangle with a vertical colour gradient (top to bottom).

    Great for skies, water and soft lighting.

    Args:
      x1: Left edge (0-199).
      y1: Top edge (0-199).
      x2: Right edge (0-199).
      y2: Bottom edge (0-199).
      top_color: Colour at the top edge (hex or CSS name).
      bottom_color: Colour at the bottom edge (hex or CSS name).
    """
    if (b := _begin(tool_context)) is not None:
        return b
    try:
        CANVAS.gradient(x1, y1, x2, y2, parse_color(top_color), parse_color(bottom_color))
    except Exception as e:  # noqa: BLE001
        return _err(e)
    return _ok(tool_context, f"gradient {top_color}->{bottom_color} in ({x1},{y1})-({x2},{y2})")


def draw_rectangle(
    x1: int, y1: int, x2: int, y2: int, fill_color: str,
    tool_context: ToolContext, outline_color: str = "", outline_width: int = 1,
) -> dict:
    """Draws an axis-aligned filled rectangle.

    Args:
      x1: Left edge (0-199).
      y1: Top edge (0-199).
      x2: Right edge (0-199).
      y2: Bottom edge (0-199).
      fill_color: Fill colour (hex or CSS name). Use "" for no fill.
      outline_color: Optional outline colour; "" for no outline.
      outline_width: Outline thickness in pixels (1-10).
    """
    if (b := _begin(tool_context)) is not None:
        return b
    try:
        CANVAS.rectangle(
            x1, y1, x2, y2,
            fill=parse_color(fill_color) if fill_color else None,
            outline=parse_color(outline_color) if outline_color else None,
            width=max(1, min(10, outline_width)),
        )
    except Exception as e:  # noqa: BLE001
        return _err(e)
    return _ok(tool_context, f"rectangle ({x1},{y1})-({x2},{y2})")


def draw_ellipse(
    center_x: int, center_y: int, radius_x: int, radius_y: int, fill_color: str,
    tool_context: ToolContext, outline_color: str = "", outline_width: int = 1,
) -> dict:
    """Draws a filled ellipse or circle (radius_x == radius_y gives a circle).

    Args:
      center_x: Centre x (0-199).
      center_y: Centre y (0-199).
      radius_x: Horizontal radius in pixels.
      radius_y: Vertical radius in pixels.
      fill_color: Fill colour (hex or CSS name). Use "" for no fill.
      outline_color: Optional outline colour; "" for no outline.
      outline_width: Outline thickness in pixels (1-10).
    """
    if (b := _begin(tool_context)) is not None:
        return b
    try:
        if radius_x <= 0 or radius_y <= 0:
            raise ValueError("radii must be positive")
        CANVAS.ellipse(
            center_x, center_y, radius_x, radius_y,
            fill=parse_color(fill_color) if fill_color else None,
            outline=parse_color(outline_color) if outline_color else None,
            width=max(1, min(10, outline_width)),
        )
    except Exception as e:  # noqa: BLE001
        return _err(e)
    return _ok(tool_context, f"ellipse at ({center_x},{center_y}) r=({radius_x},{radius_y})")


def draw_polygon(
    points: str, fill_color: str, tool_context: ToolContext,
    outline_color: str = "", outline_width: int = 1,
) -> dict:
    """Draws a filled polygon (triangles, roofs, mountains, leaves, ...).

    Args:
      points: At least 3 vertices as "x,y" pairs separated by spaces,
        e.g. "100,20 160,120 40,120".
      fill_color: Fill colour (hex or CSS name). Use "" for no fill.
      outline_color: Optional outline colour; "" for no outline.
      outline_width: Outline thickness in pixels (1-10).
    """
    if (b := _begin(tool_context)) is not None:
        return b
    try:
        pts = _parse_points(points)
        if len(pts) < 3:
            raise ValueError("a polygon needs at least 3 points")
        CANVAS.polygon(
            pts,
            fill=parse_color(fill_color) if fill_color else None,
            outline=parse_color(outline_color) if outline_color else None,
            width=max(1, min(10, outline_width)),
        )
    except Exception as e:  # noqa: BLE001
        return _err(e)
    return _ok(tool_context, f"polygon with {len(pts)} vertices")


def draw_line(points: str, color: str, width: int, tool_context: ToolContext) -> dict:
    """Draws a thick stroke through 2 or more points (a polyline).

    Use it for outlines, branches, stems, horizons, whiskers, etc.

    Args:
      points: 2 or more "x,y" pairs separated by spaces, e.g. "10,150 60,140 120,150".
      color: Stroke colour (hex or CSS name).
      width: Stroke width in pixels (1-20).
    """
    if (b := _begin(tool_context)) is not None:
        return b
    try:
        pts = _parse_points(points)
        if len(pts) < 2:
            raise ValueError("a line needs at least 2 points")
        CANVAS.line(pts, parse_color(color), width=max(1, min(20, width)))
    except Exception as e:  # noqa: BLE001
        return _err(e)
    return _ok(tool_context, f"line through {len(pts)} points")


def flood_fill(x: int, y: int, color: str, tool_context: ToolContext, tolerance: int = 20) -> dict:
    """Paint-bucket: fills the connected region of similar colour that contains (x, y).

    Args:
      x: Seed x (0-199).
      y: Seed y (0-199).
      color: New colour (hex or CSS name).
      tolerance: How different a neighbouring colour may be and still be filled (0-100).
    """
    if (b := _begin(tool_context)) is not None:
        return b
    try:
        CANVAS.flood_fill(x, y, parse_color(color), tolerance=max(0, min(100, tolerance)))
    except Exception as e:  # noqa: BLE001
        return _err(e)
    return _ok(tool_context, f"flood fill from ({x},{y})")


def spray_texture(
    center_x: int, center_y: int, radius: int, color: str, density: int,
    tool_context: ToolContext,
) -> dict:
    """Airbrush: scatters many single-pixel dots inside a circle.

    Use for foliage, grass, snow, stars, fur or shading texture.

    Args:
      center_x: Centre x (0-199).
      center_y: Centre y (0-199).
      radius: Spray radius in pixels (1-60).
      color: Dot colour (hex or CSS name).
      density: 1 (sparse) to 10 (almost solid).
    """
    if (b := _begin(tool_context)) is not None:
        return b
    try:
        n = CANVAS.spray(
            center_x, center_y, max(1, min(60, radius)), parse_color(color),
            max(1, min(10, density)),
        )
    except Exception as e:  # noqa: BLE001
        return _err(e)
    return _ok(tool_context, f"sprayed {n} pixels around ({center_x},{center_y})")


def undo_last(tool_context: ToolContext) -> dict:
    """Reverts the most recent drawing operation (can be called repeatedly)."""
    if CANVAS.undo():
        return {"status": "ok", "result": "last operation undone"}
    return {"status": "error", "message": "nothing to undo"}


PAINTER_TOOLS = [
    fill_background,
    draw_gradient,
    draw_rectangle,
    draw_ellipse,
    draw_polygon,
    draw_line,
    flood_fill,
    spray_texture,
    undo_last,
]

__all__ = ["CANVAS", "CANVAS_SIZE", "OPS_PER_ROUND", "PAINTER_TOOLS", "STATE_OPS"]
