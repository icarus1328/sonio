"""Loaded by every Python program that runs in a container of Sonio.

A folder made with mode 0o700, as temporary folders are, gets permissions for the account alone. A container is not the
account, so that a program could not open its own folder. Inside the container nobody else can open it anyway.

Named pipes connect the processes of a program. A container may only make those whose names start with LOCAL.
"""

import _winapi
import os
from collections.abc import Callable
from typing import Any

_PIPE, _LOCAL = "\\\\.\\pipe\\", "\\\\.\\pipe\\LOCAL\\"
_mkdir = os.mkdir


def mkdir(path: Any, mode: int = 0o777, *, dir_fd: int | None = None) -> None:
    _mkdir(path, 0o777 if mode == 0o700 else mode, dir_fd=dir_fd)


def _with_local_name(function: Callable[..., Any]) -> Callable[..., Any]:
    def call(name: str, *args: Any) -> Any:
        if name.startswith(_PIPE) and not name.startswith(_LOCAL):
            name = _LOCAL + name[len(_PIPE) :]
        return function(name, *args)

    return call


if not hasattr(os, "_sonio"):  # loaded from two places in some programs
    os._sonio = True  # type: ignore[attr-defined]
    os.mkdir = mkdir
    for _function in ("CreateNamedPipe", "CreateFile", "WaitNamedPipe"):
        setattr(_winapi, _function, _with_local_name(getattr(_winapi, _function)))
