"""Finding a provider's API key, in Image Description Toolkit's order.

``resolve_api_key(provider, store, extra_sources)`` takes the first key it finds in:

1. the provider's environment variable (``ANTHROPIC_API_KEY``, ``OPENAI_API_KEY``,
   ``OLLAMA_API_KEY``, ``MODEL_API_KEY``);
2. the app's ``SecretStore``, under the entry name in ``STORE_ENTRIES``;
3. each of ``extra_sources`` in turn: callables the app passes for its own places, such as a
   settings file or an old key file. Each is called with one argument, this module's name for
   the provider ("anthropic", "openai" or "ollama-cloud", never an alias), and returns a key or
   None. A source keyed by Image Description Toolkit's names ("claude", "ollama.com") can look
   them up in ``STORE_ENTRIES``. Give one as a ``(label, callable)`` pair to have
   ``key_source`` name it.

Providers:

- ``"anthropic"`` (also ``"claude"``): Anthropic's API.
- ``"openai"`` (also ``"open ai"``).
- ``"ollama-cloud"`` (also ``"ollama.com"``): the API at ollama.com, which needs a key.
  Ollama on this computer, and Ollama's cloud models run through it, need none.
- ``"meta"`` (also ``"muse"``): Meta's Model API, which needs a key. The ``muse`` CLI on a
  Muse subscription needs none, and never reads this key.

Every other provider (``"ollama"``, ``"claude-code"``, ``"apple"`` and the rest) needs no key,
and ``resolve_api_key`` gives None for it, which isn't an error.

The store entry names are the ones Image Description Toolkit has always used ("claude",
"openai", "ollama.com"), so the keys it saved are found where they are.

Nothing here logs or prints a key, or any part of one.
"""
from __future__ import annotations

import os
import re
from typing import Callable, Iterable, Optional, Tuple, Union

__all__ = [
    "PROVIDERS",
    "ENV_VARS",
    "STORE_ENTRIES",
    "canonical",
    "requires_api_key",
    "resolve_api_key",
    "key_source",
    "looks_like_key",
    "save_api_key",
    "delete_api_key",
]

#: The providers that need a key, in the order a settings screen lists them.
PROVIDERS = ("anthropic", "openai", "ollama-cloud", "meta")

#: Provider -> its environment variable.
ENV_VARS = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "ollama-cloud": "OLLAMA_API_KEY",
    "meta": "MODEL_API_KEY",
}

#: Provider -> the name its key is kept under in a SecretStore. Image Description Toolkit's
#: names, so its saved keys are read as they are.
STORE_ENTRIES = {
    "anthropic": "claude",
    "openai": "openai",
    "ollama-cloud": "ollama.com",
    "meta": "muse",
}

_ALIASES = {
    "claude": "anthropic",
    "anthropic": "anthropic",
    "openai": "openai",
    "open ai": "openai",
    "open_ai": "openai",
    "ollama-cloud": "ollama-cloud",
    "ollama.com": "ollama-cloud",
    "ollama_com": "ollama-cloud",
    "meta": "meta",
    "muse": "meta",
    "meta ai": "meta",
}

ExtraSource = Union[Callable[[str], Optional[str]], Tuple[str, Callable[[str], Optional[str]]]]


def canonical(provider) -> str:
    """The provider's name as this module spells it ("claude" -> "anthropic"); any other name
    comes back lowercased and stripped."""
    key = (provider or "").strip().lower() if isinstance(provider, str) else ""
    return _ALIASES.get(key, key)


def requires_api_key(provider) -> bool:
    """Whether this provider can't work without an API key."""
    return canonical(provider) in ENV_VARS


def _clean(value) -> Optional[str]:
    if not isinstance(value, str):
        return None
    # utf-8-sig files and pasted text: a byte-order mark or spaces aren't part of a key.
    return value.strip().lstrip("﻿").strip() or None


def _sources(provider: str, store, extra_sources: Iterable[ExtraSource]):
    """(label, getter) for each place, in order."""
    var = ENV_VARS[provider]
    yield "environment", lambda: os.environ.get(var)
    if store is not None:
        yield "credential store", lambda: store.load(STORE_ENTRIES[provider])
    for source in extra_sources or ():
        if isinstance(source, tuple):
            label, fn = source
        else:
            label, fn = getattr(source, "source_name", "other"), source
        yield label, (lambda fn=fn: fn(provider))


def _first(provider, store, extra_sources) -> Tuple[Optional[str], Optional[str]]:
    name = canonical(provider)
    if name not in ENV_VARS:
        return None, None
    for label, get in _sources(name, store, extra_sources):
        try:
            value = _clean(get())
        except Exception:  # noqa: BLE001 - one broken place mustn't hide the others
            value = None
        if value:
            return value, label
    return None, None


def resolve_api_key(provider, store=None, extra_sources: Iterable[ExtraSource] = ()
                    ) -> Optional[str]:
    """The provider's API key, or None if there's none to find (always None for a provider
    that needs no key). ``store`` is a ``SecretStore``, or None to skip it."""
    return _first(provider, store, extra_sources)[0]


def key_source(provider, store=None, extra_sources: Iterable[ExtraSource] = ()
               ) -> Optional[str]:
    """Where ``resolve_api_key`` would find the key, for a settings screen: "environment",
    "credential store", an extra source's label ("other" when it has none), or None when
    there's no key. Takes the same arguments, so it can't give a different answer."""
    return _first(provider, store, extra_sources)[1]


# -- Telling a key from other text ----------------------------------------------------------

_SHAPES = {
    "anthropic": re.compile(r"sk-ant-[A-Za-z0-9_-]{20,300}"),
    "openai": re.compile(r"sk-(?!ant-)(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}"),
    # Ollama doesn't publish a shape for its keys: anything long enough, with no spaces.
    "ollama-cloud": re.compile(r"[A-Za-z0-9_.\-]{20,300}"),
    # Meta's keys start LLM_ (older ones LLM|<id>|<secret>).
    "meta": re.compile(r"LLM[_|][A-Za-z0-9_|.\-]{16,300}"),
}


def looks_like_key(provider, text) -> bool:
    """Whether pasted ``text`` has the shape of this provider's API key (surrounding spaces
    allowed). An Anthropic key starts ``sk-ant-``; an OpenAI key starts ``sk-`` and never
    ``sk-ant-``. False for a provider that takes no key."""
    shape = _SHAPES.get(canonical(provider))
    return bool(shape and isinstance(text, str) and shape.fullmatch(text.strip()))


# -- Keeping a key --------------------------------------------------------------------------

def _entry(provider) -> str:
    name = canonical(provider)
    if name not in STORE_ENTRIES:
        raise ValueError(f"{provider!r} doesn't take an API key.")
    return STORE_ENTRIES[name]


def save_api_key(store, provider, key: str) -> None:
    """Keep ``key`` for ``provider`` in ``store`` (a ``SecretStore``), under the name
    ``resolve_api_key`` looks for. Raises ``ValueError`` for a provider that takes no key or an
    empty key, and ``SecretStoreError`` if the store won't keep it. It doesn't check the key's
    shape: call ``looks_like_key`` first if the app wants that."""
    value = _clean(key)
    if not value:
        raise ValueError("There's no key to keep.")
    store.save(_entry(provider), value)


def delete_api_key(store, provider) -> bool:
    """Forget ``provider``'s key in ``store``. True if one was there."""
    return store.delete(_entry(provider))
