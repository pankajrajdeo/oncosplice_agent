"""Gradio chat UI for the OncoSplice Agent.

Launch:
    python scripts/gradio_app.py           # http://127.0.0.1:7860
    python scripts/gradio_app.py --share   # public tunnel

Features
- Token-by-token streaming via ``oncosplice_agent.streaming.stream_events``.
- Live tool-call transcript (the agent's "reasoning trace") rendered in a
  collapsible ``<details>`` block that appears above the final answer.
- Per-browser-session conversation memory — the agent keeps context for
  as long as the browser tab stays open (cleared by the "Clear" button).
"""
from __future__ import annotations

import argparse
import sys
import uuid
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

import gradio as gr

from oncosplice_agent.agent import create_agent, CANCER_CODES, CANCER_NAMES
from oncosplice_agent.streaming import stream_events


# Build the agent once at import — creating the SQLDatabase pool and
# the Deep Agent is expensive relative to a single request.
AGENT = create_agent()


EXAMPLES = [
    "What cancers are available for analysis?",
    "How many splicing events are present for LUAD?",
    "How many subtypes are available for LUAD?",
    "What splicing events exist for TP53 in LUAD and which are poor prognosis?",
    "How many splicing junctions exist in the database?",
    "Rank the top cancers by number of significant TP53 splicing events.",
]


def _format_trace(trace: list[dict]) -> str:
    """Render the collected tool-call trace as collapsible markdown."""
    if not trace:
        return ""
    lines = ["<details><summary>🔧 tool trace</summary>\n"]
    for entry in trace:
        src = entry["source"]
        name = entry["name"]
        args = entry.get("args", "") or ""
        result = entry.get("result") or ""
        if len(result) > 600:
            result = result[:600] + "…"
        lines.append(
            f"\n**[{src}] `{name}`**\n\n"
            f"```json\n{args or '{}'}\n```\n\n"
            f"```\n{result}\n```\n"
        )
    lines.append("\n</details>\n\n")
    return "".join(lines)


def _ensure_session(state: dict | None) -> dict:
    if state is None or "thread_id" not in state:
        return {"thread_id": str(uuid.uuid4())}
    return state


def respond(message: str, history: list[dict], state: dict | None):
    """Streaming generator for the chatbot.

    Yields ``(history, state, textbox_update)`` tuples. ``history`` uses
    the OpenAI-style messages format that ``gr.Chatbot(type="messages")``
    expects.
    """
    if not message or not message.strip():
        yield history, state, gr.update()
        return

    state = _ensure_session(state)
    config = {"configurable": {"thread_id": state["thread_id"]}}

    # Post the user's turn immediately and clear the textbox.
    history = list(history) + [
        {"role": "user", "content": message},
        {"role": "assistant", "content": ""},
    ]
    yield history, state, gr.update(value="", interactive=False)

    trace: list[dict] = []
    answer_parts: list[str] = []

    def render() -> str:
        return _format_trace(trace) + "".join(answer_parts)

    try:
        for event in stream_events(AGENT, message, config=config):
            etype = event["type"]

            if etype == "tool_start":
                trace.append({
                    "source": event["source"],
                    "name": event["name"],
                    "args": "",
                    "result": None,
                })

            elif etype == "tool_args_delta":
                for entry in reversed(trace):
                    if entry["result"] is None:
                        entry["args"] += event["args"]
                        break

            elif etype == "tool_result":
                for entry in trace:
                    if entry["result"] is None and entry["name"] == event["name"]:
                        entry["result"] = event["content"]
                        break

            elif etype == "token":
                if event["source"] == "main":
                    answer_parts.append(event["text"])
                else:
                    if not trace or trace[-1].get("name") != "_subagent":
                        trace.append({
                            "source": event["source"],
                            "name": "_subagent",
                            "args": "",
                            "result": "",
                        })
                    trace[-1]["result"] = (trace[-1]["result"] or "") + event["text"]

            elif etype == "custom":
                trace.append({
                    "source": event["source"],
                    "name": "_custom_event",
                    "args": "",
                    "result": str(event["data"]),
                })

            history[-1]["content"] = render()
            yield history, state, gr.update()
    except Exception as err:  # surface backend errors in the chat
        history[-1]["content"] = (
            render()
            + f"\n\n> ⚠️ **Agent error:** `{type(err).__name__}: {err}`"
        )
        yield history, state, gr.update(interactive=True)
        return

    yield history, state, gr.update(interactive=True)


def build_ui() -> gr.Blocks:
    cohort_md = ", ".join(
        f"**{c}** ({CANCER_NAMES[c]})" for c in sorted(CANCER_CODES)
    )

    with gr.Blocks(title="OncoSplice Agent") as demo:
        gr.Markdown(
            "# OncoSplice Agent\n"
            "Ask questions about alternative splicing in TCGA + GTEx. "
            "The agent streams tokens live, and every database query it "
            "runs is shown in a collapsible **tool trace** at the top "
            "of each answer.\n\n"
            f"<details><summary>Available cohorts "
            f"({len(CANCER_CODES)})</summary>\n\n{cohort_md}\n\n</details>"
        )

        state = gr.State(value=None)

        chatbot = gr.Chatbot(
            height=560,
            avatar_images=(None, None),
        )

        with gr.Row():
            textbox = gr.Textbox(
                placeholder="e.g. What splicing events exist for TP53 in LUAD?",
                show_label=False,
                scale=7,
                autofocus=True,
            )
            submit_btn = gr.Button("Send", variant="primary", scale=1)
            clear_btn = gr.Button("Clear", scale=1)

        gr.Examples(
            examples=EXAMPLES,
            inputs=textbox,
            label="Try one of these:",
        )

        submit_btn.click(
            respond,
            inputs=[textbox, chatbot, state],
            outputs=[chatbot, state, textbox],
            concurrency_limit=4,
        )
        textbox.submit(
            respond,
            inputs=[textbox, chatbot, state],
            outputs=[chatbot, state, textbox],
            concurrency_limit=4,
        )

        def _clear() -> tuple[list, dict, gr.update]:
            return [], {"thread_id": str(uuid.uuid4())}, gr.update(value="")

        clear_btn.click(
            _clear, inputs=None, outputs=[chatbot, state, textbox], queue=False,
        )

    return demo


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--share", action="store_true",
                        help="Expose via Gradio's public tunnel.")
    parser.add_argument("--port", type=int, default=7860)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()

    demo = build_ui()
    demo.queue().launch(
        server_name=args.host,
        server_port=args.port,
        share=args.share,
    )


if __name__ == "__main__":
    main()
