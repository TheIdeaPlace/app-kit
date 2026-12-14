"""ai.secrets: the system's secret store, DPAPI files, scrubbing.

The round trip runs against the real store of whichever system the tests are on: Credential
Manager, the Keychain, or the Secret Service through secret-tool. It runs only with
APPKIT_REAL_SECRET_STORE=1, which CI sets (after giving macOS an unlocked keychain of its own and
Linux a keyring), and then a store that isn't there fails instead of skipping, so the real check
can't quietly stop running. Without it the real tests skip: on a Mac they can raise Keychain
prompts. Everything else uses fakes.
"""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from theideaplace_appkit.ai import secrets
from theideaplace_appkit.ai.secrets import SecretStore, SecretStoreError

FAKE_ANTHROPIC = "sk-ant-test-0000000000000000000000000000"
FAKE_OPENAI = "sk-proj-test0000000000000000000000000000"
REQUIRED = os.environ.get("APPKIT_REAL_SECRET_STORE") == "1"


@pytest.fixture
def real_store():
    if not REQUIRED:
        pytest.skip("Set APPKIT_REAL_SECRET_STORE=1 to test the real store.")
    store = SecretStore(f"app-kit tests {uuid.uuid4().hex[:12]}")
    if not store.available():
        pytest.fail(f"No {secrets.store_name()} on this machine, and CI needs one.")
    yield store
    for name in ("claude", "openai", "spaced name"):
        try:
            store.delete(name)
        except SecretStoreError:
            pass


# -- The real store ------------------------------------------------------------------------

def test_real_round_trip(real_store):
    assert real_store.load("claude") is None
    assert not real_store.has("claude")
    assert real_store.delete("claude") is False

    real_store.save("claude", FAKE_ANTHROPIC)
    assert real_store.load("claude") == FAKE_ANTHROPIC
    assert real_store.has("claude")

    real_store.save("claude", FAKE_ANTHROPIC + "X")          # replaces, doesn't add
    assert real_store.load("claude") == FAKE_ANTHROPIC + "X"

    assert real_store.delete("claude") is True
    assert real_store.load("claude") is None
    assert not real_store.has("claude")
    assert real_store.delete("claude") is False


def test_real_store_keeps_text_exactly(real_store):
    value = "  pass phrase with spaces, é and 中文  "
    real_store.save("spaced name", value)
    assert real_store.load("spaced name") == value


@pytest.mark.parametrize("value", ["你好", "中", "漢字", "é"])
def test_real_store_keeps_text_with_no_ascii(real_store, value):
    """Text with no ASCII can't be told apart by guessing (UTF-16LE "你好" is valid UTF-8);
    app-kit's own credentials say how they're written."""
    real_store.save("claude", value)
    assert real_store.load("claude") == value


def test_real_store_with_an_app_name_that_isnt_ascii():
    """secret-tool reads its arguments in the person's locale; "Café" must still be kept.
    With LC_ALL=C forced, as an earlier version did, this failed on Ubuntu CI: store and
    search both said "Invalid byte sequence in conversion input" (12/14/2026)."""
    if not REQUIRED:
        pytest.skip("Set APPKIT_REAL_SECRET_STORE=1 to test the real store.")
    store = SecretStore(f"app-kit tests Café {uuid.uuid4().hex[:12]}")
    try:
        store.save("claude", FAKE_ANTHROPIC)
        assert store.load("claude") == FAKE_ANTHROPIC
        assert store.has("claude")
    finally:
        assert store.delete("claude") is True
    assert store.load("claude") is None


def test_real_entries_are_separate(real_store):
    real_store.save("claude", FAKE_ANTHROPIC)
    real_store.save("openai", FAKE_OPENAI)
    other = SecretStore(real_store.app_name + " other")
    assert other.load("claude") is None
    assert real_store.load("openai") == FAKE_OPENAI
    real_store.delete("openai")
    assert real_store.load("claude") == FAKE_ANTHROPIC


@pytest.mark.skipif(sys.platform != "win32", reason="Credential Manager is Windows'")
def test_reads_a_key_written_the_way_image_description_toolkit_writes_it(real_store):
    """IDT writes target "<app>/<name>", generic, UTF-16LE, user "idt". Its saved keys must
    read back unchanged."""
    ctypes, advapi, CREDENTIAL = secrets._win_api()
    for blob in (FAKE_ANTHROPIC.encode("utf-16-le"), FAKE_ANTHROPIC.encode("utf-8")):
        buffer = ctypes.create_string_buffer(blob, len(blob))
        cred = CREDENTIAL()
        cred.Type = 1
        cred.TargetName = real_store.app_name + "/claude"
        cred.CredentialBlobSize = len(blob)
        cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
        cred.Persist = 2
        cred.UserName = "idt"
        assert advapi.CredWriteW(ctypes.byref(cred), 0)
        assert real_store.load("claude") == FAKE_ANTHROPIC
    assert real_store.target("claude") == real_store.app_name + "/claude"


@pytest.mark.skipif(sys.platform != "win32", reason="Credential Manager is Windows'")
def test_writes_the_user_name_it_is_given(real_store):
    store = SecretStore(real_store.app_name, user_name="idt")
    store.save("claude", FAKE_ANTHROPIC)
    ctypes, advapi, CREDENTIAL = secrets._win_api()
    pointer = ctypes.POINTER(CREDENTIAL)()
    assert advapi.CredReadW(store.target("claude"), 1, 0, ctypes.byref(pointer))
    try:
        assert pointer.contents.UserName == "idt"
        assert pointer.contents.Persist == 2
        assert pointer.contents.Comment == secrets._UTF16_MARK
    finally:
        advapi.CredFree(pointer)


@pytest.mark.skipif(sys.platform != "darwin", reason="the Keychain is the Mac's")
def test_keychain_item_has_the_service_and_account_idt_used(real_store):
    """IDT's keys are generic passwords with service = app name, account = name. Checked with
    the security tool, without -w, so nothing secret is printed."""
    real_store.save("claude", FAKE_ANTHROPIC)
    found = subprocess.run(["security", "find-generic-password", "-s", real_store.app_name,
                            "-a", "claude"], capture_output=True, text=True)
    assert found.returncode == 0
    assert FAKE_ANTHROPIC not in found.stdout + found.stderr


@pytest.mark.skipif(sys.platform != "darwin", reason="the Keychain is the Mac's")
def test_reads_a_key_the_security_tool_wrote(real_store):
    """IDT saved keys on a Mac with ``security add-generic-password``. -A lets any app read
    this one: an item IDT made trusts only the security tool, so the first read through the
    framework asks the person to allow it, which a test can't answer."""
    subprocess.run(["security", "add-generic-password", "-U", "-A", "-s", real_store.app_name,
                    "-a", "openai", "-w", FAKE_OPENAI], check=True, capture_output=True)
    assert real_store.load("openai") == FAKE_OPENAI


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="secret-tool is Linux's")
def test_secret_service_item_has_service_and_account_attributes(real_store):
    real_store.save("claude", FAKE_ANTHROPIC)
    found = subprocess.run(["secret-tool", "search", "service", real_store.app_name,
                            "account", "claude"], capture_output=True, text=True)
    assert found.returncode == 0
    assert "claude" in found.stdout + found.stderr


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="secret-tool is Linux's")
def test_secret_tool_search_lists_the_item_on_stdout(real_store):
    """has() and delete() count an item as found only by the "[/..." line on stdout, so check
    that's where the real secret-tool puts it. Only which stream holds what is reported, never
    the output: it includes the secret."""
    real_store.save("claude", FAKE_ANTHROPIC)
    done = secrets._secret_tool(["search", "service", real_store.app_name,
                                 "account", "claude"])
    out, err = done.stdout or b"", done.stderr or b""
    where = {name: {"item line": secrets._ITEM_LINE.search(text) is not None,
                    "attributes": b"attribute.account" in text}
             for name, text in (("stdout", out), ("stderr", err))}
    assert done.returncode == 0
    assert where["stdout"]["item line"], where
    assert not where["stderr"]["item line"], where
    assert real_store.has("claude")


# -- DPAPI files ------------------------------------------------------------------------------

@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows'")
def test_migrate_dpapi_file_reads_the_chat_places_old_key_file(tmp_path):
    path = tmp_path / "claude-api-key.dpapi"
    path.write_bytes(secrets._dpapi(FAKE_ANTHROPIC.encode("utf-8"), protect=True))
    assert FAKE_ANTHROPIC.encode() not in path.read_bytes()
    assert secrets.migrate_dpapi_file(path) == FAKE_ANTHROPIC
    assert secrets.migrate_dpapi_file(str(path)) == FAKE_ANTHROPIC
    assert path.exists()                                       # it only reads


@pytest.mark.skipif(sys.platform != "win32", reason="DPAPI is Windows'")
def test_migrate_dpapi_file_gives_none_for_damaged_or_empty_files(tmp_path):
    damaged = tmp_path / "damaged.dpapi"
    damaged.write_bytes(b"not protected data")
    empty = tmp_path / "empty.dpapi"
    empty.write_bytes(b"")
    assert secrets.migrate_dpapi_file(damaged) is None
    assert secrets.migrate_dpapi_file(empty) is None


def test_migrate_dpapi_file_gives_none_without_a_file(tmp_path):
    assert secrets.migrate_dpapi_file(tmp_path / "missing.dpapi") is None


def test_migrate_dpapi_file_gives_none_off_windows(tmp_path, monkeypatch):
    monkeypatch.setattr(secrets.sys, "platform", "linux")
    path = tmp_path / "x.dpapi"
    path.write_bytes(b"anything")
    assert secrets.migrate_dpapi_file(path) is None


# -- secret-tool, faked: the secret goes on stdin, never in argv ---------------------------

class FakeSecretTool:
    def __init__(self):
        self.items = {}
        self.calls = []
        self.fail_store = False
        self.fail = {}          # verb -> stderr, to fail that verb with
        self.timeouts = {}      # verb -> timeout it was called with

    def __call__(self, argv, input=None, capture_output=None, timeout=None, env=None):
        self.calls.append((list(argv), input))
        verb, rest = argv[1], argv[2:]
        self.timeouts[verb] = timeout
        if verb in self.fail:
            return subprocess.CompletedProcess(argv, 1, b"", self.fail[verb])
        if verb == "store":
            attrs = tuple(rest[2:])
            if self.fail_store:
                return subprocess.CompletedProcess(argv, 1, b"",
                                                   b"refused " + input)  # echoes the secret
            self.items[attrs] = input
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        attrs = tuple(rest)
        if verb == "lookup":
            if attrs in self.items:
                return subprocess.CompletedProcess(argv, 0, self.items[attrs], b"")
            return subprocess.CompletedProcess(argv, 1, b"", b"")
        if verb == "search":
            # Like secret-tool: exit 0 either way; an unlocked item's listing has its secret.
            if attrs in self.items:
                listing = b"[/org/freedesktop/secrets/collection/login/1]\nsecret = " + \
                    self.items[attrs] + b"\n"
                return subprocess.CompletedProcess(argv, 0, listing, b"")
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        if verb == "clear":
            # Like secret-tool: exit 1, saying nothing, when nothing matched.
            found = self.items.pop(attrs, None) is not None
            return subprocess.CompletedProcess(argv, 0 if found else 1, b"", b"")
        raise AssertionError(verb)


@pytest.fixture
def fake_tool(monkeypatch):
    tool = FakeSecretTool()
    monkeypatch.setattr(secrets.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(secrets.subprocess, "run", tool)
    return tool


def test_secret_tool_gets_the_secret_on_stdin_only(fake_tool):
    store = SecretStore("Test App", platform="linux")
    store.save("claude", FAKE_ANTHROPIC)
    assert store.load("claude") == FAKE_ANTHROPIC
    assert store.delete("claude") is True
    assert store.delete("claude") is False
    assert store.load("claude") is None
    for argv, _input in fake_tool.calls:
        assert not any(FAKE_ANTHROPIC in a for a in argv)
    store_argv, store_input = fake_tool.calls[0]
    assert store_argv[1:] == ["store", "--label", "Test App: claude",
                              "service", "Test App", "account", "claude"]
    assert store_input == FAKE_ANTHROPIC.encode()


def test_linux_has_searches_and_never_reads(fake_tool):
    store = SecretStore("Test App", platform="linux")
    assert not store.has("claude")
    store.save("claude", FAKE_ANTHROPIC)
    fake_tool.calls.clear()
    assert store.has("claude")
    assert [argv[1] for argv, _ in fake_tool.calls] == ["search"]
    assert fake_tool.timeouts["search"] == 5


def test_a_warning_on_stderr_is_not_an_item(monkeypatch):
    warning = b"(secret-tool:4242): GLib-GIO-WARNING **: couldn't connect to accessibility bus"

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 0, b"", warning)

    monkeypatch.setattr(secrets.shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(secrets.subprocess, "run", run)
    store = SecretStore("Test App", platform="linux")
    assert store.has("claude") is False
    assert secrets._linux_search("Test App", "claude", timeout=5) is False


def test_linux_delete_searches_then_always_clears(fake_tool):
    store = SecretStore("Test App", platform="linux")
    store.save("claude", FAKE_ANTHROPIC)
    fake_tool.calls.clear()
    assert store.delete("claude") is True
    assert [argv[1] for argv, _ in fake_tool.calls] == ["search", "clear"]
    fake_tool.calls.clear()
    assert store.delete("claude") is False
    assert [argv[1] for argv, _ in fake_tool.calls] == ["search", "clear"]


def test_linux_failures_with_a_message_are_errors_not_absence(fake_tool):
    store = SecretStore("Test App", platform="linux")
    store.save("claude", FAKE_ANTHROPIC)
    fake_tool.fail["search"] = b"Cannot autolaunch D-Bus without X11 $DISPLAY"
    with pytest.raises(SecretStoreError):
        store.delete("claude")
    assert store.has("claude") is False                 # has() never raises
    fake_tool.fail = {"lookup": b"The name org.freedesktop.secrets was not provided"}
    with pytest.raises(SecretStoreError):
        secrets._linux_read("Test App", "claude")
    assert store.load("claude") is None                 # load() never raises
    fake_tool.fail = {"clear": b"no"}
    with pytest.raises(SecretStoreError):
        store.delete("claude")
    # Found by the search, then a silent failure to clear it: still an error.
    fake_tool.fail = {"clear": b""}
    with pytest.raises(SecretStoreError):
        store.delete("claude")


def test_linux_waits_for_an_unlock_prompt(fake_tool):
    store = SecretStore("Test App", platform="linux")
    store.save("claude", FAKE_ANTHROPIC)
    store.load("claude")
    assert fake_tool.timeouts["store"] == fake_tool.timeouts["lookup"] == 120


def test_secret_tool_failure_never_repeats_a_key(fake_tool):
    fake_tool.fail_store = True
    store = SecretStore("Test App", platform="linux")
    with pytest.raises(SecretStoreError) as caught:
        store.save("claude", FAKE_ANTHROPIC)
    assert FAKE_ANTHROPIC not in str(caught.value)
    assert "sk-ant-(hidden)" in str(caught.value)


def test_without_secret_tool_linux_has_no_store(monkeypatch):
    monkeypatch.setattr(secrets.shutil, "which", lambda name: None)
    store = SecretStore("Test App", platform="linux")
    assert not store.available()
    assert store.load("claude") is None
    assert not store.has("claude")
    with pytest.raises(SecretStoreError):
        store.save("claude", FAKE_ANTHROPIC)


def test_windows_and_mac_always_have_a_store():
    assert SecretStore("A", platform="win32").available()
    assert SecretStore("A", platform="darwin").available()


def test_a_store_that_breaks_reads_as_nothing_kept(monkeypatch):
    def broken(*args, **kwargs):
        raise RuntimeError("store exploded")
    monkeypatch.setattr(secrets, "_linux_read", broken)
    assert SecretStore("A", platform="linux").load("claude") is None


# -- Names and values ----------------------------------------------------------------------

@pytest.mark.parametrize("bad", ["", " lead", "trail ", "new\nline", "x" * 201, None, 5,
                                 "-starts-with-a-hyphen"])
def test_bad_names_are_refused(bad):
    with pytest.raises(ValueError):
        SecretStore(bad)
    with pytest.raises(ValueError):
        SecretStore("Fine").load(bad)


@pytest.mark.parametrize("bad", ["", None, 5])
def test_an_empty_secret_is_refused(bad):
    with pytest.raises(ValueError):
        SecretStore("Fine", platform="linux").save("claude", bad)


def test_target_is_app_slash_name():
    assert SecretStore("Image Description Toolkit").target("ollama.com") == \
        "Image Description Toolkit/ollama.com"


@pytest.mark.parametrize("platform, name", [("win32", "Windows Credential Manager"),
                                            ("darwin", "macOS Keychain"),
                                            ("linux", "Secret Service")])
def test_store_name(platform, name):
    assert secrets.store_name(platform) == name


def test_utf16_and_utf8_blobs_decode():
    assert secrets._decode_blob("abc".encode("utf-16-le")) == "abc"
    assert secrets._decode_blob("abc".encode("utf-8")) == "abc"
    assert secrets._decode_blob("中文".encode("utf-16-le")) == "中文"


@pytest.mark.parametrize("value", ["你好", "中", "漢字", "é", FAKE_ANTHROPIC])
def test_marked_blobs_are_always_utf16(value):
    """UTF-16LE "你好" is also valid UTF-8 ("`O}Y"), so an unmarked guess gets it wrong;
    a credential app-kit wrote says what it is."""
    blob = value.encode("utf-16-le")
    assert secrets._decode_blob(blob, secrets._UTF16_MARK) == value


def test_nothing_in_the_module_logs_or_prints():
    source = Path(secrets.__file__).read_text(encoding="utf-8")
    assert "import logging" not in source and "print(" not in source


# -- Scrubbing and key endings (from The Chat Place's billing tests) -------------------------

def test_scrub_hides_anything_shaped_like_a_key():
    text = (f"Error: key {FAKE_ANTHROPIC} refused; also SK-ANT-api03-AbC_d-e00000000000000000000"
            f" and {FAKE_OPENAI}")
    scrubbed = secrets.scrub(text)
    assert "0000" not in scrubbed and "AbC" not in scrubbed
    assert scrubbed.count(secrets.HIDDEN_ANTHROPIC_KEY) == 2
    assert scrubbed.count(secrets.HIDDEN_OPENAI_KEY) == 1
    assert secrets.scrub("nothing here") == "nothing here"
    assert secrets.scrub(None) is None and secrets.scrub(5) == 5


def test_key_ending():
    assert secrets.key_ending(FAKE_ANTHROPIC) == "0000"
    assert secrets.key_ending("  abcdefgh  ") == "efgh"
    assert secrets.key_ending("abc") == ""
    assert secrets.key_ending(None) == ""
    assert secrets.key_ending(5) == ""
