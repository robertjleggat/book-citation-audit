"""Small JSON helpers. Every stage writes its output into the run directory so a
run can be stopped and resumed, and so each stage's output can be inspected."""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Iterable


def load(path: Path, default: Any = None) -> Any:
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def save(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def digest(*parts: str) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8"))
        h.update(b"\x00")
    return h.hexdigest()[:16]


def norm(text: str) -> str:
    """Lowercase, strip everything but letters and digits. Used for fuzzy
    title matching and for checking that a quote really appears in a source."""
    text = unicodedata.normalize("NFKC", text)  # folds ligatures such as "ﬁ" to "fi"
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def find_quote(quote: str, source: str) -> str:
    """Is this quote really in the source? Returns exact, near or missing.
    Comparison ignores case, spacing and punctuation, so PDF line breaks and
    hyphenation do not cause false alarms. "near" means at least 90% of the
    quote's characters line up with one stretch of the source (small OCR or
    transcription slips)."""
    src = norm(source)
    parts = [norm(p) for p in re.split(r"\.{3,}|…|\[\.\.\.\]", quote)]
    parts = [p for p in parts if len(p) >= 12]
    if not parts or not src:
        return "missing"
    if all(p in src for p in parts):
        return "exact"
    q = "".join(parts)
    if len(q) > 600:
        return "missing"
    # Anchor on the longest shared run, then compare the quote with the stretch
    # of source around it.
    m = difflib.SequenceMatcher(None, src, q, autojunk=False).find_longest_match(0, len(src), 0, len(q))
    if m.size < min(20, len(q)):
        return "missing"
    start = max(0, m.a - m.b - 10)
    window = src[start:start + len(q) + 20]
    shared = sum(b.size for b in difflib.SequenceMatcher(None, window, q, autojunk=False).get_matching_blocks())
    return "near" if shared >= 0.9 * len(q) else "missing"


def cached(cache_dir: Path, key: str, fn: Callable[[], Any]) -> Any:
    """Run fn once per key; later calls read the saved result."""
    path = cache_dir / f"{key}.json"
    hit = load(path)
    if hit is not None:
        return hit
    result = fn()
    save(path, result)
    return result


def parallel(items: Iterable[Any], fn: Callable[[Any], Any], workers: int, label: str) -> list[Any]:
    """Map fn over items with a thread pool, keeping input order. A failure on
    one item is reported and returned as None so the rest of the run survives."""
    items = list(items)
    results: list[Any] = [None] * len(items)
    if not items:
        return results
    done = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = {pool.submit(fn, item): i for i, item in enumerate(items)}
        for fut in as_completed(futures):
            i = futures[fut]
            done += 1
            try:
                results[i] = fut.result()
            except Exception as exc:  # noqa: BLE001 - keep the batch alive
                print(f"  [{label}] item {i} failed: {exc}")
            if done % 5 == 0 or done == len(items):
                print(f"  [{label}] {done}/{len(items)}")
    return results
