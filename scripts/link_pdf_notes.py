"""Link a PDF book's per-chapter numbered endnotes to the body text.

The main pipeline links claims to references through [[nNNN]] markers, which it
only gets from EPUBs. A PDF has plain superscript digits ("parents.13") and the
endnotes restart at 1 in every chapter. This script, written for the layout of
"Reset Your Child's Brain", does three things to a run folder:

1. Splits the endnotes into (chapter, note number) and gives every reference in
   refs.json the note it came from (note_key) and the right chapter_hint.
2. Rebuilds book.json's body sections as chapters instead of page ranges.
3. Replaces each superscript note number in the body with a [[nNNN]] marker,
   where NNN = chapter_index * 1000 + note number.

Originals are kept as book.pages.json and refs.before-link.json.

Usage: python scripts/link_pdf_notes.py runs/reset-brain
"""
from __future__ import annotations

import json
import re
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from bookaudit.store import norm  # noqa: E402

CHAPTER_RE = re.compile(r"\n[ \t]*((?:Introduction|Chapter \d+|Appendix [A-Z]):[^\n]{3,80})\n")
PAGE_HEADER_RE = re.compile(r"\n[^\n]{0,40}\|\s*\d{1,3}\s*\|?[^\n]{0,40}\n|\n\s*\d{1,3}\s*\|[^\n]{0,40}\n")


def parse_notes(text: str) -> list[dict]:
    """Return [{chapter, ci, num, text}] in book order."""
    end = re.search(r"\n[ \t]*INDE[xX]\s*\n", text)
    if end:
        text = text[:end.start()]
    heads = list(CHAPTER_RE.finditer(text))
    notes = []
    for ci, h in enumerate(heads):
        block = text[h.end():heads[ci + 1].start() if ci + 1 < len(heads) else len(text)]
        block = PAGE_HEADER_RE.sub("\n", "\n" + block)
        expected, cur = 1, None
        for line in block.split("\n"):
            m = re.match(r"\s{0,4}(\d{1,3}) (?=\S)", line)
            if m and int(m.group(1)) == expected:
                cur = {"chapter": h.group(1).strip(), "ci": ci, "num": expected, "text": line[m.end():]}
                notes.append(cur)
                expected += 1
            elif cur is not None:
                cur["text"] += "\n" + line
    return notes


def link_refs(refs: list[dict], notes: list[dict]) -> tuple[list[dict], list[dict]]:
    note_norm = [norm(n["text"]) for n in notes]
    ptr, kept, lost = 0, [], []
    for r in refs:
        raw = re.sub(r"^\s*\d{1,3}\s+", "", r["raw"]).lstrip(". …")
        full = norm(raw)
        frags = [f for f in (full[:45], full[15:60], norm(r.get("title") or "")[:40]) if len(f) >= 14]
        hit = None
        for i in list(range(max(0, ptr - 1), len(notes))):
            if any(f in note_norm[i] for f in frags):
                hit = i
                break
            if i > ptr + 25:  # references are in book order; do not jump far ahead
                break
        if hit is None:
            lost.append(r)
            continue
        ptr = hit
        n = notes[hit]
        r["note_key"] = f"n{n['ci'] * 1000 + n['num']}"
        r["chapter_hint"] = n["chapter"]
        r["note_number"] = n["num"]
        kept.append(r)
    return kept, lost


def takehome_ends(body: str) -> dict[int, int]:
    """Chapter number -> position just after its 'Take-Home Points' bullets."""
    out = {}
    for m in re.finditer(r"\nChapter (\d+) Take-Home Points[^\n]*\n", body):
        pos, seen = m.end(), False
        for line in body[m.end():m.end() + 6000].split("\n"):
            bullet = line.lstrip().startswith("•") or "\t" in line
            if seen and not bullet and line.strip():
                break
            seen = seen or bullet
            pos += len(line) + 1
        out[int(m.group(1))] = pos
    return out


def first_heading(body: str, pattern: str, after: int) -> int:
    m = re.compile(pattern).search(body, after)
    if not m:
        raise SystemExit(f"heading not found: {pattern}")
    return m.start()


def main(run: Path) -> None:
    book_path, refs_path = run / "book.json", run / "refs.json"
    if not (run / "book.pages.json").exists():
        shutil.copy(book_path, run / "book.pages.json")
        shutil.copy(refs_path, run / "refs.before-link.json")
    book = json.loads((run / "book.pages.json").read_text(encoding="utf-8"))
    refs = json.loads((run / "refs.before-link.json").read_text(encoding="utf-8"))
    # keep lookups that finished after the backup was taken
    live = {r["id"]: r for r in json.loads(refs_path.read_text(encoding="utf-8"))}
    for r in refs:
        if live.get(r["id"], {}).get("paper_key"):
            r["paper_key"] = live[r["id"]]["paper_key"]

    notes_sec = next(s for s in book["sections"] if s["kind"] != "body")
    notes = parse_notes(notes_sec["text"])
    chapters = list(dict.fromkeys(n["chapter"] for n in notes))
    counts = {c: sum(1 for n in notes if n["chapter"] == c) for c in chapters}
    print("notes per chapter:")
    for c in chapters:
        print(f"  {counts[c]:4d}  {c}")

    kept, lost = link_refs(refs, notes)
    print(f"references linked to a note: {len(kept)} of {len(refs)}")
    for r in lost:
        print(f"  dropped {r['id']}: {r['raw'][:90]}")

    # --- body: chapter regions ------------------------------------------------
    body = "\n\n".join(s["text"] for s in book["sections"] if s["kind"] == "body")
    th = takehome_ends(body)
    intro = first_heading(body, r"\nSOMETHIN[gG] WICKED", 0)
    ch1 = first_heading(body, r"\nchapter 1\n", intro)
    app_a = first_heading(body, r"\nTABLE OF PHYSIOLO[gG]ICAL", th[12])
    app_b = first_heading(body, r"\nELECTROMA[gG]NETIC FIELDS", app_a)
    app_c = first_heading(body, r"\nPARENTS’ MOST\s+FREQUENTLY", app_b)
    ack = first_heading(body, r"\nACKNOWLED[gG]MENTS", app_c)
    titles = {int(re.match(r"Chapter (\d+)", c).group(1)): c for c in chapters if c.startswith("Chapter")}
    titles.setdefault(8, "Chapter 8: Dealing with Doubt and Shoring Up Support")
    regions = [("Front matter", 0, intro), (chapters[0], intro, ch1), (titles[1], ch1, th[1])]
    for k in range(2, 13):
        regions.append((titles[k], th[k - 1], th[k]))
    regions += [("Appendix A: Table of Physiological Mechanisms", app_a, app_b),
                (next(c for c in chapters if c.startswith("Appendix B")), app_b, app_c),
                ("Appendix C: Parents' Most Frequently Asked Questions", app_c, ack)]

    # --- body: superscript numbers -> markers ----------------------------------
    cand = re.compile(r"(?<=[A-Za-z\.,;:!?”’\"'\)\]])(\d{1,3})(?=[\s\.,;:\)”]|$)")
    sections, report = [], []
    for title, a, b in regions:
        text = body[a:b]
        if title in counts:
            ci, total = chapters.index(title), counts[title]
            expected, pieces, last, found = 1, [], 0, 0
            for m in cand.finditer(text):
                n = int(m.group(1))
                after_punct = text[m.start() - 1] in ".,;:!?”’\"')"
                if n == expected or (after_punct and expected < n <= expected + 2 and n <= total):
                    pieces.append(text[last:m.start()] + f" [[n{ci * 1000 + n}]]")
                    last, expected, found = m.end(), n + 1, found + 1
                if expected > total:
                    break
            text = "".join(pieces) + text[last:]
            report.append((title, found, total))
        sections.append({"idx": len(sections), "kind": "body", "title": title, "text": text})
    print("note markers found in the body:")
    for title, found, total in report:
        print(f"  {found:4d} of {total:4d}  {title}")
    sections.append({**notes_sec, "idx": len(sections)})
    book["sections"] = sections
    book_path.write_text(json.dumps(book, indent=2, ensure_ascii=False), encoding="utf-8")
    refs_path.write_text(json.dumps(kept, indent=2, ensure_ascii=False), encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
