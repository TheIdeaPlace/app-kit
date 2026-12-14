"""Secrets, such as API keys, kept in the system's own store.

- **Windows:** Credential Manager, through ``CredWriteW``, ``CredReadW`` and ``CredDeleteW``
  (ctypes over advapi32). Each secret is a generic credential whose target is
  ``"<app name>/<name>"``. Image Description Toolkit has always written its keys this way
  (``"Image Description Toolkit/claude"``), so ``SecretStore("Image Description Toolkit")``
  reads them as they are.
- **macOS:** the Keychain, through the Security framework (ctypes). Each secret is a generic
  password whose service is the app name and whose account is the secret's name. The secret goes
  to the framework in memory; it is never on a command line, as it would be with
  ``security add-generic-password -w``.
- **Linux:** the Secret Service, through ``secret-tool``, with attributes ``service`` (the app
  name) and ``account`` (the name). The secret goes on standard input, never in the arguments.

Nothing here logs or prints a secret, and no error message contains one.

Call ``load`` and ``save`` off a GUI's UI thread: the Keychain or a keyring may ask the person to
allow or unlock it, and the call waits for the answer. On a Mac, a key saved by another program
(Image Description Toolkit saved its keys with the ``security`` tool) asks once to be allowed;
"Always Allow" stops it asking.

``migrate_dpapi_file`` reads a file that Windows' DPAPI protected, the way The Chat Place kept
its keys before, so that app can move a key into Credential Manager the first time it reads it.
"""
from __future__ import annotations

import os  # TEMPORARY PROBE
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Optional

__all__ = [
    "SecretStore",
    "SecretStoreError",
    "migrate_dpapi_file",
    "scrub",
    "key_ending",
    "store_name",
]


class SecretStoreError(OSError):
    """The system's store wouldn't keep, read or forget a secret. The message never holds the
    secret."""


def store_name(platform: Optional[str] = None) -> str:
    """The store's name, for a settings screen: "Windows Credential Manager", "macOS Keychain"
    or "Secret Service"."""
    platform = platform or sys.platform
    if platform == "win32":
        return "Windows Credential Manager"
    if platform == "darwin":
        return "macOS Keychain"
    return "Secret Service"


_NAME = re.compile(r"[^\x00-\x1f\x7f]{1,200}")


def _check_name(what: str, value) -> str:
    # No leading "-": secret-tool would read the name as an option.
    if not isinstance(value, str) or not _NAME.fullmatch(value) or value != value.strip() \
            or value.startswith("-"):
        raise ValueError(f"A secret's {what} must be 1 to 200 characters, with no control "
                         "characters or surrounding spaces, and not start with a hyphen.")
    return value


class SecretStore:
    """One app's secrets in the system's store.

    ``app_name`` names the app's entries: the start of each Windows target, the Keychain
    service and the Secret Service ``service`` attribute. ``user_name`` is the user name a
    Windows credential is written with; it isn't used to find one. Image Description Toolkit
    passes ``user_name="idt"`` to write its credentials exactly as it always has.
    """

    def __init__(self, app_name: str, *, user_name: Optional[str] = None,
                 platform: Optional[str] = None):
        self.app_name = _check_name("app name", app_name)
        self.user_name = _check_name("user name", user_name or app_name)
        self.platform = platform or sys.platform

    # -- what an app calls ----------------------------------------------------------------

    def available(self) -> bool:
        """Whether this computer has a store to keep secrets in."""
        if self.platform in ("win32", "darwin"):
            return True
        return shutil.which("secret-tool") is not None

    def target(self, name: str) -> str:
        """The Windows Credential Manager target for ``name``: ``"<app name>/<name>"``."""
        return f"{self.app_name}/{_check_name('name', name)}"

    def save(self, name: str, value: str) -> None:
        """Keep ``value`` under ``name``, replacing whatever was kept there. Raises
        ``ValueError`` for an empty value or a bad name, and ``SecretStoreError`` if the store
        won't keep it."""
        _check_name("name", name)
        if not isinstance(value, str) or not value:
            raise ValueError("There's no secret to keep.")
        if self.platform == "win32":
            _win_write(self.target(name), self.user_name, value)
        elif self.platform == "darwin":
            _mac_write(self.app_name, name, value)
        else:
            _linux_write(self.app_name, name, value)

    def load(self, name: str) -> Optional[str]:
        """The secret kept under ``name``, or None if there's none or it can't be read."""
        _check_name("name", name)
        try:
            if self.platform == "win32":
                return _win_read(self.target(name))
            if self.platform == "darwin":
                return _mac_read(self.app_name, name)
            return _linux_read(self.app_name, name)
        except Exception:  # noqa: BLE001 - an unreadable store reads as nothing kept
            return None

    def has(self, name: str) -> bool:
        """Whether a secret is kept under ``name``, without reading it where that's possible, so
        a settings window can ask: on a Mac reading can raise a Keychain prompt, and on Linux
        an unlock prompt, and checking doesn't. On Linux it gives up after 5 seconds."""
        _check_name("name", name)
        try:
            if self.platform == "darwin":
                return _mac_has(self.app_name, name)
            if self.platform != "win32":
                return _linux_has(self.app_name, name)
            return self.load(name) is not None
        except Exception:  # noqa: BLE001
            return False

    def delete(self, name: str) -> bool:
        """Forget the secret kept under ``name``. True if one was there, False if none was.
        Raises ``SecretStoreError`` if the store wouldn't forget it."""
        _check_name("name", name)
        if self.platform == "win32":
            return _win_delete(self.target(name))
        if self.platform == "darwin":
            return _mac_delete(self.app_name, name)
        return _linux_delete(self.app_name, name)


# -- Hiding keys in text ------------------------------------------------------------------

_ANTHROPIC_ANYWHERE = re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}", re.IGNORECASE)
_OPENAI_ANYWHERE = re.compile(r"\bsk-(?!ant-)(?:proj-|svcacct-|admin-)?[A-Za-z0-9_-]{20,}",
                              re.IGNORECASE)
HIDDEN_ANTHROPIC_KEY = "sk-ant-(hidden)"
HIDDEN_OPENAI_KEY = "sk-(hidden)"


def scrub(text):
    """``text`` with anything shaped like an Anthropic or OpenAI API key hidden, for error text,
    logs and bug reports. Anything but a string is given back as it is."""
    if not isinstance(text, str):
        return text
    text = _ANTHROPIC_ANYWHERE.sub(HIDDEN_ANTHROPIC_KEY, text)
    return _OPENAI_ANYWHERE.sub(HIDDEN_OPENAI_KEY, text)


def key_ending(key) -> str:
    """A key's last four characters, to name it by ("key ending in 7Q2x"), or "" for anything
    shorter than eight characters, where four would give away too much of it."""
    key = (key or "").strip() if isinstance(key, str) else ""
    return key[-4:] if len(key) >= 8 else ""


# -- Windows: Credential Manager ------------------------------------------------------------

_CRED_TYPE_GENERIC = 1
_CRED_PERSIST_LOCAL_MACHINE = 2
_ERROR_NOT_FOUND = 1168


def _win_api():
    import ctypes
    from ctypes import wintypes

    class CREDENTIAL(ctypes.Structure):
        _fields_ = [
            ("Flags", wintypes.DWORD),
            ("Type", wintypes.DWORD),
            ("TargetName", wintypes.LPWSTR),
            ("Comment", wintypes.LPWSTR),
            ("LastWritten", wintypes.FILETIME),
            ("CredentialBlobSize", wintypes.DWORD),
            ("CredentialBlob", ctypes.POINTER(ctypes.c_ubyte)),
            ("Persist", wintypes.DWORD),
            ("AttributeCount", wintypes.DWORD),
            ("Attributes", ctypes.c_void_p),
            ("TargetAlias", wintypes.LPWSTR),
            ("UserName", wintypes.LPWSTR),
        ]

    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    pcred = ctypes.POINTER(CREDENTIAL)
    advapi.CredReadW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                 ctypes.POINTER(pcred)]
    advapi.CredReadW.restype = wintypes.BOOL
    advapi.CredWriteW.argtypes = [pcred, wintypes.DWORD]
    advapi.CredWriteW.restype = wintypes.BOOL
    advapi.CredDeleteW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD]
    advapi.CredDeleteW.restype = wintypes.BOOL
    advapi.CredFree.argtypes = [ctypes.c_void_p]
    advapi.CredFree.restype = None
    return ctypes, advapi, CREDENTIAL


#: The Comment app-kit writes on its credentials: the blob is UTF-16LE, for certain. Image
#: Description Toolkit's reader ignores the comment.
_UTF16_MARK = "utf-16le"


def _decode_blob(blob: bytes, comment: Optional[str] = None) -> str:
    """A credential's bytes as text. app-kit marks what it writes (``_UTF16_MARK``), and those
    are always UTF-16LE. An unmarked one is guessed: Image Description Toolkit wrote UTF-16LE
    (the cmdkey and PowerShell convention), and a key added by hand with another tool may be
    UTF-8. ASCII in UTF-16LE always has zero bytes, and UTF-8 never does; text with no ASCII in
    it can't be told apart, which is why app-kit marks its own."""
    if comment == _UTF16_MARK or (b"\x00" in blob and len(blob) % 2 == 0):
        return blob.decode("utf-16-le")
    try:
        return blob.decode("utf-8")
    except UnicodeDecodeError:
        return blob.decode("utf-16-le")


def _win_read(target: str) -> Optional[str]:
    ctypes, advapi, CREDENTIAL = _win_api()
    pointer = ctypes.POINTER(CREDENTIAL)()
    if not advapi.CredReadW(target, _CRED_TYPE_GENERIC, 0, ctypes.byref(pointer)):
        return None
    try:
        cred = pointer.contents
        size = cred.CredentialBlobSize
        blob = ctypes.string_at(cred.CredentialBlob, size)
        comment = cred.Comment
        if size:
            ctypes.memset(cred.CredentialBlob, 0, size)
    finally:
        advapi.CredFree(pointer)
    return _decode_blob(blob, comment) or None


def _win_write(target: str, user_name: str, value: str) -> None:
    ctypes, advapi, CREDENTIAL = _win_api()
    blob = value.encode("utf-16-le")
    if len(blob) > 2560:  # CRED_MAX_CREDENTIAL_BLOB_SIZE (5 * 512)
        raise ValueError("That secret is too long for Credential Manager.")
    buffer = ctypes.create_string_buffer(blob, len(blob))
    cred = CREDENTIAL()
    cred.Type = _CRED_TYPE_GENERIC
    cred.TargetName = target
    cred.CredentialBlobSize = len(blob)
    cred.CredentialBlob = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))
    cred.Persist = _CRED_PERSIST_LOCAL_MACHINE
    cred.UserName = user_name
    cred.Comment = _UTF16_MARK
    try:
        if not advapi.CredWriteW(ctypes.byref(cred), 0):
            raise SecretStoreError(f"Credential Manager didn't keep it "
                                   f"(error {ctypes.get_last_error()}).")
    finally:
        ctypes.memset(buffer, 0, len(blob))


def _win_delete(target: str) -> bool:
    ctypes, advapi, _ = _win_api()
    if advapi.CredDeleteW(target, _CRED_TYPE_GENERIC, 0):
        return True
    error = ctypes.get_last_error()
    if error == _ERROR_NOT_FOUND:
        return False
    raise SecretStoreError(f"Credential Manager didn't forget it (error {error}).")


# -- Windows: DPAPI files (The Chat Place before Credential Manager) ------------------------

def _dpapi(data: bytes, protect: bool) -> bytes:
    """DPAPI for this Windows user, with no extra entropy and no UI: The Chat Place's
    ``platform_paths._dpapi``."""
    import ctypes
    from ctypes import wintypes

    class Blob(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char))]

    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    buffer = ctypes.create_string_buffer(data, len(data))
    source = Blob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    result = Blob()
    function = crypt32.CryptProtectData if protect else crypt32.CryptUnprotectData
    # The second parameter is the description: an input to CryptProtectData, an output
    # (LPWSTR*) from CryptUnprotectData. Always None here, so a pointer of either kind.
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.POINTER(Blob),
                         ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(Blob)]
    function.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    ui_forbidden = 0x1
    try:
        if not function(ctypes.byref(source), None, None, None, None, ui_forbidden,
                        ctypes.byref(result)):
            raise SecretStoreError(f"Windows couldn't {'protect' if protect else 'unprotect'} "
                                   f"it (error {ctypes.get_last_error()}).")
        try:
            return ctypes.string_at(result.pbData, result.cbData)
        finally:
            if result.cbData:
                ctypes.memset(result.pbData, 0, result.cbData)
            kernel32.LocalFree(result.pbData)
    finally:
        ctypes.memset(buffer, 0, len(data))


def migrate_dpapi_file(path) -> Optional[str]:
    """The secret in a file that DPAPI protected for this Windows user (The Chat Place's old
    ``*.dpapi`` key files), as UTF-8 text; None if there's no such file, it can't be
    unprotected, or this isn't Windows.

    It only reads. To move a key, save what this returns in a ``SecretStore``, check it reads
    back, then delete the file.
    """
    if sys.platform != "win32":
        return None
    try:
        data = Path(path).read_bytes()
        if not data:
            return None
        return _dpapi(data, protect=False).decode("utf-8") or None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


# -- macOS: the Keychain, through the Security framework -------------------------------------

_ERR_SEC_ITEM_NOT_FOUND = -25300


def _mac_api():
    import ctypes

    security = ctypes.CDLL("/System/Library/Frameworks/Security.framework/Security")
    core = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    u32, p, pp = ctypes.c_uint32, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
    security.SecKeychainFindGenericPassword.argtypes = [
        p, u32, ctypes.c_char_p, u32, ctypes.c_char_p, ctypes.POINTER(u32), pp, pp]
    security.SecKeychainFindGenericPassword.restype = ctypes.c_int32
    security.SecKeychainAddGenericPassword.argtypes = [
        p, u32, ctypes.c_char_p, u32, ctypes.c_char_p, u32, p, pp]
    security.SecKeychainAddGenericPassword.restype = ctypes.c_int32
    security.SecKeychainItemModifyAttributesAndData.argtypes = [p, p, u32, p]
    security.SecKeychainItemModifyAttributesAndData.restype = ctypes.c_int32
    security.SecKeychainItemFreeContent.argtypes = [p, p]
    security.SecKeychainItemFreeContent.restype = ctypes.c_int32
    security.SecKeychainItemDelete.argtypes = [p]
    security.SecKeychainItemDelete.restype = ctypes.c_int32
    core.CFRelease.argtypes = [p]
    core.CFRelease.restype = None
    return ctypes, security, core


def _mac_find(ctypes, security, service: bytes, account: bytes, want_data: bool):
    length, data, item = ctypes.c_uint32(), ctypes.c_void_p(), ctypes.c_void_p()
    status = security.SecKeychainFindGenericPassword(
        None, len(service), service, len(account), account,
        ctypes.byref(length) if want_data else None,
        ctypes.byref(data) if want_data else None,
        ctypes.byref(item))
    return status, length, data, item


def _mac_read(service: str, account: str) -> Optional[str]:
    ctypes, security, core = _mac_api()
    status, length, data, item = _mac_find(ctypes, security, service.encode(),
                                           account.encode(), True)
    if status != 0:
        return None
    try:
        return ctypes.string_at(data, length.value).decode("utf-8") or None
    finally:
        if data and length.value:
            ctypes.memset(data, 0, length.value)
        security.SecKeychainItemFreeContent(None, data)
        core.CFRelease(item)


def _mac_has(service: str, account: str) -> bool:
    ctypes, security, core = _mac_api()
    status, _length, _data, item = _mac_find(ctypes, security, service.encode(),
                                             account.encode(), False)
    if status == 0 and item:
        core.CFRelease(item)
    return status == 0


def _mac_write(service: str, account: str, value: str) -> None:
    ctypes, security, core = _mac_api()
    data = value.encode("utf-8")
    buffer = ctypes.create_string_buffer(data, len(data))
    try:
        status, _length, _data, item = _mac_find(ctypes, security, service.encode(),
                                                 account.encode(), False)
        if status == 0:
            try:
                status = security.SecKeychainItemModifyAttributesAndData(
                    item, None, len(data), buffer)
            finally:
                core.CFRelease(item)
        elif status == _ERR_SEC_ITEM_NOT_FOUND:
            service_b, account_b = service.encode(), account.encode()
            status = security.SecKeychainAddGenericPassword(
                None, len(service_b), service_b, len(account_b), account_b,
                len(data), buffer, None)
        if status != 0:
            raise SecretStoreError(f"The Keychain didn't keep it (error {status}).")
    finally:
        ctypes.memset(buffer, 0, len(data))


def _mac_delete(service: str, account: str) -> bool:
    ctypes, security, core = _mac_api()
    status, _length, _data, item = _mac_find(ctypes, security, service.encode(),
                                             account.encode(), False)
    if status == _ERR_SEC_ITEM_NOT_FOUND:
        return False
    if status != 0:
        raise SecretStoreError(f"The Keychain didn't forget it (error {status}).")
    try:
        status = security.SecKeychainItemDelete(item)
    finally:
        core.CFRelease(item)
    if status != 0:
        raise SecretStoreError(f"The Keychain didn't forget it (error {status}).")
    return True


# -- Linux: the Secret Service, through secret-tool -------------------------------------------

def _secret_tool(args, data: Optional[bytes] = None, timeout: float = 30):
    """Run secret-tool. The secret is only ever ``data``, sent on standard input."""
    tool = shutil.which("secret-tool")
    if not tool:
        raise SecretStoreError("secret-tool isn't installed (it's in the libsecret-tools "
                               "package).")
    # The person's own locale: secret-tool reads --label in it, so forcing C would refuse a
    # label that isn't ASCII ("Café").
    try:
        return subprocess.run([tool, *args], input=data if data is not None else b"",
                              capture_output=True, timeout=timeout,
                              env={**os.environ, "LC_ALL": "C"})  # TEMPORARY PROBE
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise SecretStoreError(f"secret-tool didn't run: {type(exc).__name__}") from None


def _stderr(done) -> str:
    return scrub((done.stderr or b"").decode("utf-8", "replace").strip()) or \
        f"exit code {done.returncode}"


#: Long enough for the person to answer a keyring unlock prompt, so a slow unlock isn't taken
#: for "no secret".
_UNLOCK_TIMEOUT = 120


def _linux_write(service: str, account: str, value: str) -> None:
    done = _secret_tool(["store", "--label", f"{service}: {account}",
                         "service", service, "account", account], value.encode("utf-8"),
                        timeout=_UNLOCK_TIMEOUT)
    if done.returncode != 0:
        raise SecretStoreError(f"secret-tool didn't keep it: {_stderr(done)}")


def _linux_read(service: str, account: str) -> Optional[str]:
    """None when nothing is kept (secret-tool exits 1 and says nothing); raises when it
    fails with a message, or gives up waiting."""
    done = _secret_tool(["lookup", "service", service, "account", account],
                        timeout=_UNLOCK_TIMEOUT)
    if done.returncode != 0:
        if done.stderr and done.stderr.strip():
            raise SecretStoreError(f"secret-tool didn't read it: {_stderr(done)}")
        return None
    return done.stdout.decode("utf-8") or None


def _linux_search(service: str, account: str, timeout: float) -> bool:
    """Whether an item exists, from ``secret-tool search`` without --unlock, so it never
    raises an unlock prompt. Found means an item line ("[/org/freedesktop/secrets/...]") on
    standard output; standard error is only for errors, as a GLib or D-Bus warning there
    mustn't read as an item. The output is only checked, never kept: for an unlocked item it
    includes the secret. Raises when the search itself fails."""
    done = _secret_tool(["search", "service", service, "account", account], timeout=timeout)
    if done.returncode != 0:
        raise SecretStoreError(f"secret-tool couldn't search: {_stderr(done)}")
    return _ITEM_LINE.search(done.stdout or b"") is not None


#: The line secret-tool search starts each item it lists with.
_ITEM_LINE = re.compile(rb"^\[/", re.M)


def _linux_has(service: str, account: str) -> bool:
    return _linux_search(service, account, timeout=5)


def _linux_delete(service: str, account: str) -> bool:
    existed = _linux_search(service, account, timeout=30)
    done = _secret_tool(["clear", "service", service, "account", account],
                        timeout=_UNLOCK_TIMEOUT)
    # clear exits 1 without a word when nothing matched, which is only right if the search
    # found nothing either.
    silent = not (done.stderr and done.stderr.strip())
    if done.returncode != 0 and (existed or not silent):
        raise SecretStoreError(f"secret-tool didn't forget it: {_stderr(done)}")
    return existed
