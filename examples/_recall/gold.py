"""Fetch a survey's referenced works from OpenAlex as a gold reference list."""

from __future__ import annotations

import argparse
import csv
import importlib.util
import os
import sys
from pathlib import Path

import httpx

_spec = importlib.util.spec_from_file_location("recall", Path(__file__).with_name("recall.py"))
_recall = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _recall
_spec.loader.exec_module(_recall)
normalize_doi = _recall.normalize_doi

_API = "https://api.openalex.org/works"
_BATCH = 50


def parse_works_page(payload: dict) -> list[tuple[str | None, str]]:
    """Extract ``(normalized_doi, title)`` tuples from an OpenAlex works page."""
    out: list[tuple[str | None, str]] = []
    for w in payload.get("results", []):
        out.append((normalize_doi(w.get("doi")), (w.get("title") or "").strip()))
    return out


def fetch_gold(survey_id: str) -> list[tuple[str | None, str]]:
    """Resolve the survey, read referenced_works, and fetch their doi+title."""
    key = os.environ.get("OPENALEX_API_KEY", "").strip()
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    sel = survey_id if survey_id.startswith("doi:") else survey_id
    survey = httpx.get(f"{_API}/{sel}", headers=headers, timeout=30).json()
    refs = [r.rsplit("/", 1)[-1] for r in survey.get("referenced_works", [])]
    rows: list[tuple[str | None, str]] = []
    for i in range(0, len(refs), _BATCH):
        chunk = refs[i : i + _BATCH]
        params = {"filter": f"openalex_id:{'|'.join(chunk)}", "per-page": _BATCH}
        page = httpx.get(_API, params=params, headers=headers, timeout=60).json()
        rows.extend(parse_works_page(page))
    return rows


def main() -> None:
    """CLI: write a survey's referenced works to a doi,title CSV."""
    ap = argparse.ArgumentParser(description="Fetch a survey's gold reference list from OpenAlex.")
    ap.add_argument("--survey", required=True, help="OpenAlex id (W...) or 'doi:10.x/...'")
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args()
    rows = fetch_gold(args.survey)
    with args.out.open("w", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(["doi", "title"])
        writer.writerows(rows)
    print(f"wrote {len(rows)} refs to {args.out}")


if __name__ == "__main__":
    main()
