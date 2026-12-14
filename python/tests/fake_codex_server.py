"""A stand-in for ``codex app-server --listen stdio://``: JSON-RPC over stdio, one object per
line. It never reads account data or runs an agent. The first argument picks a scenario.

Cut down from The Chat Place's tests/fake_codex_server.py to what codex_app_server uses.
"""
import json
import sys
import threading
import time

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8")

SCENARIO = sys.argv[1] if len(sys.argv) > 1 else ""
lock = threading.Lock()
initialized = False
pair = []
held = None


def emit(message, partial=False):
    raw = json.dumps(message, ensure_ascii=False) + "\n"
    with lock:
        if partial:
            middle = len(raw) // 2
            sys.stdout.write(raw[:middle])
            sys.stdout.flush()
            time.sleep(.01)
            sys.stdout.write(raw[middle:])
        else:
            sys.stdout.write(raw)
        sys.stdout.flush()


def model(name, **changes):
    row = dict(id=name, model=name, displayName=name.title(), hidden=False,
               isDefault=name == "gpt-one", defaultReasoningEffort="medium",
               supportedReasoningEfforts=[{"reasoningEffort": "low"},
                                          {"reasoningEffort": "medium"}],
               inputModalities=["text", "image"])
    row.update(changes)
    return row


ACCOUNTS = {
    "": {"account": {"type": "chatgpt", "email": "private@example.com"},
         "requiresOpenaiAuth": True},
    "apikey": {"account": {"type": "apiKey"}, "requiresOpenaiAuth": True},
    "signed-out": {"account": None, "requiresOpenaiAuth": True},
    "other-provider": {"account": {"type": "chatgpt"}, "requiresOpenaiAuth": False},
}

for line in sys.stdin:
    request = json.loads(line)
    method = request.get("method")
    if method is None:
        continue  # an answer from the client; this server asks nothing
    if method == "initialize":
        if SCENARIO == "hang-init":
            continue
        if SCENARIO == "bad-init":
            emit({"id": request["id"], "error": {"code": -32600,
                                                 "message": "private init error"}})
            continue
        assert request["params"]["clientInfo"]["name"], request
        emit({"id": request["id"], "result": {"userAgent": "fake"}}, partial=True)
        continue
    if method == "initialized":
        initialized = True
        continue
    if not initialized:
        emit({"id": request["id"], "error": {"code": -32600, "message": "not initialized"}})
        continue
    params = request.get("params", {})
    mode = params.get("mode", SCENARIO)
    if method == "account/read":
        if SCENARIO == "account-hang":
            continue
        if SCENARIO == "account-server-request":
            emit({"id": "approve-1", "method": "item/commandExecution/requestApproval",
                  "params": {"command": "private approve"}})
            continue
        if SCENARIO == "account-exit":
            sys.exit(0)
        emit({"method": "account/updated", "params": {"note": "private notification"}})
        emit({"id": request["id"], "result": ACCOUNTS.get(SCENARIO, ACCOUNTS[""])})
        continue
    if method == "model/list":
        cursor = params.get("cursor")
        hidden = model("gpt-hidden", hidden=True)
        audio = model("gpt-audio", inputModalities=["audio"])
        if cursor is None:
            page = {"data": [model("gpt-one"), hidden], "nextCursor": "page-2"}
        else:
            page = {"data": [model("gpt-two", supportedReasoningEfforts=[],
                                   defaultReasoningEffort=None, inputModalities=["text"]),
                             audio], "nextCursor": None}
        if not params.get("includeHidden"):
            page["data"] = [row for row in page["data"] if not row["hidden"]]
        emit({"id": request["id"], "result": page})
        continue
    # config/read and the rest: modes for protocol tests, otherwise an echo.
    if held is not None:
        # The answer "late" held back goes first: after its request timed out, and just
        # before this one's.
        emit({"id": held, "result": {"late": True}})
        held = None
    if mode == "late":
        held = request["id"]
        continue
    if mode == "hang":
        continue
    if mode == "pair":
        pair.append(request)
        if len(pair) == 2:
            for item in reversed(pair):
                emit({"method": "thread/status/changed", "params": {"private": True}})
                emit({"id": item["id"], "result": {"echo": item["params"]}})
            pair.clear()
        continue
    if mode == "error":
        emit({"id": request["id"], "error": {"code": -32603, "message": "private failure"}})
        continue
    if mode == "exit":
        sys.exit(0)
    if mode == "malformed":
        with lock:
            sys.stdout.write("{private\n")
            sys.stdout.flush()
        continue
    if mode == "nested":
        emit([{"private": True}])
        continue
    if mode == "server-request":
        emit({"id": 99, "method": "item/fileChange/requestApproval",
              "params": {"private": "approve"}})
        continue
    if mode == "unknown-id":
        emit({"id": request["id"] + 1000, "result": {"private": True}})
        continue
    if mode == "bad-result":
        emit({"id": request["id"], "result": ["private"]})
        continue
    if mode == "grandchild":
        import subprocess
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        emit({"id": request["id"], "result": {"grandchild": child.pid}})
        continue
    if mode == "escaped":
        # A descendant that leaves the process group (POSIX), still holding this stdout.
        import subprocess
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                 start_new_session=True)
        emit({"id": request["id"], "result": {"escaped": child.pid}})
        continue
    emit({"id": request["id"], "result": {"echo": params}})
