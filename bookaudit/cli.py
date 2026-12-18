"""Command line entry point.

    python -m bookaudit run BOOK.epub --out runs/mybook

Stages run in order and each saves its output in the run folder, so a run can
be stopped and resumed, and any stage can be re-run on its own with --only.
"""
from __future__ import annotations

import argparse
from collections import Counter
from pathlib import Path

from . import extract as extract_mod
from . import llm, papers, report, stages
from .store import load, save

STAGES = ["extract", "refs", "claims", "resolve", "fetch", "grade", "report"]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="bookaudit", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    run = sub.add_parser("run", help="run the pipeline (or part of it)")
    run.add_argument("book", type=Path, nargs="?", help="book file (.epub, .pdf, .txt); needed for the extract stage")
    run.add_argument("--out", type=Path, required=True, help="run folder for all outputs")
    run.add_argument("--refs", type=Path, help="separate references file, if the book's citations live elsewhere")
    run.add_argument("--only", help="comma-separated stages to run: " + ",".join(STAGES))
    run.add_argument("--sections", help="regex; only read body sections whose title matches")
    run.add_argument("--limit", type=int, help="grade only the first N cited claims (a cheap trial run)")
    run.add_argument("--full-text-only", action="store_true",
                     help="grade only claims with at least one cited paper held in full text")
    run.add_argument("--workers", type=int, default=4, help="parallel model calls (default 4)")
    run.add_argument("--notes-start-page", type=int, help="PDF only: page where the notes begin")
    args = ap.parse_args(argv)

    todo = args.only.split(",") if args.only else STAGES
    unknown = [s for s in todo if s not in STAGES]
    if unknown:
        ap.error(f"unknown stage(s): {', '.join(unknown)}")
    out: Path = args.out
    out.mkdir(parents=True, exist_ok=True)

    if "extract" in todo:
        if not args.book:
            ap.error("the extract stage needs a book file")
        book = extract_mod.extract(args.book, args.refs, args.notes_start_page)
        save(out / "book.json", book)
        _describe(book)
    elif not (out / "book.json").exists():
        ap.error(f"{out}/book.json not found; run the extract stage first")

    if any(s in todo for s in ("refs", "claims", "grade")):
        print(f"model backend: {llm.backend()} ({llm.model_name()})")
    if "refs" in todo:
        stages.parse_references(out, args.workers)
    if "claims" in todo:
        stages.extract_claims(out, args.workers, args.sections)

    # Only look up and download the papers behind the claims about to be graded.
    cited = [c for c in load(out / "claims.json", []) if c["ref_ids"]]
    if args.limit:
        cited = cited[: args.limit]
    wanted_refs = {i for c in cited for i in c["ref_ids"]}
    if "resolve" in todo:
        papers.resolve(out, wanted_refs)
    if "fetch" in todo:
        keys = {r.get("paper_key") for r in load(out / "refs.json", []) if r["id"] in wanted_refs}
        papers.fetch(out, keys)
    if "grade" in todo:
        graded = stages.grade_claims(out, args.workers, args.limit, args.full_text_only)
        tally = Counter(g["grade"]["verdict"] for g in graded)
        print("verdicts: " + ", ".join(f"{k} {v}" for k, v in tally.most_common()))
    if "report" in todo:
        print(f"report: {report.build(out)}")


def _describe(book: dict) -> None:
    kinds = Counter(s["kind"] for s in book["sections"])
    print(f"extract: {len(book['sections'])} sections ({dict(kinds)}), {len(book['notes'])} linked notes")
    for s in book["sections"]:
        markers = s["text"].count("[[n")
        print(f"  {s['idx']:>3} {s['kind']:<12} {len(s['text']):>7} chars {markers:>4} markers  {s['title'][:70]}")
    raw_notes = [s for s in book["sections"] if s["kind"] == "notes"]
    if not book["notes"] and not raw_notes:
        print("  WARNING: no notes or references were found in this file. If the book's citations are\n"
              "  published separately (a website or PDF), save them and pass --refs FILE.")


if __name__ == "__main__":
    main()
