"""Turning attached PDFs and images into text with docling.

docling is large and parses complex formats, so it lives in an environment of its own and runs as a confined process,
like the code of a project: it cannot write outside a temporary folder.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from aep.config import Settings
from aep.domain.errors import InvalidInputError, ResourceError
from aep.execution.broker import ExecutionBroker

_WORKER = Path(__file__).with_name("docling_worker.py")
_SIGNATURES = {b"%PDF-": "application/pdf", b"\x89PNG\r\n\x1a\n": "image/png", b"\xff\xd8\xff": "image/jpeg"}
_SUFFIX = {"application/pdf": ".pdf", "image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}
_RESULT = "result.json"


@dataclass(frozen=True)
class DocumentText:
    text: str
    note: str | None = None  # what the reader of the result has to know


def media_type(content: bytes) -> str:
    """Judged by content, because a file name proves nothing."""
    for signature, kind in _SIGNATURES.items():
        if content.startswith(signature):
            return kind
    if content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    raise InvalidInputError("Only PDF, PNG, JPEG and WebP files can be attached.")


class DocumentReader:
    def __init__(self, settings: Settings, broker: ExecutionBroker) -> None:
        self._settings = settings
        self._broker = broker

    @property
    def _python(self) -> Path:
        return self._settings.docling_dir / "Scripts" / "python.exe"

    @property
    def _models(self) -> Path:
        return self._settings.docling_dir / "models"

    def available(self) -> bool:
        return self._python.is_file() and (self._models / "ready").is_file()

    def read(self, file: Path, kind: str, cancelled: Callable[[], bool]) -> DocumentText:
        if not self.available():
            raise ResourceError("The document reader is not installed. Run scripts\\docling.ps1, then try again.")
        name, pages = f"input{_SUFFIX[kind]}", self._settings.document_max_pages
        result = self._broker.run_tool(
            self._python,
            ["-I", _WORKER.name, name, _RESULT, str(self._models), str(pages)],
            files={name: file, _WORKER.name: _WORKER},
            collect=[_RESULT],
            timeout_s=self._settings.document_timeout_s,
            memory_mb=self._settings.document_memory_mb,
            environment={"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"},
            cancelled=cancelled,
        )
        if result.outcome == "timed_out":
            raise InvalidInputError("Reading the file took too long. Attach a shorter document.")
        try:
            found = json.loads(result.files[_RESULT])
            text, total = str(found["markdown"]).replace("<!-- image -->", "").strip(), found["pages"]
        except (KeyError, ValueError, TypeError) as exc:
            last = (result.output(2000).strip().splitlines() or ["no message"])[-1]
            raise InvalidInputError(f"The file could not be read: {last[:300]}") from exc
        note = (
            f"Only the first {pages} of {total} pages were read." if isinstance(total, int) and total > pages else None
        )
        return DocumentText(text, note)
