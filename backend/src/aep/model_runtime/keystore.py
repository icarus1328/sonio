"""Where API keys are kept: encrypted for this Windows account, in a folder that project code cannot read.

Project code runs in containers, which cannot open the folder. If the developer allows the weaker isolation, it runs
under the same account and could have the keys decrypted, so the folder also denies reading to low-integrity processes.
"""

import json
import logging
import os
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

from aep.domain.errors import AepError
from aep.execution.access import current_user_sid
from aep.execution.isolation import MEDIUM, integrity_level

log = logging.getLogger(__name__)
_PURPOSE = "Sonio model provider keys"


class KeyStoreError(AepError):
    code = "key_store_error"


@dataclass(frozen=True)
class Connection:
    key: str = field(repr=False)  # never shown in logs or tracebacks
    url: str

    @property
    def hint(self) -> str:
        return f"…{self.key[-4:]}" if len(self.key) >= 16 else ""


class KeyStore:
    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._file = folder / "providers.bin"

    def load(self) -> dict[str, Connection]:
        if not self._file.is_file():
            return {}
        try:
            return {name: Connection(**c) for name, c in json.loads(_unprotect(self._file.read_bytes())).items()}
        except (KeyStoreError, OSError, ValueError, TypeError) as exc:
            # For example after the folder was copied from another account, which cannot be repaired.
            log.warning("the stored API keys cannot be read", extra={"error": type(exc).__name__})
            return {}

    def save(self, connections: dict[str, Connection]) -> None:
        data = _protect(json.dumps({name: asdict(c) for name, c in connections.items()}).encode())
        try:
            self._folder.mkdir(parents=True, exist_ok=True)
            _close_to_others(self._folder)  # before the file exists, which inherits it
            draft = self._file.with_suffix(".new")
            draft.write_bytes(data)
            os.replace(draft, self._file)
        except OSError as exc:
            raise KeyStoreError(f"The key could not be stored in {self._folder}: {exc}") from exc


def _close_to_others(folder: Path) -> None:
    """Only this account may open the folder, and not from a low-integrity process. Files inside inherit both."""
    if sys.platform != "win32":
        raise KeyStoreError("Keys can only be stored safely on Windows.")
    import pywintypes
    import win32security as ws

    # The label has medium integrity and denies reading, writing and executing to everything below.
    rights = f"D:P(A;OICI;FA;;;{current_user_sid()})(A;OICI;FA;;;SY)S:(ML;OICI;NRNWNX;;;ME)"
    try:
        wanted = ws.ConvertStringSecurityDescriptorToSecurityDescriptor(rights, ws.SDDL_REVISION_1)
        access = ws.DACL_SECURITY_INFORMATION | ws.PROTECTED_DACL_SECURITY_INFORMATION
        name, kind = str(folder), ws.SE_FILE_OBJECT
        # First, because folders outside the user profile usually do not give the right to set a label.
        ws.SetNamedSecurityInfo(name, kind, access, None, None, wanted.GetSecurityDescriptorDacl(), None)
        ws.SetNamedSecurityInfo(
            name, kind, ws.LABEL_SECURITY_INFORMATION, None, None, None, wanted.GetSecurityDescriptorSacl()
        )
        applied = integrity_level(folder) == MEDIUM  # some drives accept it without keeping it
        reason = "the drive does not keep permissions"
    except pywintypes.error as exc:
        applied, reason = False, str(exc.strerror)
    if not applied:
        raise KeyStoreError(f"{folder} cannot be closed to project code ({reason}), so the key was not stored.")


def _protect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise KeyStoreError("Keys can only be stored safely on Windows.")
    import win32crypt

    return bytes(win32crypt.CryptProtectData(data, _PURPOSE, None, None, None, 1))  # 1: never show a window


def _unprotect(data: bytes) -> bytes:
    if sys.platform != "win32":
        raise KeyStoreError("Keys can only be read on Windows.")
    import pywintypes
    import win32crypt

    try:
        return bytes(win32crypt.CryptUnprotectData(data, None, None, None, 1)[1])
    except pywintypes.error as exc:
        raise KeyStoreError("The keys belong to another Windows account.") from exc
