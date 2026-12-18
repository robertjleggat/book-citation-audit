"""The model-driven stages: parse references, extract claims, grade claims."""
from __future__ import annotations

import re
from pathlib import Path

from . import llm, prompts
from .store import cached, digest, find_quote, load, norm, parallel, save

CHUNK = 14000  # characters of notes per model call
SECTION_CHUNK = 30000  # characters of body text per model call
MAX_PAPER_CHARS = 400000  # longer sources are cut and the cut is recorded


# --- Stage 2: references -----------------------------------------------------

def parse_references(run: Path, workers: int) -> list[dict]:
    book = load(run / "book.json")
    jobs: list[str] = []

    keyed = [f"{k}: {v}" for k, v in book["notes"].items() if v]
    jobs += ["Keyed notes:\n\n" + c for c in _pack(keyed, CHUNK, sep="\n")]

    for sec in book["sections"]:
        if sec["kind"] != "notes":
            continue
        heading = ""
        for chunk in _pack(sec["text"].split("\n\n"), CHUNK, sep="\n\n"):
            lead = f"Heading in force at the start of this slice: {heading}\n\n" if heading else ""
            jobs.append(f"Raw text from the section titled \"{sec['title']}\":\n\n{lead}{chunk}")
            heading = _last_heading(chunk) or heading

    print(f"references: {len(jobs)} slices of notes to parse")

    def run_job(text: str) -> dict:
        return cached(run / "cache" / "refs", digest(prompts.REFS_SYSTEM, text),
                      lambda: llm.call_json(prompts.REFS_SYSTEM, text, prompts.REFS_SCHEMA, effort="medium"))

    refs: list[dict] = []
    for out in parallel(jobs, run_job, workers, "refs"):
        for r in (out or {}).get("references", []):
            if not r.get("raw", "").strip():
                continue
            r["id"] = f"R{len(refs) + 1:04d}"
            r["doi"] = _clean_doi(r.get("doi", ""))
            refs.append(r)
    save(run / "refs.json", refs)
    print(f"references: {len(refs)} parsed")
    return refs


def _pack(pieces: list[str], limit: int, sep: str) -> list[str]:
    chunks, cur, size = [], [], 0
    for piece in pieces:
        if cur and size + len(piece) > limit:
            chunks.append(sep.join(cur))
            cur, size = [], 0
        cur.append(piece)
        size += len(piece) + len(sep)
    if cur:
        chunks.append(sep.join(cur))
    return chunks


def _last_heading(chunk: str) -> str:
    for line in reversed(chunk.split("\n")):
        line = line.strip()
        if 3 < len(line) < 70 and not line.endswith((".", ",", ";")) and not re.search(r"\(\d{4}\)|\d{4}[.;]", line):
            if re.match(r"(chapter|part|section|protocol)\b", line, re.I) or line.istitle() or line.isupper():
                return line
    return ""


def _clean_doi(doi: str) -> str:
    m = re.search(r"10\.\d{4,9}/\S+", doi or "")
    return m.group(0).rstrip(".,;)").lower() if m else ""


# --- Stage 3: claims ---------------------------------------------------------

def extract_claims(run: Path, workers: int, section_filter: str | None) -> list[dict]:
    book = load(run / "book.json")
    refs = load(run / "refs.json", [])
    by_note: dict[str, list[dict]] = {}
    for r in refs:
        if r.get("note_key"):
            by_note.setdefault(r["note_key"], []).append(r)
    unkeyed = [r for r in refs if not r.get("note_key")]
    valid_ids = {r["id"] for r in refs}

    jobs = []
    for sec in book["sections"]:
        if sec["kind"] != "body":
            continue
        if section_filter and not re.search(section_filter, sec["title"], re.I):
            continue
        for part, chunk in enumerate(_pack(sec["text"].split("\n\n"), SECTION_CHUNK, sep="\n\n")):
            jobs.append((sec, part, chunk))
    print(f"claims: {len(jobs)} slices of body text to read")

    def run_job(job: tuple) -> list[dict]:
        sec, part, chunk = job
        keys = list(dict.fromkeys(re.findall(r"\[\[(n\d+)\]\]", chunk)))
        lines = []
        if keys:
            for k in keys:
                for r in by_note.get(k, []):
                    lines.append(f"[[{k}]] -> {r['id']}: {_short(r)}")
            mode = "References cited by the markers in this text:"
        else:
            pool = [r for r in unkeyed if _hint_matches(r.get("chapter_hint", ""), sec["title"])] or unkeyed
            lines = [f"{r['id']}: {_short(r)}" for r in pool]
            mode = "This text has no note markers. The book's reference list for this part:"
        user = (f"Section title: {sec['title']}\n\n{mode}\n" + ("\n".join(lines) or "(none)") +
                f"\n\n--- SECTION TEXT ---\n{chunk}")
        out = cached(run / "cache" / "claims", digest(prompts.CLAIMS_SYSTEM, user),
                     lambda: llm.call_json(prompts.CLAIMS_SYSTEM, user, prompts.CLAIMS_SCHEMA, effort="medium"))
        plain = re.sub(r"\s*\[\[n\d+\]\]\s*", " ", chunk)
        claims = []
        for c in out.get("claims", []):
            c["ref_ids"] = [i for i in dict.fromkeys(c["ref_ids"]) if i in valid_ids]
            if not c["ref_ids"]:
                c["link"] = "none"
            c["section"] = sec["title"]
            c["section_idx"] = sec["idx"]
            c["part"] = part
            c["quote_in_book"] = find_quote(c["quote"], plain)
            claims.append(c)
        return claims

    claims: list[dict] = []
    for out in parallel(jobs, run_job, workers, "claims"):
        for c in out or []:
            c["id"] = f"C{len(claims) + 1:04d}"
            claims.append(c)
    save(run / "claims.json", claims)
    cited = sum(1 for c in claims if c["ref_ids"])
    print(f"claims: {len(claims)} found, {cited} with a citation, {len(claims) - cited} uncited")
    return claims


def _short(r: dict) -> str:
    bits = [r.get("first_author"), r.get("year"), r.get("title") or r.get("raw", "")[:160], r.get("journal")]
    return " | ".join(b for b in bits if b)


def _hint_matches(hint: str, title: str) -> bool:
    if not hint:
        return False
    a, b = norm(hint), norm(title)
    if a and b and (a in b or b in a):
        return True
    na, nb = re.search(r"chapter\s*(\d+)", hint, re.I), re.search(r"chapter\s*(\d+)", title, re.I)
    return bool(na and nb and na.group(1) == nb.group(1))


# --- Stage 6: grading --------------------------------------------------------

def grade_claims(run: Path, workers: int, limit: int | None, full_text_only: bool = False) -> list[dict]:
    claims = [c for c in load(run / "claims.json", []) if c["ref_ids"]]
    refs = {r["id"]: r for r in load(run / "refs.json", [])}
    papers = load(run / "papers.json", {})
    if full_text_only:
        # Grade only claims with at least one cited paper held in full; an
        # abstract is too thin to judge whether a claim follows from a study.
        def has_full(i: str) -> bool:
            p = papers.get(refs.get(i, {}).get("paper_key") or "", {})
            return p.get("text_source") not in (None, "abstract", "none")
        claims = [c for c in claims if any(has_full(i) for i in c["ref_ids"])]
    if limit:
        claims = claims[:limit]
    print(f"grading: {len(claims)} cited claims")

    def source_block(ref_id: str) -> tuple[str, str, bool]:
        """Returns (prompt block, the text quotes are checked against, was it cut)."""
        r = refs[ref_id]
        p = papers.get(r.get("paper_key") or "", {})
        head = f"=== SOURCE {ref_id} ===\nCitation as printed in the book: {r['raw']}\n"
        if p.get("status") != "found":
            why = {"not_checked": "not a journal article, so it was not retrieved",
                   "not_found": "no matching paper was found in Europe PMC or Crossref"}.get(
                       p.get("status", ""), "not retrieved")
            return head + f"Text available: NO TEXT ({why})\n", "", False
        head += f"Matched record: {p.get('title', '')} ({p.get('journal', '')}, {p.get('year', '')})\n"
        text_file = run / "papers" / f"{r['paper_key']}.txt"
        if p.get("text_source") not in (None, "abstract", "none") and text_file.exists():
            text = text_file.read_text(encoding="utf-8")
            cut = len(text) > MAX_PAPER_CHARS
            if cut:
                text = text[:MAX_PAPER_CHARS]
            note = " (cut at 400,000 characters; the end of the paper is missing)" if cut else ""
            return head + f"Text available: FULL TEXT{note}\n\n{text}\n", text, cut
        if p.get("abstract"):
            return head + f"Text available: ABSTRACT ONLY\n\n{p['abstract']}\n", p["abstract"], False
        return head + "Text available: NO TEXT (record found, but no abstract or full text)\n", "", False

    def run_job(c: dict) -> dict:
        blocks = [source_block(i) for i in c["ref_ids"]]
        if not any(b[1] for b in blocks):
            # Nothing to read, so there is nothing for the model to judge.
            return {**c, "grade": {
                "sources": [{"ref_id": i, "study_type": "unknown", "population": "", "sample_size": "not stated",
                             "intervention": "", "outcome": "", "finding": "", "support": "cannot_tell",
                             "quotes": [], "quote_checks": [], "limitations": "", "text_basis": "none"}
                            for i in c["ref_ids"]],
                "verdict": "cannot_assess", "gaps": ["source_not_retrieved"], "confidence": "high",
                "rationale": "None of the sources cited for this claim could be retrieved, so it was not "
                             "graded. See each source below for whether the paper was not found at all "
                             "(worth checking that it exists) or is a book or web page.",
                "needs_review": True, "truncated_sources": []}}
        user = (f"CLAIM FROM THE BOOK\nSection: {c['section']}\nQuote: \"{c['quote']}\"\n"
                f"Restated: {c['statement']}\nSpecifics given: {c['specifics'] or '(none)'}\n"
                f"How certain the book sounds: {c['certainty']}\n"
                f"How the citation was linked to the claim: {c['link']}\n\n"
                f"SOURCES CITED FOR IT ({len(blocks)})\n\n" + "\n".join(b[0] for b in blocks))
        out = cached(run / "cache" / "grades", digest(prompts.GRADE_SYSTEM, user),
                     lambda: llm.call_json(prompts.GRADE_SYSTEM, user, prompts.GRADE_SCHEMA, effort="high"))
        texts = {i: b[1] for i, b in zip(c["ref_ids"], blocks)}
        any_real_quote = False
        for s in out["sources"]:
            src_text = texts.get(s["ref_id"], "")
            s["quote_checks"] = [find_quote(q, src_text) for q in s["quotes"]]
            any_real_quote |= any(q != "missing" for q in s["quote_checks"])
            r = refs.get(s["ref_id"], {})
            p = papers.get(r.get("paper_key") or "", {})
            s["text_basis"] = ("full_text" if p.get("text_source") not in (None, "abstract", "none")
                               else "abstract" if p.get("abstract") else "none")
        # A favourable verdict that rests on no checkable passage is the case
        # most likely to be the model being agreeable, so it goes to a human.
        out["needs_review"] = (out["verdict"] in ("supported", "partially_supported") and not any_real_quote) \
            or any("missing" in s["quote_checks"] for s in out["sources"])
        out["truncated_sources"] = [i for i, b in zip(c["ref_ids"], blocks) if b[2]]
        return {**c, "grade": out}

    graded = [g for g in parallel(claims, run_job, workers, "grade") if g]
    save(run / "graded.json", graded)
    return graded
