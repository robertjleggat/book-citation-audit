"""Stage 1: turn a book file into plain-text sections plus its notes.

Output shape (book.json):
  sections: [{idx, title, kind, text}]   kind is body | notes | other
  notes:    {key: text}                  one entry per linked endnote/footnote

In an EPUB, endnote markers are links. Each marker is replaced in the body text
with `[[n12]]` and the text it points at is stored under notes["n12"], so later
stages know exactly which citation backs which sentence. Books with no markers
(a bibliography per chapter, or a PDF) still work: their notes sections are kept
as raw text and the model matches claims to references by content instead.
"""
from __future__ import annotations

import posixpath
import re
import zipfile
from pathlib import Path
from urllib.parse import unquote, urldefrag
from xml.etree import ElementTree as ET

from bs4 import BeautifulSoup, NavigableString, Tag

BLOCKS = ["p", "li", "div", "aside", "dd", "dt", "tr", "blockquote", "section",
          "h1", "h2", "h3", "h4", "h5", "h6", "figcaption", "td"]
NOTE_BLOCKS = {"p", "li", "aside", "dd", "div", "tr", "td"}
MARKER_TEXT = re.compile(r"^[\[\(]?(\d{1,4}|[*†‡§]+)[\]\)]?\.?$")
NOTES_TITLE = re.compile(
    r"\b(end\s?notes?|foot\s?notes?|notes|references|bibliography|sources|citations|works cited|"
    r"further reading|selected reading)\b", re.I)
SKIP_TITLE = re.compile(
    r"\b(copyright|contents|index|acknowledge?ments|dedication|about the author|also by|"
    r"title page|cover|praise for|permissions|credits)\b", re.I)


def extract(book: Path, extra_refs: Path | None = None, notes_start_page: int | None = None) -> dict:
    suffix = book.suffix.lower()
    if suffix == ".epub":
        data = _extract_epub(book)
    elif suffix == ".pdf":
        data = _extract_pdf(book, notes_start_page)
    elif suffix in (".txt", ".md"):
        data = _extract_text(book)
    else:
        raise ValueError(f"unsupported book format: {suffix} (use .epub, .pdf or .txt)")

    if extra_refs:
        data["sections"].append({
            "idx": len(data["sections"]),
            "title": f"References ({extra_refs.name})",
            "kind": "notes",
            "text": _read_any_text(extra_refs),
        })
    return data


# --- EPUB --------------------------------------------------------------------

def _extract_epub(path: Path) -> dict:
    with zipfile.ZipFile(path) as zf:
        spine = _epub_spine(zf)
        docs: list[tuple[str, BeautifulSoup]] = []
        for name in spine:
            try:
                raw = zf.read(name)
            except KeyError:
                continue
            docs.append((name, BeautifulSoup(raw, "html.parser")))

    # Pass 1: index every id so a marker's target can be looked up across files.
    targets: dict[tuple[str, str], Tag] = {}
    for name, soup in docs:
        for el in soup.find_all(id=True):
            targets[(name, el["id"])] = el

    # Pass 2: find markers, record the note each points to. Note text is read
    # before any marker is rewritten, so notes keep their original wording.
    notes: dict[str, str] = {}
    key_for: dict[tuple[str, str], str] = {}
    marker_hits: dict[str, int] = {}
    pending: list[tuple[Tag, str]] = []
    for name, soup in docs:
        for a in soup.find_all("a", href=True):
            if not _is_marker(a):
                continue
            href, frag = urldefrag(a["href"])
            if not frag:
                continue
            target_file = posixpath.normpath(posixpath.join(posixpath.dirname(name), unquote(href))) if href else name
            target = targets.get((target_file, unquote(frag)))
            if target is None:
                continue
            ident = (target_file, unquote(frag))
            if ident not in key_for:
                key = f"n{len(key_for) + 1}"
                key_for[ident] = key
                notes[key] = _clean(_note_block(target).get_text(" "))
                marker_hits[target_file] = marker_hits.get(target_file, 0) + 1
            pending.append((a, key_for[ident]))
    for a, key in pending:
        a.replace_with(NavigableString(f" [[{key}]] "))

    sections = []
    for name, soup in docs:
        title = _doc_title(soup, name)
        text = _block_text(soup)
        if marker_hits.get(name, 0) >= 3 and text.count("[[n") * 2 < marker_hits[name]:
            # A file that markers point into, with few markers of its own, is
            # an endnotes file; its content already lives in `notes`. (A chapter
            # with its own footnotes has as many markers as notes, so stays body.)
            kind = "notes_linked"
        elif NOTES_TITLE.search(title) or NOTES_TITLE.search(Path(name).stem.replace("_", " ")):
            kind = "notes"
        elif len(text) < 400 or SKIP_TITLE.search(title):
            kind = "other"
        else:
            kind = "body"
        sections.append({"idx": len(sections), "title": title, "kind": kind, "text": text, "file": name})
    return {"source": path.name, "format": "epub", "sections": sections, "notes": notes}


def _epub_spine(zf: zipfile.ZipFile) -> list[str]:
    container = ET.fromstring(zf.read("META-INF/container.xml"))
    rootfile = next(el for el in container.iter() if el.tag.endswith("rootfile"))
    opf_path = rootfile.attrib["full-path"]
    opf = ET.fromstring(zf.read(opf_path))
    base = posixpath.dirname(opf_path)
    manifest = {}
    for el in opf.iter():
        if el.tag.endswith("}item") or el.tag == "item":
            manifest[el.attrib.get("id")] = el.attrib.get("href")
    names = []
    for el in opf.iter():
        if el.tag.endswith("}itemref") or el.tag == "itemref":
            href = manifest.get(el.attrib.get("idref"))
            if href:
                names.append(posixpath.normpath(posixpath.join(base, unquote(href))))
    return names


def _is_marker(a: Tag) -> bool:
    """True for a body-to-note link, false for a note's back-link to the body."""
    role = " ".join([str(a.get("epub:type", "")), str(a.get("role", ""))]).lower()
    if "backlink" in role:
        return False
    if "noteref" in role:
        return True
    if not MARKER_TEXT.match(a.get_text().strip()):
        return False
    # A back-link sits at the very start of its note ("12. Smith et al...").
    # A marker comes after the sentence it supports.
    block = a.find_parent(BLOCKS)
    if block is None:
        return True
    before = 0
    for node in block.descendants:
        if node is a:
            break
        if isinstance(node, NavigableString):
            before += len(node.strip())
    return before > 3


def _note_block(target: Tag) -> Tag:
    if target.name in NOTE_BLOCKS and len(target.get_text(strip=True)) > 8:
        return target
    parent = target.find_parent(NOTE_BLOCKS)
    return parent if parent is not None else target


def _doc_title(soup: BeautifulSoup, name: str) -> str:
    for tag in ("h1", "h2", "h3"):
        el = soup.find(tag)
        if el and el.get_text(strip=True):
            return _clean(el.get_text(" "))[:160]
    if soup.title and soup.title.get_text(strip=True):
        return _clean(soup.title.get_text(" "))[:160]
    return Path(name).stem


def _block_text(soup: BeautifulSoup) -> str:
    body = soup.body or soup
    for tag in body.find_all(["script", "style"]):
        tag.decompose()
    for br in body.find_all("br"):
        br.replace_with("\n")
    for el in body.find_all(BLOCKS):
        el.append("\n\n")
    lines = [re.sub(r"[ \t ]+", " ", ln).strip() for ln in body.get_text().split("\n")]
    text = "\n".join(lines)
    text = re.sub(r" +(\[\[n\d+\]\])", r" \1", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


# --- PDF / plain text --------------------------------------------------------

def _extract_pdf(path: Path, notes_start_page: int | None) -> dict:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    pages = [(page.extract_text() or "") for page in reader.pages]
    if notes_start_page is None:
        # Guess: the first page in the back half whose heading is Notes/References.
        for i in range(len(pages) // 2, len(pages)):
            head = pages[i].strip().split("\n", 1)[0].strip()
            if len(head) < 40 and NOTES_TITLE.search(head):
                notes_start_page = i + 1
                break
    sections = []
    cut = (notes_start_page - 1) if notes_start_page else len(pages)
    for start in range(0, cut, 12):  # PDFs carry no chapter structure; use 12-page slices
        end = min(start + 12, cut)
        text = "\n\n".join(pages[start:end]).strip()
        if text:
            sections.append({"idx": len(sections), "title": f"Pages {start + 1}-{end}", "kind": "body", "text": text})
    if cut < len(pages):
        sections.append({"idx": len(sections), "title": f"Notes (from page {cut + 1})", "kind": "notes",
                         "text": "\n\n".join(pages[cut:]).strip()})
    return {"source": path.name, "format": "pdf", "sections": sections, "notes": {}}


def _extract_text(path: Path) -> dict:
    text = path.read_text(encoding="utf-8", errors="replace")
    parts = re.split(r"\n(?=#{1,3} )", text)
    sections = []
    for part in parts:
        part = part.strip()
        if not part:
            continue
        title = part.split("\n", 1)[0].lstrip("# ").strip()[:160]
        kind = "notes" if NOTES_TITLE.search(title) else "body"
        sections.append({"idx": len(sections), "title": title, "kind": kind, "text": part})
    return {"source": path.name, "format": "text", "sections": sections, "notes": {}}


def _read_any_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        from pypdf import PdfReader
        return "\n\n".join((p.extract_text() or "") for p in PdfReader(str(path)).pages)
    raw = path.read_text(encoding="utf-8", errors="replace")
    if suffix in (".html", ".htm", ".xhtml"):
        return _block_text(BeautifulSoup(raw, "html.parser"))
    return raw
