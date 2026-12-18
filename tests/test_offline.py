"""Checks that need no network and no model. Run: .venv/bin/python tests/test_offline.py"""
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bookaudit.extract import extract  # noqa: E402
from bookaudit.papers import jats_to_text  # noqa: E402
from bookaudit.store import find_quote  # noqa: E402
import make_fixture  # noqa: E402


def test_markers_link_to_notes():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "b.epub"
        make_fixture.build(str(path), plain=False)
        book = extract(path)
    kinds = [s["kind"] for s in book["sections"]]
    assert kinds == ["body", "body", "notes_linked"], kinds
    assert len(book["notes"]) == 7
    ch1 = book["sections"][0]["text"]
    key = ch1.split("more than an hour. [[")[1].split("]]")[0]
    assert "Drake" in book["notes"][key]  # the marker after the caffeine claim points at the caffeine paper
    assert "[[" not in book["sections"][2]["text"]  # back-links in the notes are not treated as markers


def test_plain_book_keeps_raw_notes():
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "b.epub"
        make_fixture.build(str(path), plain=True)
        book = extract(path)
    assert [s["kind"] for s in book["sections"]] == ["body", "body", "notes"]
    assert book["notes"] == {}


def test_find_quote():
    src = "Total sleep time was signifi-\ncantly reduced (p < 0.05) when ca\ufb00eine was taken 6 hours before bed."
    assert find_quote("total sleep time was significantly reduced", src) == "exact"
    assert find_quote("caffeine was taken 6 hours before bed", src) == "exact"  # ligature folded
    assert find_quote("Total sleep time ... 6 hours before bed", src) == "exact"  # elided middle
    assert find_quote("total sleep time was significantly reduccd (p < 0.05) when caffeine was taken", src) == "near"
    assert find_quote("sleep time doubled in every participant", src) == "missing"
    assert find_quote("", src) == "missing"


def test_jats_drops_citations_and_reference_list():
    xml = ("<article><front><article-meta><title-group><article-title>A Trial</article-title></title-group>"
           "<abstract><p>We tested X.</p></abstract></article-meta></front>"
           "<body><sec><title>Results</title><p>Sleep fell by 41 minutes <xref ref-type='bibr'>12</xref>.</p>"
           "<table-wrap><table><tr><td>Group</td><td>n=12</td></tr></table></table-wrap></sec></body>"
           "<back><ref-list><ref>Smith 2001 secret reference</ref></ref-list></back></article>")
    text = jats_to_text(xml)
    assert "Sleep fell by 41 minutes." in text, text
    assert "## Results" in text and "We tested X." in text and "n=12" in text
    assert "secret reference" not in text


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("ok", name)
