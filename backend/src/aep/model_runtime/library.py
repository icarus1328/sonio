"""The open models on ollama.com, read from its public pages, so new ones appear here without an update.

Ollama offers no interface for this, and asks programs not to use /api/ on its website. The pages are read for their
text and links only, not for their styling, which changes more often.
"""

import re
import ssl
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser

import httpx

from aep.domain.errors import InvalidInputError, NotFoundError, ProviderError, ProviderUnavailableError

_KEEP_S = 3600.0
_NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,99}")
_LINK = re.compile(r"/library/([a-z0-9][a-z0-9._-]*)(?::([A-Za-z0-9._-]+))?")
_PARAMETERS = re.compile(r"(?:(\d+)x|e)?(\d+(?:\.\d+)?)([bmt])")
_UNITS = {"KB": 10**3, "MB": 10**6, "GB": 10**9, "TB": 10**12}


@dataclass(frozen=True)
class LibraryModel:
    name: str
    description: str
    abilities: list[str]  # tools, thinking, vision, ...
    sizes: list[str]  # such as 8b
    pulls: str
    updated: str | None  # ISO date


@dataclass(frozen=True)
class Variant:
    ref: str
    bytes: int
    context: str
    inputs: str
    digest: str


class _Links(HTMLParser):
    """Collects each link to a model with the texts inside it, and whether they stand in a paragraph."""

    def __init__(self) -> None:
        super().__init__()
        self.found: list[tuple[str, list[tuple[str, str]]]] = []  # address, then (tag, text)
        self.titles: list[list[str]] = []
        self._open = False
        self._tag = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "a" and (values.get("href") or "").startswith("/library/"):
            self._open = True
            self.found.append((values["href"] or "", []))
            self.titles.append([])
        elif self._open and values.get("title"):
            self.titles[-1].append(values["title"] or "")
        self._tag = tag

    def handle_endtag(self, tag: str) -> None:
        if tag == "a":
            self._open = False
        self._tag = ""

    def handle_data(self, data: str) -> None:
        if self._open and (text := " ".join(data.split())):
            self.found[-1][1].append((self._tag, text))


def _links(page: str) -> _Links:
    reader = _Links()
    reader.feed(page)
    return reader


def parse_library(page: str) -> list[LibraryModel]:
    reader = _links(page)
    models: dict[str, LibraryModel] = {}
    for (address, parts), titles in zip(reader.found, reader.titles, strict=True):
        link = _LINK.fullmatch(address)
        texts = [t for _, t in parts]
        if not link or link[2] or "Pulls" not in texts:
            continue
        description = next((t for tag, t in parts if tag == "p"), "")
        end = texts.index("Pulls")
        labels = [t for t in texts[1 : max(end - 1, 1)] if t != description and re.fullmatch(r"[a-z0-9.]+", t)]
        sizes = [x for x in labels if _PARAMETERS.fullmatch(x)]
        models[link[1]] = LibraryModel(
            name=link[1],
            description=description[:400],
            abilities=[x for x in labels if x not in sizes],
            sizes=sizes,
            pulls=texts[end - 1],
            updated=next((d for t in titles if (d := _date(t))), None),
        )
    return list(models.values())


def parse_variants(page: str, name: str) -> list[Variant]:
    found: dict[str, Variant] = {}
    for address, parts in _links(page).found:
        link = _LINK.fullmatch(address)
        text = " ".join(t for _, t in parts)
        size = re.search(r"\b(\d+(?:\.\d+)?)\s?([KMGT]B)\b", text)
        if not link or link[1] != name or not link[2] or not size:
            continue  # what runs only in Ollama's cloud has no size
        context = re.search(r"(\d+(?:\.\d+)?[KM]?) context window", text)
        inputs = re.search(r"((?:[A-Z][a-z]+(?:, )?)+) input", text)
        digest = re.search(r"\b[0-9a-f]{12}\b", text)
        found.setdefault(
            link[2],
            Variant(
                ref=f"{name}:{link[2]}",
                bytes=int(float(size[1]) * _UNITS[size[2]]),
                context=context[1] if context else "",
                inputs=inputs[1] if inputs else "",
                digest=digest[0] if digest else "",
            ),
        )
    return list(found.values())


def _date(text: str) -> str | None:
    try:
        return datetime.strptime(text.removesuffix(" UTC"), "%b %d, %Y %I:%M %p").replace(tzinfo=UTC).isoformat()
    except ValueError:
        return None


def usual_bytes(size: str) -> int | None:
    """The download for a number of parameters at the usual compression to about 4 bits. Only an estimate."""
    match = _PARAMETERS.fullmatch(size)
    if not match:
        return None
    count = float(match[2]) * {"m": 10**6, "b": 10**9, "t": 10**12}[match[3]]
    if match[1]:
        return int(int(match[1]) * count * 0.47)  # experts share a part of their weights
    return int(count * (1.6 if size.startswith("e") else 0.65))  # "e4b" counts only the active parameters


class OllamaLibrary:
    def __init__(self, url: str = "https://ollama.com", transport: httpx.BaseTransport | None = None) -> None:
        self._http = httpx.Client(
            base_url=url,
            timeout=30,
            verify=ssl.create_default_context(),  # the certificates of Windows, which include a company proxy's
            headers={"User-Agent": "Sonio"},
            transport=transport,
        )
        self._lock = threading.Lock()
        self._pages: dict[str, tuple[float, str]] = {}

    def models(self, *, fresh: bool = False) -> list[LibraryModel]:
        found = parse_library(self._page("/library", fresh))
        if not found:
            self._forget("/library")
            raise ProviderError("The list on ollama.com could not be read. Its page may have changed.")
        return found

    def variants(self, name: str) -> list[Variant]:
        if not _NAME.fullmatch(name):
            raise InvalidInputError("This is not the name of a model.")
        path = f"/library/{name}/tags"
        found = parse_variants(self._page(path, False), name)
        if not found:
            raise ProviderError(f"ollama.com lists nothing to download for {name}.")
        return found

    def variant(self, ref: str) -> Variant:
        for found in self.variants(ref.partition(":")[0]):
            if found.ref == ref:
                return found
        raise NotFoundError(f"ollama.com does not offer {ref}.")

    def _forget(self, path: str) -> None:
        with self._lock:
            self._pages.pop(path, None)

    def _page(self, path: str, fresh: bool) -> str:
        with self._lock:
            at, text = self._pages.get(path, (0.0, ""))
            if text and not fresh and time.monotonic() - at < _KEEP_S:
                return text
        try:
            response = self._http.get(path)
        except httpx.HTTPError as exc:
            raise ProviderUnavailableError("ollama.com could not be reached. Check the internet connection.") from exc
        if response.status_code == 404:
            raise NotFoundError("ollama.com does not know this model.")
        if response.status_code != 200:
            raise ProviderUnavailableError(f"ollama.com answered with an error ({response.status_code}).")
        with self._lock:
            self._pages[path] = (time.monotonic(), response.text)
        return response.text
