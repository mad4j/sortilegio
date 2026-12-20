"""Riconoscimento delle didascalie OCR e link ai paragrafi dell'avventura."""

import re


OCR_CAPTION = re.compile(
    r"(?P<number>[0-9]{1,3})(?:[ \t]*\.[ \t]*|[ \t]+)"
    r"(?:(?:\(?fig\.?|a|ga|g\.|zz|—)[ \t]*)?(?P<figure>[0-9]{1,3})\)",
    re.IGNORECASE,
)
LINK_RE = re.compile(
    r"(?P<pre>\b(?:vai|va[:;]?|andando|andare|torna|torni|tornare|ritorna|ritorni|ritornare|riprendi|continua|prosegui|procedi|passa|ripartendo)"
    r"\s+(?:al|all['’]|alla)\s*)(?P<n>\d{1,3})\b"
    r"(?!\s*(?:del (?:primo|secondo|terzo|quarto) volume|punti|punto|pezzi))", re.I)
ITEM_RE = re.compile(r"(?P<pre>\b(?:la pozione|lo spadone|il flauto|l[’']ascia|la borsa di denti|il gioiello)\s+)(?P<n>\d{1,3})\b", re.I)
LOOSE_RE = re.compile(r"\b(?:al|all['’])\s*(\d{1,3})\b")
ALT_RE = re.compile(r"(?P<pre>\]\(#\d+\)\s+(?:o|oppure)\s+(?:al|all['’])\s*)(?P<n>\d{1,3})\b")


class Report:
    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.links: list[tuple[int, int]] = []
        self.loose: list[str] = []
        self.missing_links: set[tuple[int, int]] = set()

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)


def link_number(number: str, src: int, targets: set[int], report: Report) -> str:
    n = int(number)
    if n not in targets:
        report.missing_links.add((src, n))
        return number
    report.links.append((src, n))
    return f"[{n}](#{n})"


def linkify(text: str, src: int, targets: set[int], report: Report) -> str:
    def repl(match: re.Match[str]) -> str:
        return match["pre"] + link_number(match["n"], src, targets, report)

    linked = {m.start("n") for m in LINK_RE.finditer(text)}
    for m in LOOSE_RE.finditer(text):
        if m.start(1) not in linked and not re.search(r"(?:\bo|\boppure)\s+(?:al|all['’])\s*$", text[:m.start(1)]):
            report.loose.append(f"paragrafo {src}: «…{text[max(0, m.start() - 25):m.end() + 25]}…»")
    out = ITEM_RE.sub(repl, LINK_RE.sub(repl, text))
    # La seconda alternativa può non ripetere il verbo.
    return ALT_RE.sub(repl, out)
