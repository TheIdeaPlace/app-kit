"""A minimal, read-only client for ``codex app-server``: the account, and the models.

``codex app-server --listen stdio://`` speaks JSON-RPC, one JSON object per line, over its
standard input and output. This client starts it with ``cli_agents.codex_child_environment``
in a ``cli_agents.ProcessTree``, does the ``initialize`` handshake, and sends only the
read-only requests in ``READ_ONLY_METHODS``. Notifications are ignored; a request from the
server (an approval, a question) closes the connection, since a read-only client has nothing
to grant. Every request times out, and closing always ends the process and everything it
started.

Two things are built on it:

* ``check_account``: ``account/read`` with ``{"refreshToken": true}``, judged by
  ``is_chatgpt_account``: signed in to ChatGPT with the default model provider, which is
  what runs on the person's subscription.
* ``list_models``: every page of ``model/list``, checked whole by ``read_models``.

Ported from The Chat Place (TheIdeaPlace/AIChat): ``thechatplace/providers/codex_rpc.py``
(``ReadOnlyCodexConnection``, cut down to what these need), ``providers/codex_models.py``,
``codex_signin.py``, and ``platform_paths.py`` (``CodexServerProcess``,
``start_codex_server``). Error text never includes what the server sent. Nothing here
imports wx.
"""
from __future__ import annotations

import errno
import json
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple

from . import __version__
from .cli_agents import (MISSING, ProcessTree, codex_child_environment, find_codex,
                         is_native_program)

#: How the app-server is started, after the program's path.
APP_SERVER_ARGUMENTS: Tuple[str, ...] = ("app-server", "--listen", "stdio://")

#: The requests this client sends. Nothing that starts a turn, changes settings or signs in.
READ_ONLY_METHODS = frozenset({"account/read", "account/rateLimits/read", "config/read",
                               "model/list"})


class CodexRpcError(RuntimeError):
    """A failed request or connection. The text is this module's own, never the server's."""


class CodexTimeout(CodexRpcError):
    """A request got no answer in time. The connection is still usable; a late answer is
    dropped."""


class CodexServerProcess:
    """The app-server process and its pipes, with forced cleanup: ``close`` kills the whole
    process tree, waits for it, and closes both pipes, once.

    From The Chat Place's ``platform_paths.CodexServerProcess``."""

    def __init__(self, process, tree):
        self.process, self.tree = process, tree
        self.stdin, self.stdout = process.stdin, process.stdout
        self._lock = threading.Lock()
        self._closed = False

    def close(self):
        with self._lock:
            if self._closed:
                return
            self._closed = True
            # Kill the process group even if the parent has already exited; descendants
            # must not keep pipe readers or the app alive.
            try:
                self.tree.kill()
                self.process.wait(timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                self.process.kill()
                self.process.wait(timeout=5)
            finally:
                failure = None
                try:
                    self.tree.close()
                except Exception as exc:  # noqa: BLE001 - reported after the pipes close
                    failure = exc
                for stream in (self.stdin, self.stdout):
                    if stream is not None:
                        try:
                            stream.close()
                        except OSError as exc:
                            # Killing a child during a buffered write makes stdin's final
                            # flush fail (EINVAL on Windows, CPython bpo-35754). That's
                            # harmless only once the child is gone and the pipe is closed.
                            expected_flush = (stream is self.stdin and stream.closed
                                              and self.process.poll() is not None
                                              and (isinstance(exc, BrokenPipeError)
                                                   or (sys.platform == "win32"
                                                       and exc.errno == errno.EINVAL)))
                            if not expected_flush and failure is None:
                                failure = exc
                        except Exception as exc:  # noqa: BLE001
                            if failure is None:
                                failure = exc
                if failure is not None:
                    raise failure


def start_app_server(executable: Optional[str] = None) -> CodexServerProcess:
    """Start ``<codex> app-server --listen stdio://`` without a shell, with
    ``codex_child_environment()``, in a kill-on-close ``ProcessTree``. ``executable``
    defaults to ``find_codex()``; anything but a native program raises OSError.

    From The Chat Place's ``platform_paths.start_codex_server``."""
    executable = executable or find_codex()
    if not executable or not is_native_program(executable):
        raise OSError("Codex isn't installed, or isn't a native program.")
    tree = ProcessTree()
    process = subprocess.Popen([executable, *APP_SERVER_ARGUMENTS],
                               env=codex_child_environment(),
                               stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, **tree.popen_kwargs())
    owned = CodexServerProcess(process, tree)
    try:
        tree.attach(process)
    except Exception:
        owned.close()
        raise
    return owned


@dataclass
class _Pending:
    ready: threading.Event = field(default_factory=threading.Event)
    result: Optional[dict] = None
    error: Optional[CodexRpcError] = None


class CodexAppServer:
    """A read-only connection to one ``codex app-server`` process.

    Use it as a context manager, or call ``close``::

        with CodexAppServer(client_name="myapp", client_title="My App") as server:
            account = server.request("account/read", {"refreshToken": True})

    Requests from several threads are matched to their answers by id. ``timeout`` bounds
    the handshake and each request. ``start`` (``start_app_server`` by default) is for tests:
    it's called with ``executable`` and returns an object with ``stdin``, ``stdout`` and
    ``close()``.

    From The Chat Place's ``providers/codex_rpc.ReadOnlyCodexConnection``, without its turn,
    event and approval handling."""

    MAX_FRAME = 32 * 1024 * 1024
    MAX_REQUEST = 64 * 1024
    MAX_PENDING = 32

    def __init__(self, executable: Optional[str] = None, *, timeout: float = 20.0,
                 client_name: str = "theideaplace-appkit", client_title: str = "",
                 client_version: str = __version__, start=None):
        if timeout <= 0:
            raise ValueError("Codex request timeout must be positive")
        self._timeout = timeout
        self._lock = threading.Lock()
        self._pending: Dict[int, _Pending] = {}
        self._abandoned = set()
        self._next_id = 0
        self._closed = False
        self._failure: Optional[CodexRpcError] = None
        self._cleanup_done = threading.Event()
        self._cleanup_failed = False
        self._outgoing: queue.Queue = queue.Queue()
        self._process = (start or start_app_server)(executable)
        self._reader = threading.Thread(target=self._read, name="codex-app-server-read",
                                        daemon=True)
        self._writer = threading.Thread(target=self._write, name="codex-app-server-write",
                                        daemon=True)
        self._reader.start()
        self._writer.start()
        try:
            self._request("initialize", {
                "clientInfo": {"name": client_name, "title": client_title or client_name,
                               "version": client_version},
                "capabilities": {"experimentalApi": True}})
            self._send({"method": "initialized", "params": {}})
        except BaseException:
            self.close()
            raise

    @property
    def closed(self) -> bool:
        with self._lock:
            return self._closed

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def request(self, method: str, params: dict) -> dict:
        """Send one of ``READ_ONLY_METHODS`` and return its ``result``. Raises ValueError for
        any other method or a request too large, ``CodexTimeout`` when no answer comes in
        time, and ``CodexRpcError`` for an error answer (with ``rpc_code``) or a lost
        connection."""
        if method not in READ_ONLY_METHODS:
            raise ValueError("Method is not supported by the read-only Codex connection")
        return self._request(method, params)

    def close(self) -> None:
        """End the process and everything it started, and wait for that. Safe to call more
        than once and from several threads. Raises CodexRpcError if cleanup failed."""
        self._fail("Codex connection closed")
        done = self._cleanup_done.wait(10)
        for thread in (self._reader, self._writer):
            if thread is not threading.current_thread():
                thread.join(5)
        if not done or self._cleanup_failed:
            raise CodexRpcError("Codex process cleanup failed")

    # -- the wire --

    def _encode(self, message) -> bytes:
        payload = (json.dumps(message, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        if len(payload) > self.MAX_REQUEST:
            raise ValueError("Codex request is too large")
        return payload

    def _send(self, message) -> None:
        payload = self._encode(message)
        with self._lock:
            if self._closed:
                raise self._failure or CodexRpcError("Codex connection closed")
            self._outgoing.put(payload)

    def _request(self, method, params) -> dict:
        if not isinstance(params, dict):
            raise ValueError("Codex request parameters must be an object")
        pending = _Pending()
        with self._lock:
            if self._closed:
                raise CodexRpcError("Codex connection closed")
            if len(self._pending) >= self.MAX_PENDING:
                raise CodexRpcError("Too many pending Codex requests")
            self._next_id += 1
            request_id = self._next_id
            payload = self._encode({"id": request_id, "method": method, "params": params})
            self._pending[request_id] = pending
            self._outgoing.put(payload)
        if not pending.ready.wait(self._timeout):
            with self._lock:
                expired = self._pending.pop(request_id, None) is pending
                if expired:
                    self._abandoned.add(request_id)
            if expired:
                raise CodexTimeout("Codex request timed out")
        if pending.error is not None:
            raise pending.error
        return pending.result

    def _write(self) -> None:
        try:
            while True:
                payload = self._outgoing.get()
                if payload is None:
                    return
                self._process.stdin.write(payload)
                self._process.stdin.flush()
        except (OSError, ValueError):
            self._fail("Codex connection write failed")

    def _read(self) -> None:
        try:
            while True:
                raw = self._process.stdout.readline(self.MAX_FRAME + 1)
                if not raw:
                    self._fail("Codex connection closed")
                    return
                if len(raw) > self.MAX_FRAME or not raw.endswith(b"\n"):
                    raise ValueError("Invalid frame")
                self._receive(json.loads(raw.decode("utf-8")))
        except (OSError, ValueError, TypeError, RecursionError):
            self._fail("Codex returned an invalid protocol message")

    def _receive(self, message) -> None:
        if not isinstance(message, dict):
            raise ValueError("Invalid protocol object")
        if "method" in message:
            if not isinstance(message["method"], str) or "id" in message:
                # A request from the server: a read-only client grants nothing.
                raise ValueError("Unexpected server request")
            return  # a notification
        request_id = message.get("id")
        if type(request_id) is not int or request_id <= 0:
            raise ValueError("Invalid response id")
        with self._lock:
            if self._closed or request_id in self._abandoned:
                self._abandoned.discard(request_id)
                return  # a late answer can't bring back a timed-out request
            pending = self._pending.get(request_id)
            if pending is None:
                raise ValueError("Unknown response id")
            if "error" in message and "result" not in message:
                details = message.get("error")
                code = details.get("code") if isinstance(details, dict) else None
                pending.error = CodexRpcError("Codex request failed")
                pending.error.rpc_code = code if type(code) is int else None
            elif "error" not in message and isinstance(message.get("result"), dict):
                pending.result = message["result"]
            else:
                raise ValueError("Invalid response")
            del self._pending[request_id]
            pending.ready.set()

    def _fail(self, reason: str) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            self._failure = CodexRpcError(reason)
            for pending in self._pending.values():
                pending.error = self._failure
                pending.ready.set()
            self._pending.clear()
            self._outgoing.put(None)
        try:
            self._process.close()
        except Exception:  # noqa: BLE001 - reported by close() without the details
            self._cleanup_failed = True
        finally:
            self._cleanup_done.set()


# -- The account ----------------------------------------------------------------------------


def is_chatgpt_account(result) -> bool:
    """Whether an ``account/read`` answer is a ChatGPT sign-in with the default (OpenAI) model
    provider: ``{"account": {"type": "chatgpt", ...}, "requiresOpenaiAuth": true}``.

    From The Chat Place's ``providers/codex_rpc.is_chatgpt_account``."""
    return (isinstance(result, dict) and isinstance(result.get("account"), dict)
            and result["account"].get("type") == "chatgpt"
            and result.get("requiresOpenaiAuth") is True)


#: ``CodexAccount.problem`` when the app-server couldn't be asked or failed.
FAILED = "failed"
#: ``CodexAccount.problem`` when its answer couldn't be read.
UNREADABLE = "unreadable"


@dataclass(frozen=True)
class CodexAccount:
    """How Codex is signed in, from ``account/read``.

    ``account_type`` is what Codex said ("chatgpt", "apiKey", or another), or "" when not
    signed in. ``settings_problem`` is True for a ChatGPT sign-in whose settings use another
    model provider, which wouldn't run on the subscription. ``known`` is False when Codex
    couldn't be asked; ``problem`` is then ``MISSING``, ``FAILED`` or ``UNREADABLE``, and
    ``detail`` holds this module's error text.

    From The Chat Place's ``codex_signin.SignIn``, without its wording."""

    known: bool
    signed_in: bool = False
    account_type: str = ""
    settings_problem: bool = False
    executable: str = ""
    problem: str = ""
    detail: str = ""

    @property
    def usable(self) -> bool:
        """Signed in to ChatGPT with the default model provider: runs on the subscription."""
        return self.signed_in and self.account_type == "chatgpt" and not self.settings_problem


def account_status(answer, executable: str = "") -> CodexAccount:
    """Judge an ``account/read`` answer. From The Chat Place's ``codex_signin.check``."""
    if is_chatgpt_account(answer):
        return CodexAccount(True, True, "chatgpt", executable=executable)
    value = answer.get("account") if isinstance(answer, dict) else None
    if isinstance(answer, dict) and value is None:
        return CodexAccount(True, executable=executable)
    if isinstance(value, dict):
        kind = value.get("type")
        kind = kind if isinstance(kind, str) and kind else "unknown"
        return CodexAccount(True, True, kind, settings_problem=kind == "chatgpt",
                            executable=executable)
    return CodexAccount(False, executable=executable, problem=UNREADABLE)


def check_account(executable: Optional[str] = None, *, timeout: float = 20.0,
                  client_name: str = "theideaplace-appkit", client_title: str = "",
                  connection_factory=None) -> CodexAccount:
    """Start the app-server, send ``account/read`` with ``{"refreshToken": true}``, close it,
    and say how Codex is signed in. ``executable`` defaults to ``find_codex()``.
    ``connection_factory`` (``CodexAppServer`` by default) is for tests.

    From The Chat Place's ``codex_signin.check``."""
    executable = executable or find_codex()
    if not executable:
        return CodexAccount(False, problem=MISSING)
    try:
        if connection_factory is None:
            connection = CodexAppServer(executable, timeout=timeout, client_name=client_name,
                                        client_title=client_title)
        else:
            connection = connection_factory(executable)
        with connection:
            answer = connection.request("account/read", {"refreshToken": True})
    except Exception as exc:  # noqa: BLE001 - this module's errors never hold server text
        return CodexAccount(False, executable=executable, problem=FAILED,
                            detail=str(exc).strip() or type(exc).__name__)
    return account_status(answer, executable)


# -- The models -----------------------------------------------------------------------------


@dataclass(frozen=True)
class CodexModel:
    """One model Codex offers. ``efforts`` are its reasoning efforts ("low", "medium",
    "high", ...), possibly none; ``default_effort`` is one of them or "". ``is_default`` marks
    the model Codex uses when none is chosen. ``input_modalities`` says what it can be sent
    ("text", "image").

    From The Chat Place's ``providers/codex_models.CodexModel``, with ``hidden`` and
    ``input_modalities`` added."""

    model: str
    display_name: str
    efforts: Tuple[str, ...]
    default_effort: str
    is_default: bool
    hidden: bool = False
    input_modalities: Tuple[str, ...] = ("text", "image")

    @property
    def takes_images(self) -> bool:
        return "image" in self.input_modalities


def _text(value, limit=256) -> bool:
    return (isinstance(value, str) and bool(value.strip()) and len(value) <= limit
            and not any(ord(c) < 32 or ord(c) == 127 for c in value))


def read_models(connection, include_hidden: bool = False) -> Tuple[CodexModel, ...]:
    """Every model on every page of ``model/list``, or CodexRpcError: a page that doesn't
    check out (a bad field, a repeated model, a bad or repeated cursor, more than 1000 models
    or 100 pages) fails the whole list, so part of one is never taken for all of it. Models
    that can't take text are left out, and so are hidden ones unless ``include_hidden``.
    ``connection`` is anything with ``request(method, params)``.

    The list says what Codex offers, not what the account is entitled to.

    From The Chat Place's ``providers/codex_models.read_models``."""
    models, cursors, names, ids = [], set(), set(), set()
    cursor = None
    for _ in range(100):
        page = connection.request("model/list", {"cursor": cursor, "limit": 100,
                                                 "includeHidden": bool(include_hidden)})
        if not isinstance(page, dict) or not isinstance(page.get("data"), list):
            raise CodexRpcError("Codex model catalog could not be verified")
        for row in page["data"]:
            if (not isinstance(row, dict) or not _text(row.get("id"))
                    or not _text(row.get("model")) or not _text(row.get("displayName"), 512)
                    or type(row.get("hidden")) is not bool
                    or type(row.get("isDefault")) is not bool
                    or not isinstance(row.get("supportedReasoningEfforts"), list)
                    or (row.get("defaultReasoningEffort") not in (None, "")
                        and not _text(row.get("defaultReasoningEffort")))):
                raise CodexRpcError("Codex model catalog could not be verified")
            if row["id"] in ids or row["model"] in names:
                raise CodexRpcError("Codex model catalog contains duplicate choices")
            ids.add(row["id"])
            names.add(row["model"])
            if len(ids) > 1000:
                raise CodexRpcError("Codex model catalog exceeds the supported size")
            efforts = []
            for option in row["supportedReasoningEfforts"]:
                if (not isinstance(option, dict) or not _text(option.get("reasoningEffort"))
                        or option["reasoningEffort"] in efforts or len(efforts) >= 64):
                    raise CodexRpcError("Codex model efforts could not be verified")
                efforts.append(option["reasoningEffort"])
            if efforts and row.get("defaultReasoningEffort") not in efforts:
                raise CodexRpcError("Codex default model effort could not be verified")
            modalities = row.get("inputModalities", ["text", "image"])
            if (not isinstance(modalities, list)
                    or not all(_text(value) for value in modalities)):
                raise CodexRpcError("Codex model input support could not be verified")
            if (include_hidden or not row["hidden"]) and "text" in modalities:
                models.append(CodexModel(row["model"], row["displayName"], tuple(efforts),
                                         row.get("defaultReasoningEffort") or "",
                                         row["isDefault"], row["hidden"], tuple(modalities)))
        cursor = page.get("nextCursor")
        if cursor is None:
            return tuple(models)
        if not _text(cursor, 4096) or cursor in cursors:
            raise CodexRpcError("Codex model catalog pagination could not be verified")
        cursors.add(cursor)
    raise CodexRpcError("Codex model catalog pagination exceeds the supported size")


def list_models(executable: Optional[str] = None, *, include_hidden: bool = False,
                timeout: float = 20.0, client_name: str = "theideaplace-appkit",
                client_title: str = "", connection_factory=None) -> Tuple[CodexModel, ...]:
    """Start the app-server, read every model with ``read_models``, and close it. Raises
    OSError when Codex isn't found, and CodexRpcError when it fails or times out.
    ``executable`` defaults to ``find_codex()``; ``connection_factory`` is for tests."""
    executable = executable or find_codex()
    if not executable:
        raise OSError("Codex isn't installed, or isn't a native program.")
    if connection_factory is None:
        connection = CodexAppServer(executable, timeout=timeout, client_name=client_name,
                                    client_title=client_title)
    else:
        connection = connection_factory(executable)
    with connection:
        return read_models(connection, include_hidden=include_hidden)
