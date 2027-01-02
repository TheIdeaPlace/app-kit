"""Running the ``claude``, ``codex`` and ``muse`` command-line tools on the person's subscription.

Apps that hand work to Claude Code, Codex or Muse run their command-line programs, signed in
with the person's own Claude, ChatGPT or Meta account. Doing that safely takes four things, all here:

* **Finding the real program.** Only a native executable is ever returned, never a ``.cmd``,
  ``.bat`` or ``.ps1`` shim (Windows runs those through cmd.exe, which re-reads the command
  line, so an argument holding ``&`` or ``"`` could run a second command) and never a Node
  script. An app started from the Finder gets only ``/usr/bin:/bin:/usr/sbin:/sbin``, and one
  started from a Linux desktop's menu misses what the shell's profile adds, so the usual
  install folders (Homebrew, npm, the native installers') are looked in by name.
* **A clean child environment.** Variables that would move billing off the subscription (API
  keys, other endpoints, cloud providers) are removed, as are the ones a host Claude Code
  session injects, some of which make a child wait for a login refresh that never comes.
* **Sign-in checks**, as plain data, so each app words them its own way.
* **A process tree** that ends with everything the child started.

Ported from The Chat Place (TheIdeaPlace/AIChat): ``thechatplace/platform_paths.py``,
``claude_cli.py`` and ``signin.py``. The app-server client for Codex is in
``codex_app_server``. Nothing here imports wx.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, List, Mapping, Optional, Tuple

#: What Windows runs through cmd.exe or PowerShell, so never a program to start.
SCRIPT_SUFFIXES: Tuple[str, ...] = (".cmd", ".bat", ".ps1")

# -- Finding claude -------------------------------------------------------------------------

#: Claude Code's own install commands (https://code.claude.com/docs/en/setup).
INSTALL_SH = "curl -fsSL https://claude.ai/install.sh | bash"
INSTALL_PS1 = "irm https://claude.ai/install.ps1 | iex"
INSTALL_CMD = ("curl -fsSL https://claude.ai/install.cmd -o install.cmd && install.cmd "
               "&& del install.cmd")

#: ``ClaudeLookup.reason`` when the only ``claude`` isn't a native program: usually an old npm
#: install, which runs as a script.
CLAUDE_IS_SCRIPT = "script"
#: ``ClaudeLookup.reason`` when no ``claude`` was found at all.
CLAUDE_NOT_FOUND = "not_found"


@dataclass(frozen=True)
class ClaudeLookup:
    """Where ``claude`` is, or why it can't be used.

    ``path`` is the native program, or None. ``reason`` is "" when it was found,
    ``CLAUDE_IS_SCRIPT`` when the only one on the PATH isn't a native program, usually an
    older npm install that runs as a script (its path is in ``refused``), or
    ``CLAUDE_NOT_FOUND``. Each app words these itself.

    From The Chat Place's ``platform_paths.ClaudeLookup``, without its app-specific text.
    """

    path: Optional[str] = None
    reason: str = ""
    refused: str = ""

    @property
    def found(self) -> bool:
        return self.path is not None


def claude_install_command(platform: Optional[str] = None) -> str:
    """The native installer's command for this computer: PowerShell's on Windows, the shell
    script elsewhere. ``INSTALL_CMD`` is the Command Prompt alternative on Windows.

    From The Chat Place's ``platform_paths.claude_install_help``, without its wording."""
    return INSTALL_PS1 if (platform or sys.platform) == "win32" else INSTALL_SH


def claude_native_candidates() -> List[Path]:
    """Where the native ``claude`` is when it isn't on the PATH, in the order looked in.

    An app started from the Finder gets only /usr/bin:/bin:/usr/sbin:/sbin, so on a Mac the
    Homebrew and npm folders are looked in by name; on Windows a PATH change made by an
    installer reaches the app only after signing out and in again; on Linux an app started
    from the desktop's menu gets the session's PATH, without what the shell's profile adds.

    From The Chat Place's ``platform_paths._native_candidates``."""
    home = Path.home()
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        return [home / ".local" / "bin" / "claude.exe",
                Path(local) / "Microsoft" / "WinGet" / "Links" / "claude.exe"]
    if sys.platform == "darwin":
        return [home / ".local" / "bin" / "claude",
                Path("/opt/homebrew/bin/claude"), Path("/usr/local/bin/claude"),
                home / ".npm-global" / "bin" / "claude"]
    # Linux: the native installer's folder, which a desktop session's PATH often lacks (it's
    # added by the shell's profile), then the usual others.
    return [home / ".local" / "bin" / "claude", Path("/usr/local/bin/claude"),
            home / ".npm-global" / "bin" / "claude",
            Path("/home/linuxbrew/.linuxbrew/bin/claude"), Path("/usr/bin/claude")]


#: What an npm shim runs: ``"%dp0%\\node_modules\\...\\claude.exe"   %*``. Only a claude.exe:
#: an old shim also names the node.exe that runs cli.js.
_SHIM_TARGET = re.compile(r'"%~?dp0%?\\((?:[^"%]*?\\)?claude\.exe)"', re.IGNORECASE)


def _native_behind_shim(script: str) -> Optional[str]:
    """The native ``claude.exe`` an npm ``claude.cmd`` starts, or None.

    Newer npm installs of Claude Code put the same native program in node_modules, and
    started directly it takes its arguments as they are, so it is as safe as the native
    installer's.

    From The Chat Place's ``platform_paths._native_behind_shim``."""
    try:
        text = Path(script).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    match = _SHIM_TARGET.search(text)
    if not match:
        return None
    exe = Path(script).parent / match.group(1).replace("\\", "/")
    return str(exe) if is_native_program(str(exe)) else None


def _is_node_script(path: str) -> bool:
    """Whether ``path`` is a JavaScript file run by Node (``#!...node``), as an old npm
    install's ``claude`` is; an app started from the Finder can't find Node.

    From The Chat Place's ``platform_paths._is_node_script``."""
    try:
        with open(path, "rb") as f:
            first = f.read(128)
    except OSError:
        return False
    return first.startswith(b"#!") and b"node" in first.split(b"\n", 1)[0]


def find_claude(which=None, native_candidates=None) -> ClaudeLookup:
    """Find the native ``claude`` executable.

    The one on the PATH is used if it's a native program (``is_native_program``). A
    ``claude.cmd`` / ``.bat`` / ``.ps1`` (the npm install) is never run: the native program a
    newer npm shim starts is used instead, if there is one. Otherwise the folders in
    ``claude_native_candidates`` are looked in. A shell-script wrapper, a Node script or an
    empty file is never returned. ``which`` (``shutil.which`` by default) and
    ``native_candidates`` are for tests.

    From The Chat Place's ``platform_paths.find_claude``, which accepted any file that wasn't
    a ``.cmd``/``.bat``/``.ps1`` or a Node script; this checks for a native program as
    ``find_codex`` does."""
    import shutil

    which = which or shutil.which
    if native_candidates is None:
        native_candidates = claude_native_candidates()
    found = which("claude")
    if found and is_native_program(found):
        return ClaudeLookup(found)
    if found and found.lower().endswith(SCRIPT_SUFFIXES):
        native = _native_behind_shim(found)
        if native:
            return ClaudeLookup(native)
    for candidate in native_candidates:
        if is_native_program(str(candidate)):
            return ClaudeLookup(str(candidate))
    if found:
        return ClaudeLookup(None, CLAUDE_IS_SCRIPT, found)
    return ClaudeLookup(None, CLAUDE_NOT_FOUND)


# -- Finding codex --------------------------------------------------------------------------


def _codex_npm_candidates(roots) -> List[Path]:
    """The native program inside an npm install of Codex, under each node_modules folder in
    ``roots``, so its JavaScript shim is never run. Both the older ``codex/`` and current
    ``bin/`` layouts (https://github.com/openai/codex/blob/main/codex-cli/bin/codex.js).

    From The Chat Place's ``platform_paths._codex_npm_candidates``."""
    import platform

    arm = platform.machine().lower() in ("arm64", "aarch64")
    arch = "arm64" if arm else "x64"
    cpu = "aarch64" if arm else "x86_64"
    triple = cpu + ("-apple-darwin" if sys.platform == "darwin"
                    else "-pc-windows-msvc" if sys.platform == "win32"
                    else "-unknown-linux-musl")
    name = "codex.exe" if sys.platform == "win32" else "codex"
    package = "codex-" + sys.platform + "-" + arch
    candidates = []
    for root in roots:
        scope = Path(root) / "@openai"
        for vendor in (scope / "codex/vendor", scope / package / "vendor",
                       scope / "codex/node_modules/@openai" / package / "vendor"):
            candidates.extend(vendor / triple / folder / name for folder in ("bin", "codex"))
    return candidates


def _codex_package_candidates(home: Path, name: str):
    """Codex's own installer packages under CODEX_HOME, as (standalone, daemon) lists.

    The installer unpacks each release into a staging folder, moves it into releases/, then
    retargets the ``current`` link, so only ``current`` is used: a half-written release is
    never chosen. ``packages/standalone`` is the CLI install (``bin/`` layout, or the older
    flat one); ``app-server-daemon`` is the daemon-only install. ``.sandbox-bin`` is a sandbox
    helper copy and deliberately not a candidate. A relative or network (UNC) CODEX_HOME falls
    back to the default: a program is never started from a share.

    From The Chat Place's ``platform_paths._codex_package_candidates``."""
    configured = os.environ.get("CODEX_HOME")
    usable = (configured and os.path.isabs(configured)
              and not configured.startswith(("//", "\\\\")))
    root = (Path(configured) if usable else home / ".codex") / "packages"
    standalone = [root / "standalone/current/bin" / name,
                  root / "standalone/current" / name]
    return standalone, [root / "app-server-daemon/current/bin" / name]


def _nvm_node_modules(home: Path) -> List[Path]:
    """The global node_modules of each Node that nvm installed, newest first (at most 16).

    From The Chat Place's ``platform_paths._nvm_node_modules``."""
    versions = home / ".nvm/versions/node"
    try:
        folders = [p for p in versions.iterdir() if p.is_dir() and p.name.startswith("v")]
    except OSError:
        return []
    folders.sort(key=lambda p: [int(n) if n.isdigit() else 0
                                for n in p.name[1:].split(".")], reverse=True)
    return [p / "lib/node_modules" for p in folders[:16]]


def codex_native_candidates() -> List[Path]:
    """Where a native ``codex`` may be when it isn't on the PATH, in the order looked in:
    the CLI installs first, then app-managed copies (ChatGPT's bundle on a Mac, the Codex
    app's relocated builds on Windows), npm's native payloads, and the daemon-only install.

    From The Chat Place's ``platform_paths.codex_native_candidates``."""
    home = Path.home()
    if sys.platform == "darwin":
        bundled = Path("Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex")
        standalone, daemon = _codex_package_candidates(home, "codex")
        return ([Path("/opt/homebrew/bin/codex"), Path("/usr/local/bin/codex"),
                 home / ".local/bin/codex", home / ".npm-global/bin/codex"] + standalone
                + [Path("/Applications/ChatGPT.app") / bundled,
                   home / "Applications/ChatGPT.app" / bundled] + _codex_npm_candidates([
                       Path("/opt/homebrew/lib/node_modules"), Path("/usr/local/lib/node_modules"),
                       home / ".npm-global/lib/node_modules"]) + daemon)
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        roaming = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
        standalone, daemon = _codex_package_candidates(home, "codex.exe")
        candidates = [home / ".local/bin/codex.exe",
                      local / "Microsoft/WinGet/Links/codex.exe",
                      local / "Programs/OpenAI/Codex/bin/codex.exe"] + standalone
        # The Store app relocates its bundled CLI outside WindowsApps. Only direct build
        # folders, newest first, never a recursive walk of app data.
        cache = local / "OpenAI/Codex/bin"
        try:
            builds = sorted((p for p in cache.iterdir() if p.is_dir()
                             and not p.name.startswith(".")),
                            key=lambda p: p.stat().st_mtime_ns, reverse=True)[:64]
            candidates.extend(p / "codex.exe" for p in builds)
        except OSError:
            pass
        # The app can leave an older top-level executable beside its current, hash-named
        # build; an old CLI may not understand the config the current app wrote, so it's last.
        candidates.append(cache / "codex.exe")
        return candidates + _codex_npm_candidates([roaming / "npm/node_modules"]) + daemon
    # Linux: an app started from the desktop's menu gets the session's PATH, without what
    # the shell's profile adds (~/.local/bin, nvm's Node).
    standalone, daemon = _codex_package_candidates(home, "codex")
    return ([home / ".local/bin/codex", Path("/usr/local/bin/codex"),
             home / ".npm-global/bin/codex", Path("/home/linuxbrew/.linuxbrew/bin/codex"),
             Path("/usr/bin/codex")] + standalone
            + _codex_npm_candidates([
                Path("/usr/local/lib/node_modules"), Path("/usr/lib/node_modules"),
                home / ".npm-global/lib/node_modules",
                Path("/home/linuxbrew/.linuxbrew/lib/node_modules"), *_nvm_node_modules(home)])
            + daemon)


#: The first four bytes of a Mach-O program: 32- and 64-bit, both byte orders, and universal.
_MACH_O = (b"\xfe\xed\xfa\xce", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xcf\xfa\xed\xfe",
           b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"\xca\xfe\xba\xbf", b"\xbf\xba\xfe\xca")


def is_native_program(path: str) -> bool:
    """Whether ``path`` is a native program this user can run: an MZ (Windows), ELF (Linux)
    or Mach-O (macOS) header, executable, and not named as a script.

    From The Chat Place's ``platform_paths._native_codex``."""
    if str(path).lower().endswith(SCRIPT_SUFFIXES):
        return False
    try:
        with open(path, "rb") as stream:
            header = stream.read(4)
        native = header.startswith(b"MZ") or header == b"\x7fELF" or header in _MACH_O
        return native and os.access(path, os.X_OK)
    except OSError:
        return False


def find_codex(which=None, native_candidates=None) -> Optional[str]:
    """The native ``codex`` program, including ChatGPT's bundled one, or None. The one on the
    PATH is used if it's a native program, then the folders in ``codex_native_candidates``.
    Shell shims and Node scripts are never returned.

    From The Chat Place's ``platform_paths.find_codex``."""
    import shutil

    found = (which or shutil.which)("codex")
    if native_candidates is None:
        native_candidates = codex_native_candidates()
    for candidate in ([found] if found else []) + list(native_candidates):
        if is_native_program(str(candidate)):
            return str(candidate)
    return None


# -- Child environments ---------------------------------------------------------------------

#: Set by a host Claude Code session (seen in the desktop app's terminal). They describe
#: *that* session, and some make a child wait for the host to refresh its login.
#: From The Chat Place's ``claude_cli.SESSION_INJECTED_VARS``, which includes ``CLAUDECODE``.
CLAUDE_SESSION_INJECTED_VARS = frozenset({
    "CLAUDECODE", "CLAUDE_PID", "CLAUDE_EFFORT", "CLAUDE_AGENT_SDK_VERSION",
    "CLAUDE_PREVIEW_CLASSIFIER_FLOOR",
    "CLAUDE_CODE_ENTRYPOINT", "CLAUDE_CODE_SESSION_ID", "CLAUDE_CODE_HOST_SESSION_ID",
    "CLAUDE_CODE_CHILD_SESSION", "CLAUDE_CODE_SESSION_ATTENDED",
    "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH", "CLAUDE_CODE_OAUTH_TOKEN",
    "CLAUDE_CODE_OAUTH_REFRESH_TOKEN", "CLAUDE_CODE_OAUTH_SCOPES",
    "CLAUDE_CODE_ACCOUNT_UUID", "CLAUDE_CODE_ORGANIZATION_UUID", "CLAUDE_CODE_USER_EMAIL",
    "CLAUDE_CODE_MESSAGING_SOCKET", "CLAUDE_CODE_MESSAGING_TOKEN",
    "CLAUDE_CODE_DESKTOP_APP_VERSION", "CLAUDE_CODE_EXECPATH",
    "CLAUDE_CODE_EMIT_TOOL_USE_SUMMARIES", "CLAUDE_CODE_ENABLE_ASK_USER_QUESTION_TOOL",
    "CLAUDE_CODE_ENABLE_SDK_FILE_CHECKPOINTING", "CLAUDE_CODE_REPORT_FINDINGS",
    "CLAUDE_CODE_EAGER_FLUSH", "CLAUDE_CODE_DISABLE_CRON",
    "CLAUDE_CODE_DISABLE_TERMINAL_TITLE", "CLAUDE_CODE_TERMINAL_MCP_TOOLS",
})

#: Would take a run off the subscription login (per-use billing or a cloud provider), or
#: point it at another endpoint. From The Chat Place's ``claude_cli.BILLING_VARS``.
CLAUDE_BILLING_VARS = frozenset({
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL",
    "ANTHROPIC_CUSTOM_HEADERS", "ANTHROPIC_BEDROCK_BASE_URL", "ANTHROPIC_VERTEX_BASE_URL",
    "ANTHROPIC_VERTEX_PROJECT_ID", "ANTHROPIC_FOUNDRY_API_KEY", "ANTHROPIC_FOUNDRY_BASE_URL",
    "ANTHROPIC_FOUNDRY_RESOURCE",
    "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY",
})

#: Every name ``claude_child_environment`` removes (it also removes the prefixes below). For a
#: terminal window, which can't be given an environment and has to unset them instead.
CLAUDE_STRIPPED_VARS = CLAUDE_SESSION_INJECTED_VARS | CLAUDE_BILLING_VARS

#: Whole families a host session sets, including names newer Claude Code versions add. User
#: settings (CLAUDE_CODE_GIT_BASH_PATH and the like) don't use these prefixes.
CLAUDE_SESSION_INJECTED_PREFIXES: Tuple[str, ...] = (
    "CLAUDE_CODE_SDK_", "CLAUDE_CODE_HOST_", "CLAUDE_CODE_MESSAGING_")


def claude_child_environment(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """The environment for a ``claude`` child: ``env`` (``os.environ`` by default) without
    ``CLAUDE_STRIPPED_VARS`` or names starting with ``CLAUDE_SESSION_INJECTED_PREFIXES``,
    matched case-insensitively, as Windows treats names. Everything else is kept, including
    settings the person chose such as ``CLAUDE_CONFIG_DIR``, proxies and timeouts. ``env``
    itself isn't changed.

    From The Chat Place's ``claude_cli.child_environment``."""
    base = dict(os.environ if env is None else env)
    return {k: v for k, v in base.items()
            if k.upper() not in CLAUDE_STRIPPED_VARS
            and not k.upper().startswith(CLAUDE_SESSION_INJECTED_PREFIXES)}


#: Would move Codex off the ChatGPT sign-in or to another endpoint.
#: From The Chat Place's ``platform_paths.CODEX_BILLING_VARS``.
CODEX_BILLING_VARS = frozenset({
    "CODEX_API_KEY", "CODEX_BASE_URL", "CODEX_CHATGPT_BASE_URL",
    "CODEX_AUTH_TOKEN", "CHATGPT_BASE_URL", "AZURE_API_KEY",
})

#: Whole families removed for Codex too: every OpenAI and Azure OpenAI setting.
CODEX_BILLING_PREFIXES: Tuple[str, ...] = ("OPENAI_", "AZURE_OPENAI_")


def codex_child_environment(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """The environment for a ``codex`` child: ``env`` (``os.environ`` by default) without
    ``CODEX_BILLING_VARS`` or names starting with ``CODEX_BILLING_PREFIXES``, matched
    case-insensitively. PATH, HOME and CODEX_HOME are kept so the CLI finds its login.
    ``env`` itself isn't changed.

    From The Chat Place's ``platform_paths.codex_child_environment``."""
    source = os.environ if env is None else env
    return {key: value for key, value in source.items()
            if key.upper() not in CODEX_BILLING_VARS
            and not key.upper().startswith(CODEX_BILLING_PREFIXES)}


# -- Windows process flags ------------------------------------------------------------------


def hidden_window_flags() -> int:
    """``creationflags`` that keep a console window from flashing up on Windows; 0 elsewhere.

    From The Chat Place's ``platform_paths.hidden_window_flags``."""
    if sys.platform == "win32":
        return subprocess.CREATE_NO_WINDOW
    return 0


# -- Claude sign-in -------------------------------------------------------------------------

#: ``problem`` values in a sign-in check that couldn't tell.
MISSING = "missing"            # no usable program (see ``ClaudeLookup.reason``)
TIMED_OUT = "timed_out"        # it didn't answer in time
NOT_STARTED = "not_started"    # it couldn't be started (``detail`` has the error)
TOO_OLD = "too_old"            # it doesn't know the command
UNREADABLE = "unreadable"      # it answered in a form that couldn't be read
NO_ANSWER = "no_answer"        # it printed nothing usable (``detail`` has what it said)


@dataclass(frozen=True)
class ClaudeSignIn:
    """What ``claude auth status --json`` said.

    ``known`` is False when Claude Code couldn't be asked; ``problem`` then says why (one of
    the constants above) and ``detail`` holds what it printed or the error, for a log or a
    message. ``auth_method`` is "claude.ai" for a subscription sign-in, "oauth_token" for a
    long-lived token made from one, or "api_key", "third_party" and the like.
    ``subscription_type`` is "pro", "max", "team" and so on.

    From The Chat Place's ``signin.SignIn``, without its wording."""

    known: bool
    logged_in: bool = False
    auth_method: str = ""
    api_provider: str = ""
    subscription_type: str = ""
    email: str = ""
    executable: str = ""
    problem: str = ""
    detail: str = ""
    lookup: Optional[ClaudeLookup] = None

    @property
    def subscription(self) -> bool:
        """A Claude subscription: a sign-in, or a long-lived token made from one
        (``claude setup-token``). Check ``logged_in`` as well."""
        return self.auth_method in ("claude.ai", "oauth_token")


#: Line starts where a JSON object may begin, after an optional byte-order mark.
_LINE_STARTS = re.compile(r"^[\ufeff \t]*\{", re.MULTILINE)
#: Terminal control codes: CSI ("ESC [2G"), OSC (a window title, ended by BEL or ESC \) and
#: other escapes ("ESC 7", "ESC ( B"). JSON can't hold a raw ESC, so none of an answer is lost.
_TERMINAL_CODES = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[ -/]*[0-~])")


def _plain(text: str) -> str:
    """``text`` without terminal control codes. From The Chat Place's ``signin._plain``."""
    return _TERMINAL_CODES.sub("", text)


def _json_in(text: str) -> Optional[dict]:
    """The answer in what ``claude auth status`` printed, or None: the first object starting
    a line that has ``loggedIn``. Some installs print a notice with it, which may hold braces
    or JSON of its own.

    From The Chat Place's ``signin._json_in``."""
    decoder = json.JSONDecoder()
    for start in _LINE_STARTS.finditer(text):
        try:
            data = decoder.raw_decode(text, start.end() - 1)[0]
        except ValueError:
            continue
        if isinstance(data, dict) and "loggedIn" in data:
            return data
    return None


def _why_no_answer(out) -> Tuple[str, str]:
    """(problem, detail) for an answer that couldn't be used. A version from before
    ``auth status`` says "unknown command"; JSON that couldn't be read is spread over lines
    whose first is just "{", so it isn't quoted.

    From The Chat Place's ``signin._no_answer``, as data."""
    stdout, stderr = _plain(out.stdout or ""), _plain(out.stderr or "")
    lines = (stderr or stdout).replace("\ufeff", "").splitlines()
    said = next((line.strip() for line in lines if line.strip()), "")
    lowered = said.lower()
    if "unknown" in lowered and ("command" in lowered or "option" in lowered):
        return TOO_OLD, said[:200]
    if "{" in stdout:
        return UNREADABLE, f"exit code {out.returncode}"
    return NO_ANSWER, said[:200] or f"exit code {out.returncode}"


def check_claude_sign_in(executable: Optional[str] = None, run=subprocess.run,
                         timeout: float = 20) -> ClaudeSignIn:
    """Ask ``<claude> auth status --json`` whether Claude Code is signed in. It answers at
    once and at no cost. The child gets ``claude_child_environment()``, so an API key set for
    other tools doesn't count. ``executable`` defaults to ``find_claude()``; ``run`` is for
    tests.

    From The Chat Place's ``signin.check``."""
    lookup = None
    if not executable:
        lookup = find_claude()
        if not lookup.path:
            return ClaudeSignIn(False, problem=MISSING, lookup=lookup)
        executable = lookup.path
    try:
        out = run([executable, "auth", "status", "--json"], capture_output=True, text=True,
                  encoding="utf-8", errors="replace", timeout=timeout,
                  env=claude_child_environment(), creationflags=hidden_window_flags())
    except subprocess.TimeoutExpired:
        return ClaudeSignIn(False, executable=executable, problem=TIMED_OUT,
                            detail=f"{timeout:g} seconds", lookup=lookup)
    except (OSError, subprocess.SubprocessError) as exc:
        return ClaudeSignIn(False, executable=executable, problem=NOT_STARTED,
                            detail=str(exc), lookup=lookup)
    data = _json_in(_plain(out.stdout or ""))
    if data is None:
        problem, detail = _why_no_answer(out)
        return ClaudeSignIn(False, executable=executable, problem=problem, detail=detail,
                            lookup=lookup)
    return ClaudeSignIn(True, logged_in=bool(data.get("loggedIn")),
                        auth_method=str(data.get("authMethod") or ""),
                        api_provider=str(data.get("apiProvider") or ""),
                        subscription_type=str(data.get("subscriptionType") or ""),
                        email=str(data.get("email") or ""), executable=executable,
                        lookup=lookup)


#: ``tokenSource`` values that are the subscription: a claude.ai sign-in, and the long-lived
#: token ``claude setup-token`` makes from one. From The Chat Place's
#: ``billing.SUBSCRIPTION_TOKEN_SOURCES``.
CLAUDE_SUBSCRIPTION_TOKEN_SOURCES: Tuple[str, ...] = ("claude.ai", "CLAUDE_CODE_OAUTH_TOKEN")


def _no_source(source) -> bool:
    """From The Chat Place's ``billing._no_source``."""
    return source is None or source in ("", "none")


def _is_init_event(event) -> bool:
    return (isinstance(event, dict) and event.get("type") == "system"
            and event.get("subtype") == "init")


def claude_api_key_source(event) -> Optional[str]:
    """The ``apiKeySource`` of a stream-json ``system/init`` event, or None for any other
    event or a missing value. On a subscription login it is "none"."""
    if not _is_init_event(event):
        return None
    source = event.get("apiKeySource")
    return source if isinstance(source, str) else None


def claude_token_problem_source(account) -> Optional[str]:
    """A ``tokenSource`` that isn't the subscription, or None. ``account`` is a dict holding
    ``tokenSource``: a ``system/init`` event, or the ``account`` in Claude Code's answer to
    ``initialize``. Missing, "", "none" and ``CLAUDE_SUBSCRIPTION_TOKEN_SOURCES`` are the
    subscription (or no sign-in, which Claude Code refuses itself). Anything else, such as
    ``ANTHROPIC_AUTH_TOKEN`` from a settings file's ``env``, or a source not known yet, is
    returned: a token whose billing can't be checked.

    From The Chat Place's ``billing.token_problem_source``."""
    source = account.get("tokenSource") if isinstance(account, dict) else None
    if _no_source(source) or source in CLAUDE_SUBSCRIPTION_TOKEN_SOURCES:
        return None
    return source if isinstance(source, str) else repr(source)


def claude_uses_api_key(source) -> bool:
    """Whether Claude Code is about to run off the subscription, so a run should be stopped
    before a message is sent.

    Given an ``apiKeySource`` (or None), True for anything but "none", "" or missing; a value
    that isn't a string counts as a key. Given a whole ``system/init`` event, True when its
    ``apiKeySource`` says so or its ``tokenSource`` isn't the subscription
    (``claude_token_problem_source``). Any other dict raises ValueError, so passing the wrong
    event can't read as "go ahead".

    This catches only what the init event shows. ``claude_child_environment`` removes
    billing variables from the child's environment, but it can't reach settings files: an
    ``env.ANTHROPIC_BASE_URL`` in Claude Code's settings still points it at another endpoint
    without the init event saying so.

    From The Chat Place's ``claude_cli.api_key_problem`` (as a yes or no) and
    ``billing.token_problem_source``."""
    if isinstance(source, dict):
        if not _is_init_event(source):
            raise ValueError("Not a system/init event")
        return (not _no_source(source.get("apiKeySource"))
                or claude_token_problem_source(source) is not None)
    return not _no_source(source)


# -- Codex sign-in, the plain way -----------------------------------------------------------


@dataclass(frozen=True)
class CodexLoginStatus:
    """What ``codex login status`` said.

    ``method`` is "chatgpt", "api_key", "other" (signed in some other way) or "" (not signed
    in or not known). ``known`` is False when Codex couldn't be asked or its answer wasn't
    recognized; ``problem`` then is one of ``MISSING``, ``TIMED_OUT``, ``NOT_STARTED`` or
    ``NO_ANSWER``, and ``detail`` holds what it printed or the error. ``text`` is the status
    line itself ("Logged in using ChatGPT")."""

    known: bool
    logged_in: bool = False
    method: str = ""
    text: str = ""
    executable: str = ""
    problem: str = ""
    detail: str = ""

    @property
    def chatgpt(self) -> bool:
        """Signed in with a ChatGPT account, the subscription."""
        return self.logged_in and self.method == "chatgpt"


def check_codex_login(executable: Optional[str] = None, run=subprocess.run,
                      timeout: float = 20) -> CodexLoginStatus:
    """Ask ``<codex> login status`` how Codex is signed in. Codex 0.172 prints "Logged in
    using ChatGPT", "Logged in using an API key - ..." or "Not logged in" on stderr (exit code
    0 when signed in, 1 when not), after any warnings, so both streams are read and the
    status line is looked for. The child gets ``codex_child_environment()``. For whether a
    ChatGPT sign-in also has the default model provider, use
    ``codex_app_server.check_account``. ``executable`` defaults to ``find_codex()``; ``run``
    is for tests."""
    executable = executable or find_codex()
    if not executable:
        return CodexLoginStatus(False, problem=MISSING)
    try:
        out = run([executable, "login", "status"], capture_output=True, text=True,
                  encoding="utf-8", errors="replace", timeout=timeout,
                  env=codex_child_environment(), creationflags=hidden_window_flags())
    except subprocess.TimeoutExpired:
        return CodexLoginStatus(False, executable=executable, problem=TIMED_OUT,
                                detail=f"{timeout:g} seconds")
    except (OSError, subprocess.SubprocessError) as exc:
        return CodexLoginStatus(False, executable=executable, problem=NOT_STARTED,
                                detail=str(exc))
    lines = [line.strip() for line in
             _plain((out.stdout or "") + "\n" + (out.stderr or "")).replace("\ufeff", "")
             .splitlines() if line.strip()]
    for line in lines:
        # "Logged in using an API key - sk-proj-***ABCDE": whatever the wording, nothing
        # after " - " is kept, so no part of a key reaches ``text`` or ``detail``.
        line = line.split(" - ", 1)[0].strip()
        lowered = line.lower()
        if lowered.startswith("not logged in"):
            return CodexLoginStatus(True, text=line[:200], executable=executable)
        if lowered.startswith("logged in using chatgpt"):
            return CodexLoginStatus(True, True, "chatgpt", line[:200], executable)
        if lowered.startswith("logged in using an api key"):
            return CodexLoginStatus(True, True, "api_key", line[:200], executable)
        if lowered.startswith("logged in"):
            return CodexLoginStatus(True, True, "other", line[:200], executable)
    said = lines[-1].split(" - ", 1)[0].strip()[:200] if lines else ""
    return CodexLoginStatus(False, executable=executable, problem=NO_ANSWER,
                            detail=said or f"exit code {out.returncode}")


# -- Finding muse ---------------------------------------------------------------------------

def muse_native_candidates() -> List[Path]:
    """Where the native ``muse`` is when it isn't on the PATH, in the order looked in.

    Windows: the installer's folder under ``%LOCALAPPDATA%\\Programs\\muse`` (the newest
    ``muse-bin-*.exe`` first). Elsewhere the usual bins. A desktop-launched app doesn't get
    the shell's PATH, so these are looked in by name, as for ``claude``."""
    home = Path.home()
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        folder = Path(local) / "Programs" / "muse"
        try:
            bins = sorted((p for p in folder.glob("muse-bin-*.exe") if p.is_file()),
                          reverse=True)
        except OSError:
            bins = []
        return bins + [folder / "muse.exe"]
    if sys.platform == "darwin":
        return [home / ".local" / "bin" / "muse",
                Path("/opt/homebrew/bin/muse"), Path("/usr/local/bin/muse")]
    return [home / ".local" / "bin" / "muse", Path("/usr/local/bin/muse"),
            Path("/home/linuxbrew/.linuxbrew/bin/muse"), Path("/usr/bin/muse")]


def _muse_behind_shim(script: str) -> Optional[str]:
    """The native ``muse-bin-*.exe`` beside a ``muse.cmd`` launcher shim, or None.

    The shim runs a PowerShell launcher script, which cmd.exe would re-read; the native
    program it launches takes its arguments as they are, so it is started directly."""
    folder = Path(script).parent
    try:
        bins = sorted((p for p in folder.glob("muse-bin-*.exe") if p.is_file()),
                      reverse=True)
    except OSError:
        return None
    for candidate in bins:
        if is_native_program(str(candidate)):
            return str(candidate)
    return None


def find_muse(which=None, native_candidates=None) -> Optional[str]:
    """The native ``muse`` program, or None. The one on the PATH is used if it's a native
    program; a ``muse.cmd`` / ``.bat`` / ``.ps1`` shim is never run — the native program
    beside it is used instead. Otherwise the folders in ``muse_native_candidates`` are
    looked in. ``which`` and ``native_candidates`` are for tests."""
    import shutil

    which = which or shutil.which
    if native_candidates is None:
        native_candidates = muse_native_candidates()
    found = which("muse")
    if found and is_native_program(found):
        return found
    if found and found.lower().endswith(SCRIPT_SUFFIXES):
        native = _muse_behind_shim(found)
        if native:
            return native
    for candidate in native_candidates:
        if is_native_program(str(candidate)):
            return str(candidate)
    return None


# -- Muse child environment -----------------------------------------------------------------

#: Would take a ``muse`` run off the subscription login: the Model API key. ``META_API_KEY``
#: always wins over the account login in the CLI, and ``MODEL_API_KEY`` is the same key
#: under the API's name, so both go.
MUSE_BILLING_VARS = frozenset({"META_API_KEY", "MODEL_API_KEY"})


def muse_child_environment(env: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """The environment for a ``muse`` child: ``env`` (``os.environ`` by default) without
    ``MUSE_BILLING_VARS``, matched case-insensitively. PATH and HOME are kept so the CLI
    finds its login. ``env`` itself isn't changed."""
    source = os.environ if env is None else env
    return {key: value for key, value in source.items()
            if key.upper() not in MUSE_BILLING_VARS}


# -- Muse sign-in ---------------------------------------------------------------------------

@dataclass(frozen=True)
class MuseLoginStatus:
    """What ``muse usage`` said.

    ``known`` is False when Muse couldn't be asked or its answer wasn't recognized;
    ``problem`` then is one of ``MISSING``, ``TIMED_OUT``, ``NOT_STARTED`` or
    ``NO_ANSWER``, and ``detail`` holds what it printed or the error. ``tier`` is the
    subscription plan name ("Muse Code Everyday Usage"), or "" on pay-as-you-go."""

    known: bool
    logged_in: bool = False
    tier: str = ""
    text: str = ""
    executable: str = ""
    problem: str = ""
    detail: str = ""

    @property
    def subscription(self) -> bool:
        """Signed in on a Muse subscription, not an API key."""
        return self.logged_in and bool(self.tier)


def check_muse_login(executable: Optional[str] = None, run=subprocess.run,
                     timeout: float = 30) -> MuseLoginStatus:
    """Ask ``muse usage`` how Muse is signed in. It prints "Tier: ..." with window and
    weekly allowance lines on a subscription, and "No subscription allowance (api_key)"
    when an API key (from the environment or ``muse auth set``) is in charge — the CLI
    states that ``META_API_KEY`` always takes priority over the account login. Measured
    with Muse 1.5. The child gets ``muse_child_environment()``, so an API key in the
    caller's environment can't shadow the login this checks. ``executable`` defaults to
    ``find_muse()``; ``run`` is for tests."""
    executable = executable or find_muse()
    if not executable:
        return MuseLoginStatus(False, problem=MISSING)
    try:
        out = run([executable, "usage"], capture_output=True, text=True,
                  encoding="utf-8", errors="replace", timeout=timeout,
                  env=muse_child_environment(), creationflags=hidden_window_flags())
    except subprocess.TimeoutExpired:
        return MuseLoginStatus(False, executable=executable, problem=TIMED_OUT,
                               detail=f"{timeout:g} seconds")
    except (OSError, subprocess.SubprocessError) as exc:
        return MuseLoginStatus(False, executable=executable, problem=NOT_STARTED,
                               detail=str(exc))
    lines = [line.strip() for line in
             _plain((out.stdout or "") + "\n" + (out.stderr or "")).replace("\ufeff", "")
             .splitlines() if line.strip()]
    for line in lines:
        lowered = line.lower()
        if lowered.startswith("tier:"):
            tier = line.split(":", 1)[1].strip()
            return MuseLoginStatus(True, True, tier, line[:200], executable)
        if "no subscription allowance" in lowered:
            # An API key is in charge (environment or stored): not a subscription.
            return MuseLoginStatus(True, True, "", line[:200], executable)
        if "not logged in" in lowered or "not signed in" in lowered:
            return MuseLoginStatus(True, False, "", line[:200], executable)
    said = lines[-1][:200] if lines else ""
    return MuseLoginStatus(False, executable=executable, problem=NO_ANSWER,
                           detail=said or f"exit code {out.returncode}")


# -- Process tree ---------------------------------------------------------------------------

CREATE_SUSPENDED = 0x00000004


class ProcessTree:
    """Lets a child process be killed together with everything it started.

    On Windows the child goes into a Job Object with KILL_ON_JOB_CLOSE, so terminating the
    job, closing it, or the app exiting ends the whole tree: claude and codex run tools as
    child processes, and killing only the parent would leave a long build or test run going.

    The child is created suspended and only resumed once it is in the job, so nothing it
    starts can escape the job in between. If the job can't be set up the child is still
    resumed, and ``kill`` falls back to ``taskkill /T /F``.

    Elsewhere the child gets its own process group. ``kill`` sends the group SIGKILL, and so
    does ``close``, to match the job's kill-on-close, but only while the attached ``Popen``
    hasn't reaped the child (its ``returncode`` is None): until then the child's id, which is
    the group's, can't belong to anyone else. Once it has been reaped the id may be reused by
    an unrelated group leader, so nothing is sent; to sweep up what a child left running,
    call ``kill`` or ``close`` before ``wait``. The window that remains is another thread
    reaping the child between that check and the signal.

    The limits on macOS and Linux: a descendant that leaves the group (``setsid``,
    ``setpgid``, a daemon that double-forks) isn't reached, and if it still holds the child's
    stdout, a reader of that pipe doesn't see it end. ``codex_app_server`` allows for that by
    not waiting on its reader forever.

    ``close`` is final: after it, ``kill`` and ``close`` do nothing, so a process id that may
    have been reused is never signalled. ``kill`` and ``close`` may be called from different
    threads.

    Use::

        tree = ProcessTree()
        process = subprocess.Popen(argv, ..., **tree.popen_kwargs())
        tree.attach(process)
        ...
        tree.kill()    # to cancel
        tree.close()   # always, when done

    From The Chat Place's ``platform_paths.ProcessTree``, with a lock, ``close`` being final,
    a group kill on ``close`` outside Windows, no group kill once the child is reaped, and a
    time limit on ``taskkill``."""

    def __init__(self) -> None:
        import threading

        self._lock = threading.Lock()
        self._closed = False
        self._job = None
        self._pid: Optional[int] = None
        self._process = None

    def _group_still_ours(self) -> bool:
        """Outside Windows: whether the child hasn't been reaped, so its id (the group's)
        can't have been reused."""
        return getattr(self._process, "returncode", None) is None

    @staticmethod
    def popen_kwargs() -> dict:
        """What to pass to ``subprocess.Popen``: hidden and suspended on Windows, a new
        session (and so process group) elsewhere."""
        if sys.platform == "win32":
            return {"creationflags": hidden_window_flags() | CREATE_SUSPENDED}
        return {"start_new_session": True}

    def attach(self, process) -> None:
        """Put a (suspended) child into the job, then let it run. Raises OSError if a real
        Windows child can't be resumed, after killing it, so nothing waits on a process that
        never started. Raises OSError after ``close``."""
        pid = getattr(process, "pid", None)
        handle = getattr(process, "_handle", None)
        with self._lock:
            if self._closed:
                raise OSError("This process tree is closed.")
            self._pid = pid if isinstance(pid, int) else None
            self._process = process
            if sys.platform != "win32" or self._pid is None or handle is None:
                return
            try:
                self._job = _create_kill_on_close_job()
                if self._job is not None and not _assign_to_job(self._job, int(handle)):
                    _close_handle(self._job)
                    self._job = None
            except Exception:  # noqa: BLE001 - fall back to taskkill
                self._job = None
        if not _resume_process(int(handle)):
            try:
                process.kill()
            except OSError:
                pass
            raise OSError("Couldn't start the program (it could not be resumed).")

    def kill(self) -> None:
        """End the child and everything it started. Does nothing after ``close``."""
        with self._lock:
            if self._closed or self._pid is None:
                return
            if sys.platform == "win32":
                if self._job is not None and _kernel32().TerminateJobObject(self._job, 1):
                    return
                try:
                    subprocess.run(["taskkill", "/T", "/F", "/PID", str(self._pid)],
                                   capture_output=True, timeout=TASKKILL_SECONDS,
                                   creationflags=hidden_window_flags())
                except (OSError, subprocess.SubprocessError):
                    pass
                return
            if self._group_still_ours():
                _kill_group(self._pid)

    def members(self) -> frozenset:
        """The processes in this tree now, as far as can be told: the job's on Windows,
        otherwise only the one started. Empty after ``close``."""
        with self._lock:
            own = frozenset() if self._pid is None else frozenset((self._pid,))
            job = self._job
            return own | _job_process_ids(job) if job is not None else own

    def close(self) -> None:
        """End anything still in the tree and let go of it: closing the job (whose
        KILL_ON_JOB_CLOSE ends what's in it) on Windows, a SIGKILL to the process group
        elsewhere while the child hasn't been reaped. On Windows without a job, nothing is
        killed here: ``taskkill`` by process id could reach a process that took a finished
        child's id. Safe to call twice."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            job, pid = self._job, self._pid
            ours = self._group_still_ours()
            self._job = self._pid = self._process = None
            if job is not None:
                _close_handle(job)
            elif pid is not None and sys.platform != "win32" and ours:
                _kill_group(pid)


#: The longest ``ProcessTree.kill`` waits for ``taskkill``, when Windows gave no job.
TASKKILL_SECONDS = 10


def _kill_group(pid: int) -> None:
    """SIGKILL the process group ``pid`` leads, if it still exists."""
    import signal

    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass


_K32 = None


def _kernel32():
    """kernel32 with argument and result types declared, so 64-bit handles are passed whole
    instead of being truncated to C ints."""
    global _K32
    if _K32 is not None:
        return _K32
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
    k.CreateJobObjectW.restype = wintypes.HANDLE
    k.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int,
                                          wintypes.LPVOID, wintypes.DWORD]
    k.SetInformationJobObject.restype = wintypes.BOOL
    k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
    k.AssignProcessToJobObject.restype = wintypes.BOOL
    k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
    k.TerminateJobObject.restype = wintypes.BOOL
    k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                            wintypes.DWORD, wintypes.LPVOID]
    k.QueryInformationJobObject.restype = wintypes.BOOL
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    k.CloseHandle.restype = wintypes.BOOL
    _K32 = k
    return k


def _resume_process(handle: int) -> bool:
    """Resume a process created with CREATE_SUSPENDED (its only thread)."""
    import ctypes
    from ctypes import wintypes

    ntdll = ctypes.WinDLL("ntdll")
    ntdll.NtResumeProcess.argtypes = [wintypes.HANDLE]
    ntdll.NtResumeProcess.restype = ctypes.c_long
    return ntdll.NtResumeProcess(handle) == 0


def _create_kill_on_close_job():
    import ctypes
    from ctypes import wintypes

    class IO_COUNTERS(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in (
            "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
            "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64),
                    ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD),
                    ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t),
                    ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t),
                    ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class EXTENDED(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO_COUNTERS),
                    ("ProcessMemoryLimit", ctypes.c_size_t),
                    ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t),
                    ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k = _kernel32()
    job = k.CreateJobObjectW(None, None)
    if not job:
        return None
    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k.SetInformationJobObject(job, 9,  # JobObjectExtendedLimitInformation
                                     ctypes.byref(info), ctypes.sizeof(info)):
        _close_handle(job)
        return None
    return job


def _job_process_ids(job, rooms=(1024, 65536)) -> frozenset:
    """The process ids in a job (none if Windows won't say). A list too small for a big
    build's processes is tried once larger."""
    import ctypes
    from ctypes import wintypes

    for room in rooms:
        class PROCESS_ID_LIST(ctypes.Structure):
            _fields_ = [("NumberOfAssignedProcesses", wintypes.DWORD),
                        ("NumberOfProcessIdsInList", wintypes.DWORD),
                        ("ProcessIdList", ctypes.c_size_t * room)]

        found = PROCESS_ID_LIST()
        if _kernel32().QueryInformationJobObject(job, 3, ctypes.byref(found),  # BasicProcessIdList
                                                 ctypes.sizeof(found), None):
            return frozenset(found.ProcessIdList[:found.NumberOfProcessIdsInList])
    return frozenset()


def _assign_to_job(job, process_handle: int) -> bool:
    return bool(_kernel32().AssignProcessToJobObject(job, process_handle))


def _close_handle(handle) -> None:
    _kernel32().CloseHandle(handle)
