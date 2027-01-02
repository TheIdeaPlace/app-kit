"""cli_agents: finding claude and codex, their environments, sign-in checks, process trees.

Most of these come from The Chat Place's tests/test_claude_cli.py, test_signin.py and
test_codex_rpc.py. Paths for other systems are tested by pretending to be on them, with
folders under tmp_path; nothing here needs Claude Code or Codex installed.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from theideaplace_appkit import cli_agents
from theideaplace_appkit.cli_agents import (ClaudeLookup, find_claude, find_codex,
                                            is_native_program)

windows_only = pytest.mark.skipif(sys.platform != "win32", reason="Windows-only")
posix_only = pytest.mark.skipif(sys.platform == "win32", reason="POSIX permissions")


def _native(path, header=b"MZ synthetic"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header)
    path.chmod(0o755)
    return path


# -- finding claude -------------------------------------------------------------------------


def test_find_claude_prefers_the_native_program_on_the_path(tmp_path):
    native = str(_native(tmp_path / "claude.exe"))
    other = _native(tmp_path / "other" / "claude.exe")
    lookup = find_claude(which=lambda n: native, native_candidates=[other])
    assert lookup == ClaudeLookup(native) and lookup.found


@pytest.mark.parametrize("script", ["C:\\npm\\claude.CMD", "C:\\npm\\claude.bat",
                                    "C:\\npm\\claude.ps1"])
def test_find_claude_refuses_scripts(script, tmp_path):
    lookup = find_claude(which=lambda n: script, native_candidates=[])
    assert lookup.path is None and lookup.reason == cli_agents.CLAUDE_IS_SCRIPT
    assert lookup.refused == script and not lookup.found
    native = _native(tmp_path / "claude.exe")
    assert find_claude(which=lambda n: script, native_candidates=[native]).path == str(native)


@pytest.mark.parametrize("content", [b"", b"#!/bin/sh\nexec ~/.claude/local/claude \"$@\"\n",
                                     b"echo not a program"])
def test_find_claude_never_returns_a_wrapper_or_an_empty_file(tmp_path, content):
    """Only a native program, on the PATH and among the candidates alike."""
    wrapper = _native(tmp_path / "bin" / "claude", content)
    candidate = _native(tmp_path / "local" / "claude", content)
    lookup = find_claude(which=lambda n: str(wrapper), native_candidates=[candidate])
    assert lookup == ClaudeLookup(None, cli_agents.CLAUDE_IS_SCRIPT, str(wrapper))
    native = _native(tmp_path / "native" / "claude", b"\x7fELF")
    assert find_claude(which=lambda n: str(wrapper),
                       native_candidates=[candidate, native]).path == str(native)


def test_find_claude_missing():
    lookup = find_claude(which=lambda n: None, native_candidates=[])
    assert lookup == ClaudeLookup(None, cli_agents.CLAUDE_NOT_FOUND)


def test_find_claude_uses_the_native_program_behind_an_npm_shim(tmp_path):
    """A newer npm install's claude.cmd starts the native claude.exe, which is used
    directly, never through cmd.exe."""
    npm = tmp_path / "npm"
    exe = _native(npm / "node_modules" / "@anthropic-ai" / "claude-code" / "bin" / "claude.exe")
    shim = npm / "claude.cmd"
    shim.write_text("@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n"
                    ":start\r\nSETLOCAL\r\nCALL :find_dp0\r\n"
                    '"%dp0%\\node_modules\\@anthropic-ai\\claude-code\\bin\\claude.exe"   %*\r\n')
    lookup = find_claude(which=lambda n: str(shim), native_candidates=[])
    assert lookup.path is not None and Path(lookup.path).samefile(exe)
    # Not if what it names isn't a native program.
    exe.write_bytes(b"")
    assert find_claude(which=lambda n: str(shim), native_candidates=[]).path is None
    # An old shim that runs cli.js through Node is refused, even with node.exe beside it
    # (nvm-windows), which it also names.
    exe.unlink()
    (npm / "node.exe").write_bytes(b"")
    shim.write_text(
        "@ECHO off\r\nGOTO start\r\n:find_dp0\r\nSET dp0=%~dp0\r\nEXIT /b\r\n:start\r\n"
        "SETLOCAL\r\nCALL :find_dp0\r\n\r\n"
        'IF EXIST "%dp0%\\node.exe" (\r\n  SET "_prog=%dp0%\\node.exe"\r\n) ELSE (\r\n'
        '  SET "_prog=node"\r\n  SET PATHEXT=%PATHEXT:;.JS;=;%\r\n)\r\n\r\n'
        'endLocal & goto #_undefined_# 2>NUL || title %COMSPEC% & "%_prog%"  '
        '"%dp0%\\node_modules\\@anthropic-ai\\claude-code\\cli.js" %*\r\n')
    lookup = find_claude(which=lambda n: str(shim), native_candidates=[])
    assert lookup.path is None and lookup.reason == cli_agents.CLAUDE_IS_SCRIPT


def test_find_claude_refuses_a_node_script(tmp_path):
    """An old npm install on a Mac: a JavaScript file that needs Node, which an app started
    from the Finder can't find."""
    script = tmp_path / "claude"
    script.write_text("#!/usr/bin/env node\nrequire('./cli.js')\n")
    native = _native(tmp_path / "native-claude", b"\xcf\xfa\xed\xfe")
    lookup = find_claude(which=lambda n: str(script), native_candidates=[])
    assert lookup.path is None and lookup.reason == cli_agents.CLAUDE_IS_SCRIPT
    lookup = find_claude(which=lambda n: str(script), native_candidates=[script, native])
    assert lookup.path == str(native)


def test_claude_is_looked_for_where_installers_put_it(monkeypatch, tmp_path):
    """Off the PATH, as for an app started from the Finder: the native installer's,
    Homebrew's and npm's folders on a Mac, the native installer's and WinGet's on Windows,
    and on Linux the native installer's first."""
    monkeypatch.setattr(cli_agents.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(cli_agents.sys, "platform", "darwin")
    mac = cli_agents.claude_native_candidates()
    assert mac[0] == tmp_path / ".local" / "bin" / "claude"
    assert Path("/opt/homebrew/bin/claude") in mac and Path("/usr/local/bin/claude") in mac
    assert cli_agents.claude_install_command() == cli_agents.INSTALL_SH
    monkeypatch.setattr(cli_agents.sys, "platform", "linux")
    linux = cli_agents.claude_native_candidates()
    assert linux[0] == tmp_path / ".local" / "bin" / "claude"
    assert Path("/home/linuxbrew/.linuxbrew/bin/claude") in linux
    monkeypatch.setattr(cli_agents.sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    windows = cli_agents.claude_native_candidates()
    assert windows[0] == tmp_path / ".local" / "bin" / "claude.exe"
    assert windows[1] == tmp_path / "Local" / "Microsoft" / "WinGet" / "Links" / "claude.exe"
    assert cli_agents.claude_install_command() == "irm https://claude.ai/install.ps1 | iex"


def test_the_real_claude_lookup_finds_a_program_or_nothing():
    """On each CI system, with or without Claude Code installed: never a script."""
    lookup = find_claude()
    if lookup.path is None:
        assert lookup.reason in (cli_agents.CLAUDE_IS_SCRIPT, cli_agents.CLAUDE_NOT_FOUND)
    else:
        assert is_native_program(lookup.path)


def _program_on_path(tmp_path, monkeypatch, name):
    """A real native program (a copy of this Python) named ``name``, first on the PATH."""
    import shutil
    folder = tmp_path / "path"
    folder.mkdir(exist_ok=True)
    program = folder / (name + (".exe" if sys.platform == "win32" else ""))
    shutil.copy(sys.executable, program)
    monkeypatch.setenv("PATH", str(folder) + os.pathsep + os.environ.get("PATH", ""))
    return program


def test_the_real_claude_lookup_finds_a_program_on_the_path(tmp_path, monkeypatch):
    """The real lookup (shutil.which, this system's headers and permissions) on each CI
    system, with a real native program to find."""
    program = _program_on_path(tmp_path, monkeypatch, "claude")
    lookup = find_claude()
    assert lookup.path is not None and Path(lookup.path).samefile(program)


def test_the_real_codex_lookup_finds_a_program_on_the_path(tmp_path, monkeypatch):
    program = _program_on_path(tmp_path, monkeypatch, "codex")
    found = find_codex()
    assert found is not None and Path(found).samefile(program)


# -- finding codex --------------------------------------------------------------------------


@pytest.mark.parametrize("header,suffix", [(b"#!/usr/bin/node\n", ""),
                                           (b"#!/bin/sh\n", ""), (b"@echo off", ".cmd"),
                                           (b"MZ", ".bat"), (b"MZ", ".ps1"), (b"text", "")])
def test_codex_lookup_refuses_scripts(tmp_path, header, suffix):
    path = _native(tmp_path / ("codex" + suffix), header)
    assert find_codex(which=lambda name: str(path), native_candidates=[]) is None
    assert not is_native_program(str(path))


@pytest.mark.parametrize("header", [b"MZ\x90\x00", b"\x7fELF", b"\xcf\xfa\xed\xfe",
                                    b"\xca\xfe\xba\xbe", b"\xfe\xed\xfa\xce"])
def test_native_headers_are_programs(tmp_path, header):
    assert is_native_program(str(_native(tmp_path / "codex", header)))


@posix_only
def test_a_native_file_that_cant_be_run_isnt_a_program(tmp_path):
    path = _native(tmp_path / "codex", b"\x7fELF")
    path.chmod(0o644)
    assert not is_native_program(str(path))
    assert not is_native_program(str(tmp_path / "missing"))


def test_codex_lookup_finds_a_native_candidate_after_a_rejected_shim(tmp_path):
    shim = tmp_path / "codex.cmd"
    shim.write_bytes(b"@echo off")
    native = _native(tmp_path / "codex.exe", b"MZ native fixture")
    assert find_codex(which=lambda name: str(shim), native_candidates=[native]) == str(native)


@pytest.mark.parametrize("native", [False, True])
def test_finder_lookup_finds_only_a_native_chatgpt_bundle(tmp_path, monkeypatch, native):
    monkeypatch.setattr(cli_agents.sys, "platform", "darwin")
    monkeypatch.setattr(cli_agents.Path, "home", lambda: tmp_path)
    path = tmp_path / ("Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/"
                       "Contents/MacOS/codex")
    _native(path, b"\xcf\xfa\xed\xfe" if native else b"#!/bin/sh")
    candidates = [p for p in cli_agents.codex_native_candidates() if _under(p, tmp_path)]
    monkeypatch.setattr(cli_agents, "codex_native_candidates", lambda: candidates)
    assert find_codex(which=lambda _: None) == (str(path) if native else None)


def _under(path, folder):
    try:
        Path(path).relative_to(folder)
        return True
    except ValueError:
        return False


def test_mac_candidates_include_homebrew_chatgpt_and_codex_packages(monkeypatch, tmp_path):
    monkeypatch.setattr(cli_agents.sys, "platform", "darwin")
    monkeypatch.setattr(cli_agents.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    candidates = cli_agents.codex_native_candidates()
    assert candidates[0] == Path("/opt/homebrew/bin/codex")
    suffix = "Applications/ChatGPT.app/Contents/Resources/codex-cli/CodexCLI.app/Contents/MacOS/codex"
    assert Path("/" + suffix) in candidates
    assert tmp_path / suffix in candidates
    assert tmp_path / ".codex/packages/standalone/current/bin/codex" in candidates
    assert candidates[-1] == tmp_path / ".codex/packages/app-server-daemon/current/bin/codex"


@pytest.mark.parametrize("layout", ["bin", "codex"])
def test_npm_native_payload_is_found_without_running_js(tmp_path, monkeypatch, layout):
    import platform
    monkeypatch.setattr(cli_agents.sys, "platform", "darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    monkeypatch.setattr(cli_agents.Path, "home", lambda: tmp_path)
    path = _native(tmp_path / (".npm-global/lib/node_modules/@openai/codex/node_modules/"
                               "@openai/codex-darwin-arm64/vendor/aarch64-apple-darwin")
                   / layout / "codex", b"\xcf\xfa\xed\xfe")
    candidates = [p for p in cli_agents.codex_native_candidates() if _under(p, tmp_path)]
    assert find_codex(which=lambda _: None, native_candidates=candidates) == str(path)


def _windows_lookup(tmp_path, monkeypatch):
    import platform
    monkeypatch.setattr(cli_agents.sys, "platform", "win32")
    monkeypatch.setattr(platform, "machine", lambda: "ARM64")
    monkeypatch.setattr(cli_agents.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))
    monkeypatch.delenv("CODEX_HOME", raising=False)


def test_windows_relocated_bundle_and_native_npm_candidates(tmp_path, monkeypatch):
    _windows_lookup(tmp_path, monkeypatch)
    native = _native(tmp_path / "local/OpenAI/Codex/bin/build-hash/codex.exe")
    candidates = cli_agents.codex_native_candidates()
    assert native in candidates
    assert tmp_path / "local/Programs/OpenAI/Codex/bin/codex.exe" in candidates
    assert any("codex-win32-arm64" in str(p) for p in candidates)
    assert find_codex(which=lambda _: None) == str(native)


@windows_only
def test_windows_current_app_build_precedes_a_stale_top_level_copy(tmp_path, monkeypatch):
    """The Codex app can leave an old bin/codex.exe that can't read the configuration the
    current hash-named build wrote."""
    _windows_lookup(tmp_path, monkeypatch)
    stale = _native(tmp_path / "local/OpenAI/Codex/bin/codex.exe")
    current = _native(tmp_path / "local/OpenAI/Codex/bin/current-build/codex.exe")
    candidates = cli_agents.codex_native_candidates()
    assert candidates.index(current) < candidates.index(stale)
    assert find_codex(which=lambda _: None) == str(current)


@windows_only
def test_windows_daemon_package_found_only_through_the_current_junction(tmp_path, monkeypatch):
    """The daemon-only install has no command on PATH. Only the installer's ``current``
    junction counts: a newer or staging release may be half-written, and the sandbox helper
    copy isn't one to start."""
    import _winapi
    _windows_lookup(tmp_path, monkeypatch)
    packages = tmp_path / ".codex/packages/app-server-daemon"
    _native(tmp_path / ".codex/.sandbox-bin/codex.exe")
    _native(packages / "releases/9.9.9-aarch64-pc-windows-msvc/bin/codex.exe")
    _native(packages / "releases/.staging.1.0.0-aarch64-pc-windows-msvc.42/bin/codex.exe")
    assert find_codex(which=lambda _: None) is None
    release = packages / "releases/0.162.1-aarch64-pc-windows-msvc"
    _native(release / "bin/codex.exe")
    _winapi.CreateJunction(str(release), str(packages / "current"))
    assert find_codex(which=lambda _: None) == str(packages / "current/bin/codex.exe")


@windows_only
@pytest.mark.parametrize("layout", ["bin/codex.exe", "codex.exe"])
def test_windows_standalone_package_respects_an_absolute_codex_home(tmp_path, monkeypatch,
                                                                    layout):
    _windows_lookup(tmp_path, monkeypatch)
    home = tmp_path / "elsewhere"
    monkeypatch.setenv("CODEX_HOME", str(home))
    native = _native(home / "packages/standalone/current" / layout)
    _native(tmp_path / ".codex/packages/standalone/current" / layout)
    assert find_codex(which=lambda _: None) == str(native)
    # A relative CODEX_HOME would depend on the working folder, and a program is never
    # started from a network share: the default is used.
    for ignored in ("relative", r"\\server\share\codex"):
        monkeypatch.setenv("CODEX_HOME", ignored)
        assert find_codex(which=lambda _: None) == str(
            tmp_path / ".codex/packages/standalone/current" / layout)


@windows_only
def test_windows_order_puts_cli_installs_before_app_managed_copies(tmp_path, monkeypatch):
    _windows_lookup(tmp_path, monkeypatch)
    daemon = _native(tmp_path / ".codex/packages/app-server-daemon/current/bin/codex.exe")
    npm = _native(tmp_path / ("roaming/npm/node_modules/@openai/codex/node_modules/@openai/"
                              "codex-win32-arm64/vendor/aarch64-pc-windows-msvc/bin/codex.exe"))
    relocated = _native(tmp_path / "local/OpenAI/Codex/bin/build-hash/codex.exe")
    standalone = _native(tmp_path / ".codex/packages/standalone/current/bin/codex.exe")
    candidates = cli_agents.codex_native_candidates()
    order = [candidates.index(p) for p in (standalone, relocated, npm, daemon)]
    assert order == sorted(order)
    assert candidates[-1] == daemon
    assert find_codex(which=lambda _: str(npm)) == str(npm)


def test_linux_candidates_find_codex_outside_the_desktops_path(tmp_path, monkeypatch):
    """An app started from the desktop's menu doesn't get what the shell's profile adds to
    PATH: ~/.local/bin, and nvm's Node for an npm install, whose bin/codex is a Node script
    that's never run."""
    import platform
    monkeypatch.setattr(cli_agents.sys, "platform", "linux")
    monkeypatch.setattr(platform, "machine", lambda: "aarch64")
    monkeypatch.setattr(cli_agents.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("CODEX_HOME", raising=False)
    candidates = cli_agents.codex_native_candidates()
    assert tmp_path / ".local/bin/codex" in candidates
    assert Path("/usr/local/bin/codex") in candidates
    assert tmp_path / ".codex/packages/standalone/current/bin/codex" in candidates
    assert candidates[-1] == tmp_path / ".codex/packages/app-server-daemon/current/bin/codex"
    older = tmp_path / ".nvm/versions/node/v9.0.0"
    node = tmp_path / ".nvm/versions/node/v22.11.0"
    older.mkdir(parents=True)
    native = _native(node / ("lib/node_modules/@openai/codex/node_modules/@openai/"
                             "codex-linux-arm64/vendor/aarch64-unknown-linux-musl/codex/codex"),
                     b"\x7fELF synthetic")
    shim = node / "bin/codex"
    shim.parent.mkdir(parents=True)
    shim.write_text("#!/usr/bin/env node\n")
    shim.chmod(0o755)
    candidates = [p for p in cli_agents.codex_native_candidates() if _under(p, tmp_path)]
    # The newest Node first.
    assert cli_agents._nvm_node_modules(tmp_path) == [node / "lib/node_modules",
                                                      older / "lib/node_modules"]
    assert find_codex(which=lambda _: str(shim), native_candidates=candidates) == str(native)


def test_the_real_codex_lookup_finds_a_native_program_or_nothing():
    """On each CI system, with or without Codex installed."""
    found = find_codex()
    assert found is None or is_native_program(found)


# -- child environments ---------------------------------------------------------------------


def test_claude_environment_strips_session_and_billing_vars_only():
    parent = {
        "PATH": "x", "USERPROFILE": "u",
        "ANTHROPIC_API_KEY": "secret", "ANTHROPIC_AUTH_TOKEN": "t",
        "ANTHROPIC_BASE_URL": "http://localhost", "CLAUDE_CODE_USE_BEDROCK": "1",
        "CLAUDECODE": "1", "CLAUDE_CODE_SDK_HAS_HOST_AUTH_REFRESH": "1",
        "CLAUDE_CODE_SESSION_ID": "s", "CLAUDE_CODE_OAUTH_TOKEN": "o",
        "claude_code_entrypoint": "lower", "anthropic_api_key": "lower secret",
        # Families a host session sets, including names not in the list yet.
        "CLAUDE_CODE_SDK_FUTURE_THING": "1", "CLAUDE_CODE_HOST_PORT": "1",
        "claude_code_messaging_new": "1",
        "CLAUDE_CODE_GIT_BASH_PATH_EXTRA": "kept",
        # Chosen by the person: kept.
        "CLAUDE_CONFIG_DIR": "D:/c", "CLAUDE_CODE_GIT_BASH_PATH": "C:/Git/bash.exe",
        "HTTPS_PROXY": "http://proxy", "API_TIMEOUT_MS": "60000",
        "ANTHROPIC_MODEL": "opus",
    }
    before = dict(parent)
    assert cli_agents.claude_child_environment(parent) == {
        "PATH": "x", "USERPROFILE": "u", "CLAUDE_CONFIG_DIR": "D:/c",
        "CLAUDE_CODE_GIT_BASH_PATH_EXTRA": "kept",
        "CLAUDE_CODE_GIT_BASH_PATH": "C:/Git/bash.exe",
        "HTTPS_PROXY": "http://proxy", "API_TIMEOUT_MS": "60000",
        "ANTHROPIC_MODEL": "opus"}
    assert parent == before
    assert "CLAUDECODE" in cli_agents.CLAUDE_STRIPPED_VARS


def test_claude_environment_defaults_to_this_process(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "for other tools")
    monkeypatch.setenv("APPKIT_TEST_KEPT", "yes")
    env = cli_agents.claude_child_environment()
    assert "ANTHROPIC_API_KEY" not in env and env["APPKIT_TEST_KEPT"] == "yes"
    assert os.environ["ANTHROPIC_API_KEY"] == "for other tools"


def test_codex_environment_removes_billing_overrides_without_changing_the_parent():
    overrides = {name: "synthetic" for name in cli_agents.CODEX_BILLING_VARS}
    overrides.update({"OPENAI_API_KEY": "synthetic", "openai_base_url": "synthetic",
                      "OPENAI_AUTH_TOKEN": "synthetic", "AZURE_OPENAI_ENDPOINT": "synthetic",
                      "OPENAI_FUTURE_OVERRIDE": "synthetic", "codex_api_key": "synthetic"})
    keep = {"PATH": "native", "HOME": "login", "CODEX_HOME": "profile", "LANG": "en_US.UTF-8"}
    parent = dict(overrides, **keep)
    assert cli_agents.codex_child_environment(parent) == keep
    assert parent == dict(overrides, **keep)


# -- Claude sign-in -------------------------------------------------------------------------


def _run(stdout="", error=None, seen=None, stderr="", code=0, command=("auth", "status", "--json")):
    def run(argv, **kwargs):
        assert argv[1:] == list(command)
        if seen is not None:
            seen.update(kwargs)
        if error:
            raise error
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr=stderr)
    return run


def test_signed_in_to_a_subscription():
    out = json.dumps({"loggedIn": True, "authMethod": "claude.ai", "subscriptionType": "pro",
                      "apiProvider": "firstParty", "email": "k@example.com"})
    status = cli_agents.check_claude_sign_in("claude", run=_run(out))
    assert status.known and status.logged_in and status.subscription
    assert (status.auth_method, status.subscription_type, status.api_provider, status.email) == (
        "claude.ai", "pro", "firstParty", "k@example.com")
    assert status.executable == "claude" and status.problem == ""


def test_not_signed_in_api_keys_and_no_answer():
    status = cli_agents.check_claude_sign_in("claude", run=_run(json.dumps({"loggedIn": False})))
    assert status.known and not status.logged_in
    key = cli_agents.check_claude_sign_in("claude", run=_run(json.dumps(
        {"loggedIn": True, "authMethod": "api_key"})))
    assert key.logged_in and not key.subscription
    token = cli_agents.check_claude_sign_in("claude", run=_run(json.dumps(
        {"loggedIn": True, "authMethod": "oauth_token"})))
    assert token.subscription
    for run, problem in ((_run("not json"), cli_agents.NO_ANSWER),
                         (_run(error=OSError("gone")), cli_agents.NOT_STARTED),
                         (_run(error=subprocess.TimeoutExpired("claude", 20)),
                          cli_agents.TIMED_OUT)):
        status = cli_agents.check_claude_sign_in("claude", run=run)
        assert not status.known and status.problem == problem
    assert cli_agents.check_claude_sign_in(
        "claude", run=_run(error=OSError("gone"))).detail == "gone"


def test_terminal_control_codes_around_the_answer_are_ignored():
    """A claude ended its answer with ESC [2G, which made it unreadable; a code just before
    the "{" must not hide it either, and a code is never kept as what Claude Code said."""
    answer = json.dumps({"loggedIn": True, "authMethod": "claude.ai",
                         "apiProvider": "firstParty", "subscriptionType": "pro"}, indent=2)
    for out in (answer + "\x1b[2G",
                "\x1b[?25l" + answer + "\x1b[2G\x1b[K",
                "\x1b]0;claude\x07" + answer + "\n\x1b[?25h",
                "\x1b7" + answer + "\x1b8",
                "\x1b(B" + answer):
        status = cli_agents.check_claude_sign_in("claude", run=_run(out))
        assert status.known and status.logged_in and status.subscription_type == "pro"
    old = cli_agents.check_claude_sign_in("/x/claude", run=_run(
        stderr="\x1b[31merror: unknown command 'auth'\x1b[0m\n", code=1))
    assert old.problem == cli_agents.TOO_OLD and "\x1b" not in old.detail


def test_a_notice_around_the_answer_is_skipped():
    answer = json.dumps({"loggedIn": True, "authMethod": "claude.ai",
                         "subscriptionType": "max"}, indent=2)
    for out in (answer + "\nClaude Code has switched from npm to a native installer.\n",
                "Warning: an update is available.\n" + answer + "\n",
                answer + "\n" + answer + "\n",
                "Warning: setting {x} ignored\n" + answer,
                '{"level": "warn"}\n' + answer,
                "\ufeff" + answer):
        status = cli_agents.check_claude_sign_in("claude", run=_run(out, stderr="npm warn\n"))
        assert status.known and status.logged_in and status.subscription_type == "max"


def test_an_unreadable_answer_is_not_taken_as_signed_out():
    cut_off = '{\n  "loggedIn": true,\n  "authMethod": "claude.ai",\n'
    for out in (cut_off, "\ufeff" + cut_off, "Notice\n" + cut_off, '[{"loggedIn": false}',
                '{"level": "warn"}\n'):
        for stderr in ("", "npm warn something\n"):
            status = cli_agents.check_claude_sign_in("/x/claude",
                                                     run=_run(out, stderr=stderr, code=1))
            assert not status.known and status.problem == cli_agents.UNREADABLE
            assert status.detail == "exit code 1"
    status = cli_agents.check_claude_sign_in("/x/claude", run=_run("\ufeff[1, 2]\n"))
    assert (status.problem, status.detail) == (cli_agents.NO_ANSWER, "[1, 2]")


def test_says_why_it_could_not_tell():
    def check(run):
        status = cli_agents.check_claude_sign_in("/x/claude", run=run)
        return status.problem, status.detail
    assert check(_run(error=subprocess.TimeoutExpired("claude", 20))) == (
        cli_agents.TIMED_OUT, "20 seconds")
    assert check(_run(stdout="setting {x} ignored\n", stderr="error: unknown command 'auth'\n",
                      code=1)) == (cli_agents.TOO_OLD, "error: unknown command 'auth'")
    assert check(_run(stderr="\nenv: node: No such file or directory\n", code=127)) == (
        cli_agents.NO_ANSWER, "env: node: No such file or directory")
    assert check(_run(code=3)) == (cli_agents.NO_ANSWER, "exit code 3")


def test_asked_with_the_child_environment(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-for-other-tools")
    monkeypatch.setenv("CLAUDECODE", "1")
    seen = {}
    cli_agents.check_claude_sign_in("claude", run=_run(json.dumps({"loggedIn": True}), seen=seen))
    assert "ANTHROPIC_API_KEY" not in seen["env"] and "CLAUDECODE" not in seen["env"]
    assert seen["encoding"] == "utf-8" and seen["timeout"] == 20
    assert seen["creationflags"] == cli_agents.hidden_window_flags()


def test_no_claude_is_said_as_missing_with_the_lookup(monkeypatch):
    lookup = ClaudeLookup(None, cli_agents.CLAUDE_IS_SCRIPT, "/npm/claude")
    monkeypatch.setattr(cli_agents, "find_claude", lambda: lookup)
    status = cli_agents.check_claude_sign_in()
    assert not status.known and status.problem == cli_agents.MISSING
    assert status.lookup is lookup


def test_found_claude_is_asked(monkeypatch):
    monkeypatch.setattr(cli_agents, "find_claude", lambda: ClaudeLookup("/bin/claude"))
    status = cli_agents.check_claude_sign_in(run=_run(json.dumps({"loggedIn": True})))
    assert status.logged_in and status.executable == "/bin/claude"


@pytest.mark.parametrize("source,uses_key", [
    ("none", False), (None, False), ("", False),
    ("ANTHROPIC_API_KEY", True), ("apiKeyHelper", True)])
def test_api_key_source(source, uses_key):
    assert cli_agents.claude_uses_api_key(source) is uses_key
    event = {"type": "system", "subtype": "init", "model": "opus"}
    if source is not None:
        event["apiKeySource"] = source
    assert cli_agents.claude_api_key_source(event) == source
    assert cli_agents.claude_uses_api_key(event) is uses_key


def test_api_key_source_only_from_the_init_event():
    assert cli_agents.claude_api_key_source({"type": "assistant", "apiKeySource": "x"}) is None
    assert cli_agents.claude_api_key_source(
        {"type": "system", "subtype": "init", "apiKeySource": 3}) is None
    assert cli_agents.claude_api_key_source("not an event") is None
    # Any other dict: refused, so the wrong event can't read as "go ahead".
    for event in ({"type": "assistant", "apiKeySource": "x"}, {},
                  {"type": "system", "subtype": "status"}):
        with pytest.raises(ValueError):
            cli_agents.claude_uses_api_key(event)


@pytest.mark.parametrize("value", [3, True, ["ANTHROPIC_API_KEY"], {"name": "x"}])
def test_an_api_key_source_that_isnt_a_string_counts_as_a_key(value):
    event = {"type": "system", "subtype": "init", "apiKeySource": value}
    assert cli_agents.claude_uses_api_key(event) is True
    if not isinstance(value, dict):
        assert cli_agents.claude_uses_api_key(value) is True


@pytest.mark.parametrize("token,off", [
    (None, False), ("", False), ("none", False), ("claude.ai", False),
    ("CLAUDE_CODE_OAUTH_TOKEN", False), ("ANTHROPIC_AUTH_TOKEN", True),
    ("apiKeyHelper", True), ("something-new", True)])
def test_a_token_that_isnt_the_subscription_is_off_it(token, off):
    """From The Chat Place's billing.token_problem_source: a token from a settings file's
    env.ANTHROPIC_AUTH_TOKEN, or one not known yet, isn't the subscription."""
    event = {"type": "system", "subtype": "init", "apiKeySource": "none"}
    if token is not None:
        event["tokenSource"] = token
    assert cli_agents.claude_uses_api_key(event) is off
    assert cli_agents.claude_token_problem_source(event) == (token if off else None)
    # Also read from initialize's account, which has no type.
    account = {"tokenSource": token} if token is not None else {}
    assert cli_agents.claude_token_problem_source(account) == (token if off else None)


# -- Codex login status ---------------------------------------------------------------------

#: What Codex 0.172 prints on Windows when CODEX_HOME is a temporary folder.
_WARNING = ("WARNING: proceeding, even though we could not create PATH aliases: Refusing to "
            "create helper binaries under temporary dir\n")


def _codex(stdout="", stderr="", code=0, **kwargs):
    return _run(stdout, stderr=stderr, code=code, command=("login", "status"), **kwargs)


def test_codex_signed_in_to_chatgpt():
    status = cli_agents.check_codex_login("codex", run=_codex(stderr="Logged in using ChatGPT\n"))
    assert status.known and status.logged_in and status.chatgpt
    assert (status.method, status.text) == ("chatgpt", "Logged in using ChatGPT")


def test_codex_other_answers():
    out = cli_agents.check_codex_login("codex", run=_codex(stderr=_WARNING + "Not logged in\n",
                                                           code=1))
    assert out.known and not out.logged_in and out.method == "" and out.text == "Not logged in"
    key = cli_agents.check_codex_login("codex", run=_codex(
        stdout="Logged in using an API key - sk-proj-***ABCDE\n"))
    assert key.logged_in and key.method == "api_key" and not key.chatgpt
    assert "sk-" not in key.text
    other = cli_agents.check_codex_login("codex", run=_codex(stdout="Logged in using SSO\n"))
    assert other.logged_in and other.method == "other"
    # Nothing after " - " is kept, whatever the wording.
    for line in ("Logged in using a token - tok-***XYZ", "Logged in using ChatGPT - a@b.c",
                 "Not logged in - key sk-***1"):
        said = cli_agents.check_codex_login("codex", run=_codex(stderr=line + "\n"))
        assert " - " not in said.text and "***" not in said.text
    odd = cli_agents.check_codex_login("codex", run=_codex(stderr="Odd - sk-***2\n", code=2))
    assert odd.detail == "Odd"
    odd = cli_agents.check_codex_login("codex", run=_codex(stderr="error: unknown\n", code=2))
    assert not odd.known and odd.problem == cli_agents.NO_ANSWER and odd.detail == "error: unknown"
    silent = cli_agents.check_codex_login("codex", run=_codex(code=2))
    assert silent.detail == "exit code 2"


def test_codex_could_not_be_asked(monkeypatch):
    status = cli_agents.check_codex_login("codex", run=_codex(error=OSError("gone")))
    assert (status.known, status.problem, status.detail) == (False, cli_agents.NOT_STARTED, "gone")
    status = cli_agents.check_codex_login("codex", run=_codex(
        error=subprocess.TimeoutExpired("codex", 20)))
    assert status.problem == cli_agents.TIMED_OUT
    monkeypatch.setattr(cli_agents, "find_codex", lambda: None)
    assert cli_agents.check_codex_login().problem == cli_agents.MISSING


def test_codex_asked_with_its_child_environment(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "for other tools")
    seen = {}
    cli_agents.check_codex_login("codex", run=_codex(stderr="Logged in using ChatGPT\n",
                                                     seen=seen))
    assert "OPENAI_API_KEY" not in seen["env"] and seen["encoding"] == "utf-8"


# -- process tree ---------------------------------------------------------------------------


def _alive(pid):
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.OpenProcess.restype = wintypes.HANDLE
        k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = wintypes.DWORD()
            return bool(k32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == 259
        finally:
            k32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    # A zombie still answers; on Linux /proc says so.
    try:
        with open(f"/proc/{pid}/stat") as stat:
            return stat.read().rsplit(")", 1)[1].split()[0] != "Z"
    except OSError:
        return True


_PARENT = """
import subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
print(child.pid, flush=True)
time.sleep(60)
"""


def test_killing_the_tree_ends_the_child_and_what_it_started():
    tree = cli_agents.ProcessTree()
    process = subprocess.Popen([sys.executable, "-c", _PARENT], stdout=subprocess.PIPE,
                               **tree.popen_kwargs())
    try:
        tree.attach(process)
        grandchild = int(process.stdout.readline())
        assert _alive(grandchild)
        if sys.platform == "win32":
            assert {process.pid, grandchild} <= tree.members()
        else:
            assert tree.members() == frozenset((process.pid,))
        tree.kill()
        process.wait(10)
        deadline = time.time() + 10
        while _alive(grandchild) and time.time() < deadline:
            time.sleep(0.1)
        assert not _alive(grandchild)
    finally:
        tree.kill()
        tree.close()
        process.stdout.close()
        process.wait(10)


def test_closing_the_tree_ends_it_on_every_system():
    """Windows closes the job (KILL_ON_JOB_CLOSE); elsewhere the group gets SIGKILL."""
    tree = cli_agents.ProcessTree()
    process = subprocess.Popen([sys.executable, "-c", _PARENT], stdout=subprocess.PIPE,
                               **tree.popen_kwargs())
    try:
        tree.attach(process)
        grandchild = int(process.stdout.readline())
        tree.close()
        process.wait(10)
        deadline = time.time() + 10
        while _alive(grandchild) and time.time() < deadline:
            time.sleep(0.1)
        assert not _alive(grandchild)
    finally:
        tree.kill()
        process.stdout.close()
        process.wait(10)


def test_an_unattached_tree_does_nothing():
    tree = cli_agents.ProcessTree()
    tree.kill()
    tree.close()
    assert tree.members() == frozenset()


def test_nothing_is_killed_after_close(monkeypatch):
    """A closed tree never signals its old process id, which may have been reused."""
    killed = []
    monkeypatch.setattr(cli_agents, "_kill_group", lambda pid: killed.append(("group", pid)))
    monkeypatch.setattr(cli_agents.subprocess, "run",
                        lambda argv, **kwargs: killed.append(("taskkill", argv)))
    tree = cli_agents.ProcessTree()
    tree.attach(type("Fake", (), {"pid": 4242})())  # no Windows handle: no job
    assert tree.members() == frozenset((4242,))
    tree.close()
    # Outside Windows, close kills the group; on Windows without a job it kills nothing.
    assert killed == ([] if sys.platform == "win32" else [("group", 4242)])
    killed.clear()
    tree.kill()
    tree.close()
    assert killed == [] and tree.members() == frozenset()
    with pytest.raises(OSError):
        tree.attach(type("Fake", (), {"pid": 4343})())


def test_kill_and_close_from_two_threads():
    import threading
    for _ in range(5):
        tree = cli_agents.ProcessTree()
        process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                   **tree.popen_kwargs())
        try:
            tree.attach(process)
            start = threading.Barrier(2)
            errors = []

            def call(method):
                try:
                    start.wait(5)
                    method()
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            threads = [threading.Thread(target=call, args=(m,)) for m in (tree.kill, tree.close)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(20)
            assert not errors and not any(t.is_alive() for t in threads)
            assert process.wait(10) is not None
        finally:
            process.kill()
            process.wait(10)


def test_a_kill_during_close_waits_and_then_does_nothing(monkeypatch):
    """close() holds the lock while it ends the tree (slowed down here), so a kill() from
    another thread waits for it and then finds the tree closed: no TerminateJobObject, no
    taskkill, no second group kill. Without the lock, or with the job cleared only after it
    was closed (as The Chat Place's was), the kill would go through."""
    import threading
    tree = cli_agents.ProcessTree()
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                               **tree.popen_kwargs())
    calls, finished = [], {}
    closing = threading.Event()
    try:
        tree.attach(process)

        def slow_end(real):
            def end(value):
                calls.append(("close", threading.current_thread().name))
                closing.set()
                time.sleep(0.5)
                real(value)
            return end

        if sys.platform == "win32":
            real_kernel = cli_agents._kernel32()
            monkeypatch.setattr(cli_agents, "_close_handle",
                                slow_end(lambda job: real_kernel.CloseHandle(job)))

            class Kernel:
                def TerminateJobObject(self, job, code):
                    calls.append(("TerminateJobObject", threading.current_thread().name))
                    return True
            monkeypatch.setattr(cli_agents, "_kernel32", lambda: Kernel())
        else:
            # Each group kill is recorded once, as ("close", thread) by slow_end; the process
            # is killed in the finally below.
            monkeypatch.setattr(cli_agents, "_kill_group", slow_end(lambda pid: None))
        monkeypatch.setattr(cli_agents.subprocess, "run",
                            lambda *a, **k: calls.append(("taskkill", "")))

        def close():
            tree.close()
            finished["close"] = time.monotonic()

        closer = threading.Thread(target=close, name="closer")
        closer.start()
        assert closing.wait(5)
        tree.kill()
        finished["kill"] = time.monotonic()
        closer.join(10)
        assert calls == [("close", "closer")]
        assert finished["kill"] >= finished["close"]
    finally:
        process.kill()
        process.wait(10)


@pytest.mark.skipif(sys.platform == "win32", reason="process groups are POSIX")
def test_close_after_the_child_is_reaped_signals_nothing(monkeypatch):
    """Once Popen has reaped the child, its id (the group's) may belong to someone else."""
    tree = cli_agents.ProcessTree()
    process = subprocess.Popen([sys.executable, "-c", "pass"], **tree.popen_kwargs())
    tree.attach(process)
    process.wait(10)
    sent = []
    monkeypatch.setattr(cli_agents.os, "killpg", lambda pid, sig: sent.append((pid, sig)))
    tree.kill()
    tree.close()
    assert sent == []
    # Before it's reaped, close does kill the group.
    tree = cli_agents.ProcessTree()
    process = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                               **tree.popen_kwargs())
    try:
        tree.attach(process)
        tree.close()
        assert [pid for pid, _ in sent] == [process.pid]
    finally:
        process.kill()
        process.wait(10)


# -- finding muse ---------------------------------------------------------------------------


def test_find_muse_prefers_the_native_program_on_the_path(tmp_path):
    native = str(_native(tmp_path / "muse.exe"))
    assert cli_agents.find_muse(which=lambda n: native, native_candidates=[]) == native


def test_find_muse_uses_the_native_program_behind_a_launcher_shim(tmp_path):
    folder = tmp_path / "Programs" / "muse"
    shim = folder / "muse.cmd"
    shim.parent.mkdir(parents=True, exist_ok=True)
    shim.write_text("@echo off\npowershell -File launcher.ps1 %*\n", encoding="utf-8")
    native = _native(folder / "muse-bin-1.5.5-R1.exe")
    assert cli_agents.find_muse(which=lambda n: str(shim),
                                native_candidates=[]) == str(native)


def test_find_muse_never_returns_a_shim_alone(tmp_path):
    shim = tmp_path / "muse.cmd"
    shim.write_text("@echo off\n", encoding="utf-8")
    assert cli_agents.find_muse(which=lambda n: str(shim), native_candidates=[]) is None
    assert cli_agents.find_muse(which=lambda n: None, native_candidates=[]) is None


def test_muse_environment_strips_billing_keys_only():
    env = {"META_API_KEY": "a", "MODEL_API_KEY": "b", "meta_api_key": "c", "PATH": "p"}
    assert cli_agents.muse_child_environment(env) == {"PATH": "p"}
    assert env["META_API_KEY"] == "a"  # the parent's environment isn't changed


def _usage_run(stdout, stderr=""):
    def run(cmd, **kwargs):
        assert cmd[1] == "usage"
        assert "META_API_KEY" not in kwargs["env"]
        return subprocess.CompletedProcess(cmd, 0, stdout, stderr)
    return run


def test_muse_login_subscription():
    status = cli_agents.check_muse_login(
        "muse", run=_usage_run("Tier: Muse Code Everyday Usage\nWindow: 1% used\n"))
    assert status.known and status.subscription and status.tier == "Muse Code Everyday Usage"


def test_muse_login_api_key_is_not_a_subscription():
    status = cli_agents.check_muse_login(
        "muse", run=_usage_run("No subscription allowance (api_key)\n"))
    assert status.known and status.logged_in and not status.subscription


def test_muse_login_unrecognized_answer_is_not_known():
    status = cli_agents.check_muse_login("muse", run=_usage_run("something new\n"))
    assert not status.known and status.problem == cli_agents.NO_ANSWER


def test_popen_arguments_for_this_system():
    kwargs = cli_agents.ProcessTree.popen_kwargs()
    if sys.platform == "win32":
        assert kwargs == {"creationflags": subprocess.CREATE_NO_WINDOW
                          | cli_agents.CREATE_SUSPENDED}
    else:
        assert kwargs == {"start_new_session": True}
        assert cli_agents.hidden_window_flags() == 0
