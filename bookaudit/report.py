"""Stage 7: write report.html (filterable, self-contained) and report.csv."""
from __future__ import annotations

import csv
import html
from collections import Counter
from pathlib import Path

from .store import load

VERDICTS = [
    ("contradicted", "Contradicted"),
    ("unsupported", "Unsupported"),
    ("overreach", "Overreach"),
    ("partially_supported", "Partly supported"),
    ("supported", "Supported"),
    ("cannot_assess", "Cannot assess"),
]
LABEL = dict(VERDICTS)


def e(text) -> str:
    return html.escape(str(text if text is not None else ""))


def build(run: Path) -> Path:
    book = load(run / "book.json", {})
    refs = {r["id"]: r for r in load(run / "refs.json", [])}
    papers = load(run / "papers.json", {})
    claims = load(run / "claims.json", [])
    graded = load(run / "graded.json", [])

    used = {i for g in graded for i in g["ref_ids"]}
    used_papers = {refs[i].get("paper_key") for i in used if i in refs}
    status = Counter(papers.get(k, {}).get("status", "unresolved") for k in used_papers)
    basis = Counter()
    for k in used_papers:
        p = papers.get(k, {})
        if p.get("status") == "found":
            basis["full text" if p.get("text_source") not in (None, "abstract", "none")
                  else "abstract only" if p.get("abstract") else "no text"] += 1
    verdicts = Counter(g["grade"]["verdict"] for g in graded)
    uncited = [c for c in claims if not c["ref_ids"]]
    review = sum(1 for g in graded if g["grade"].get("needs_review"))

    _write_csv(run / "report.csv", graded, refs, papers)

    cards = "\n".join(_card(g, refs, papers) for g in sorted(
        graded, key=lambda g: ([v for v, _ in VERDICTS].index(g["grade"]["verdict"]), g["id"])))
    chips = "".join(
        f'<button class="chip v-{v}" data-v="{v}">{e(label)} <b>{verdicts.get(v, 0)}</b></button>'
        for v, label in VERDICTS)
    missing = _missing_table(used, refs, papers)
    uncited_html = "".join(
        f"<li><span class='sec'>{e(c['section'])}</span> {e(c['statement'])}</li>" for c in uncited)

    page = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Reference audit: {e(book.get('source', ''))}</title>
<style>{CSS}</style></head><body>
<header>
  <h1>Reference audit</h1>
  <p class="sub">{e(book.get('source', ''))}</p>
  <div class="stats">
    <div><b>{len(claims)}</b><span>claims found</span></div>
    <div><b>{len(graded)}</b><span>graded against sources</span></div>
    <div><b>{len(uncited)}</b><span>claims with no citation</span></div>
    <div><b>{status.get('found', 0)}</b><span>cited papers found</span></div>
    <div><b>{status.get('not_found', 0)}</b><span>papers not found</span></div>
    <div><b>{basis.get('full text', 0)}</b><span>read in full</span></div>
    <div><b>{basis.get('abstract only', 0)}</b><span>abstract only</span></div>
    <div><b>{review}</b><span>flagged for a human look</span></div>
  </div>
  <p class="note">Verdicts are a model's reading of each cited source. Passages quoted from a source are
  checked by string match; a tick means the passage is in the source text, a cross means it was not
  found. Anything flagged, and any verdict that matters to you, deserves a look at the paper itself.</p>
</header>
<nav><button class="chip on" data-v="all">All <b>{len(graded)}</b></button>{chips}
  <label><input type="checkbox" id="rev"> flagged only</label></nav>
<main>{cards or '<p>No graded claims yet.</p>'}</main>
<section><h2>Sources that could not be read in full</h2>
<p class="note">To include one, save its PDF or text as <code>manual/&lt;key&gt;.pdf</code> in the run
folder and run the fetch, grade and report stages again.</p>{missing}</section>
<section><h2>Claims with no citation ({len(uncited)})</h2><ul class="uncited">{uncited_html}</ul></section>
<script>{JS}</script></body></html>"""
    out = run / "report.html"
    out.write_text(page, encoding="utf-8")
    return out


def _card(g: dict, refs: dict, papers: dict) -> str:
    gr = g["grade"]
    rows = []
    for s in gr["sources"]:
        r = refs.get(s["ref_id"], {})
        p = papers.get(r.get("paper_key") or "", {})
        link = (f'<a href="https://doi.org/{e(p["doi"])}">doi</a>' if p.get("doi")
                else f'<a href="https://pubmed.ncbi.nlm.nih.gov/{e(p["pmid"])}/">pubmed</a>' if p.get("pmid") else "")
        quotes = "".join(
            f"<li class='q-{c}'>{'✓' if c != 'missing' else '✗'} “{e(q)}”"
            f"{' <i>(close match)</i>' if c == 'near' else ' <i>(not found in source text)</i>' if c == 'missing' else ''}</li>"
            for q, c in zip(s["quotes"], s.get("quote_checks", [])))
        found = {"found": "", "not_found": " · <b class='warn'>paper not found</b>",
                 "not_checked": " · not a journal article"}.get(p.get("status", ""), " · unresolved")
        rows.append(f"""<div class="src">
  <div class="cite">{e(s['ref_id'])} · {e(r.get('raw', ''))} {link}{found}</div>
  <div class="tags"><span>{e(s['study_type'].replace('_', ' '))}</span><span>n: {e(s['sample_size'])}</span>
    <span>support: {e(s['support'].replace('_', ' '))}</span><span>read: {e(s.get('text_basis', '').replace('_', ' '))}</span></div>
  <dl><dt>Population</dt><dd>{e(s['population'])}</dd><dt>What was done</dt><dd>{e(s['intervention'])}</dd>
  <dt>Measured</dt><dd>{e(s['outcome'])}</dd><dt>Found</dt><dd>{e(s['finding'])}</dd>
  <dt>Limits</dt><dd>{e(s['limitations'])}</dd></dl>
  <ul class="quotes">{quotes}</ul></div>""")
    gaps = "".join(f"<span>{e(x.replace('_', ' '))}</span>" for x in gr["gaps"])
    flag = '<span class="flag">check by hand</span>' if gr.get("needs_review") else ""
    book_q = "" if g.get("quote_in_book") != "missing" else " <i>(wording not matched in book text)</i>"
    return f"""<article class="card" data-v="{e(gr['verdict'])}" data-rev="{int(bool(gr.get('needs_review')))}">
<div class="top"><span class="badge v-{e(gr['verdict'])}">{e(LABEL.get(gr['verdict'], gr['verdict']))}</span>
  <span class="meta">{e(g['id'])} · {e(g['section'])} · {e(g['kind'])} · book sounds {e(g['certainty'])} ·
  citation {e(g['link'])} · confidence {e(gr['confidence'])}</span>{flag}</div>
<h3>{e(g['statement'])}</h3>
<blockquote>“{e(g['quote'])}”{book_q}</blockquote>
<p class="why">{e(gr['rationale'])}</p>
<div class="gaps">{gaps}</div>
<details><summary>{len(gr['sources'])} source{'s' if len(gr['sources']) != 1 else ''}</summary>{''.join(rows)}</details>
</article>"""


def _missing_table(used: set, refs: dict, papers: dict) -> str:
    rows, seen = [], set()
    for i in sorted(used):
        r = refs.get(i, {})
        key = r.get("paper_key") or ""
        p = papers.get(key, {})
        if key in seen or (p.get("status") == "found" and p.get("text_source") not in (None, "abstract", "none")):
            continue
        seen.add(key)
        state = {"not_found": "not found", "not_checked": "not looked up"}.get(
            p.get("status", ""), "abstract only" if p.get("abstract") else "no text")
        link = f'<a href="https://doi.org/{e(p["doi"])}">{e(p["doi"])}</a>' if p.get("doi") else ""
        rows.append(f"<tr><td><code>{e(key)}</code></td><td>{e(state)}</td><td>{e(r.get('raw', ''))} {link}</td></tr>")
    if not rows:
        return "<p>Every cited source was read in full.</p>"
    return "<div class='scroll'><table><tr><th>Key</th><th>State</th><th>Citation</th></tr>" + "".join(rows) + "</table></div>"


def _write_csv(path: Path, graded: list, refs: dict, papers: dict) -> None:
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["claim_id", "section", "kind", "statement", "book_quote", "book_certainty", "verdict",
                    "confidence", "needs_review", "gaps", "rationale", "ref_id", "citation", "doi",
                    "paper_status", "text_basis", "study_type", "sample_size", "support", "finding"])
        for g in graded:
            gr = g["grade"]
            for s in gr["sources"]:
                r = refs.get(s["ref_id"], {})
                p = papers.get(r.get("paper_key") or "", {})
                w.writerow([g["id"], g["section"], g["kind"], g["statement"], g["quote"], g["certainty"],
                            gr["verdict"], gr["confidence"], gr.get("needs_review"), "; ".join(gr["gaps"]),
                            gr["rationale"], s["ref_id"], r.get("raw", ""), p.get("doi", ""),
                            p.get("status", ""), s.get("text_basis", ""), s["study_type"], s["sample_size"],
                            s["support"], s["finding"]])


CSS = """
:root{--bg:#f7f6f3;--card:#fff;--ink:#1d1d1b;--mute:#6b6a66;--line:#e2e0da;--accent:#2f5d8a;
--bad:#b3261e;--warn:#b26a00;--ok:#2e7d4f;--grey:#6b6a66}
@media (prefers-color-scheme:dark){:root{--bg:#161615;--card:#1f1f1e;--ink:#ecebe7;--mute:#a09f9a;
--line:#34332f;--accent:#8ab4e0;--bad:#f2867f;--warn:#e6b25a;--ok:#7ccf9c;--grey:#a09f9a}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);
font:15px/1.55 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
header,nav,main,section{max-width:920px;margin:0 auto;padding:0 16px}
header{padding-top:32px}h1{margin:0;font-size:26px}.sub{color:var(--mute);margin:4px 0 20px}
.stats{display:grid;grid-template-columns:repeat(auto-fill,minmax(130px,1fr));gap:10px}
.stats div{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:10px 12px}
.stats b{display:block;font-size:22px}.stats span{color:var(--mute);font-size:12.5px}
.note{color:var(--mute);font-size:13.5px}
nav{position:sticky;top:0;background:var(--bg);padding-top:10px;padding-bottom:10px;display:flex;
flex-wrap:wrap;gap:6px;align-items:center;border-bottom:1px solid var(--line);z-index:2}
.chip{border:1px solid var(--line);background:var(--card);color:var(--ink);border-radius:999px;
padding:5px 11px;font:inherit;font-size:13px;cursor:pointer}.chip.on{border-color:var(--accent);
box-shadow:inset 0 0 0 1px var(--accent)}nav label{font-size:13px;color:var(--mute);margin-left:6px}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;padding:16px;margin:14px 0}
.top{display:flex;flex-wrap:wrap;gap:8px;align-items:center}.meta{color:var(--mute);font-size:12.5px}
.badge{font-size:12px;font-weight:600;padding:2px 9px;border-radius:999px;border:1px solid currentColor}
.v-contradicted,.v-unsupported{color:var(--bad)}.v-overreach,.v-partially_supported{color:var(--warn)}
.v-supported{color:var(--ok)}.v-cannot_assess{color:var(--grey)}
button.chip[class*=v-]{color:var(--ink)}button.chip[class*=v-] b{margin-left:2px}
.flag{font-size:12px;color:var(--bad);border:1px dashed var(--bad);border-radius:4px;padding:1px 6px}
h3{margin:10px 0 6px;font-size:16.5px}h2{font-size:18px;margin-top:36px}
blockquote{margin:6px 0;padding:2px 12px;border-left:3px solid var(--line);color:var(--mute)}
.why{margin:10px 0}.gaps span,.tags span{display:inline-block;font-size:12px;border:1px solid var(--line);
border-radius:4px;padding:1px 6px;margin:0 4px 4px 0;color:var(--mute)}
details{margin-top:8px}summary{cursor:pointer;color:var(--accent);font-size:13.5px}
.src{border-top:1px solid var(--line);margin-top:10px;padding-top:10px}.cite{font-size:13.5px}
dl{display:grid;grid-template-columns:110px 1fr;gap:2px 10px;margin:8px 0;font-size:13.5px}
dt{color:var(--mute)}dd{margin:0}.quotes{padding-left:0;list-style:none;font-size:13.5px}
.quotes li{margin:4px 0}.q-exact,.q-near{color:var(--ok)}.q-missing{color:var(--bad)}
.quotes li{color:var(--ink)}.quotes li::first-letter{font-weight:700}
.warn{color:var(--bad)}a{color:var(--accent)}.scroll{overflow-x:auto}
table{border-collapse:collapse;width:100%;font-size:13px}td,th{border-bottom:1px solid var(--line);
padding:6px 8px;text-align:left;vertical-align:top}.uncited{font-size:14px}.sec{color:var(--mute);font-size:12px;
margin-right:6px}section{padding-bottom:20px}code{font-size:12px}
"""

JS = """
const chips=[...document.querySelectorAll('nav .chip')],rev=document.getElementById('rev');
let cur='all';
function apply(){document.querySelectorAll('.card').forEach(c=>{
  const ok=(cur==='all'||c.dataset.v===cur)&&(!rev.checked||c.dataset.rev==='1');
  c.style.display=ok?'':'none'})}
chips.forEach(b=>b.onclick=()=>{cur=b.dataset.v;chips.forEach(x=>x.classList.toggle('on',x===b));apply()});
rev.onchange=apply;
"""
