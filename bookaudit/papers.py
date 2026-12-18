"""Stages 4 and 5: find each cited paper, then get as much of its text as is
legally open.

Lookup uses Europe PMC first (it returns abstracts and open-access status in one
call) and Crossref second (wider coverage of non-biomedical journals). Neither
needs an API key or an email address.

Full text is tried in this order:
  1. a file you put in <run>/manual/<paper_key>.pdf or .txt (for paywalled papers)
  2. Europe PMC open-access XML
  3. NCBI PMC XML (covers author manuscripts that Europe PMC does not serve)
  4. an open-access PDF link listed by Europe PMC
  5. Unpaywall, only if UNPAYWALL_EMAIL is set (their API requires an email)
If all fail, the abstract is used and the report says so.
"""
from __future__ import annotations

import difflib
import io
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import warnings

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

from .store import load, norm, save

EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest"
# JATS XML is read with the HTML parser on purpose: it is lenient with the
# malformed files some publishers produce, and needs no extra dependency.
warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
UA = {"User-Agent": "bookaudit/0.1 (citation checker)"}


def _get(url: str, timeout: int = 40) -> tuple[bytes, str]:
    last: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read(), resp.headers.get("Content-Type", "")
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504):
                last = exc
                time.sleep(2 * (attempt + 1))
                continue
            raise
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last = exc
            time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"request failed: {url} ({last})")


def _get_json(url: str) -> dict:
    body, _ = _get(url)
    return json.loads(body)


# --- Stage 4: resolve --------------------------------------------------------

def resolve(run: Path, only_ids: set[str] | None = None) -> dict:
    refs = load(run / "refs.json", [])
    papers: dict = load(run / "papers.json", {})
    todo = [r for r in refs if (only_ids is None or r["id"] in only_ids) and not r.get("paper_key")]
    print(f"resolve: {len(todo)} references to look up")
    seen: dict[str, str] = {}  # citation fingerprint -> paper_key, so repeats are looked up once
    for r in refs:
        if r.get("paper_key"):
            seen[_fingerprint(r)] = r["paper_key"]

    for n, r in enumerate(todo, 1):
        fp = _fingerprint(r)
        if fp in seen:
            r["paper_key"] = seen[fp]
            continue
        if r["kind"] in ("book", "website", "other") and not r.get("doi") and not r.get("pmid"):
            key = f"unchecked_{r['id']}"
            papers[key] = {"status": "not_checked", "reason": f"{r['kind']}, not a journal article"}
        else:
            try:
                rec = _lookup(r)
            except Exception as exc:  # noqa: BLE001 - a network failure is not "paper does not exist"
                print(f"  lookup error for {r['id']}: {exc}")
                continue  # left unresolved so a re-run retries it
            if rec:
                key = _slug(rec.get("doi") or rec.get("pmid") or rec.get("pmcid") or r["id"])
                papers.setdefault(key, {**rec, "status": "found"})
            else:
                key = f"notfound_{r['id']}"
                papers[key] = {"status": "not_found"}
        r["paper_key"] = key
        seen[fp] = key
        if n % 10 == 0 or n == len(todo):
            print(f"  [resolve] {n}/{len(todo)}")
            save(run / "refs.json", refs)
            save(run / "papers.json", papers)
        time.sleep(0.15)
    save(run / "refs.json", refs)
    save(run / "papers.json", papers)
    return papers


def _fingerprint(r: dict) -> str:
    return r.get("doi") or r.get("pmid") or norm(r.get("title") or r["raw"])[:120]


def _slug(ident: str) -> str:
    return re.sub(r"[^a-zA-Z0-9]+", "_", ident).strip("_")[:120]


def _lookup(r: dict) -> dict | None:
    if r.get("doi"):
        hit = _epmc_search(f'DOI:"{r["doi"]}"')
        if hit:
            return _epmc_record(hit[0], 1.0)
        cr = _crossref_doi(r["doi"])
        if cr:
            return cr
    if r.get("pmid") and r["pmid"].isdigit():
        hit = _epmc_search(f'EXT_ID:{r["pmid"]} AND SRC:MED')
        if hit:
            return _epmc_record(hit[0], 1.0)
    title = (r.get("title") or "").strip()
    if len(title) >= 12:
        q = re.sub(r'["\\]', " ", title)
        best = _best(_epmc_search(f'TITLE:"{q}"'), r)
        if not best:
            loose = re.sub(r"[^\w\s]", " ", f"{title} {r.get('first_author', '')}")
            best = _best(_epmc_search(loose), r)
        if best:
            return _epmc_record(*best)
    return _crossref_search(r)


def _epmc_search(query: str) -> list[dict]:
    url = f"{EPMC}/search?" + urllib.parse.urlencode(
        {"query": query, "format": "json", "resultType": "core", "pageSize": 5})
    return _get_json(url).get("resultList", {}).get("result", [])


def _title_score(a: str, b: str) -> float:
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if len(a) >= 25 and len(b) >= 25 and (a in b or b in a):
        return 0.95  # same title, with or without a subtitle
    return difflib.SequenceMatcher(None, a, b).ratio()


def _best(results: list[dict], r: dict) -> tuple[dict, float] | None:
    scored = []
    for res in results:
        score = _title_score(r.get("title", ""), res.get("title", ""))
        if r.get("year") and str(res.get("pubYear", "")) == r["year"][:4]:
            score += 0.02  # tie-break toward the cited year
        scored.append((score, res))
    scored.sort(key=lambda x: -x[0])
    if scored and scored[0][0] >= 0.9:
        return scored[0][1], round(min(scored[0][0], 1.0), 3)
    return None


def _epmc_record(res: dict, score: float) -> dict:
    urls = [u for u in res.get("fullTextUrlList", {}).get("fullTextUrl", [])
            if u.get("availability") in ("Open access", "Free")]
    return {
        "match_score": score,
        "title": (res.get("title") or "").rstrip("."),
        "authors": res.get("authorString", ""),
        "year": str(res.get("pubYear", "")),
        "journal": (res.get("journalInfo", {}).get("journal", {}) or {}).get("title", "")
                   or res.get("bookOrReportDetails", {}).get("publisher", ""),
        "doi": (res.get("doi") or "").lower(),
        "pmid": res.get("pmid", ""),
        "pmcid": res.get("pmcid", ""),
        "pub_types": res.get("pubTypeList", {}).get("pubType", []),
        "is_open_access": res.get("isOpenAccess") == "Y",
        "abstract": _strip_tags(res.get("abstractText", "")),
        "oa_urls": [{"url": u["url"], "style": u.get("documentStyle", "")} for u in urls],
    }


def _crossref_doi(doi: str) -> dict | None:
    try:
        msg = _get_json("https://api.crossref.org/works/" + urllib.parse.quote(doi))["message"]
    except urllib.error.HTTPError:
        return None
    return _crossref_record(msg, 1.0)


def _crossref_search(r: dict) -> dict | None:
    url = "https://api.crossref.org/works?" + urllib.parse.urlencode(
        {"query.bibliographic": r["raw"][:400], "rows": 3})
    items = _get_json(url).get("message", {}).get("items", [])
    for item in items:
        title = " ".join(item.get("title") or [])
        surnames = [norm(a.get("family", "")) for a in item.get("author", [])]
        year = str((item.get("issued", {}).get("date-parts") or [[None]])[0][0] or "")
        score = _title_score(r.get("title", ""), title)
        if score >= 0.9:
            return _crossref_record(item, round(score, 3))
        # No usable title in the citation: accept on first author plus year.
        if not r.get("title") and r.get("first_author") and r.get("year") \
                and norm(r["first_author"]) in surnames[:1] and year == r["year"][:4]:
            return _crossref_record(item, 0.8)
    return None


def _crossref_record(item: dict, score: float) -> dict:
    authors = ", ".join(f"{a.get('family', '')} {a.get('given', '')[:1]}".strip()
                        for a in item.get("author", [])[:8])
    return {
        "match_score": score,
        "title": " ".join(item.get("title") or []),
        "authors": authors,
        "year": str((item.get("issued", {}).get("date-parts") or [[None]])[0][0] or ""),
        "journal": " ".join(item.get("container-title") or []),
        "doi": (item.get("DOI") or "").lower(),
        "pmid": "", "pmcid": "",
        "pub_types": [item.get("type", "")],
        "is_open_access": False,
        "abstract": _strip_tags(item.get("abstract", "")),
        "oa_urls": [],
    }


def _strip_tags(text: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text or "")).strip()


# --- Stage 5: fetch full text ------------------------------------------------

def fetch(run: Path, only_keys: set[str] | None = None) -> dict:
    papers: dict = load(run / "papers.json", {})
    out_dir = run / "papers"
    out_dir.mkdir(parents=True, exist_ok=True)
    (run / "manual").mkdir(exist_ok=True)
    todo = [k for k, p in papers.items() if p.get("status") == "found"
            and (only_keys is None or k in only_keys)]
    print(f"fetch: {len(todo)} papers")
    for n, key in enumerate(todo, 1):
        p = papers[key]
        manual = _manual_text(run / "manual", key)
        if manual:
            text, source = manual, "manual"
        elif p.get("text_source") and p["text_source"] not in ("abstract", "none"):
            continue  # already fetched on an earlier run
        else:
            text, source = _fetch_text(p)
        if text and len(text) > 1500:
            (out_dir / f"{key}.txt").write_text(text, encoding="utf-8")
            p["text_source"], p["text_chars"] = source, len(text)
        else:
            p["text_source"] = "abstract" if p.get("abstract") else "none"
        if n % 10 == 0 or n == len(todo):
            print(f"  [fetch] {n}/{len(todo)}")
            save(run / "papers.json", papers)
        time.sleep(0.35)  # NCBI allows three requests a second without a key
    save(run / "papers.json", papers)
    return papers


def _manual_text(folder: Path, key: str) -> str | None:
    txt, pdf = folder / f"{key}.txt", folder / f"{key}.pdf"
    if txt.exists():
        return txt.read_text(encoding="utf-8", errors="replace")
    if pdf.exists():
        return _pdf_text(pdf.read_bytes())
    return None


def _fetch_text(p: dict) -> tuple[str | None, str]:
    pmcid = p.get("pmcid")
    if pmcid:
        for source, url in (
            ("europepmc_xml", f"{EPMC}/{pmcid}/fullTextXML"),
            ("ncbi_pmc_xml", "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id="
                             f"{pmcid.replace('PMC', '')}&rettype=xml"),
        ):
            try:
                body, _ = _get(url)
                text = jats_to_text(body.decode("utf-8", errors="replace"))
                # Some PMC records hold only the abstract; that is not full text.
                if len(text) > len(p.get("abstract") or "") + 3000:
                    return text, source
            except Exception:  # noqa: BLE001 - fall through to the next source
                pass
    pdf_urls = []
    if pmcid:  # author manuscripts often have a PDF in Europe PMC but no XML
        pdf_urls.append(f"https://europepmc.org/articles/{pmcid}?pdf=render")
    pdf_urls += [u["url"] for u in p.get("oa_urls", []) if u.get("style") == "pdf"]
    if p.get("doi"):  # OpenAlex lists legal open copies (publisher or repository)
        try:
            work = _get_json("https://api.openalex.org/works/doi:" + urllib.parse.quote(p["doi"]))
            for loc in work.get("locations") or []:
                if loc.get("is_oa") and loc.get("pdf_url") and loc["pdf_url"] not in pdf_urls:
                    pdf_urls.append(loc["pdf_url"])
        except Exception:  # noqa: BLE001
            pass
    email = os.environ.get("UNPAYWALL_EMAIL")
    if email and p.get("doi"):
        try:
            data = _get_json(f"https://api.unpaywall.org/v2/{urllib.parse.quote(p['doi'])}?"
                             + urllib.parse.urlencode({"email": email}))
            loc = data.get("best_oa_location") or {}
            if loc.get("url_for_pdf"):
                pdf_urls.append(loc["url_for_pdf"])
        except Exception:  # noqa: BLE001
            pass
    for url in pdf_urls[:6]:
        try:
            body, ctype = _get(url, timeout=60)
            if body[:5] == b"%PDF-" or "pdf" in ctype.lower():
                text = _pdf_text(body)
                if text and len(text) > len(p.get("abstract") or "") + 3000:
                    return text, "open_access_pdf"
        except Exception:  # noqa: BLE001
            pass
    return None, "none"


def _pdf_text(data: bytes) -> str | None:
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(data))
        return "\n\n".join((page.extract_text() or "") for page in reader.pages).strip()
    except Exception:  # noqa: BLE001 - a corrupt PDF is treated as no text
        return None


def jats_to_text(xml: str) -> str:
    """Flatten a JATS article to readable text: abstract, body sections, table
    cells and figure captions. Reference lists and in-text citation numbers are
    dropped; the numbers would otherwise break exact-quote checking."""
    soup = BeautifulSoup(xml, "html.parser")
    article = soup.find("article") or soup
    for tag in article.find_all(["ref-list", "back", "object-id", "journal-meta", "contrib-group",
                                 "aff", "author-notes", "permissions", "history", "pub-date"]):
        tag.decompose()
    for x in article.find_all("xref"):
        if x.get("ref-type") == "bibr":
            x.decompose()
    for cell in article.find_all(["td", "th"]):
        cell.append(" | ")
    for el in article.find_all(["title", "article-title"]):
        el.insert(0, "\n\n## ")
    for el in article.find_all(["p", "title", "article-title", "tr", "caption", "label", "abstract", "sec"]):
        el.append("\n\n")
    parts = []
    for name in ("article-title", "abstract", "body"):
        el = article.find(name)
        if el:
            parts.append(el.get_text())
    for el in article.find_all("floats-group"):
        parts.append(el.get_text())
    text = "\n\n".join(parts)
    text = "\n".join(re.sub(r"[ \t ]+", " ", ln).strip() for ln in text.split("\n"))
    text = re.sub(r"\s+([.,;:)])", r"\1", text)  # tidy gaps left by removed citation numbers
    text = re.sub(r"[\[(][\s,;–-]*[\])]", "", text)  # and the empty brackets they leave behind
    return re.sub(r"\n{3,}", "\n\n", text).strip()
