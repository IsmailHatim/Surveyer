from __future__ import annotations

from surveyer.bibio import load_import, parse_bibtex, parse_ris, to_ris
from surveyer.models import Record

RIS = """TY  - JOUR
TI  - A paper with a title
      that wraps
AU  - Doe, Jane
AU  - van der Berg, Hans
PY  - 2021/03/01
JO  - Nature
AB  - Abstract.
KW  - graphs
KW  - learning
DO  - https://doi.org/10.1234/ab.c
ER  - 

TY  - CONF
T1  - Second
Y1  - 2019
"""


def test_parse_ris():
    first, second = parse_ris(RIS)
    assert first.title == "A paper with a title that wraps"
    assert first.authors == ["Jane Doe", "Hans van der Berg"]
    assert (first.year, first.venue) == (2021, "Nature")
    assert first.doi == "10.1234/ab.c"
    assert first.keywords == ["graphs", "learning"]
    assert (second.title, second.year) == ("Second", 2019)  # no final ER


def test_ris_round_trip():
    record = Record(
        title="T", authors=["Jane Doe"], year=2020, venue="Proc. X", doi="10.1234/x"
    )
    text = to_ris([record])
    assert text.startswith("TY  - CONF\n")
    assert "AU  - Doe, Jane\n" in text
    back = parse_ris(text)[0]
    assert (back.title, back.authors, back.doi) == ("T", ["Jane Doe"], "10.1234/x")
    assert to_ris([]) == ""


def test_parse_bibtex():
    text = r"""
    @comment{ignored}
    @string{nat = "Nature"}
    @article{k1,
      title = {The {GNN} \& friends},
      author = {M{\"u}ller, J{\'e}r{\^o}me and Erd{\H o}s, P. and Stra{\ss}e, K.
                and others},
      journal = nat # " Reviews",
      year = 2020,
      doi = {https://doi.org/10.1234/a{\_}b},
      keywords = {a, b; c}
    }
    @inproceedings(skipped, title={parens})
    @inproceedings{k2, title = "Quoted {with "} brace", booktitle={Proc}, date={2018-05}}
    """
    first, second = parse_bibtex(text)
    assert first.title == "The GNN & friends"
    assert first.authors == ["Jérôme Müller", "P. Erdős", "K. Straße"]
    assert first.venue == "Nature Reviews"
    assert first.doi == "10.1234/a_b"
    assert first.keywords == ["a", "b", "c"]
    assert (second.year, second.venue) == (2018, "Proc")


def test_load_import_handles_bom_and_legacy_encoding(tmp_path):
    ris = tmp_path / "wos.ris"
    ris.write_bytes("\ufeffTY  - JOUR\nTI  - Café\nER  - \n".encode())
    assert load_import(ris)[0].title == "Café"
    bib = tmp_path / "old.BIB"
    bib.write_bytes("@article{a, title={Café}}".encode("cp1252"))
    assert load_import(bib)[0].title == "Café"
