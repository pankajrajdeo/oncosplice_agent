"""Streaming helpers for the OncoSplice Agent.

Uses LangGraph's v2 streaming format with ``subgraphs=True`` so tokens,
tool calls, and tool results flow out in real time. Subgraph labelling
is kept generic — the current agent has no subagents, but the plumbing
still works transparently if one is added later.
"""
from __future__ import annotations

import sys
from typing import Any, Callable, Iterable, Iterator

# ANSI colours — disabled automatically when stdout isn't a TTY.
_IS_TTY = sys.stdout.isatty()


def _c(code: str, text: str) -> str:
    return f"\033[{code}m{text}\033[0m" if _IS_TTY else text


def _source_label(ns: Iterable[str]) -> str:
    """Return a short label for the agent that produced a streamed chunk."""
    for seg in ns:
        if seg.startswith("tools:"):
            return f"subagent[{seg.split(':', 1)[1][:8]}]"
    return "main"


def _extract_text(content: Any) -> str:
    """Pull plain text out of an AIMessageChunk's content.

    Anthropic streams content as a list of typed blocks:
        [{"type": "text", "text": "hello"}, {"type": "tool_use", ...}]
    Other providers may send a plain string. Handle both.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(block.get("text", ""))
            elif isinstance(block, str):
                parts.append(block)
        return "".join(parts)
    return ""


def stream_response(
    agent: Any,
    message: str,
    *,
    config: dict | None = None,
    on_token: Callable[[str, str], None] | None = None,
    show_tool_calls: bool = True,
    show_step_headers: bool = False,
) -> str:
    """Stream an agent response to stdout and return the final text.

    Args:
        agent: The compiled deep agent (from ``create_agent``).
        message: The user message text.
        config: Optional LangGraph config dict (for thread_id etc).
        on_token: Optional callback ``(source_label, token_text)`` invoked
            for every streamed AI content token. When provided, stdout
            printing is suppressed so the caller controls display.
        show_tool_calls: When True, print ``[tool] name(args)`` and its
            truncated result as tool calls fire.
        show_step_headers: When True, print ``>> main step: model_request``
            style lines from the ``updates`` stream. Off by default —
            the token stream is usually enough signal.

    Returns:
        The concatenated final-assistant text.
    """
    interesting_steps = {"model_request", "tools"}
    last_source = ""
    mid_line = False
    final_chunks: list[str] = []

    def _break_line() -> None:
        nonlocal mid_line
        if mid_line and on_token is None:
            print()
            mid_line = False

    stream = agent.stream(
        {"messages": [{"role": "user", "content": message}]},
        config=config or {},
        stream_mode=["updates", "messages", "custom"],
        subgraphs=True,
        version="v2",
    )

    for chunk in stream:
        ns = chunk.get("ns", ()) or ()
        source = _source_label(ns)
        ctype = chunk["type"]

        if ctype == "updates" and show_step_headers:
            for node_name in chunk["data"]:
                if node_name in interesting_steps:
                    _break_line()
                    print(_c("2;37", f">> {source} step: {node_name}"))

        elif ctype == "messages":
            token, _meta = chunk["data"]
            ttype = getattr(token, "type", None)
            tool_chunks = getattr(token, "tool_call_chunks", None)

            if show_tool_calls and tool_chunks:
                for tc in tool_chunks:
                    if tc.get("name"):
                        _break_line()
                        if on_token is None:
                            print(
                                _c("36", f"[{source}] → {tc['name']}("),
                                end="", flush=True,
                            )
                            mid_line = True
                    if tc.get("args") and on_token is None:
                        sys.stdout.write(_c("36", tc["args"]))
                        sys.stdout.flush()
                # Don't also treat this chunk as text.
                continue

            if ttype == "tool":
                if show_tool_calls:
                    _break_line()
                    preview = str(token.content).replace("\n", " ")
                    if len(preview) > 220:
                        preview = preview[:220] + "…"
                    if on_token is None:
                        print(_c("36", f")  ← {token.name}: {preview}"))
                continue

            # Streamed AI text content (AIMessageChunk or similar).
            text = _extract_text(getattr(token, "content", None))
            if not text:
                continue

            if on_token is not None:
                on_token(source, text)
            else:
                if source != last_source:
                    _break_line()
                    print(_c("1;32", f"\n[{source}] "), end="", flush=True)
                    last_source = source
                print(text, end="", flush=True)
                mid_line = True
            if source == "main":
                final_chunks.append(text)

        elif ctype == "custom":
            _break_line()
            if on_token is None:
                print(_c("35", f"[{source}] {chunk['data']}"))

    if on_token is None and mid_line:
        print()

    return "".join(final_chunks)


# ── Structured event generator ──────────────────────────────
# Emits one dict per semantic event. Frontends (Gradio, SSE, websockets)
# can consume these directly without having to parse the raw LangGraph
# chunk format themselves.

def stream_events(
    agent: Any,
    message: str,
    *,
    config: dict | None = None,
) -> Iterator[dict]:
    """Yield structured events for a single agent invocation.

    Event shapes:
        {"type": "tool_start", "source": ..., "name": str,
         "tool_call_id": str | None}
        {"type": "tool_args_delta", "source": ..., "args": str}
        {"type": "tool_result", "source": ..., "name": str, "content": str}
        {"type": "token", "source": ..., "text": str}
        {"type": "custom", "source": ..., "data": Any}

    ``source`` is "main" for the primary agent or
    "subagent[<tool_call_id8>]" for a deep-agent subagent.
    """
    for chunk in agent.stream(
        {"messages": [{"role": "user", "content": message}]},
        config=config or {},
        stream_mode=["messages", "custom"],
        subgraphs=True,
        version="v2",
    ):
        ns = chunk.get("ns", ()) or ()
        source = _source_label(ns)
        ctype = chunk["type"]

        if ctype == "custom":
            yield {"type": "custom", "source": source, "data": chunk["data"]}
            continue

        if ctype != "messages":
            continue

        token, _meta = chunk["data"]
        ttype = getattr(token, "type", None)
        tool_chunks = getattr(token, "tool_call_chunks", None)

        if tool_chunks:
            for tc in tool_chunks:
                if tc.get("name"):
                    yield {
                        "type": "tool_start",
                        "source": source,
                        "name": tc["name"],
                        "tool_call_id": tc.get("id"),
                    }
                if tc.get("args"):
                    yield {
                        "type": "tool_args_delta",
                        "source": source,
                        "args": tc["args"],
                    }
            continue

        if ttype == "tool":
            yield {
                "type": "tool_result",
                "source": source,
                "name": getattr(token, "name", ""),
                "content": str(token.content),
            }
            continue

        text = _extract_text(getattr(token, "content", None))
        if text:
            yield {"type": "token", "source": source, "text": text}
