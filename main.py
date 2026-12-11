"""Run the Painter/Critic multi-agent drawing system.

    python main.py                       # real run against the Lehmus Gemma model
    python main.py --max-rounds 10       # fewer rounds
    python main.py --offline             # pipeline smoke test without network

The rounds are orchestrated entirely by ADK: ``runner.run_async`` is called
ONCE; the LoopAgent inside repeats Painter -> Critic until the Critic calls
``exit_loop`` or ``max_iterations`` (30) is reached. This script only streams
the resulting events to the console and to a log file.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import warnings
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

warnings.filterwarnings("ignore", category=DeprecationWarning)
warnings.filterwarnings("ignore", category=UserWarning)

from google.adk.agents.run_config import RunConfig  # noqa: E402
from google.adk.runners import InMemoryRunner  # noqa: E402
from google.genai import types  # noqa: E402

from painter_critic.agents import (  # noqa: E402
    S_MIN_ROUNDS, S_OUT_DIR, S_SUBJECT, build_root_agent,
)

APP_NAME = "painter_critic"
MODEL_ID = "openai/jwwqblcgkizlhxjjbkcp"
API_BASE = "https://api.lehmus-ai.oulu.fi/v1"

DEFAULT_SUBJECT = (
    "A cozy red wooden cabin with a white-framed window glowing warm yellow and a dark door, "
    "standing on a snowy hill at night. Behind it, a dark blue starry sky with a pale full moon "
    "in the upper right. Two dark green pine trees with snow on their branches flank the cabin, "
    "and grey smoke curls up from a stone chimney on the roof."
)


def make_models(offline: bool):
    if offline:
        from painter_critic.offline_model import OfflineScriptedLlm
        return (OfflineScriptedLlm(model="offline-painter", role="painter"),
                OfflineScriptedLlm(model="offline-critic", role="critic"))

    from google.adk.models.lite_llm import LiteLlm

    api_key = os.environ.get("LEHMUS_API_KEY")
    if not api_key:
        sys.exit("LEHMUS_API_KEY is not set. Copy .env.example to .env and fill in the key.")

    def model(temperature: float):
        return LiteLlm(
            model=MODEL_ID,
            api_base=API_BASE,
            api_key=api_key,
            temperature=temperature,
            timeout=300,
            num_retries=3,
        )

    # Painter: a bit of creativity. Critic: consistent, analytical.
    return model(0.6), model(0.2)


class ConversationLog:
    """Writes every agent message / tool call / tool result to console + file."""

    def __init__(self, path: Path):
        self.f = path.open("w", encoding="utf-8")

    def write(self, line: str = "") -> None:
        print(line, flush=True)
        self.f.write(line + "\n")
        self.f.flush()

    def event(self, ev) -> None:
        if ev.partial or not ev.content or not ev.content.parts:
            return
        for p in ev.content.parts:
            if p.text and p.text.strip() and not p.thought:
                self.write(f"\n[{ev.author.upper()}]\n{p.text.strip()}")
            elif p.function_call:
                args = json.dumps(dict(p.function_call.args or {}), ensure_ascii=False)
                self.write(f"[{ev.author}] -> {p.function_call.name}({args})")
            elif p.function_response:
                resp = json.dumps(p.function_response.response, ensure_ascii=False, default=str)
                self.write(f"[{ev.author}] <- {p.function_response.name}: {resp}")

    def close(self) -> None:
        self.f.close()


async def run(args) -> None:
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("round_*.png"):
        old.unlink()

    painter_model, critic_model = make_models(args.offline)
    root = build_root_agent(painter_model, critic_model, max_rounds=args.max_rounds)

    runner = InMemoryRunner(agent=root, app_name=APP_NAME)
    session = await runner.session_service.create_session(
        app_name=APP_NAME,
        user_id="student",
        state={S_SUBJECT: args.subject, S_OUT_DIR: str(out_dir), S_MIN_ROUNDS: args.min_rounds},
    )

    log = ConversationLog(out_dir / "conversation_log.md")
    log.write(f"# Painter / Critic conversation log ({datetime.now():%Y-%m-%d %H:%M})")
    log.write(f"Model: {'offline scripted stand-in' if args.offline else MODEL_ID}")
    log.write(f"Subject: {args.subject}")
    log.write(f"Max rounds: {args.max_rounds}, min rounds before stop: {args.min_rounds}\n")

    user_msg = types.Content(
        role="user",
        parts=[types.Part.from_text(text=f"Please paint this subject on the canvas: {args.subject}")],
    )
    log.write(f"[USER]\n{user_msg.parts[0].text}")

    current_round = 0
    # One single run: the LoopAgent drives all rounds.
    async for ev in runner.run_async(
        user_id=session.user_id,
        session_id=session.id,
        new_message=user_msg,
        run_config=RunConfig(max_llm_calls=3000),
    ):
        if ev.author == "painter" and ev.actions and ev.actions.state_delta.get("round"):
            current_round = ev.actions.state_delta["round"]
            log.write(f"\n{'=' * 30} ROUND {current_round} {'=' * 30}")
        log.event(ev)
        if ev.actions and ev.actions.state_delta.get("last_image_path"):
            log.write(f"[system] saved {ev.actions.state_delta['last_image_path']}")

    final = await runner.session_service.get_session(
        app_name=APP_NAME, user_id=session.user_id, session_id=session.id
    )
    rounds = final.state.get("round", 0)
    reason = ("the critic stopped the loop" if final.state.get("stopped_by_critic_at_round")
              else f"max rounds ({args.max_rounds}) reached")
    log.write(f"\n{'=' * 70}\nFinished after {rounds} round(s): {reason}.")
    log.write(f"Images: {out_dir}/round_001.png ... round_{rounds:03d}.png")
    log.close()


def main() -> None:
    load_dotenv()
    ap = argparse.ArgumentParser(description="ADK Painter/Critic multi-agent drawing loop")
    ap.add_argument("--subject", default=DEFAULT_SUBJECT, help="what to paint")
    ap.add_argument("--max-rounds", type=int, default=30, help="LoopAgent max_iterations (<=30)")
    ap.add_argument("--min-rounds", type=int, default=3, help="critic may not stop before this round")
    ap.add_argument("--out", default="output", help="directory for round_NNN.png and the log")
    ap.add_argument("--offline", action="store_true", help="scripted stand-in model, no network")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    args.max_rounds = max(1, min(30, args.max_rounds))
    args.min_rounds = max(1, min(args.min_rounds, args.max_rounds))
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    if not args.verbose:  # hide noisy telemetry warnings ("missing token usage metadata")
        logging.getLogger("google_adk").setLevel(logging.ERROR)
    asyncio.run(run(args))


if __name__ == "__main__":
    main()
