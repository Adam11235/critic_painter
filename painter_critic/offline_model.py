"""A scripted stand-in model for OFFLINE smoke tests (``--offline``).

The Lehmus API is reachable only from the University network/VPN. This tiny
BaseLlm lets you check the whole ADK pipeline (loop, tools, callbacks, image
injection, round saving, exit_loop) without network access. It is NOT used in
a real run. It asserts that every request carries a PNG image part, which
verifies that both agents really receive the rendered canvas.
"""

from __future__ import annotations

import re
from typing import AsyncGenerator

from google.adk.models import BaseLlm, LlmRequest, LlmResponse
from google.genai import types

_PAINTER_SCRIPT = [
    [
        ("fill_background", {"color": "white"}),
        ("draw_gradient", {"x1": 0, "y1": 0, "x2": 199, "y2": 139, "top_color": "#ffb36b", "bottom_color": "#ffe3b0"}),
        ("draw_gradient", {"x1": 0, "y1": 140, "x2": 199, "y2": 199, "top_color": "#2b6ca3", "bottom_color": "#123b5e"}),
        ("draw_ellipse", {"center_x": 100, "center_y": 120, "radius_x": 28, "radius_y": 28, "fill_color": "#ff7a2f"}),
    ],
    [
        ("draw_polygon", {"points": "0,140 50,85 95,140", "fill_color": "#5b4a6b"}),
        ("draw_polygon", {"points": "110,140 165,75 199,115 199,140", "fill_color": "#4a3c5a"}),
        ("draw_line", {"points": "70,160 130,160", "color": "#ffb36b", "width": 3}),
    ],
    [
        ("spray_texture", {"center_x": 100, "center_y": 175, "radius": 30, "color": "#ffcf8a", "density": 2}),
        ("draw_polygon", {"points": "140,170 175,170 168,182 147,182", "fill_color": "#3b2a1a"}),
        ("draw_line", {"points": "157,170 157,140", "color": "#3b2a1a", "width": 2}),
    ],
]


def _has_image(req: LlmRequest) -> bool:
    return any(
        p.inline_data is not None and (p.inline_data.mime_type or "").startswith("image/")
        for c in req.contents for p in (c.parts or [])
    )


class OfflineScriptedLlm(BaseLlm):
    role: str = "painter"

    async def generate_content_async(
        self, llm_request: LlmRequest, stream: bool = False
    ) -> AsyncGenerator[LlmResponse, None]:
        assert _has_image(llm_request), f"{self.role}: no image in request!"
        system = str(llm_request.config.system_instruction or "")
        rnd = int(re.search(r"ROUND (\d+)", system).group(1))
        after_tools = any(p.function_response for c in llm_request.contents for p in (c.parts or []))

        if self.role == "painter":
            if not after_tools:
                script = _PAINTER_SCRIPT[min(rnd, len(_PAINTER_SCRIPT)) - 1]
                parts = [types.Part.from_function_call(name=n, args=a) for n, a in script]
            else:
                parts = [types.Part.from_text(text=f"- Round {rnd}: applied scripted strokes.")]
        else:  # critic
            if after_tools:
                return  # exit_loop uses skip_summarization; never reached
            stop = rnd >= 3
            text = (
                f"ROUND: {rnd}\nSCORE: {5 + rnd}\nWHAT WORKS:\n- composition\n"
                "WHAT TO CHANGE:\n- add detail\nNEXT STEPS FOR THE PAINTER:\n"
                "1. add mountains x=0-199, y=75-140\n"
                f"DECISION: {'STOP' if stop else 'CONTINUE'}"
            )
            parts = [types.Part.from_text(text=text)]
            if stop:
                parts.append(types.Part.from_function_call(name="exit_loop", args={}))
        yield LlmResponse(content=types.Content(role="model", parts=parts))
