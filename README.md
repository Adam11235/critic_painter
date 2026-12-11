# Painter & Critic: a multi-agent drawing loop with Google ADK

Two ADK `LlmAgent`s work together on a 200×200 digital canvas. The **Painter** draws with
shape tools. The **Critic** looks at the rendered PNG and gives structured feedback, and it
decides when the picture is finished. Both agents use the multimodal Gemma 4 31B model on
Lehmus AI, connected through ADK's LiteLLM integration.

```
LoopAgent "painting_studio"  (max_iterations = 30, one iteration = one round)
 ├── painter : LlmAgent  tools = 9 drawing tools        sees: canvas (3× zoom + coordinate grid)
 └── critic  : LlmAgent  tools = [exit_loop] (built-in) sees: the saved round_NNN.png
```

## How to run

Requires Python 3.11 or newer and access to the University network or VPN (for the Lehmus API).

```bash
python3 -m venv .venv
source .venv/bin/activate            # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                 # then put your key in .env: LEHMUS_API_KEY=...
python main.py
```

Options:

| flag | default | meaning |
|---|---|---|
| `--subject "..."` | cabin scene (below) | what to paint |
| `--max-rounds N` | 30 | `LoopAgent.max_iterations` (capped at 30) |
| `--min-rounds N` | 3 | the Critic's `exit_loop` is refused before this round |
| `--out DIR` | `output` | where `round_001.png, round_002.png, …` and `conversation_log.md` go |
| `--offline` | off | test the whole pipeline with a scripted stand-in model, no network needed |
| `-v` | off | verbose ADK logging |

Output:

* `output/round_001.png`, `output/round_002.png`, …: the canvas after each Painter turn.
* `output/conversation_log.md`: the full conversation. It includes every Painter tool call
  and tool result, every Painter summary and every Critic review. The same text is printed
  to the console.

`python main.py --offline` needs no API access. It runs three rounds with a scripted model and
checks that every model request contains an image. Use it to confirm the installation works.

## Drawing subject (subject prompt)

> A cozy red wooden cabin with a white-framed window glowing warm yellow and a dark door,
> standing on a snowy hill at night. Behind it, a dark blue starry sky with a pale full moon
> in the upper right. Two dark green pine trees with snow on their branches flank the cabin,
> and grey smoke curls up from a stone chimney on the roof.

I picked this subject because it has a clear list of elements the Critic can check (cabin,
window, door, chimney, smoke, moon, stars, two trees, snow). It also fits well with shape
tools: rectangles, polygons, ellipses, a gradient sky and spray texture for stars and snow.
It still leaves room for improvement across rounds: shading, snow on branches, the window
glow and the smoke.

## Design decisions

### Pattern: generator–critic loop (iterative refinement) with `LoopAgent`

The task is a two-step cycle that repeats until a quality bar is met. That is ADK's
"iterative refinement / generator–critic" pattern, and `LoopAgent([painter, critic])` fits it
exactly:

* **One `LoopAgent` iteration is one round:** the Painter step, then the Critic step.
* **The loop stops** when the Critic calls ADK's built-in **`exit_loop`** tool, which sets
  `actions.escalate = True` and makes `LoopAgent` stop. It also stops at
  **`max_iterations=30`**.
* **The framework drives the rounds.** `main.py` calls `runner.run_async(...)` once and only
  prints the events it streams back. There is no Python `for` loop over rounds or agents.
* `LoopAgent` prints a `DeprecationWarning` in ADK 2.14.1. The assignment allows it, and the
  warning is suppressed.

Extra safeguards, all still driven by the Critic:

* `critic_before_tool` refuses `exit_loop` before `--min-rounds` (default 3). This stops the
  Critic from approving a rough first sketch.
* `critic_after_agent` covers a common failure of smaller models: they write
  "DECISION: STOP" but never emit the tool call. In that case the callback raises the same
  `escalate` action that `exit_loop` raises. The stop decision still comes from the Critic.

### Both agents see the image (multimodal)

Each agent has a `before_model_callback` that adds a `google.genai.types.Part` with
`inline_data` (PNG bytes) to the outgoing `LlmRequest`. LiteLLM converts that part to an
OpenAI `image_url` content block. I checked the requests ADK actually sends: every Painter
and Critic call carries an image.

* **Painter:** gets a fresh view of the canvas before every model call, including after each
  batch of tool calls. That way it checks where its shapes landed instead of guessing. The
  view is enlarged 3× and has a magenta grid every 20 px, labelled in canvas coordinates.
  Small models are much better at placing shapes when they can read coordinates off the image.
  The instructions say the grid is only a viewing aid.
* **Critic:** gets the actual saved `round_NNN.png` file, with no grid and no edits. It is told
  to judge only what it sees, not the Painter's description of its work.
* Images go only into the request, never into session history. Each call carries exactly one
  current image, and old images do not pile up across 30 rounds.
* When the request already ends with a user message, the image is merged into it. This keeps
  user and assistant turns alternating, which some chat templates (for example Gemma's)
  require.

### Passing feedback, and keeping context small

* The Critic writes its review to session state with `output_key="critique"`. The Painter's
  instruction is an `InstructionProvider` that inserts the latest critique, the subject and the
  round number.
* Both agents use `include_contents="none"`. They see only the current turn, not 30 rounds of
  history. The Painter's memory is the canvas itself (which it sees) plus the latest critique.
  The Critic also gets its own previous review, so it can check whether the Painter acted on it.
* The Critic must answer in a fixed format: `SCORE`, `WHAT WORKS`, `WHAT TO CHANGE`,
  `NEXT STEPS FOR THE PAINTER` (concrete steps with coordinates and colours) and
  `DECISION: CONTINUE/STOP`. Each step has to be something the Painter's tools can actually do.

### Tools

There are nine tools, and each one changes many pixels per call, so every round shows visible
progress:

| tool | why |
|---|---|
| `fill_background` | start or restart the canvas |
| `draw_gradient` | skies, water, light; a lot of visual quality for one call |
| `draw_rectangle` | buildings, doors, windows |
| `draw_ellipse` | moon, sun, tree crowns, smoke puffs |
| `draw_polygon` | roofs, hills, pine trees; any custom shape |
| `draw_line` | thick polylines: outlines, branches, horizons |
| `flood_fill` | paint-bucket recolouring of a region |
| `spray_texture` | airbrush dots for stars, snow, foliage, texture |
| `undo_last` | lets the Painter fix a mistake it sees in the canvas view |

Design notes:

* Point lists are strings such as `"10,20 30,40 50,60"`. Nested-array JSON schemas are a common
  cause of broken tool calls with open models.
* Tools never raise errors. They return `{"status": "error", "message": ...}`, so the model can
  correct itself.
* Each round has a budget of 30 operations. Every tool result reports how many remain. This keeps
  rounds focused and limits cost.
* All tool arguments are required and simple: there are no optional parameters and no
  "empty string means none" values. An earlier version had optional `outline_color=""`
  arguments. Gemma kept producing broken JSON for them: the remaining arguments ended up inside
  that string (`"outline_color": "\"\"`,x1:0,y1:150,..."`), and ADK rejected the call.
* Each round has a hard limit of 10 Painter model calls (`before_model_callback`). Rejected
  calls never reach the tool, so they don't use up the operation budget. Without this limit,
  a model stuck repeating broken calls could stay in one round forever, which happened in a
  real test run. When the limit is reached, the callback returns a short text reply instead of
  calling the model. That ends the Painter's turn, and the loop continues normally.

### Files

```
main.py                        CLI, runner, conversation logging
painter_critic/canvas.py       Pillow canvas, PNG export, gridded view for the Painter
painter_critic/tools.py        the 9 Painter tools
painter_critic/agents.py       instructions, callbacks, LlmAgents, LoopAgent
painter_critic/offline_model.py scripted stand-in model for --offline smoke tests
```

## Observations on the Painter's output

*Fill this in after your run on the University network. The Lehmus API could not be reached
from the environment where this code was written, so no real-model results are included yet.*

* **Rounds run / why it stopped:** …
* **What went well:** (e.g. composition laid down in round 1; the Critic's coordinate-based
  steps were followed; the window glow and snow improved …)
* **What went wrong:** (e.g. misplaced shapes, the Painter repainting the background, the Critic
  repeating the same advice, the score plateauing …)
* **Progression:** round_001 → round_00N (paste a few thumbnails here)
