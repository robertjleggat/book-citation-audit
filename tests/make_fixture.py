"""Build a tiny invented self-help book that cites real papers, with known
answers, so the pipeline can be tested end to end.

    python tests/make_fixture.py OUT.epub            linked endnote markers
    python tests/make_fixture.py OUT.epub --plain    no markers, bibliography by chapter

What a correct audit should find:
  1 caffeine      accurate summary of a small human trial        -> supported
  2 sighing       "proven to lower cortisol and cure anxiety"    -> overreach / unsupported
  3 cold shower   2-minute shower vs 1-hour immersion at 14 C     -> dose mismatch (abstract only)
  4 eating window human advice from a mouse study                -> animal to human
  5 morning light everyone vs a single-arm pilot in veterans     -> population mismatch
  6 grounding     the cited paper does not exist                 -> paper not found
  7 a book        cited work is a book                           -> not looked up
  8 water         no citation at all                             -> listed as uncited
"""
import sys
import zipfile

NOTES = [
    "Drake C, Roehrs T, Shambroom J, Roth T. Caffeine effects on sleep taken 0, 3, or 6 hours before going to bed. "
    "Journal of Clinical Sleep Medicine. 2013;9(11):1195-1200.",
    "Balban MY, Neri E, Kogon MM, et al. Brief structured respiration practices enhance mood and reduce "
    "physiological arousal. Cell Reports Medicine. 2023;4(1):100895.",
    "Sramek P, Simeckova M, Jansky L, Savlikova J, Vybiral S. Human physiological responses to immersion into "
    "water of different temperatures. European Journal of Applied Physiology. 2000;81:436-442.",
    "Bushman T, Su H, Chen X. Impact of time-restricted feeding on metabolic health and adipose tissue metabolism "
    "in aged female mice with high-fat diet-induced obesity. The Journal of Physiology. 2026;604:1137-1157.",
    "Elliott JE, McBride AA, Balba NM, et al. Feasibility and preliminary efficacy for morning bright light therapy "
    "to improve sleep and plasma biomarkers in US Veterans with TBI. A prospective, open-label, single-arm trial. "
    "PLoS One. 2022;17(4):e0262955.",
    "Halloran P, Quist D. Ten minutes of barefoot grounding doubles deep sleep in healthy adults: a crossover "
    "trial. Journal of Restorative Physiology. 2019;4(2):11-19.",
    "Walker M. Why We Sleep: Unlocking the Power of Sleep and Dreams. New York: Scribner; 2017.",
]

CH1 = [
    "Chapter 1: Sleep",
    "Most people underestimate how long caffeine lingers. In one laboratory study, 400 mg of caffeine taken "
    "six hours before bedtime still cut total sleep time by more than an hour.{1} So set a caffeine curfew at "
    "least six hours before bed.",
    "Light is the other lever. Getting bright light in the morning improves sleep quality in everyone, and the "
    "effect is now beyond dispute.{5}",
    "Then there is grounding. Ten minutes barefoot on grass each evening has been shown to double the amount of "
    "deep sleep you get.{6} Sleep is, after all, the foundation of health.{7}",
    "Finally, drink 500 ml of water immediately on waking. It rehydrates the brain and sharpens alertness for "
    "the whole morning.",
]
CH2 = [
    "Chapter 2: Stress and Energy",
    "When stress spikes, breathe. Just five minutes of cyclic sighing a day is proven to lower cortisol and "
    "cure anxiety.{2}",
    "Cold is the cheapest stimulant there is. A two-minute cold shower raises dopamine by 250 percent, and the "
    "lift lasts for hours.{3}",
    "Watch the clock when you eat. If you are a woman over sixty, eating all your meals inside an eight-hour "
    "window will improve your metabolic health and shrink fat cells.{4}",
]


def page(title: str, body: str) -> str:
    return (f'<?xml version="1.0" encoding="utf-8"?><html xmlns="http://www.w3.org/1999/xhtml">'
            f"<head><title>{title}</title></head><body>{body}</body></html>")


def chapter(paras: list[str], fname: str, plain: bool) -> str:
    out = [f"<h1>{paras[0]}</h1>"]
    for p in paras[1:]:
        for n in range(1, len(NOTES) + 1):
            mark = "" if plain else f'<a id="r{n}" href="notes.xhtml#fn{n}"><sup>{n}</sup></a>'
            p = p.replace("{%d}" % n, mark)
        out.append(f"<p>{p}</p>")
    return page(paras[0], "".join(out))


def notes(plain: bool) -> str:
    if plain:
        by_ch = {"Chapter 1: Sleep": [1, 5, 6, 7], "Chapter 2: Stress and Energy": [2, 3, 4]}
        body = "<h1>References</h1>"
        for ch, nums in by_ch.items():
            body += f"<h2>{ch}</h2>" + "".join(f"<p>{NOTES[n - 1]}</p>" for n in nums)
        return page("References", body)
    where = {1: "ch1", 5: "ch1", 6: "ch1", 7: "ch1", 2: "ch2", 3: "ch2", 4: "ch2"}
    body = "<h1>Notes</h1>" + "".join(
        f'<p id="fn{n}"><a href="{where[n]}.xhtml#r{n}">{n}.</a> {text}</p>' for n, text in enumerate(NOTES, 1))
    return page("Notes", body)


def build(path: str, plain: bool) -> None:
    files = {"ch1.xhtml": chapter(CH1, "ch1", plain), "ch2.xhtml": chapter(CH2, "ch2", plain),
             "notes.xhtml": notes(plain)}
    manifest = "".join(f'<item id="{n[:-6]}" href="{n}" media-type="application/xhtml+xml"/>' for n in files)
    spine = "".join(f'<itemref idref="{n[:-6]}"/>' for n in files)
    opf = (f'<?xml version="1.0"?><package xmlns="http://www.idpf.org/2007/opf" version="3.0">'
           f"<metadata/><manifest>{manifest}</manifest><spine>{spine}</spine></package>")
    container = ('<?xml version="1.0"?><container version="1.0" '
                 'xmlns="urn:oasis:names:tc:opendocument:xmlns:container"><rootfiles>'
                 '<rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>'
                 "</rootfiles></container>")
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr("META-INF/container.xml", container)
        zf.writestr("OEBPS/content.opf", opf)
        for name, content in files.items():
            zf.writestr(f"OEBPS/{name}", content)


if __name__ == "__main__":
    build(sys.argv[1], "--plain" in sys.argv)
    print("wrote", sys.argv[1])
