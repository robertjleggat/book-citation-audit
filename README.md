# book-audit

Checks whether the research a book cites supports what the book says.

For each claim in the book it finds the cited paper, reads as much of it as is openly
available, and reports the study type, sample, what was actually done, and whether the
claim goes beyond it. Output is a filterable `report.html` and a `report.csv`.

## Setup

Developed on Python 3.12.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

## Run it

```bash
.venv/bin/python -m bookaudit run path/to/book.epub --out runs/mybook
```

A cheap trial first (one chapter, ten claims) is worth doing on a real book:

```bash
.venv/bin/python -m bookaudit run path/to/book.epub --out runs/mybook --sections "sleep" --limit 10
```

EPUB is the best input because endnote markers are links, so each claim is tied to its exact
citation. PDF and plain text work, with claims matched to references by content instead.
DRM-protected files (Kindle, Apple Books) cannot be read.

If the book's citations are published separately (a website or a PDF), save them and add
`--refs references.pdf`.

## Stages

Each stage saves its output in the run folder, so a run can be stopped and resumed, and
`--only stage1,stage2` re-runs part of it.

| Stage | Output | What it does |
|---|---|---|
| extract | `book.json` | Splits the book into sections; links note markers to notes. No model calls, so check its printed summary before going further. |
| refs | `refs.json` | Model parses the notes into individual references. |
| claims | `claims.json` | Model lists checkable claims per section and the references behind each. |
| resolve | `papers.json` | Looks up each cited paper in Europe PMC, then Crossref. A paper found in neither is flagged. |
| fetch | `papers/*.txt` | Gets open full text (Europe PMC, PMC, open-access PDFs); falls back to the abstract. |
| grade | `graded.json` | Model grades each claim against its sources and quotes the passages it relied on. |
| report | `report.html`, `report.csv` | |

## Paywalled papers

The report lists every source that was read as an abstract only, with a key. Save the PDF as
`runs/mybook/manual/<key>.pdf` and run:

```bash
.venv/bin/python -m bookaudit run --out runs/mybook --only fetch,grade,report
```

Setting `UNPAYWALL_EMAIL=you@example.com` adds Unpaywall as a source of open-access PDFs
(their API requires an email, so it is off unless you set it).

## Model backend

With no API key set, model calls go through the `claude` command on your Claude Code login,
with tools switched off. This is slow (roughly a minute per call) and counts against your
plan's usage. With `ANTHROPIC_API_KEY` set, calls go through the Anthropic API instead
(`claude-opus-5-5`), billed per token. `BOOKAUDIT_MODEL` overrides the model, for example
`BOOKAUDIT_MODEL=sonnet` for a cheaper pass.

## How far to trust it

- Every passage the model quotes from a paper is checked by string match against the paper's
  text. A quote that is not found, or a favourable verdict with no verified quote, is flagged
  "check by hand".
- A verdict based on an abstract is weaker than one based on full text; the report says which.
- "Paper not found" means no match in Europe PMC or Crossref. It usually means a book, an
  obscure journal or a garbled citation, and occasionally a paper that does not exist.
- The model only judges the claim against the sources the book cites. It does not say whether
  the claim is true.

## Tests

```bash
.venv/bin/python tests/test_offline.py
```

`tests/make_fixture.py` builds a small invented book citing real papers with known answers,
for an end-to-end run.

## Licence

MIT. See [LICENSE](LICENSE).
