"""Read .ris/.bib database exports into Records, and write Records as RIS."""

from __future__ import annotations

import html
import re
import unicodedata
from pathlib import Path

from surveyer.models import Record

_RIS_TAG = re.compile(r"^([A-Z][A-Z0-9])  -(?: (.*))?$")
_DOI = re.compile(r"10\.\d{4,9}/\S+")
_CONFERENCE = re.compile(r"\b(proc|conf|symposium|workshop)", re.IGNORECASE)

# LaTeX accent command -> combining character.
_ACCENTS = {
    "'": "\u0301",
    "`": "\u0300",
    "^": "\u0302",
    '"': "\u0308",
    "~": "\u0303",
    "=": "\u0304",
    ".": "\u0307",
    "u": "\u0306",
    "v": "\u030c",
    "H": "\u030b",
    "c": "\u0327",
    "k": "\u0328",
    "r": "\u030a",
}
_ACCENT = re.compile(
    r"\\(?:(['`^\"~=.])\s*|([uvHckr])(?=[\s{])\s*)\{?\s*\\?([A-Za-z])\s*\}?"
)
_LATEX_LETTERS = {
    "ss": "ß",
    "o": "ø",
    "O": "Ø",
    "l": "ł",
    "L": "Ł",
    "ae": "æ",
    "AE": "Æ",
    "oe": "œ",
    "OE": "Œ",
    "aa": "å",
    "AA": "Å",
}


def _clean_doi(value: str | None) -> str | None:
    """Extract a bare DOI from a DOI field that may hold a URL or a prefix."""
    m = _DOI.search(value or "")
    return m.group().rstrip(".,;") if m else None


def _year(value: str | None) -> int | None:
    m = re.search(r"\b(1[5-9]|20|21)\d{2}\b", value or "")
    return int(m.group()) if m else None


def _display_name(name: str) -> str:
    """Turn 'Last, First' into 'First Last', the order every source uses."""
    last, sep, first = name.partition(",")
    return f"{first.strip()} {last.strip()}".strip() if sep else name.strip()


def parse_ris(text: str) -> list[Record]:
    """Parse RIS text (Scopus, Web of Science, Zotero, ...) into Records."""
    out: list[Record] = []
    fields: dict[str, list[str]] = {}
    tag: str | None = None

    def flush() -> None:
        def first(*tags: str) -> str | None:
            values = (v for t in tags for v in fields.get(t, []))
            return next((v.strip() for v in values if v.strip()), None)

        title = first("TI", "T1", "CT")
        if title:
            names = fields.get("AU") or fields.get("A1") or []
            out.append(
                Record(
                    title=title,
                    doi=_clean_doi(first("DO")),
                    authors=[_display_name(a) for a in names if a.strip()],
                    year=_year(first("PY", "Y1", "DA")),
                    venue=first("JO", "JF", "T2", "BT", "JA"),
                    abstract=first("AB", "N2"),
                    keywords=[k.strip() for k in fields.get("KW", []) if k.strip()],
                    url=first("UR", "L2"),
                )
            )
        fields.clear()

    for line in text.splitlines():
        m = _RIS_TAG.match(line.rstrip())
        if m is None:
            if tag and line.strip():  # wrapped continuation of the previous field
                fields[tag][-1] += " " + line.strip()
            continue
        tag, value = m.group(1), m.group(2) or ""
        if tag == "ER":
            flush()
            tag = None
        else:
            fields.setdefault(tag, []).append(value)
    flush()  # tolerate a missing final ER
    return out


def _delatex(value: str) -> str:
    """Decode common LaTeX accents and escapes, then drop grouping braces."""
    value = _ACCENT.sub(
        lambda m: unicodedata.normalize(
            "NFC", m.group(3) + _ACCENTS[m.group(1) or m.group(2)]
        ),
        value,
    )
    value = re.sub(
        r"\\(ss|ae|AE|oe|OE|aa|AA|o|O|l|L)(?![A-Za-z])\s?",
        lambda m: _LATEX_LETTERS[m.group(1)],
        value,
    )
    value = re.sub(r"\\([%&_#$])", r"\1", value)
    value = re.sub(r"\\[A-Za-z]+\s*", "", value)
    value = value.replace("{", "").replace("}", "").replace("~", " ")
    return " ".join(value.split())


def _closing(text: str, start: int) -> int:
    """Index of the brace closing the one at start (or end of text)."""
    depth = 0
    i = start
    while i < len(text):
        if text[i] == "\\":
            i += 2
            continue
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return i
        i += 1
    return len(text)


def _read_value(body: str, i: int, macros: dict[str, str]) -> tuple[str, int]:
    """Read a field value at i: braced, quoted or bare parts joined with `#`."""
    parts: list[str] = []
    while i < len(body):
        while i < len(body) and body[i].isspace():
            i += 1
        if i >= len(body):
            break
        if body[i] == "{":
            end = _closing(body, i)
            parts.append(body[i + 1 : end])
            i = end + 1
        elif body[i] == '"':
            end = i + 1
            while end < len(body) and body[end] != '"':
                end = _closing(body, end) + 1 if body[end] == "{" else end + 1
            parts.append(body[i + 1 : end])
            i = end + 1
        else:
            m = re.compile(r"[^\s,#}]*").match(body, i)
            word = m.group() if m else ""
            parts.append(macros.get(word.lower(), word))
            i += len(word)
        while i < len(body) and body[i].isspace():
            i += 1
        if i < len(body) and body[i] == "#":
            i += 1
            continue
        break
    return "".join(parts), i


def _read_fields(body: str, macros: dict[str, str]) -> dict[str, str]:
    """Read every `name = value` pair of an entry body."""
    fields: dict[str, str] = {}
    name_re = re.compile(r"[\s,]*([\w-]+)\s*=\s*")
    i = 0
    while (m := name_re.match(body, i)) is not None:
        value, i = _read_value(body, m.end(), macros)
        fields[m.group(1).lower()] = value
    return fields


def parse_bibtex(text: str) -> list[Record]:
    """Parse BibTeX/BibLaTeX text into Records."""
    out: list[Record] = []
    macros: dict[str, str] = {}
    entry_re = re.compile(r"@(\w+)\s*\{")
    pos = 0
    while (m := entry_re.search(text, pos)) is not None:
        end = _closing(text, m.end() - 1)
        body = text[m.end() : end]
        pos = end + 1
        kind = m.group(1).lower()
        if kind in ("comment", "preamble"):
            continue
        if kind == "string":
            macros.update(_read_fields(body, macros))
            continue
        _key, _, rest = body.partition(",")
        fields = _read_fields(rest, macros)
        get = {k: _delatex(v) for k, v in fields.items()}.get
        title = get("title")
        if not title:
            continue
        authors = re.split(r"\s+and\s+", fields.get("author", "").strip())
        names = [_display_name(_delatex(a)) for a in authors if a.strip()]
        keywords = re.split(r"[;,]", get("keywords") or get("author_keywords") or "")
        out.append(
            Record(
                title=title,
                # The raw value: a DOI's underscores must survive de-LaTeXing.
                doi=_clean_doi(re.sub(r"[\\{}]", "", fields.get("doi", ""))),
                authors=[n for n in names if n.lower() != "others"],
                year=_year(get("year") or get("date")),
                venue=get("journal") or get("journaltitle") or get("booktitle"),
                abstract=get("abstract"),
                keywords=[k.strip() for k in keywords if k.strip()],
                url=fields.get("url", "").replace("\\", "").strip() or None,
            )
        )
    return out


def load_import(path: str | Path) -> list[Record]:
    """Load one database export, choosing the parser from its suffix."""
    path = Path(path)
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("cp1252", errors="replace")
    return parse_ris(text) if path.suffix.lower() == ".ris" else parse_bibtex(text)


def _ris_name(name: str) -> str:
    """Turn 'First Last' into RIS's 'Last, First'."""
    if "," in name or " " not in name.strip():
        return name.strip()
    first, last = name.strip().rsplit(None, 1)
    return f"{last}, {first}"


def to_ris(records: list[Record]) -> str:
    """Render records as RIS, readable by Zotero, EndNote and ASReview."""
    blocks: list[str] = []
    for r in records:
        kind = "GEN"
        if r.venue:
            kind = "CONF" if _CONFERENCE.search(r.venue) else "JOUR"
        rows: list[tuple[str, object]] = [("TY", kind), ("TI", r.title)]
        rows += [("AU", _ris_name(a)) for a in r.authors]
        rows += [
            ("PY", r.year),
            ("T2", r.venue),
            ("AB", r.abstract),
            ("DO", r.doi),
            ("UR", r.url),
        ]
        rows += [("KW", k) for k in r.keywords]
        lines = [
            f"{tag}  - {' '.join(html.unescape(str(value)).split())}"
            for tag, value in rows
            if value
        ]
        blocks.append("\n".join([*lines, "ER  - "]))
    return "\n\n".join(blocks) + "\n" if blocks else ""
