"""LLM provider resolution for the OncoSplice Agent.

Reads ``LLM_MODEL`` from the environment (typically set in ``.env``) and
resolves it to a model string that ``deepagents.create_deep_agent`` accepts.

Format::

    LLM_MODEL=provider:model_name

Supported providers
-------------------
======== ====================== ========================
Alias    pip package            API-key env var
======== ====================== ========================
anthropic langchain-anthropic   ANTHROPIC_API_KEY
openai    langchain-openai      OPENAI_API_KEY
google    langchain-google-genai GOOGLE_API_KEY
groq      langchain-groq        GROQ_API_KEY
aws       langchain-aws         (boto3 credential chain)
ollama    langchain-ollama      (local — no key needed)
======== ====================== ========================
"""
from __future__ import annotations

import importlib
import os
import sys
from dataclasses import dataclass


DEFAULT_MODEL = "anthropic:claude-sonnet-4-6"


@dataclass(frozen=True)
class _Provider:
    init_key: str          # provider key that init_chat_model expects
    package: str           # pip install target
    import_name: str       # top-level Python module to probe
    env_vars: tuple[str, ...]  # API-key vars (empty for local providers)


PROVIDERS: dict[str, _Provider] = {
    "anthropic": _Provider(
        init_key="anthropic",
        package="langchain-anthropic",
        import_name="langchain_anthropic",
        env_vars=("ANTHROPIC_API_KEY",),
    ),
    "openai": _Provider(
        init_key="openai",
        package="langchain-openai",
        import_name="langchain_openai",
        env_vars=("OPENAI_API_KEY",),
    ),
    "google": _Provider(
        init_key="google_genai",
        package="langchain-google-genai",
        import_name="langchain_google_genai",
        env_vars=("GOOGLE_API_KEY",),
    ),
    "groq": _Provider(
        init_key="groq",
        package="langchain-groq",
        import_name="langchain_groq",
        env_vars=("GROQ_API_KEY",),
    ),
    "aws": _Provider(
        init_key="bedrock",
        package="langchain-aws",
        import_name="langchain_aws",
        env_vars=(),
    ),
    "ollama": _Provider(
        init_key="ollama",
        package="langchain-ollama",
        import_name="langchain_ollama",
        env_vars=(),
    ),
}

_SUPPORTED = ", ".join(sorted(PROVIDERS))


def resolve_model() -> str:
    """Return the ``provider:model`` string for ``create_deep_agent``.

    Reads ``LLM_MODEL`` from the environment.  Falls back to
    ``DEFAULT_MODEL`` when the variable is unset or empty.

    Raises ``SystemExit`` with a human-readable message when:
    * the format is wrong (missing ``:``)
    * the provider is not in :data:`PROVIDERS`
    * the required LangChain integration package is not installed
    """
    raw = os.environ.get("LLM_MODEL", "").strip()
    if not raw:
        return DEFAULT_MODEL

    if ":" not in raw:
        _die(
            f"LLM_MODEL={raw!r} is missing the provider prefix.\n"
            f"Expected format: provider:model_name\n"
            f"Example: anthropic:claude-sonnet-4-6\n"
            f"Supported providers: {_SUPPORTED}"
        )

    provider, model_name = raw.split(":", 1)
    provider = provider.strip().lower()
    model_name = model_name.strip()

    if not model_name:
        _die(
            f"LLM_MODEL={raw!r} has an empty model name after the colon.\n"
            f"Example: {provider}:my-model-id"
        )

    if provider not in PROVIDERS:
        _die(
            f"Unknown provider {provider!r} in LLM_MODEL.\n"
            f"Supported providers: {_SUPPORTED}"
        )

    info = PROVIDERS[provider]

    try:
        importlib.import_module(info.import_name)
    except ImportError:
        _die(
            f"Provider {provider!r} requires package {info.package!r} "
            f"which is not installed.\n"
            f"Install it with:  pip install {info.package}"
        )

    for var in info.env_vars:
        if not os.environ.get(var):
            print(
                f"WARNING: LLM_MODEL uses provider {provider!r} "
                f"but {var} is not set in the environment.",
                file=sys.stderr,
            )

    return f"{info.init_key}:{model_name}"


def _die(msg: str) -> None:
    print(f"\nLLM_MODEL configuration error:\n{msg}\n", file=sys.stderr)
    raise SystemExit(1)
