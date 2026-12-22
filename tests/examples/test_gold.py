import importlib.util
import json
import sys
from pathlib import Path

_base = Path(__file__).resolve().parents[2] / "examples" / "_recall"
_spec = importlib.util.spec_from_file_location("gold", _base / "gold.py")
gold = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = gold
_spec.loader.exec_module(gold)


def test_parse_works_page_extracts_doi_and_title():
    payload = json.loads(
        (Path(__file__).parent / "fixtures" / "openalex_refs_page.json").read_text()
    )
    rows = gold.parse_works_page(payload)
    assert rows == [
        ("10.1/aaa", "First Referenced Paper"),
        (None, "Second Paper Without DOI"),
        ("10.1/ccc", "Third Referenced Paper"),
    ]
