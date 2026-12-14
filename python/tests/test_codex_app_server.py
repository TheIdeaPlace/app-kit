"""codex_app_server: the read-only client, the account check and the model list.

Ported from The Chat Place's tests/test_codex_rpc.py, test_codex_models.py and
test_codex_signin.py. The client talks to fake_codex_server.py over real pipes, in a real
ProcessTree, on every CI system.
"""
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest

from theideaplace_appkit import cli_agents, codex_app_server
from theideaplace_appkit.codex_app_server import (CodexAppServer, CodexRpcError, CodexTimeout,
                                                  read_models)

FAKE = str(Path(__file__).with_name("fake_codex_server.py"))


@pytest.fixture
def server():
    """(start, owned): ``start`` launches the fake server, the scenario given as the
    executable, as start_app_server would launch codex."""
    owned = []

    def start(scenario):
        tree = cli_agents.ProcessTree()
        argv = [sys.executable, "-u", FAKE] + ([scenario] if scenario else [])
        process = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, **tree.popen_kwargs())
        tree.attach(process)
        child = codex_app_server.CodexServerProcess(process, tree)
        owned.append(child)
        return child

    yield start, owned
    for child in owned:
        child.close()


def _ended(child):
    return (child.process.poll() is not None and child.stdin.closed and child.stdout.closed)


# -- the client -----------------------------------------------------------------------------


def test_handshake_partial_lines_unicode_and_cleanup(server):
    start, owned = server
    with CodexAppServer(start=start, client_name="appkit-tests") as connection:
        assert connection.request("config/read", {"text": "café chat"}) == {
            "echo": {"text": "café chat"}}
    assert _ended(owned[0]) and connection.closed
    connection.close()  # again: harmless
    with pytest.raises(CodexRpcError, match="closed"):
        connection.request("config/read", {})


def test_interleaved_notifications_and_answers_in_reverse_order_go_by_id(server):
    start, _ = server
    with CodexAppServer(start=start) as connection, ThreadPoolExecutor(2) as pool:
        first = pool.submit(connection.request, "config/read", {"mode": "pair", "n": "one"})
        second = pool.submit(connection.request, "config/read", {"mode": "pair", "n": "two"})
        assert first.result(timeout=10)["echo"]["n"] == "one"
        assert second.result(timeout=10)["echo"]["n"] == "two"


@pytest.mark.parametrize("mode", ["exit", "malformed", "nested", "server-request",
                                  "unknown-id", "bad-result"])
def test_protocol_failures_end_the_process_without_the_servers_words(server, mode):
    start, owned = server
    connection = CodexAppServer(start=start)
    with pytest.raises(CodexRpcError) as error:
        connection.request("config/read", {"mode": mode})
    assert "private" not in str(error.value) and "approve" not in str(error.value)
    connection.close()
    assert not connection._reader.is_alive() and not connection._writer.is_alive()
    assert _ended(owned[0])


def test_an_error_answer_keeps_the_connection(server):
    start, _ = server
    with CodexAppServer(start=start) as connection:
        with pytest.raises(CodexRpcError, match="^Codex request failed$") as error:
            connection.request("config/read", {"mode": "error"})
        assert error.value.rpc_code == -32603
        assert connection.request("config/read", {}) == {"echo": {}}


def test_a_timeout_leaves_the_connection_usable_and_drops_the_late_answer(server):
    start, owned = server
    # A generous timeout for the handshake, then a short one for the request that times out.
    with CodexAppServer(start=start, timeout=30) as connection:
        connection._timeout = 0.3
        with pytest.raises(CodexTimeout, match="timed out"):
            connection.request("config/read", {"mode": "late"})
        assert owned[0].process.poll() is None and not connection.closed
        connection._timeout = 30
        # The fake sends the held answer just before this one's: it's dropped, not taken
        # for an unknown id, and this request gets its own answer.
        assert connection.request("config/read", {}) == {"echo": {}}
        assert not connection.closed and not connection._pending


def test_an_answer_to_an_id_never_sent_ends_the_connection(server):
    start, owned = server
    with CodexAppServer(start=start) as connection:
        connection._receive({"id": 1, "result": {"handshake": "late"}})  # sent: ignored
        assert not connection.closed
        with pytest.raises(ValueError, match="Unknown response id"):
            connection._receive({"id": connection._next_id + 1, "result": {}})


def test_close_wakes_a_waiting_request_at_once(server):
    start, owned = server
    connection = CodexAppServer(start=start, timeout=30)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(connection.request, "config/read", {"mode": "hang"})
        time.sleep(0.2)
        began = time.monotonic()
        connection.close()
        with pytest.raises(CodexRpcError, match="closed"):
            future.result(timeout=10)
        assert time.monotonic() - began < 10
    assert _ended(owned[0])


def test_only_read_only_methods_and_small_requests(server):
    start, _ = server
    with CodexAppServer(start=start) as connection:
        for method in ("turn/start", "thread/start", "initialize", "account/login/start",
                       "config/value/write"):
            with pytest.raises(ValueError, match="read-only"):
                connection.request(method, {})
        with pytest.raises(ValueError, match="too large"):
            connection.request("config/read", {"text": "x" * connection.MAX_REQUEST})
        with pytest.raises(ValueError, match="object"):
            connection.request("config/read", ["not", "an", "object"])
        assert connection.request("config/read", {}) == {"echo": {}}


def test_an_oversize_answer_ends_the_connection(server):
    start, owned = server
    with CodexAppServer(start=start) as connection:
        connection.MAX_FRAME = 80
        with pytest.raises(CodexRpcError, match="invalid protocol"):
            connection.request("config/read", {"text": "x" * 100})
    assert _ended(owned[0])


def test_a_failed_handshake_ends_the_process_before_the_constructor_raises(server):
    start, owned = server
    with pytest.raises(CodexRpcError, match="request failed"):
        CodexAppServer("bad-init", start=start)
    assert _ended(owned[0])


def test_a_hung_handshake_times_out_and_ends_the_process(server):
    start, owned = server
    began = time.monotonic()
    with pytest.raises(CodexTimeout):
        CodexAppServer("hang-init", start=start, timeout=0.5)
    assert time.monotonic() - began < 10
    assert _ended(owned[0])


@pytest.mark.skipif(sys.platform == "win32",
                    reason="a Windows job holds every descendant; none can escape the tree")
def test_close_doesnt_hang_on_a_descendant_that_escaped_the_tree(server):
    """A descendant that left the process group still holds the server's stdout, so the
    reader never sees it end. close() waits a bounded time for the reader and leaves stdout
    alone rather than block on the reader's lock. (stdin has the same pattern, but blocks
    the writer only with more than a pipe's buffer, about 64 KB, queued.)"""
    import os
    import signal
    start, owned = server
    connection = CodexAppServer(start=start)
    escaped = connection.request("config/read", {"mode": "escaped"})["escaped"]
    try:
        began = time.monotonic()
        connection.close()
        assert time.monotonic() - began < 15
        assert owned[0].process.poll() is not None
        assert connection._reader.is_alive()  # still blocked, as the test means it to be
        assert not owned[0].stdout.closed
    finally:
        os.kill(escaped, signal.SIGKILL)
        connection._reader.join(10)
        owned[0].stdout.close()
    assert not connection._reader.is_alive()


def test_a_bad_timeout_is_refused():
    with pytest.raises(ValueError):
        CodexAppServer(timeout=0, start=lambda executable: pytest.fail("started"))


def test_cancel_ends_a_hung_handshake_at_once(server):
    """An app quitting mid-check doesn't wait for the timeout."""
    import threading
    start, owned = server
    cancel = threading.Event()
    timer = threading.Timer(0.3, cancel.set)
    timer.start()
    began = time.monotonic()
    try:
        with pytest.raises(codex_app_server.CodexCancelled):
            CodexAppServer("hang-init", start=start, timeout=60, cancel=cancel)
    finally:
        timer.cancel()
    assert time.monotonic() - began < 15
    assert _ended(owned[0])


def test_cancel_ends_a_request_and_a_set_cancel_starts_nothing(server):
    import threading
    start, owned = server
    cancel = threading.Event()
    with CodexAppServer(start=start, timeout=60, cancel=cancel) as connection:
        timer = threading.Timer(0.3, cancel.set)
        timer.start()
        with pytest.raises(codex_app_server.CodexCancelled):
            connection.request("config/read", {"mode": "hang"})
        assert connection.closed
    assert _ended(owned[0])
    with pytest.raises(codex_app_server.CodexCancelled):
        CodexAppServer(start=lambda executable: pytest.fail("started"), cancel=cancel)
    status = codex_app_server.check_account("x", cancel=cancel, connection_factory=lambda e:
                                            CodexAppServer(e, start=start, cancel=cancel))
    assert status.problem == codex_app_server.FAILED and "cancelled" in status.detail


def _failing_close(start):
    """``start``, but the process's first close raises after really cleaning up."""
    def wrapped(executable):
        child = start(executable)
        real = child.close
        raised = []

        def close():
            real()
            if not raised:
                raised.append(True)
                raise OSError("cleanup failed")
        child.close = close
        return child
    return wrapped


def test_a_cleanup_failure_inside_with_doesnt_raise(server):
    start, owned = server
    with CodexAppServer(start=_failing_close(start)) as connection:
        answer = connection.request("config/read", {"n": 1})
    assert answer == {"echo": {"n": 1}}
    assert connection.closed and connection.cleanup_failed
    connection.close()  # a second close is a no-op
    assert _ended(owned[0])


def test_a_cleanup_failure_doesnt_replace_a_real_error(server):
    start, _ = server
    with pytest.raises(CodexRpcError, match="request failed"):
        with CodexAppServer(start=_failing_close(start)) as connection:
            connection.request("config/read", {"mode": "error"})
    with pytest.raises(CodexRpcError, match="request failed"):
        CodexAppServer("bad-init", start=_failing_close(start))


class _BadClose:
    """A connection whose close raises, as a factory might give."""

    def __init__(self, answers):
        self.answers = iter(answers)
        self.closes = 0

    def request(self, method, params):
        return next(self.answers)

    def close(self):
        self.closes += 1
        raise RuntimeError("cleanup failed")

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


def test_check_account_and_list_models_keep_what_they_read_when_close_fails(server):
    start, _ = server
    real = codex_app_server.check_account(
        "default", connection_factory=lambda e: CodexAppServer(e, start=_failing_close(start)))
    assert real.usable
    bad = _BadClose([{"account": {"type": "chatgpt"}, "requiresOpenaiAuth": True}])
    assert codex_app_server.check_account("codex", connection_factory=lambda e: bad).usable
    assert bad.closes == 1
    bad = _BadClose([{"data": [model()], "nextCursor": None}])
    models = codex_app_server.list_models("codex", connection_factory=lambda e: bad)
    assert [m.model for m in models] == ["model-one"] and bad.closes == 1
    models = codex_app_server.list_models(
        "default", connection_factory=lambda e: CodexAppServer(e, start=_failing_close(start)))
    assert [m.model for m in models] == ["gpt-one", "gpt-two"]


def test_killing_the_connection_ends_what_the_server_started(server):
    start, owned = server
    from test_cli_agents import _alive
    with CodexAppServer(start=start) as connection:
        grandchild = connection.request("config/read", {"mode": "grandchild"})["grandchild"]
        assert _alive(grandchild)
    deadline = time.time() + 10
    while _alive(grandchild) and time.time() < deadline:
        time.sleep(0.1)
    assert not _alive(grandchild)


# -- starting codex -------------------------------------------------------------------------


@pytest.mark.parametrize("header,suffix", [(b"#!/usr/bin/node\n", ""), (b"#!/bin/sh\n", ""),
                                           (b"@echo off", ".cmd"), (b"MZ", ".bat")])
def test_scripts_are_never_started(tmp_path, header, suffix):
    path = tmp_path / ("codex" + suffix)
    path.write_bytes(header)
    path.chmod(0o755)
    with pytest.raises(OSError, match="isn't installed"):
        codex_app_server.start_app_server(str(path))


@pytest.mark.parametrize("attach_fails", [False, True])
def test_a_native_launch_uses_stdio_and_a_process_tree(tmp_path, monkeypatch, attach_fails):
    executable = tmp_path / "native codex.exe"
    executable.write_bytes(b"MZ native fixture")
    executable.chmod(0o755)
    calls = []
    process = SimpleNamespace(stdin=BytesIO(), stdout=BytesIO(),
                              wait=lambda timeout: calls.append(("wait", timeout)),
                              kill=lambda: calls.append("process kill"))

    class Tree:
        def popen_kwargs(self):
            return {"creationflags": 123}

        def attach(self, child):
            assert child is process
            calls.append("attach")
            if attach_fails:
                raise OSError("attach failed")

        def kill(self):
            calls.append("tree kill")

        def close(self):
            calls.append("tree close")

    def popen(argv, **kwargs):
        assert argv == [str(executable), "app-server", "--listen", "stdio://"]
        assert kwargs == dict(stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, creationflags=123,
                              env=cli_agents.codex_child_environment())
        return process

    monkeypatch.setenv("OPENAI_API_KEY", "for other tools")
    monkeypatch.setattr(codex_app_server, "ProcessTree", Tree)
    monkeypatch.setattr(subprocess, "Popen", popen)
    if attach_fails:
        with pytest.raises(OSError, match="attach failed"):
            codex_app_server.start_app_server(str(executable))
    else:
        child = codex_app_server.start_app_server(str(executable))
        child.close()
        child.close()
    assert calls == ["attach", "tree kill", ("wait", 5), "tree close"]
    assert process.stdin.closed and process.stdout.closed


# -- the account ----------------------------------------------------------------------------


def test_is_chatgpt_account():
    assert codex_app_server.is_chatgpt_account(
        {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": True})
    for answer in ({"account": {"type": "chatgpt"}, "requiresOpenaiAuth": False},
                   {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": "true"},
                   {"account": {"type": "apiKey"}, "requiresOpenaiAuth": True},
                   {"account": None, "requiresOpenaiAuth": True}, None, []):
        assert not codex_app_server.is_chatgpt_account(answer)


@pytest.mark.parametrize("scenario,signed_in,kind,usable,settings", [
    ("", True, "chatgpt", True, False),
    ("apikey", True, "apiKey", False, False),
    ("signed-out", False, "", False, False),
    ("other-provider", True, "chatgpt", False, True),
])
def test_check_account_through_a_real_app_server(server, scenario, signed_in, kind, usable,
                                                 settings):
    start, owned = server

    def factory(executable):
        return CodexAppServer(executable, start=start)

    status = codex_app_server.check_account(scenario or "default", connection_factory=factory)
    assert status.known and status.signed_in is signed_in and status.account_type == kind
    assert status.usable is usable and status.settings_problem is settings
    assert all(_ended(child) for child in owned)


@pytest.mark.parametrize("scenario,said", [
    ("account-hang", "Codex request timed out"),
    ("account-server-request", "Codex returned an invalid protocol message"),
    ("account-exit", "Codex connection closed"),
])
def test_check_account_failures_end_the_process(server, scenario, said):
    """Each fails for its own reason, after a handshake with time to spare."""
    start, owned = server

    def factory(executable):
        connection = CodexAppServer(executable, start=start, timeout=30)
        connection._timeout = 0.5
        return connection

    status = codex_app_server.check_account(scenario, connection_factory=factory)
    assert not status.known and status.problem == codex_app_server.FAILED
    assert status.detail == said
    assert all(_ended(child) for child in owned)


def test_check_account_with_a_hung_handshake(server):
    start, owned = server
    status = codex_app_server.check_account("hang-init", connection_factory=lambda e:
                                            CodexAppServer(e, start=start, timeout=0.5))
    assert (status.problem, status.detail) == (codex_app_server.FAILED, "Codex request timed out")
    assert all(_ended(child) for child in owned)


def test_check_account_without_codex(monkeypatch):
    monkeypatch.setattr(codex_app_server, "find_codex", lambda: None)
    status = codex_app_server.check_account()
    assert not status.known and status.problem == cli_agents.MISSING


def test_account_answers_that_cant_be_read():
    assert codex_app_server.account_status(None).problem == codex_app_server.UNREADABLE
    assert codex_app_server.account_status({"account": "chatgpt"}).problem == \
        codex_app_server.UNREADABLE
    odd = codex_app_server.account_status({"account": {"type": 3}})
    assert odd.signed_in and odd.account_type == "unknown" and not odd.usable


# -- the models -----------------------------------------------------------------------------


def model(name="model-one", **changes):
    return dict(id=name, model=name, displayName="Synthetic model", hidden=False,
                isDefault=True, defaultReasoningEffort="future-effort",
                supportedReasoningEfforts=[{"reasoningEffort": "future-effort"}], **changes)


class Catalog:
    def __init__(self, pages):
        self.pages = iter(pages)
        self.calls = []

    def request(self, method, params):
        self.calls.append((method, deepcopy(params)))
        return next(self.pages)


def test_a_complete_catalog_with_efforts_and_opaque_pages():
    connection = Catalog([{"data": [model()], "nextCursor": "opaque-next"},
                          {"data": [model("two")], "nextCursor": None}])
    choices = read_models(connection)
    assert [choice.model for choice in choices] == ["model-one", "two"]
    assert choices[0].efforts == ("future-effort",)
    assert choices[0].default_effort == "future-effort"
    assert choices[0].display_name == "Synthetic model" and choices[0].is_default
    assert choices[0].input_modalities == ("text", "image") and choices[0].takes_images
    assert connection.calls == [
        ("model/list", {"cursor": None, "limit": 100, "includeHidden": False}),
        ("model/list", {"cursor": "opaque-next", "limit": 100, "includeHidden": False})]


def test_hidden_and_non_text_models_are_left_out():
    hidden, audio = model("hidden"), model("audio")
    hidden["hidden"] = True
    audio["inputModalities"] = ["audio"]
    choices = read_models(Catalog([{"data": [hidden, audio, model()]}]))
    assert [choice.model for choice in choices] == ["model-one"]
    connection = Catalog([{"data": [hidden, audio, model()]}])
    choices = read_models(connection, include_hidden=True)
    assert [(c.model, c.hidden) for c in choices] == [("hidden", True), ("model-one", False)]
    assert connection.calls[0][1]["includeHidden"] is True


@pytest.mark.parametrize("field,value", [
    ("model", "injected\nname"), ("isDefault", 1), ("hidden", "false"),
    ("defaultReasoningEffort", "unadvertised"), ("inputModalities", "text"),
    ("supportedReasoningEfforts", [{"reasoningEffort": "future-effort"},
                                   {"reasoningEffort": "future-effort"}]),
])
def test_invalid_choices_fail_the_whole_list(field, value):
    row = model()
    row[field] = value
    with pytest.raises(CodexRpcError):
        read_models(Catalog([{"data": [model("valid")], "nextCursor": "next"}, {"data": [row]}]))


@pytest.mark.parametrize("last", [
    {"data": [model()], "nextCursor": None},
    {"data": [], "nextCursor": "next"}, {"data": [], "nextCursor": 3},
    {"data": None},
])
def test_repeated_choices_and_bad_pages_never_give_part_of_the_list(last):
    with pytest.raises(CodexRpcError):
        read_models(Catalog([{"data": [model()], "nextCursor": "next"}, last]))


def test_the_number_of_pages_is_bounded():
    connection = Catalog([{"data": [], "nextCursor": str(index)} for index in range(101)])
    with pytest.raises(CodexRpcError, match="supported size"):
        read_models(connection)
    assert len(connection.calls) == 100


def test_a_model_without_reasoning_efforts_is_kept():
    row = model()
    row.update(supportedReasoningEfforts=[], defaultReasoningEffort=None)
    choice, = read_models(Catalog([{"data": [row]}]))
    assert choice.efforts == () and choice.default_effort == ""


def test_list_models_through_a_real_app_server(server):
    start, owned = server

    def factory(executable):
        return CodexAppServer(executable, start=start)

    models = codex_app_server.list_models("default", connection_factory=factory)
    assert [(m.model, m.display_name, m.efforts, m.default_effort, m.is_default,
             m.input_modalities) for m in models] == [
        ("gpt-one", "Gpt-One", ("low", "medium"), "medium", True, ("text", "image")),
        ("gpt-two", "Gpt-Two", (), "", False, ("text",))]
    hidden = codex_app_server.list_models("default", include_hidden=True,
                                          connection_factory=factory)
    assert [m.model for m in hidden] == ["gpt-one", "gpt-hidden", "gpt-two"]
    assert all(_ended(child) for child in owned)


def test_list_models_without_codex(monkeypatch):
    monkeypatch.setattr(codex_app_server, "find_codex", lambda: None)
    with pytest.raises(OSError):
        codex_app_server.list_models()
