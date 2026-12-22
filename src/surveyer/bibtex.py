"""Resolve a BibTeX entry for each record: DBLP key -> DOI -> local @misc."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote

import httpx
import structlog

from surveyer.models import Record
from surveyer.sources.base import HttpClient
from surveyer.sources.dblp import API_ROOT, APP_PARAMS

log = structlog.get_logger()

DBLP_REC = f"{API_ROOT}/rec/{{key}}.bib"
# After this many failures in a row, DBLP is considered down for the run.
_DBLP_MAX_FAILURES = 3
DOI_BASE = "https://doi.org/{doi}"
_BIBTEX_ACCEPT = {"Accept": "application/x-bibtex"}
# DBLP allows 2 requests/s to identified apps
_MIN_INTERVAL = 0.6


_ENTRY_KEY_RE = re.compile(r"@\w+\s*\{\s*([^,\s}]+)")


def _as_bibtex(text: str | None) -> str | None:
    """Return text if it is a BibTeX entry; None for anything else (web pages)."""
    text = (text or "").strip()
    return text if text.startswith("@") else None


def extract_bibtex_keys(records: list[Record]) -> set[str]:
    """Collect the citation keys already present in records' resolved bibtex."""
    keys: set[str] = set()
    for r in records:
        if r.bibtex:
            m = _ENTRY_KEY_RE.search(r.bibtex)
            if m:
                keys.add(m.group(1))
    return keys


def _unique_key(base: str, seen: set[str]) -> str:
    """Return base, or base plus a letter suffix (a, b, ..., aa) when it is taken.

    Keys compare case-insensitively, as classic BibTeX does. The result is
    added to seen.
    """
    key = base
    n = 0
    while key.lower() in seen:
        # Base26 letter suffix
        n += 1
        suffix, m = "", n
        while m:
            m, r = divmod(m - 1, 26)
            suffix = chr(ord("a") + r) + suffix
        key = f"{base}{suffix}"
    seen.add(key.lower())
    return key


def _dedupe_entry_key(text: str, seen: set[str]) -> str:
    """Rename a fetched entry's citation key when an earlier paper has it."""
    m = _ENTRY_KEY_RE.search(text)
    if m is None:
        return text
    key = _unique_key(m.group(1), seen)
    return text[: m.start(1)] + key + text[m.end(1) :]


def _citation_key(record: Record, seen: set[str]) -> str:
    """A unique-within-run key like ``doe2024great``."""
    surname = record.authors[0].split()[-1] if record.authors else ""
    first_word = record.title.split()[0] if record.title else ""
    base = f"{surname}{record.year or ''}{first_word}"
    base = re.sub(r"[^A-Za-z0-9]", "", base).lower() or "ref"
    return _unique_key(base, seen)


def _escape_bibtex(value: str) -> str:
    """Make a field value safe to wrap in braces for LaTeX/biber.

    Escapes the special characters ``% # & _ $`` and strips stray braces so an
    unbalanced ``{``/``}`` in source metadata can't break the synthesized entry.
    """
    value = value.replace("\\", "")  # drop backslashes so escapes stay literal
    value = value.replace("{", "").replace("}", "")  # balance by removing braces
    for ch in "%#&_$":
        value = value.replace(ch, f"\\{ch}")
    return value


def build_local_entry(record: Record, *, seen: set[str]) -> str:
    """Construct a minimal @misc entry from whatever fields are present."""
    key = _citation_key(record, seen)
    fields: list[tuple[str, str]] = []
    if record.title:
        fields.append(("title", record.title))
    if record.authors:
        fields.append(("author", " and ".join(record.authors)))
    if record.year:
        fields.append(("year", str(record.year)))
    howpublished = record.venue or record.url
    if howpublished:
        fields.append(("howpublished", howpublished))
    body = ",\n".join(
        f"  {name} = {{{_escape_bibtex(value)}}}" for name, value in fields
    )
    if body:
        return f"@misc{{{key},\n{body}\n}}"
    return f"@misc{{{key},\n}}"


class BibtexResolver:
    """Resolve BibTeX for records via DBLP, then DOI, then a local fallback."""

    def __init__(self, client: HttpClient) -> None:
        """Initialise with an HTTP client used for both DBLP and DOI fetches."""
        self.client = client
        self._seen: set[str] = set()
        self._dblp_failures = 0

    def _fetch(self, url: str, headers: dict | None = None) -> str | None:
        try:
            text = self.client.get_text(url, headers=headers)
        except httpx.HTTPError as exc:
            log.warning("bibtex.fetch_failed", url=url, error=str(exc))
            return None
        return _as_bibtex(text)

    def _fetch_dblp(self, key: str) -> str | None:
        """Fetch a DBLP .bib entry; repeated failures give up on DBLP for the run."""
        try:
            text = self.client.get_text(DBLP_REC.format(key=key), params=APP_PARAMS)
        except httpx.HTTPError as exc:
            self._dblp_failures += 1
            log.warning("bibtex.dblp_failed", key=key, error=str(exc))
            if self._dblp_failures == _DBLP_MAX_FAILURES:
                log.warning("bibtex.dblp_disabled", fallback="doi")
            return None
        self._dblp_failures = 0
        return _as_bibtex(text)

    def resolve(self, record: Record) -> tuple[str, str]:
        """Return ``(bibtex_text, source)`` where source is dblp/doi/local."""
        if record.dblp_key and self._dblp_failures < _DBLP_MAX_FAILURES:
            text = self._fetch_dblp(record.dblp_key)
            if text:
                return text, "dblp"
        if record.doi:
            # Percent encode so DOI containing # or ? aren't truncated
            doi = quote(record.doi, safe="/")
            text = self._fetch(DOI_BASE.format(doi=doi), headers=_BIBTEX_ACCEPT)
            if text:
                return text, "doi"
        return build_local_entry(record, seen=self._seen), "local"

    def resolve_all(
        self, records: list[Record], *, seed_keys: set[str] | None = None
    ) -> None:
        """Resolve and set bibtex/bibtex_source on each record."""
        self._seen = {k.lower() for k in seed_keys or ()}
        n_local = 0
        total = len(records)
        for i, r in enumerate(records, start=1):
            text, source = self.resolve(r)
            if source != "local":  # local keys are already unique
                text = _dedupe_entry_key(text, self._seen)
            r.bibtex = text
            r.bibtex_source = source
            if source == "local":
                n_local += 1
            log.info("bibtex.resolving", done=i, total=total, source=source)
        log.info("bibtex.resolved", total=total, local_fallbacks=n_local)


def build_resolver(cache_root: str | Path, *, refresh: bool = False) -> BibtexResolver:
    """Build a resolver with a throttled, caching HTTP client."""
    client = HttpClient(
        cache_dir=Path(cache_root) / "bibtex",
        min_interval=_MIN_INTERVAL,
        headers={"User-Agent": "Surveyer (https://github.com/IsmailHatim/Surveyer)"},
        follow_redirects=True,
        refresh=refresh,
    )
    return BibtexResolver(client)
