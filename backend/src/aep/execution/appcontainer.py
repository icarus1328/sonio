"""Starting a process in a Windows AppContainer, without administrator rights.

An AppContainer has an identity of its own. Windows lets it open only what is granted to that identity or to all
containers, which are the folders of Windows and of installed programs. It cannot reach the files and stored sign-ins
of the user, other containers, or programs that listen on this computer, and the network only if that is allowed.
"""

import ctypes
import os
import subprocess
from collections.abc import Mapping, Sequence
from ctypes import wintypes
from pathlib import Path
from typing import Any

from aep.domain.errors import IsolationUnavailableError

_INTERNET = "S-1-15-3-1"  # the capability internetClient
_CREATE_SUSPENDED, _CREATE_NO_WINDOW = 0x4, 0x08000000
_CREATE_UNICODE_ENVIRONMENT, _EXTENDED_STARTUPINFO_PRESENT = 0x400, 0x80000
_STARTF_USESTDHANDLES = 0x100
_HANDLE_LIST, _SECURITY_CAPABILITIES = 0x20002, 0x20009
_SE_GROUP_ENABLED = 0x4


class _StartupInfo(ctypes.Structure):
    _fields_ = (
        ("cb", wintypes.DWORD),
        ("lpReserved", wintypes.LPWSTR),
        ("lpDesktop", wintypes.LPWSTR),
        ("lpTitle", wintypes.LPWSTR),
        ("dwX", wintypes.DWORD),
        ("dwY", wintypes.DWORD),
        ("dwXSize", wintypes.DWORD),
        ("dwYSize", wintypes.DWORD),
        ("dwXCountChars", wintypes.DWORD),
        ("dwYCountChars", wintypes.DWORD),
        ("dwFillAttribute", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("wShowWindow", wintypes.WORD),
        ("cbReserved2", wintypes.WORD),
        ("lpReserved2", ctypes.c_void_p),
        ("hStdInput", wintypes.HANDLE),
        ("hStdOutput", wintypes.HANDLE),
        ("hStdError", wintypes.HANDLE),
        ("lpAttributeList", ctypes.c_void_p),
    )


class _ProcessInformation(ctypes.Structure):
    _fields_ = (
        ("hProcess", wintypes.HANDLE),
        ("hThread", wintypes.HANDLE),
        ("dwProcessId", wintypes.DWORD),
        ("dwThreadId", wintypes.DWORD),
    )


class _SidAndAttributes(ctypes.Structure):
    _fields_ = (("Sid", ctypes.c_void_p), ("Attributes", wintypes.DWORD))


class _SecurityCapabilities(ctypes.Structure):
    _fields_ = (
        ("AppContainerSid", ctypes.c_void_p),
        ("Capabilities", ctypes.POINTER(_SidAndAttributes)),
        ("CapabilityCount", wintypes.DWORD),
        ("Reserved", wintypes.DWORD),
    )


_ALREADY_EXISTS = 0x800700B7


def register(name: str) -> str:
    """Make a container known to Windows, unless it is already. Returns its identity (SID)."""
    userenv = ctypes.WinDLL("userenv")
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32")
    sid, text = ctypes.c_void_p(), wintypes.LPWSTR()
    title = ctypes.c_wchar_p("Sonio")
    result = userenv.CreateAppContainerProfile(ctypes.c_wchar_p(name), title, title, None, 0, ctypes.byref(sid))
    if result & 0xFFFFFFFF == _ALREADY_EXISTS:
        result = userenv.DeriveAppContainerSidFromAppContainerName(ctypes.c_wchar_p(name), ctypes.byref(sid))
    if result:
        raise IsolationUnavailableError(f"Windows could not create a container (error {result & 0xFFFFFFFF:#x}).")
    try:
        if not advapi.ConvertSidToStringSidW(sid, ctypes.byref(text)):
            raise IsolationUnavailableError("Windows could not name a container.")
        found = str(text.value)
        kernel.LocalFree(ctypes.cast(text, ctypes.c_void_p))
        return found
    finally:
        advapi.FreeSid(sid)


def unregister(name: str) -> None:
    """Forget a container. Nothing happens if there is none."""
    ctypes.WinDLL("userenv").DeleteAppContainerProfile(ctypes.c_wchar_p(name))


def registered(prefix: str) -> list[str]:
    """Containers of this account whose names start like this."""
    folder = Path(os.environ.get("LOCALAPPDATA", "")) / "Packages"
    return [f.name for f in folder.glob(f"{prefix}*")]


def create_process(
    sid: str,
    executable: Path,
    args: Sequence[str],
    cwd: Path,
    env: Mapping[str, str],
    handles: tuple[int, int],
    *,
    network: bool,
) -> tuple[int, int]:
    """Start a suspended process in a container. Returns the handles of the process and its thread.

    `handles` are the inheritable ones for input and for output. The process gets no others.
    """
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi = ctypes.WinDLL("advapi32", use_last_error=True)

    def check(ok: Any) -> None:
        if not ok:
            code = ctypes.get_last_error()
            reason = ctypes.FormatError(code).strip()
            raise IsolationUnavailableError(f"Could not start {executable.name} in a container: {reason}")

    allocated: list[ctypes.c_void_p] = []

    def parse(text: str) -> ctypes.c_void_p:
        found = ctypes.c_void_p()
        check(advapi.ConvertStringSidToSidW(ctypes.c_wchar_p(text), ctypes.byref(found)))
        allocated.append(found)
        return found

    attributes = None
    try:
        capabilities = _SecurityCapabilities(parse(sid), None, 0, 0)
        if network:
            capabilities.Capabilities = (_SidAndAttributes * 1)(_SidAndAttributes(parse(_INTERNET), _SE_GROUP_ENABLED))
            capabilities.CapabilityCount = 1
        inherited = (wintypes.HANDLE * 2)(*handles)
        size = ctypes.c_size_t()
        kernel.InitializeProcThreadAttributeList(None, 2, 0, ctypes.byref(size))
        attributes = ctypes.create_string_buffer(size.value)
        check(kernel.InitializeProcThreadAttributeList(attributes, 2, 0, ctypes.byref(size)))
        for key, value in ((_SECURITY_CAPABILITIES, capabilities), (_HANDLE_LIST, inherited)):
            check(
                kernel.UpdateProcThreadAttribute(
                    attributes,
                    0,
                    ctypes.c_size_t(key),
                    ctypes.byref(value),
                    ctypes.c_size_t(ctypes.sizeof(value)),
                    None,
                    None,
                )
            )
        startup = _StartupInfo()
        startup.cb = ctypes.sizeof(startup)
        startup.dwFlags = _STARTF_USESTDHANDLES
        startup.hStdInput, startup.hStdOutput = handles
        startup.hStdError = handles[1]
        startup.lpAttributeList = ctypes.cast(attributes, ctypes.c_void_p)
        # Windows wants the variables in alphabetical order.
        block = "".join(f"{k}={v}\0" for k, v in sorted(env.items(), key=lambda kv: kv[0].upper())) + "\0"
        command = ctypes.create_unicode_buffer(subprocess.list2cmdline([str(executable), *args]))
        started = _ProcessInformation()
        check(
            kernel.CreateProcessW(
                ctypes.c_wchar_p(str(executable)),
                command,
                None,
                None,
                True,
                _CREATE_SUSPENDED | _CREATE_NO_WINDOW | _CREATE_UNICODE_ENVIRONMENT | _EXTENDED_STARTUPINFO_PRESENT,
                ctypes.create_unicode_buffer(block, len(block)),
                ctypes.c_wchar_p(str(cwd)),
                ctypes.byref(startup),
                ctypes.byref(started),
            )
        )
        return started.hProcess, started.hThread
    finally:
        if attributes is not None:
            kernel.DeleteProcThreadAttributeList(attributes)
        for pointer in allocated:
            kernel.LocalFree(pointer)
