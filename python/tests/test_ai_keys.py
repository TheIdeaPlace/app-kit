"""ai.keys: Image Description Toolkit's lookup order, with a fake store and fake sources."""
import pytest

from theideaplace_appkit.ai import keys

FAKE_ANTHROPIC = "sk-ant-test-0000000000000000000000000000"
FAKE_OPENAI = "sk-proj-test0000000000000000000000000000"


class FakeStore:
    def __init__(self, items=None, broken=False):
        self.items = dict(items or {})
        self.broken = broken
        self.loaded = []

    def load(self, name):
        self.loaded.append(name)
        if self.broken:
            raise OSError("store exploded")
        return self.items.get(name)

    def save(self, name, value):
        self.items[name] = value

    def delete(self, name):
        return self.items.pop(name, None) is not None


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch):
    for var in keys.ENV_VARS.values():
        monkeypatch.delenv(var, raising=False)


# -- Which providers need a key --------------------------------------------------------------

@pytest.mark.parametrize("provider", ["ollama", "claude-code", "apple", "mlx", "windows-ai",
                                      "ollama cloud", "", None, "unknown"])
def test_providers_needing_no_key(provider):
    assert not keys.requires_api_key(provider)
    assert keys.resolve_api_key(provider, FakeStore({"claude": "x"})) is None
    assert keys.key_source(provider) is None


@pytest.mark.parametrize("provider", ["anthropic", "claude", "Claude", " ANTHROPIC ", "openai",
                                      "OpenAI", "open ai", "ollama-cloud", "ollama.com",
                                      "meta", "muse", "Muse"])
def test_providers_needing_a_key(provider):
    assert keys.requires_api_key(provider)


def test_meta_reads_model_api_key_and_its_entry(monkeypatch):
    monkeypatch.setenv("MODEL_API_KEY", "from-env")
    store = FakeStore({"muse": "from-store"})
    assert keys.resolve_api_key("muse", store) == "from-env"
    monkeypatch.delenv("MODEL_API_KEY")
    assert keys.resolve_api_key("meta", store) == "from-store"
    assert keys.key_source("muse", store) == "credential store"


def test_meta_key_shape():
    assert keys.looks_like_key("meta", "LLM_4691303784484320_abcdef123456")
    assert keys.looks_like_key("muse", "LLM|1839684527616160|secretsecret")
    for text in ("", "LLM_", "LLM_short", "sk-ant-api03-aaaaaaaaaaaaaaaaaaaa", None):
        assert not keys.looks_like_key("meta", text)


@pytest.mark.parametrize("spelling, name", [("Claude", "anthropic"), ("anthropic", "anthropic"),
                                            ("OPENAI", "openai"), ("ollama.com", "ollama-cloud"),
                                            ("Ollama", "ollama")])
def test_canonical(spelling, name):
    assert keys.canonical(spelling) == name


def test_env_var_names_are_image_description_toolkits():
    assert keys.ENV_VARS == {"anthropic": "ANTHROPIC_API_KEY", "openai": "OPENAI_API_KEY",
                             "ollama-cloud": "OLLAMA_API_KEY", "meta": "MODEL_API_KEY"}


def test_store_entries_are_image_description_toolkits():
    """IDT keeps its keys in Credential Manager as "Image Description Toolkit/claude",
    ".../openai", ".../ollama.com" and ".../muse"; these names keep them readable."""
    assert keys.STORE_ENTRIES == {"anthropic": "claude", "openai": "openai",
                                  "ollama-cloud": "ollama.com", "meta": "muse"}


# -- The order ------------------------------------------------------------------------------

def test_environment_is_first(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "from-env")
    store = FakeStore({"claude": "from-store"})
    assert keys.resolve_api_key("claude", store, [lambda p: "from-extra"]) == "from-env"
    assert keys.key_source("claude", store) == "environment"


def test_store_beats_extra_sources():
    store = FakeStore({"claude": "from-store"})
    assert keys.resolve_api_key("anthropic", store, [lambda p: "from-extra"]) == "from-store"
    assert keys.key_source("anthropic", store, [lambda p: "from-extra"]) == "credential store"
    assert store.loaded == ["claude", "claude"]


def test_extra_sources_in_order_and_given_the_canonical_name():
    seen = []

    def config(provider):
        seen.append(provider)
        return None

    def legacy(provider):
        seen.append(provider)
        return "from-legacy"

    assert keys.resolve_api_key("Claude", FakeStore(), [config, legacy]) == "from-legacy"
    assert seen == ["anthropic", "anthropic"]


@pytest.mark.parametrize("asked_for, config_key", [("claude", "claude"),
                                                   ("anthropic", "claude"),
                                                   ("ollama.com", "ollama.com"),
                                                   ("ollama-cloud", "ollama.com"),
                                                   ("openai", "openai")])
def test_a_source_keyed_by_image_description_toolkits_names(asked_for, config_key):
    """Sources get the canonical name; IDT's config file is keyed "claude" and "ollama.com",
    which STORE_ENTRIES gives."""
    config = {config_key: "from-config"}
    seen = []

    def idt_config(provider):
        seen.append(provider)
        return config.get(keys.STORE_ENTRIES[provider])

    assert keys.resolve_api_key(asked_for, None, [idt_config]) == "from-config"
    assert seen == [keys.canonical(asked_for)]


def test_extra_source_labels():
    sources = [("config file", lambda p: None), ("legacy file", lambda p: "k")]
    assert keys.key_source("openai", None, sources) == "legacy file"
    assert keys.key_source("openai", None, [lambda p: "k"]) == "other"

    def labelled(provider):
        return "k"
    labelled.source_name = "settings file"
    assert keys.key_source("openai", None, [labelled]) == "settings file"


def test_no_store_skips_it():
    assert keys.resolve_api_key("openai", None) is None
    assert keys.resolve_api_key("openai") is None
    assert keys.key_source("openai") is None


def test_openai_reads_its_own_variable_and_entry(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", FAKE_OPENAI)
    assert keys.resolve_api_key("openai") == FAKE_OPENAI
    assert keys.resolve_api_key("claude") is None
    monkeypatch.delenv("OPENAI_API_KEY")
    assert keys.resolve_api_key("openai", FakeStore({"openai": "s"})) == "s"


def test_ollama_cloud_reads_ollama_api_key_and_its_entry(monkeypatch):
    assert keys.resolve_api_key("ollama.com", FakeStore({"ollama.com": "s"})) == "s"
    monkeypatch.setenv("OLLAMA_API_KEY", "e")
    assert keys.resolve_api_key("ollama-cloud", FakeStore({"ollama.com": "s"})) == "e"


# -- What doesn't count as a key -----------------------------------------------------------

def test_blank_values_do_not_count(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "   ")
    store = FakeStore({"claude": "\n"})
    assert keys.resolve_api_key("claude", store, [lambda p: "", lambda p: "real"]) == "real"


def test_surrounding_whitespace_and_a_byte_order_mark_are_stripped(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "  key  \n")
    assert keys.resolve_api_key("claude") == "key"
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert keys.resolve_api_key("claude", None, [lambda p: "﻿key\r\n"]) == "key"


def test_a_source_that_returns_something_odd_is_skipped():
    assert keys.resolve_api_key("claude", None, [lambda p: 5, lambda p: b"bytes",
                                                 lambda p: "k"]) == "k"


def test_a_broken_store_or_source_does_not_hide_the_rest():
    def broken(provider):
        raise RuntimeError("config unreadable")
    store = FakeStore(broken=True)
    assert keys.resolve_api_key("claude", store, [broken, lambda p: "k"]) == "k"
    assert keys.key_source("claude", store, [broken, lambda p: "k"]) == "other"


def test_nothing_anywhere_is_none():
    assert keys.resolve_api_key("claude", FakeStore(), [lambda p: None]) is None
    assert keys.key_source("claude", FakeStore(), [lambda p: None]) is None


# -- Telling a key from other text (from The Chat Place's tests) ---------------------------

def test_anthropic_key_shape():
    assert keys.looks_like_key("anthropic", FAKE_ANTHROPIC)
    assert keys.looks_like_key("claude", "  " + FAKE_ANTHROPIC + "\n")
    for text in ("", "sk-ant-", "sk-ant-short", FAKE_OPENAI, FAKE_ANTHROPIC + " extra",
                 None, 5):
        assert not keys.looks_like_key("anthropic", text)


def test_openai_key_shape():
    for key in (FAKE_OPENAI, "sk-" + "a" * 40, "sk-svcacct-" + "b" * 30, "sk-admin-" + "c" * 30):
        assert keys.looks_like_key("openai", key)
    for text in ("", "sk-", "sk-short", FAKE_ANTHROPIC, FAKE_OPENAI + " x", None):
        assert not keys.looks_like_key("openai", text)


def test_ollama_cloud_key_shape_is_loose():
    assert keys.looks_like_key("ollama-cloud", "a1b2c3d4e5f6a7b8c9d0.e1f2")
    assert not keys.looks_like_key("ollama-cloud", "short")
    assert not keys.looks_like_key("ollama-cloud", "has a space in it, so no")


def test_no_key_shape_for_keyless_providers():
    assert not keys.looks_like_key("ollama", FAKE_OPENAI)


# -- Keeping a key --------------------------------------------------------------------------

def test_save_and_delete_use_the_entry_resolve_reads():
    store = FakeStore()
    keys.save_api_key(store, "Claude", "  " + FAKE_ANTHROPIC + "\n")
    assert store.items == {"claude": FAKE_ANTHROPIC}
    assert keys.resolve_api_key("anthropic", store) == FAKE_ANTHROPIC
    assert keys.delete_api_key(store, "anthropic") is True
    assert keys.delete_api_key(store, "anthropic") is False


@pytest.mark.parametrize("provider, key", [("ollama", "k"), ("claude", ""), ("claude", "  "),
                                           ("claude", None)])
def test_save_refuses_keyless_providers_and_empty_keys(provider, key):
    with pytest.raises(ValueError):
        keys.save_api_key(FakeStore(), provider, key)
