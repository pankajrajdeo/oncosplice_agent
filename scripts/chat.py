"""Interactive streaming chat with the OncoSplice Agent.

Usage:
    python scripts/chat.py                    # interactive
    python scripts/chat.py "your question"    # one-shot

Tokens from the main agent stream out as they're generated. Tool calls
and subagent activity are highlighted so you can see the agent's
reasoning in real time.
"""
from __future__ import annotations

import sys
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from oncosplice_agent.agent import create_agent
from oncosplice_agent.streaming import stream_response


def main() -> None:
    print("OncoSplice Agent — streaming chat (Ctrl-D / Ctrl-C to exit)")
    agent = create_agent()
    thread_id = str(uuid.uuid4())
    config = {"configurable": {"thread_id": thread_id}}

    # One-shot mode: join all CLI args as a single question and exit.
    if len(sys.argv) > 1:
        stream_response(agent, " ".join(sys.argv[1:]), config=config)
        return

    while True:
        try:
            prompt = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return
        if not prompt:
            continue
        if prompt.lower() in {":q", "exit", "quit"}:
            return
        stream_response(agent, prompt, config=config)


if __name__ == "__main__":
    main()
