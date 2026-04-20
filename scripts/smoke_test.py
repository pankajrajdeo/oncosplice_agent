"""Streaming smoke test for the OncoSplice Agent.

Runs the four canonical questions from Stuart's email against the live
Postgres DB + Anthropic API, with v2 subgraph streaming enabled so
tokens, tool calls, and tool results appear as they happen.

Invoke:
    python scripts/smoke_test.py
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from oncosplice_agent.agent import create_agent, CANCER_CODES
from oncosplice_agent.streaming import stream_response


QUESTIONS = [
    "What cancers are available for analysis?",
    "How many splicing events are present for LUAD?",
    "How many subtypes are available for LUAD?",
    "What splicing events exist for TP53 and which are poor prognosis?",
]


def main() -> None:
    print(f"Cohorts the Python layer exposes ({len(CANCER_CODES)}):",
          ", ".join(sorted(CANCER_CODES)))

    agent = create_agent()
    config = {"configurable": {"thread_id": "smoke"}}

    for q in QUESTIONS:
        print("\n" + "=" * 78)
        print(f"Q: {q}")
        print("-" * 78)
        stream_response(agent, q, config=config)
        print()


if __name__ == "__main__":
    main()
