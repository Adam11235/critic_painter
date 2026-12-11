"""Painter and Critic agents and the LoopAgent that orchestrates them.

Pattern: "generator–critic" (a.k.a. iterative refinement) loop.

    LoopAgent(max_iterations=30)
      ├── painter  (LlmAgent + drawing tools, sees the canvas)
      └── critic   (LlmAgent + exit_loop, sees the saved round image)

Images reach the model through ``before_model_callback``s that append a
``types.Part`` with ``inline_data`` (PNG bytes) to the outgoing LlmRequest.
LiteLLM turns that into an OpenAI ``image_url`` content block, so the Gemma
model genuinely *looks* at the drawing. Images are added to the request only
(not to the session history), so they never pile up across rounds.
"""

from __future__ import annotations

import logging
import warnings
from pathlib import Path

from google.adk.agents import LlmAgent, LoopAgent
from google.adk.agents.callback_context import CallbackContext
from google.adk.agents.readonly_context import ReadonlyContext
from google.adk.models import BaseLlm, LlmRequest
from google.adk.tools import exit_loop
from google.adk.tools.base_tool import BaseTool
from google.adk.tools.tool_context import ToolContext
from google.genai import types

from .tools import CANVAS, OPS_PER_ROUND, PAINTER_TOOLS, STATE_OPS

log = logging.getLogger("painter_critic")

# Session-state keys
S_SUBJECT = "subject"
S_ROUND = "round"
S_CRITIQUE = "critique"
S_IMAGE = "last_image_path"
S_OUT_DIR = "output_dir"
S_MIN_ROUNDS = "min_rounds"


# ---------------------------------------------------------------------------
# Instructions (InstructionProviders, so literal braces are never templated)
# ---------------------------------------------------------------------------
def painter_instruction(ctx: ReadonlyContext) -> str:
    s = ctx.state
    rnd = s.get(S_ROUND, 1)
    critique = s.get(S_CRITIQUE)
    feedback = (
        "This is the FIRST round: there is no feedback yet. Lay down the whole "
        "composition (background, main shapes, big colour areas) so the subject "
        "is already recognisable after this round."
        if not critique
        else "The art critic reviewed your previous round. Their feedback is below. "
        "Address the 'WHAT TO CHANGE' and 'NEXT STEPS' items first, in order of "
        "importance, while preserving what already works.\n"
        "----- CRITIC FEEDBACK -----\n"
        f"{critique}\n"
        "---------------------------"
    )
    return f"""You are PAINTER, a digital artist who paints on a 200x200 pixel canvas by calling drawing tools.

SUBJECT TO PAINT:
{s.get(S_SUBJECT)}

YOU ARE IN ROUND {rnd}.
{feedback}

HOW YOU SEE THE CANVAS
- Before every decision you receive an image of the current canvas, enlarged 3x, with a magenta
  coordinate grid every 20 px labelled in canvas coordinates along the top (x) and left (y).
  The grid and labels are only a viewing aid; they are NOT part of the painting.
- Coordinates: (0,0) is the top-left corner, x grows to the right, y grows downwards, max is 199.
- After each batch of tool calls you get a fresh image. LOOK at it and check that each shape
  landed where you intended. Fix mistakes (undo_last, or paint over them) before moving on.

HOW TO PAINT
- Work from large to small: background -> big shapes -> medium details -> small details/texture.
- Prefer shapes that cover many pixels (gradients, polygons, ellipses, thick lines, spray texture).
- Colours: hex like '#4a7c2a' or CSS names like 'darkolivegreen'. Use several shades of a colour
  for light and shadow rather than one flat colour.
- Do NOT call fill_background after round 1 unless you deliberately want to restart from scratch.
- You may call several tools in one step. You have at most {OPS_PER_ROUND} drawing operations
  this round; aim for roughly 8-20 purposeful ones.

FINISHING THE ROUND
When you are done for this round, stop calling tools and reply with a short plain-text summary
(3-6 bullet points): what you drew or changed this round and which critic points you addressed.
"""


def critic_instruction(ctx: ReadonlyContext) -> str:
    s = ctx.state
    rnd = s.get(S_ROUND, 1)
    prev = s.get(S_CRITIQUE)
    min_rounds = s.get(S_MIN_ROUNDS, 3)
    prev_block = (
        f"\nYOUR FEEDBACK FROM THE PREVIOUS ROUND (check whether it was addressed):\n{prev}\n"
        if prev
        else ""
    )
    return f"""You are CRITIC, an experienced and demanding art teacher. You evaluate a digital painting
(200x200 pixels) made by a painter agent who draws with simple shape tools (rectangles, ellipses,
polygons, lines, gradients, flood fill, spray texture).

THE PAINTER WAS ASKED TO PAINT:
{s.get(S_SUBJECT)}

This is the image produced in ROUND {rnd}. You receive the actual rendered PNG. Base your judgement
ONLY on what you SEE in the image, not on the painter's own description of what it did.
{prev_block}
Coordinates: (0,0) is top-left, x to the right, y downwards, 0-199. Refer to locations with
approximate coordinates or regions (e.g. "the tree crown around x=40-80, y=30-70").

Respond in EXACTLY this format:

ROUND: {rnd}
SCORE: <integer 1-10 for how well the image depicts the subject>
WHAT WORKS:
- <2-4 bullet points>
WHAT TO CHANGE:
- <2-5 bullet points, most important first: missing elements, wrong proportions/placement,
  colours, lack of depth/shading, messy areas>
NEXT STEPS FOR THE PAINTER:
1. <concrete instruction with location, size and colour, e.g. "add a dark brown door
   rectangle x=90-110, y=150-185">
2. ...
(3-6 steps; each step must be doable with the painter's tools)
DECISION: CONTINUE or STOP

STOPPING RULE
- Choose STOP only if SCORE >= 8, every required element of the subject is clearly present,
  and another round would bring only marginal improvement. Never stop before round {min_rounds}.
- To stop: first write the full review above with "DECISION: STOP", then call the exit_loop tool.
- To continue: write the review with "DECISION: CONTINUE" and do NOT call any tool.
"""


# ---------------------------------------------------------------------------
# Callbacks
# ---------------------------------------------------------------------------
def _attach_image(llm_request: LlmRequest, text: str, png: bytes) -> None:
    """Add a caption + PNG image part to the outgoing request (not the session).

    If the request already ends with a plain user message, the image is
    merged into it, so roles keep alternating (some chat templates, e.g.
    Gemma's, reject two consecutive user turns). After a tool result a new
    user message is appended, which is valid in the OpenAI format.
    """
    parts = [
        types.Part.from_text(text=text),
        types.Part(inline_data=types.Blob(mime_type="image/png", data=png)),
    ]
    last = llm_request.contents[-1] if llm_request.contents else None
    if (
        last is not None
        and last.role == "user"
        and not any(p.function_response for p in (last.parts or []))
    ):
        # copy, so the stored session event is not modified
        llm_request.contents[-1] = types.Content(role="user", parts=list(last.parts or []) + parts)
    else:
        llm_request.contents.append(types.Content(role="user", parts=parts))


def painter_before_agent(callback_context: CallbackContext):
    """Start of a round: bump the round counter and reset the op budget."""
    st = callback_context.state
    st[S_ROUND] = st.get(S_ROUND, 0) + 1
    st[STATE_OPS] = 0
    log.info("===== ROUND %d =====", st[S_ROUND])
    return None


def painter_before_model(callback_context: CallbackContext, llm_request: LlmRequest):
    """Let the Painter SEE the canvas before every model call."""
    st = callback_context.state
    used = st.get(STATE_OPS, 0)
    _attach_image(
            llm_request,
            f"[Canvas view] Current canvas in round {st.get(S_ROUND)} after "
            f"{used} drawing operation(s) this round ({OPS_PER_ROUND - used} left). "
            "Enlarged 3x with a coordinate grid (grid is not part of the painting).",
            CANVAS.gridded_png_bytes(),
    )
    return None


def painter_after_agent(callback_context: CallbackContext):
    """End of the Painter's turn: save this round's image to round_NNN.png."""
    st = callback_context.state
    out_dir = Path(st.get(S_OUT_DIR, "output"))
    path = out_dir / f"round_{st[S_ROUND]:03d}.png"
    CANVAS.save(path)
    st[S_IMAGE] = str(path)
    log.info("saved %s", path)
    return None


def critic_before_model(callback_context: CallbackContext, llm_request: LlmRequest):
    """Give the Critic the actual saved PNG of this round."""
    st = callback_context.state
    path = Path(st[S_IMAGE])
    _attach_image(
            llm_request,
            f"[Round {st.get(S_ROUND)} image: {path.name}, 200x200 px] "
            "Evaluate this image now.",
            path.read_bytes(),
    )
    return None


def critic_before_tool(tool: BaseTool, args: dict, tool_context: ToolContext):
    """Guard: refuse exit_loop before the configured minimum number of rounds."""
    if tool.name == "exit_loop":
        st = tool_context.state
        if st.get(S_ROUND, 1) < st.get(S_MIN_ROUNDS, 3):
            return {
                "status": "refused",
                "message": f"Too early to stop: at least {st.get(S_MIN_ROUNDS, 3)} rounds are required. "
                "Give your review with DECISION: CONTINUE instead.",
            }
        tool_context.state["stopped_by_critic_at_round"] = tool_context.state.get(S_ROUND)
    return None


def critic_after_agent(callback_context: CallbackContext):
    """Fallback for weak tool-callers: honour a written "DECISION: STOP".

    The primary stop signal is the critic calling ADK's built-in ``exit_loop``
    tool. Smaller models sometimes write "DECISION: STOP" but forget the tool
    call; in that case we raise the very same ``escalate`` action that
    exit_loop raises, so the LoopAgent ends. The decision is still the
    critic's own.
    """
    st = callback_context.state
    text = (st.get(S_CRITIQUE) or "").upper().replace("*", "")
    if "DECISION: STOP" in text and st.get(S_ROUND, 1) >= st.get(S_MIN_ROUNDS, 3):
        st["stopped_by_critic_at_round"] = st.get(S_ROUND)
        callback_context.actions.escalate = True
        log.info("critic decided to STOP at round %s", st.get(S_ROUND))
    return None


# ---------------------------------------------------------------------------
# Agent factory
# ---------------------------------------------------------------------------
def build_root_agent(painter_model: BaseLlm, critic_model: BaseLlm, max_rounds: int = 30) -> LoopAgent:
    painter = LlmAgent(
        name="painter",
        model=painter_model,
        description="Paints the subject on a 200x200 canvas using drawing tools.",
        instruction=painter_instruction,
        tools=PAINTER_TOOLS,
        # Only the current turn (critic feedback + own tool calls) is sent;
        # long-term memory lives in the canvas itself and in session state.
        include_contents="none",
        before_agent_callback=painter_before_agent,
        before_model_callback=painter_before_model,
        after_agent_callback=painter_after_agent,
        output_key="painter_summary",
    )

    critic = LlmAgent(
        name="critic",
        model=critic_model,
        description="Visually evaluates the round image and gives actionable feedback, or stops the loop.",
        instruction=critic_instruction,
        tools=[exit_loop],
        include_contents="none",
        before_model_callback=critic_before_model,
        before_tool_callback=critic_before_tool,
        after_agent_callback=critic_after_agent,
        output_key=S_CRITIQUE,
    )

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        return LoopAgent(
            name="painting_studio",
            description="Painter/Critic refinement loop: one iteration = one round.",
            sub_agents=[painter, critic],
            max_iterations=max_rounds,
        )
