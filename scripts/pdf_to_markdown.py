#!/usr/bin/env python3
"""Converte un librogame scansionato (PDF) in un file Markdown.

Il PDF contiene solo immagini: lo script esegue OCR (Tesseract, lingua italiana),
ricostruisce paragrafi, tabelle e riferimenti incrociati («vai al 178» diventa un
link al paragrafo 178), estrae le illustrazioni ritagliandole e raddrizzandole,
ricuce le illustrazioni a doppia pagina (mappa, foglio d'avventura) e conserva i
dadi stampati a pie' di pagina.

Dipendenze: pymupdf, pillow, numpy, scipy (vedi scripts/requirements.txt) e il
programma Tesseract con i dati «ita» (https://github.com/UB-Mannheim/tesseract).

Esempio:
    python scripts/pdf_to_markdown.py "references/[LibroGame] Sortilegio - 01 - Le Colline Infernali.pdf"

Per default il risultato finisce in references/md/<nome-pdf>/ (cartella ignorata
da git, perché testo e illustrazioni sono protetti da copyright):
    <nome>.md                    testo con link e immagini
    images/                      illustrazioni, ornamenti (deduplicati), copertina
    images/_contact_sheet_*.png  anteprime per il controllo visivo di crop/allineamento
    report.md                    verifiche: sequenza dei paragrafi, link sospetti,
                                 operazioni di crop/allineamento di ogni immagine
"""
from __future__ import annotations

import argparse
import concurrent.futures as cf
import difflib
import os
import pickle
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from dataclasses import dataclass, field
from pathlib import Path

import fitz
import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage as ndi

from adventure import OCR_CAPTION, Report, link_number, linkify

REF_WIDTH = 1100  # larghezza (px) a cui sono tarate le soglie; le altre scale in proporzione
SECTION_COUNTS = {1: 456, 2: 511, 3: 498, 4: 799}
BACK_MATTER = ("collane", "libro fantasy", "librofantasy", "rolegame", "catalogo", "stampare", "kata kumbas",
               "giochi di ruolo", "atlantide", "amico lettore", "edizioni e. elle")
EIGHT = np.ones((3, 3), bool)


# ----------------------------------------------------------------------------
# Modelli
# ----------------------------------------------------------------------------
@dataclass
class Word:
    text: str
    x0: int
    y0: int
    x1: int
    y1: int
    conf: float


@dataclass
class Line:
    words: list[Word]
    x0: int = 0
    y0: int = 0
    x1: int = 0
    y1: int = 0
    dens: float = 0.0
    cells: list[list[Word]] = field(default_factory=list)

    @property
    def text(self) -> str:
        return " ".join(w.text for w in self.words)

    @property
    def cy(self) -> float:
        return (self.y0 + self.y1) / 2

    @property
    def conf(self) -> float:
        return sum(w.conf for w in self.words) / max(1, len(self.words))

    def refresh(self) -> None:
        self.words.sort(key=lambda w: w.x0)
        self.x0 = min(w.x0 for w in self.words)
        self.x1 = max(w.x1 for w in self.words)
        self.y0 = min(w.y0 for w in self.words)
        self.y1 = max(w.y1 for w in self.words)


@dataclass
class Figure:
    role: str  # illustration | ornament | spread | table | cover | dice
    page: int  # 1-based
    y: float
    ops: list[str]
    file: str = ""
    width: int = 0
    height: int = 0
    alt: str = ""
    ink: np.ndarray | None = None
    rows: list[list[str]] = field(default_factory=list)
    caption: str = ""


@dataclass
class Block:
    kind: str  # title | h2 | h3 | section | para | quote | list | table | index | image
    text: str = ""
    rows: list = field(default_factory=list)
    page: int = 0
    figure: Figure | None = None
    number: int = 0


@dataclass
class PageResult:
    index: int
    W: int = 0
    H: int = 0
    S: float = 1.0
    lines: list[Line] = field(default_factory=list)
    figures: list[Figure] = field(default_factory=list)
    n_dice: int = 0
    skipped: str = ""

    @property
    def plain_text(self) -> str:
        return " ".join(l.text for l in self.lines)


@dataclass
class Ctx:
    pdf: str
    out: Path
    tess: str
    lang: str
    psm: int
    tmp: Path
    debug: bool
    spread_left: set[int]
    spread_right: set[int]


# ----------------------------------------------------------------------------
# Pagine e immagini
# ----------------------------------------------------------------------------
_tls = threading.local()


def thread_doc(path: str) -> fitz.Document:
    doc = getattr(_tls, "doc", None)
    if doc is None:
        doc = _tls.doc = fitz.open(path)
    return doc


def otsu(gray: np.ndarray) -> int:
    if int(gray.min()) == int(gray.max()):
        return -1  # pagina uniforme: nessun inchiostro
    hist = np.bincount(gray.ravel(), minlength=256).astype(float)
    total = hist.sum()
    levels = np.arange(256)
    sum_all = float(np.dot(levels, hist))
    w0 = np.cumsum(hist)
    s0 = np.cumsum(hist * levels)
    w1 = total - w0
    with np.errstate(divide="ignore", invalid="ignore"):
        var = w0 * w1 * (s0 / w0 - (sum_all - s0) / w1) ** 2
    return int(np.nanargmax(var))


def load_page(doc: fitz.Document, idx: int):
    """Restituisce (gray uint8, rgb PIL o None); rgb solo per le pagine a colori."""
    page = doc[idx]
    imgs = page.get_images(full=True)
    if imgs:
        pm = fitz.Pixmap(doc, max(imgs, key=lambda im: im[2] * im[3])[0])
    else:
        pm = page.get_pixmap(dpi=300, colorspace=fitz.csGRAY)
    if pm.colorspace is not None and pm.colorspace.n not in (1, 3):
        pm = fitz.Pixmap(fitz.csRGB, pm)
    if pm.alpha:
        pm = fitz.Pixmap(pm, 0)
    if pm.n == 1:
        return np.frombuffer(pm.samples, np.uint8).reshape(pm.height, pm.width).copy(), None
    rgb = Image.frombytes("RGB", (pm.width, pm.height), pm.samples)
    return np.asarray(rgb.convert("L")).copy(), rgb


def binarize(gray: np.ndarray) -> np.ndarray:
    return gray <= otsu(gray)


def save_ink(ink: np.ndarray, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(np.where(ink, 0, 255).astype(np.uint8)).convert("1").save(path, optimize=True)


# ----------------------------------------------------------------------------
# Segmentazione: illustrazioni, ornamenti, tabelle a griglia, dadi
# ----------------------------------------------------------------------------
@dataclass
class Region:
    box: tuple[int, int, int, int]  # x0, y0, x1, y1
    role: str  # illustration | ornament | table


def merge_boxes(boxes, margin):
    boxes = [list(b) for b in boxes]
    changed = True
    while changed:
        changed = False
        for i in range(len(boxes)):
            for j in range(i + 1, len(boxes)):
                a, b = boxes[i], boxes[j]
                if a[0] - margin <= b[2] and b[0] - margin <= a[2] and a[1] - margin <= b[3] and b[1] - margin <= a[3]:
                    boxes[i] = [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]
                    del boxes[j]
                    changed = True
                    break
            if changed:
                break
    return [tuple(b) for b in boxes]


def rule_groups(profile: np.ndarray, min_frac: float, max_thick: int) -> list[tuple[int, int]]:
    """Gruppi sottili di righe/colonne quasi interamente inchiostrate (filetti di una tabella)."""
    on = profile >= min_frac
    groups, i = [], 0
    while i < len(on):
        if on[i]:
            j = i
            while j < len(on) and on[j]:
                j += 1
            if j - i <= max_thick:
                groups.append((i, j))
            i = j
        else:
            i += 1
    return groups


def segment(ink: np.ndarray, S: float):
    H, W = ink.shape
    lab, _ = ndi.label(ink, structure=EIGHT)
    big, dice = [], []
    for k, sl in enumerate(ndi.find_objects(lab), 1):
        y0, y1, x0, x1 = sl[0].start, sl[0].stop, sl[1].start, sl[1].stop
        h, w = y1 - y0, x1 - x0
        if h >= 90 * S or w >= 220 * S:
            if (x0 <= 3 or y0 <= 3 or x1 >= W - 3 or y1 >= H - 3) and min(h, w) < 15 * S:
                continue  # bordi o righe di scansione
            big.append((x0, y0, x1, y1))
        elif 36 * S <= h <= 80 * S and 36 * S <= w <= 80 * S and 0.8 <= w / h <= 1.25 and y0 > 0.78 * H:
            if len(np.unique(lab[sl])) > 2:  # sfondo + cornice + almeno un puntino
                dice.append((x0, y0, x1, y1))
    regions = []
    for box in merge_boxes(big, 30 * S):
        x0, y0, x1, y1 = box
        role = "illustration" if (y1 - y0) >= 0.6 * H and (x1 - x0) >= 0.6 * W else "ornament"
        if (y1 - y0) > 250 * S and (x1 - x0) > 250 * S:
            crop = ink[y0:y1, x0:x1]
            thick = max(3, int(8 * S))
            # cornice + riga d'intestazione + chiusura, e almeno tre colonne separate da filetti verticali;
            # una tabella è prevalentemente bianca, un'illustrazione scura no
            if crop.mean() < 0.15 and len(rule_groups(crop.mean(1), 0.7, thick)) >= 3 \
                    and len(rule_groups(crop.mean(0), 0.7, thick)) >= 4:
                role = "table"
        regions.append(Region(box, role))
    dice = [d for d in dice if not any(r.box[0] <= (d[0] + d[2]) / 2 <= r.box[2] and r.box[1] <= (d[1] + d[3]) / 2 <= r.box[3] for r in regions)]
    return regions, dice, lab


# ----------------------------------------------------------------------------
# Raddrizzamento, ritaglio e ricucitura
# ----------------------------------------------------------------------------
def rotate_ink(ink: np.ndarray, angle: float) -> np.ndarray:
    im = Image.fromarray(np.where(ink, 0, 255).astype(np.uint8))
    return np.asarray(im.rotate(angle, resample=Image.BICUBIC, expand=False, fillcolor=255)) < 128


def estimate_skew(ink: np.ndarray):
    """Angolo (gradi, antiorario) che rende più nitidi i profili di righe e colonne.

    Restituisce (angolo, guadagno complessivo, guadagno righe, guadagno colonne).
    """
    small = Image.fromarray((ink[::2, ::2] * 255).astype(np.uint8))

    def score(a):
        r = np.asarray(small.rotate(a, resample=Image.BILINEAR, fillcolor=0)) > 100
        return (np.sum(np.diff(r.sum(1, dtype=float)) ** 2) + 1.0,
                np.sum(np.diff(r.sum(0, dtype=float)) ** 2) + 1.0)

    b_r, b_c = score(0.0)
    best = (1.0, 0.0, 1.0, 1.0)
    for angles in (np.arange(-1.5, 1.501, 0.1), None):
        if angles is None:
            angles = np.arange(best[1] - 0.1, best[1] + 0.101, 0.02)
        for a in angles:
            s_r, s_c = score(a)
            g = (s_r / b_r) * (s_c / b_c)
            if g > best[0]:
                best = (g, float(a), s_r / b_r, s_c / b_c)
    return best[1], best[0], best[2], best[3]


def tight_bbox(ink: np.ndarray):
    cols = np.where(ink.any(0))[0]
    rows = np.where(ink.any(1))[0]
    if len(cols) == 0:
        return None
    return int(cols[0]), int(rows[0]), int(cols[-1]) + 1, int(rows[-1]) + 1


def crop_figure(ink: np.ndarray, lab: np.ndarray, box, S: float, deskew: bool, ops: list[str]) -> np.ndarray:
    """Ritaglia la regione isolando le sole componenti che le appartengono, poi la raddrizza."""
    H, W = ink.shape
    pad = int(24 * S)
    x0, y0, x1, y1 = box
    cx0, cy0, cx1, cy1 = max(0, x0 - pad), max(0, y0 - pad), min(W, x1 + pad), min(H, y1 + pad)
    sub_lab = lab[cy0:cy1, cx0:cx1]
    sub = ink[cy0:cy1, cx0:cx1].copy()
    ids = np.unique(sub_lab[y0 - cy0:y1 - cy0, x0 - cx0:x1 - cx0])
    keep = np.isin(sub_lab, ids[ids > 0])
    stray = int((sub & ~keep).sum())
    sub &= keep
    ops.append(f"ritaglio sul riquadro di pagina {tuple(int(v) for v in box)}"
               + (f", scartati {stray} px estranei (testo/sporco vicino)" if stray else ""))
    if deskew:
        angle, gain, g_r, g_c = estimate_skew(sub)
        if abs(angle) >= 0.15 and gain >= 1.25 and g_r > 0.95 and g_c > 0.95:
            sub = rotate_ink(sub, angle)
            ops.append(f"raddrizzata di {angle:+.2f}° (nitidezza dei profili x{gain:.1f})")
        else:
            ops.append(f"inclinazione stimata {angle:+.2f}° (x{gain:.1f}): non corretta")
    m = max(2, int(8 * S))
    x0, y0, x1, y1 = tight_bbox(sub)
    out = np.zeros((y1 - y0 + 2 * m, x1 - x0 + 2 * m), bool)
    out[m:m + y1 - y0, m:m + x1 - x0] = sub[y0:y1, x0:x1]
    ops.append(f"margine uniforme di {m}px, risultato {out.shape[1]}x{out.shape[0]}")
    return out


def trim_gutter(ink: np.ndarray, side: str, S: float, ops: list[str]) -> np.ndarray:
    """Toglie, sul lato della piega, le colonne occupate da una linea nera continua (ombra di rilegatura)."""
    H, W = ink.shape
    limit = int(20 * S)
    xs = range(W - 1, W - 1 - limit, -1) if side == "right" else range(limit)
    removed = 0
    for x in xs:
        lab, n = ndi.label(ink[:, x])
        longest = max((int(np.sum(lab == k)) for k in range(1, n + 1)), default=0)
        if longest < 0.12 * H:
            break
        removed += 1
    if removed:
        removed += 2
        ops.append(f"tolti {removed}px di ombra di rilegatura sul lato {side}")
        ink = ink[:, :W - removed] if side == "right" else ink[:, removed:]
    return ink


def stitch(a: np.ndarray, b: np.ndarray, S: float, ops: list[str]) -> np.ndarray:
    """Affianca la metà sinistra a e la destra b allineandole in verticale lungo la giunzione.

    Il profilo verticale delle ultime colonne di a viene correlato (a media nulla) con quello delle
    prime colonne di b: le righe di cornice e i tratti che attraversano la giunzione fanno da guida.
    """
    k, rng = int(60 * S), int(70 * S)
    ha, hb = a.shape[0], b.shape[0]
    pa, pb = a[:, -k:].sum(1).astype(float), b[:, :k].sum(1).astype(float)
    best = (-1.0, 0)
    for dy in range(-rng, rng + 1):  # spostamento verticale di b rispetto ad a
        y0, y1 = max(0, dy), min(ha, hb + dy)
        if y1 - y0 < 0.5 * min(ha, hb):
            continue
        x, y = pa[y0:y1] - pa[y0:y1].mean(), pb[y0 - dy:y1 - dy] - pb[y0 - dy:y1 - dy].mean()
        den = np.sqrt((x * x).sum() * (y * y).sum())
        if den == 0:
            continue
        score = float((x * y).sum() / den) - 0.0002 * abs(dy)
        if score > best[0]:
            best = (score, dy)
    score, dy = best
    if score < 0.3:
        dy = tight_bbox(a)[1] - tight_bbox(b)[1]
        ops.append(f"giunzione: correlazione bassa ({score:.2f}); allineati i bordi superiori (dy={dy:+d}px)")
    else:
        ops.append(f"giunzione: allineamento verticale dy={dy:+d}px (correlazione dei profili {score:.2f})")
    top, bottom = min(0, dy), max(ha, hb + dy)
    canvas = np.zeros((bottom - top, a.shape[1] + b.shape[1]), bool)
    canvas[-top:-top + ha, :a.shape[1]] = a
    canvas[dy - top:dy - top + hb, a.shape[1]:] |= b
    x0, y0, x1, y1 = tight_bbox(canvas)
    return canvas[y0:y1, x0:x1]


def thumb_signature(ink: np.ndarray) -> np.ndarray:
    """Impronta a bassa risoluzione, tollerante a piccole differenze di scala e di posizione."""
    r = max(2, int(0.012 * max(ink.shape)))
    thick = ndi.binary_dilation(ink, iterations=r)
    im = Image.fromarray(np.where(thick, 0, 255).astype(np.uint8)).resize((24, 24), Image.BOX)
    return np.asarray(im, dtype=float) / 255.0


# ----------------------------------------------------------------------------
# OCR
# ----------------------------------------------------------------------------
def find_tesseract(explicit: str | None) -> str:
    candidates = [explicit, os.environ.get("TESSERACT_CMD"), shutil.which("tesseract")]
    for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs")):
        if root:
            candidates.append(os.path.join(root, "Tesseract-OCR", "tesseract.exe"))
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    sys.exit("Tesseract non trovato: installalo (winget install UB-Mannheim.TesseractOCR) oppure usa --tesseract.")


def check_language(tess: str, lang: str) -> None:
    out = subprocess.run([tess, "--list-langs"], capture_output=True, text=True).stdout
    if lang not in out.split():
        sys.exit(f"Dati Tesseract per «{lang}» mancanti: scarica {lang}.traineddata da "
                 "https://github.com/tesseract-ocr/tessdata_best nella cartella tessdata di Tesseract.")


def ocr_words(ctx: Ctx, img: np.ndarray, name: str, psm: int | None = None, border: int = 40) -> list[Word]:
    padded = np.full((img.shape[0] + 2 * border, img.shape[1] + 2 * border), 255, np.uint8)
    padded[border:border + img.shape[0], border:border + img.shape[1]] = img
    path = ctx.tmp / f"{name}.png"
    Image.fromarray(padded).save(path)
    env = dict(os.environ, OMP_THREAD_LIMIT="1")
    r = subprocess.run([ctx.tess, str(path), "stdout", "-l", ctx.lang, "--psm", str(psm or ctx.psm), "--dpi", "300", "tsv"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env)
    path.unlink(missing_ok=True)
    words = []
    for row in r.stdout.splitlines()[1:]:
        c = row.split("\t")
        if len(c) < 12 or c[0] != "5" or not c[11].strip():
            continue
        x, y, w, h = (int(v) for v in c[6:10])
        words.append(Word(c[11].strip(), x - border, y - border, x - border + w, y - border + h, float(c[10])))
    return words


def build_lines(words: list[Word], S: float) -> list[Line]:
    lines: list[Line] = []
    for w in sorted(words, key=lambda w: (w.y0 + w.y1) / 2):
        cy = (w.y0 + w.y1) / 2
        target = next((ln for ln in reversed(lines[-4:]) if abs(cy - ln.cy) <= 18 * S), None)
        if target is None:
            ln = Line([w])
            ln.refresh()
            lines.append(ln)
        else:
            target.words.append(w)
            target.refresh()
    lines.sort(key=lambda l: l.cy)
    for ln in lines:
        regroup(ln, S)
    return lines


def regroup(ln: Line, S: float) -> None:
    """Divide la riga in celle ai grandi vuoti orizzontali (tabelle, elenchi di scelte).

    Un vuoto stretto conta solo se è molto più largo dei normali spazi tra le parole della riga,
    così le righe giustificate non vengono spezzate."""
    ln.refresh()
    gaps = [w.x0 - p.x1 for p, w in zip(ln.words, ln.words[1:])]
    med = float(np.median(gaps)) if gaps else 0.0
    cells, cur = [], [ln.words[0]]
    for gap, w in zip(gaps, ln.words[1:]):
        # «Vai al   97»: il numero resta unito alla preposizione anche se spaziato
        glued = cur[-1].text.lower().rstrip("’'") in ("al", "all", "alla", "pag.")
        if not glued and (gap > 85 * S or (gap > 26 * S and len(ln.words) >= 4 and gap > 2.0 * med)):
            cells.append(cur)
            cur = [w]
        else:
            cur.append(w)
    cells.append(cur)
    ln.cells = cells


OCR_FIXES = [
    (re.compile(r"\bumn?’"), "un’"),
    (re.compile(r"\bL’Oro\b"), "d’Oro"),
    (re.compile(r"\b(Pezz[io])\s+(?:[lI°1]|d[lL])?’?Oro\b"), r"\1 d’Oro"),
    (re.compile(r"\bd[lL]’Oro\b"), "d’Oro"),
    (re.compile(r"(?<=[a-zàèéìòù,])\s+C’è\b"), " c’è"),
    (re.compile(r"(?<=[.!?»] )1(?= [a-zàèéìòù]{3,}[ie]\b)"), "I"),
    (re.compile(r"(?<=[.!?»] )1\]"), "I"),
    (re.compile(r"\b1\]"), "il"),
    (re.compile(r"(?:^|(?<=[.!?»] ))1l\b"), "Il"),
    (re.compile(r"\b1l\b"), "il"),
    (re.compile(r"\bVar al\b"), "Vai al"),
    (re.compile(r"\(va[:;] al\b"), "(vai al"),
    (re.compile(r"\bavversati\b"), "avversari"),
    (re.compile(r"\bt1\b"), "ti"),
    (re.compile(r"\bI\]"), "I"),
    (re.compile(r"(?<=[.!?»] )\](?= [a-zàèéìòù])"), "I"),
    (re.compile(r"\blP(?=incantesimo)"), "l’"),
    (re.compile(r"#on\b"), "non"),
    (re.compile(r"^[“”’‘`´'](?=[A-ZÀ-Ý])"), ""),  # granello davanti alla prima lettera
    (re.compile(r"(?<=[.!?»] )[“”’](?=[A-ZÀ-Ý])"), ""),
    (re.compile(r"(?<=[.!?»]),(?=\s|$)"), ""),
]


def tidy(text: str) -> str:
    text = text.replace("<<", "«").replace(">>", "»")
    text = re.sub(r"[‘`´']", "’", text)
    text = re.sub(r"\s+([,.;:!?»)])", r"\1", text)
    text = re.sub(r"([«(])\s+", r"\1", text)
    for pattern, repl in OCR_FIXES:
        text = pattern.sub(repl, text)
    return text.strip()


def cell_text(cell: list[Word]) -> str:
    text = tidy(" ".join(w.text for w in cell))
    return re.sub(r"^([1-6])0([1-6])$", r"\1 o \2", text)  # «1 o 2» letto come «102»


KEEP_HYPHEN = {"uomo-uccello", "uomini-orca", "uomini-lince"}


def join_lines(texts: list[str]) -> str:
    out = ""
    for t in texts:
        if not out:
            out = t
        elif out.endswith("-") and t[:1].islower():
            left, right = out.split()[-1].lower(), t.split()[0].lower()
            out = out + t if (left + right) in KEEP_HYPHEN else out[:-1] + t
        else:
            out += " " + t
    return out


# ----------------------------------------------------------------------------
# Elaborazione di una pagina (eseguita in parallelo)
# ----------------------------------------------------------------------------
def figure_name(page: int, role: str, n: int) -> str:
    return f"images/p{page:03d}-{role}{'' if n == 0 else '-' + str(n + 1)}.png"


def ocr_table(ctx: Ctx, gray: np.ndarray, ink: np.ndarray, box, S: float, name: str) -> list[list[str]]:
    """Tabella con cornice e colonne a filetti: intestazione sopra la riga di separazione e righe ancorate
    alle voci della prima colonna (le altre colonne possono andare a capo su più righe)."""
    x0, y0, x1, y1 = box
    crop = ink[y0:y1, x0:x1]
    thick = max(3, int(8 * S))
    hs = rule_groups(crop.mean(1), 0.7, thick)
    vs = rule_groups(crop.mean(0), 0.7, thick)
    cols = [(a, b) for (_, a), (b, _) in zip(vs, vs[1:]) if b - a > 30 * S]
    inset = int(6 * S)

    def lines_in(band, col, tag):
        (ya, yb), (xa, xb) = band, col
        cell = gray[y0 + ya + inset:y0 + yb - inset, x0 + xa + inset:x0 + xb - inset]
        return build_lines(ocr_words(ctx, cell, f"{name}-{tag}", psm=6), S)

    header_band = (hs[0][1], hs[1][0])
    body_band = (hs[1][1], hs[-1][0])
    header = [join_lines([tidy(l.text) for l in lines_in(header_band, c, f"h{i}")]) for i, c in enumerate(cols)]
    body = [lines_in(body_band, c, f"b{i}") for i, c in enumerate(cols)]
    anchors = sorted(l.y0 for l in body[0])
    rows = [header]
    for k, ay in enumerate(anchors):
        lo = ay - 12 * S
        hi = anchors[k + 1] - 12 * S if k + 1 < len(anchors) else 1e9
        rows.append([join_lines([tidy(l.text) for l in col if lo <= l.cy < hi]) for col in body])
    return rows


def dice_figure(ink: np.ndarray, dice: list, page_no: int, S: float, out: Path) -> Figure | None:
    if not dice:
        return None
    margin = max(1, int(4 * S))
    x0 = max(0, min(b[0] for b in dice) - margin)
    y0 = max(0, min(b[1] for b in dice) - margin)
    x1 = min(ink.shape[1], max(b[2] for b in dice) + margin)
    y1 = min(ink.shape[0], max(b[3] for b in dice) + margin)
    name = f"images/p{page_no:03d}-dice.png"
    if not (out / name).is_file():
        save_ink(ink[y0:y1, x0:x1], out / name)
    return Figure("dice", page_no, ink.shape[0], ["dadi a fondo pagina"], file=name,
                  width=x1 - x0, height=y1 - y0, alt=f"Dadi (pagina {page_no} del PDF)")


FIGURE_CAPTION = re.compile(r"\(?\s*f[îi]+[ga2o8]?\.?\s*(\d{1,3})\)\s*(.*)", re.I)


def ocr_figure_caption(ctx: Ctx, gray: np.ndarray, y: int, S: float, name: str) -> tuple[str, list[Line]]:
    strip = gray[y:]
    if not strip.size:
        return "", []
    lines = build_lines(ocr_words(ctx, strip, name, psm=6), S)
    for i, line in enumerate(lines):
        match = FIGURE_CAPTION.fullmatch(tidy(line.text))
        if not match:
            continue
        number, description = match.groups()
        parts = [f"(fig. {number})", description]
        used = [line]
        for nxt in lines[i + 1:]:
            text = tidy(nxt.text)
            if (nxt.y0 - used[-1].y1 > 20 * S or sum(c.isalpha() for c in text) < 2
                    or FIGURE_CAPTION.fullmatch(text) or OCR_CAPTION.fullmatch(text)):
                break
            parts.append(text)
            used.append(nxt)
        return join_lines(parts), used
    return "", []


def process_page(ctx: Ctx, idx: int) -> PageResult:
    doc = thread_doc(ctx.pdf)
    page_no = idx + 1
    res = PageResult(idx)
    gray, rgb = load_page(doc, idx)
    res.H, res.W = gray.shape
    S = res.S = res.W / REF_WIDTH
    if rgb is not None:
        if idx == 0:
            path = ctx.out / "images" / "cover.jpg"
            path.parent.mkdir(parents=True, exist_ok=True)
            rgb.save(path, quality=88)
            res.figures.append(Figure("cover", page_no, 0, [f"copertina a colori {rgb.width}x{rgb.height} copiata senza modifiche"],
                                      file="images/cover.jpg", width=rgb.width, height=rgb.height, alt="Copertina"))
        else:
            res.skipped = "pagina a colori"
        return res
    if idx in ctx.spread_right:
        res.skipped = "metà destra di una doppia pagina"
        return res
    ink = binarize(gray)
    if ink.mean() < 0.0012:
        res.skipped = "bianca"
        return res
    regions, dice, lab = segment(ink, S)
    res.n_dice = len(dice)

    if idx in ctx.spread_left:
        gray_b, _ = load_page(doc, idx + 1)
        ink_b = binarize(gray_b)
        reg_b, _, lab_b = segment(ink_b, res.W / REF_WIDTH)
        ops: list[str] = [f"doppia pagina: pagine PDF {page_no} e {page_no + 1} ricucite"]
        halves = []
        for tag, im, rg, lb, side in (("sinistra", ink, regions, lab, "right"), ("destra", ink_b, reg_b, lab_b, "left")):
            boxes = [r.box for r in rg]
            union = (min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes))
            ops.append(f"metà {tag}:")
            sub_ops: list[str] = []
            half = crop_figure(im, lb, union, S, True, sub_ops)
            half = trim_gutter(half, side, S, sub_ops)
            ops.extend("  " + o for o in sub_ops)
            halves.append(half)
        full = stitch(halves[0], halves[1], S, ops)
        name = f"images/p{page_no:03d}-{page_no + 1:03d}-spread.png"
        save_ink(full, ctx.out / name)
        res.figures.append(Figure("spread", page_no, 0, ops, file=name, width=full.shape[1], height=full.shape[0],
                                  alt=f"Illustrazione a doppia pagina (pagine {page_no}-{page_no + 1} del PDF)"))
        return res

    counters = {"illustration": 0, "table": 0}
    masked = gray.copy()
    m = int(8 * S)
    captions: dict[tuple[int, int, int, int], str] = {}
    artwork = [r for r in regions if r.role == "illustration"]
    if not artwork:
        # Una scena chiara può essere segmentata in più frammenti decorativi.
        ornaments = [r.box for r in regions if r.role == "ornament"]
        if ornaments:
            x0, y0 = min(b[0] for b in ornaments), min(b[1] for b in ornaments)
            x1, y1 = max(b[2] for b in ornaments), max(b[3] for b in ornaments)
            if y1 - y0 >= 0.4 * res.H and x1 - x0 >= 0.45 * res.W:
                artwork = [Region((x0, y0, x1, y1), "illustration")]
    for region_idx, r in enumerate(artwork):
        y = max(r.box[3], res.H - int(360 * S))
        caption, caption_lines = ocr_figure_caption(ctx, gray, y, S, f"p{page_no}-caption-{region_idx}")
        if not caption:
            continue
        if r not in regions:
            regions = [region for region in regions if region.role != "ornament"] + [r]
        captions[r.box] = caption
        for ln in caption_lines:
            masked[max(y, y + ln.y0 - m):y + ln.y1 + m, max(0, ln.x0 - m):ln.x1 + m] = 255
    for r in sorted(regions, key=lambda r: r.box[1]):
        y = (r.box[1] + r.box[3]) / 2
        if r.role == "table":
            rows = ocr_table(ctx, gray, ink, r.box, S, f"p{page_no}t")
            res.figures.append(Figure("table", page_no, y, [f"tabella a griglia {len(rows)} righe riconosciuta con OCR per cella"], rows=rows))
            continue
        ops = []
        fig_ink = crop_figure(ink, lab, r.box, S, r.role == "illustration", ops)
        fig = Figure(r.role, page_no, y, ops, width=fig_ink.shape[1], height=fig_ink.shape[0],
                     alt="Illustrazione" if r.role == "illustration" else "Ornamento", caption=captions.get(r.box, ""))
        if r.role == "illustration":
            fig.file = figure_name(page_no, "illustration", counters["illustration"])
            counters["illustration"] += 1
            save_ink(fig_ink, ctx.out / fig.file)
        else:
            fig.ink = fig_ink  # deduplicato più tardi, in ordine di pagina
        res.figures.append(fig)

    fig = dice_figure(ink, dice, page_no, S, ctx.out)
    if fig:
        res.figures.append(fig)

    for r in regions:
        x0, y0, x1, y1 = r.box
        masked[max(0, y0 - m):y1 + m, max(0, x0 - m):x1 + m] = 255
    d = int(4 * S)
    for x0, y0, x1, y1 in dice:
        masked[max(0, y0 - d):y1 + d, max(0, x0 - d):x1 + d] = 255
    areas = np.bincount(lab.ravel())
    masked[(lab > 0) & (areas[lab] <= 14)] = 255  # granelli di polvere che l'OCR scambia per punteggiatura
    if (masked <= otsu(gray)).mean() > 0.002:
        res.lines = build_lines(ocr_words(ctx, masked, f"page{page_no}"), S)
        for ln in res.lines:
            sub = ink[max(0, ln.y0):ln.y1, max(0, ln.x0):ln.x1]
            ln.dens = float(sub.mean()) if sub.size else 0.0

    if ctx.debug:
        im = Image.fromarray(gray).convert("RGB")
        dr = ImageDraw.Draw(im)
        for r in regions:
            dr.rectangle(r.box, outline=(255, 0, 0), width=4)
        for b in dice:
            dr.rectangle(b, outline=(0, 0, 255), width=4)
        for ln in res.lines:
            dr.rectangle([ln.x0, ln.y0, ln.x1, ln.y1], outline=(0, 160, 0), width=2)
        (ctx.out / "debug").mkdir(exist_ok=True)
        im.save(ctx.out / "debug" / f"p{page_no:03d}.png")
    return res


# ----------------------------------------------------------------------------
# Layout di pagina -> blocchi
# ----------------------------------------------------------------------------
CODE_RE = re.compile(r"[A-Z]{3}")
DIGIT_FIX = str.maketrans("OoIl|SsBZ", "001115582")
LEAD_RE = re.compile(r"^(Vai|Poi vai|Ora vai|Adesso vai|Torna|Ritorna|Procedi|Continua|Prosegui|Riprendi|Se |In |Altrimenti|Oppure)", re.I)


def build_blocks(res: PageResult, state: dict) -> list[Block]:
    """Trasforma righe OCR e figure della pagina in blocchi, in ordine di lettura."""
    page_no, H, W, S = res.index + 1, res.H, res.W, res.S
    for ln in res.lines:
        regroup(ln, S)
    kept: list[Line] = []
    for ln in res.lines:
        t = ln.text.strip()
        alnum = sum(ch.isalnum() for ch in t)
        if alnum == 0 or (ln.conf < 35 and alnum <= 3):
            continue
        if re.fullmatch(r"\d{1,3}", t) and ln.y1 > 0.9 * H and not any(o.y0 > ln.y1 for o in res.lines):
            continue  # numero di pagina: in fondo e senza testo sotto (un paragrafo ha sempre il testo dopo il numero)
        if ln.y0 > 0.85 * H and re.fullmatch(r"contin\w{0,4}", t, re.I):
            continue
        if ln.y0 > 0.9 * H and ln.conf < 60:
            continue  # residui dei dadi
        kept.append(ln)

    body = [l for l in kept if len(l.text) >= 25]
    xl = float(np.percentile([l.x0 for l in body], 25)) if body else 0.05 * W
    xr = float(np.percentile([l.x1 for l in body], 75)) if body else 0.95 * W
    center = (xl + xr) / 2
    pitch = 54 * S
    med_dens = float(np.median([l.dens for l in body])) if body else 0.1

    def is_row(ln: Line) -> bool:
        return len(ln.cells) >= 2

    # voci di elenco spezzate su più righe: le righe di continuazione si fondono nella cella
    merged: list[Line] = []
    i = 0
    while i < len(kept):
        ln = kept[i]
        nxt = kept[i + 1] if i + 1 < len(kept) else None
        if (not is_row(ln) and nxt is not None and is_row(nxt) and nxt.cells[0][0].text[:1].islower()
                and abs(nxt.cells[0][0].x0 - ln.x0) < 120 * S and ln.x1 < xr - 90 * S and nxt.y0 - ln.y1 < 0.9 * pitch):
            nxt.cells[0] = ln.words + nxt.cells[0]  # la riga precedente apre la prima cella
            nxt.words = ln.words + nxt.words
            nxt.y0, nxt.x0 = min(nxt.y0, ln.y0), min(nxt.x0, ln.x0)
            i += 1
            continue
        if (merged and is_row(merged[-1]) and not is_row(ln) and ln.text[:1].islower()
                and ln.y0 - merged[-1].y1 < 0.9 * pitch and ln.x1 < xr - 90 * S):
            row = merged[-1]
            col = min(range(len(row.cells)), key=lambda c: abs(row.cells[c][0].x0 - ln.x0))
            if abs(row.cells[col][0].x0 - ln.x0) < 30 * S or col > 0:
                row.words = row.words + ln.words  # la riga seguente prosegue la cella
                row.cells[col] = row.cells[col] + ln.words
                row.y1 = max(row.y1, ln.y1)
                i += 1
                continue
        merged.append(ln)
        i += 1

    items: list[tuple[float, str, object]] = [(ln.cy, "line", ln) for ln in merged]
    items += [(f.y, "figure", f) for f in res.figures]
    items.sort(key=lambda it: it[0])

    blocks: list[Block] = []
    para: list[Line] = []
    rows: list[list[str]] = []
    quote: list[str] = []
    index_rows: list[list[str]] = []
    skip: set[int] = set()

    def flush():
        nonlocal para, rows, quote, index_rows
        if para:
            blocks.append(Block("para", join_lines([tidy(l.text) for l in para]), page=page_no))
        if rows:
            blocks.append(Block("list", rows=rows, page=page_no))
        if quote:
            text_q = " ".join(quote)
            if state["magic"]:  # «Costa N punti di Resistenza»: riga centrata sotto ogni incantesimo
                blocks.append(Block("para", f"*{text_q}*", page=page_no))
            else:
                blocks.append(Block("quote", rows=quote, page=page_no))
        if index_rows:
            blocks.append(Block("index", rows=index_rows, page=page_no))
        para, rows, quote, index_rows = [], [], [], []

    def centered(ln: Line, tol=0.09) -> bool:
        return abs((ln.x0 + ln.x1) / 2 - center) < tol * W

    prev: Line | None = None
    for idx, (_, kind, obj) in enumerate(items):
        if idx in skip:
            continue
        if kind == "figure":
            flush()
            prev = None
            if obj.role == "table":
                blocks.append(Block("table", rows=obj.rows, page=page_no))
            else:
                blocks.append(Block("image", page=page_no, figure=obj))
            continue
        ln: Line = obj
        text = tidy(ln.text)
        # Il riferimento alla figura resta fuori dall'intestazione numerica.
        reference = OCR_CAPTION.fullmatch(text)
        core = re.sub(r"^\W+|\W+$", "", text)
        cand = reference["number"] if reference else core.translate(DIGIT_FIX) if len(core) <= 3 else core
        if not state["magic"] and not text.startswith("+") and re.fullmatch(r"\d{1,3}", cand) and centered(ln, 0.12):
            if state["adventure"] or (cand == "1" and ln.y0 < 0.3 * H):
                flush()
                prev = None
                state["adventure"] = True
                blocks.append(Block("section", text=cand, page=page_no, number=int(cand)))
                if reference:
                    blocks.append(Block("para", f"*(fig. {reference['figure']})*", page=page_no))
                continue
        if state["magic"] and CODE_RE.fullmatch(text) and centered(ln, 0.2):
            flush()
            prev = None
            blocks.append(Block("h3", text=text, page=page_no))
            continue
        # codici degli incantesimi sopra e numeri di paragrafo sotto
        toks = text.split()
        if len(toks) >= 2 and all(CODE_RE.fullmatch(t) for t in toks) and idx + 1 < len(items) and items[idx + 1][1] == "line":
            nt = tidy(items[idx + 1][2].text).split()
            if len(nt) == len(toks) and all(re.fullmatch(r"\d{3}", t) for t in nt):
                flush()
                prev = None
                blocks.append(Block("table", rows=[toks, nt], page=page_no, text="spells"))
                skip.add(idx + 1)
                continue
        if state.get("index_page") == page_no and not state["adventure"] and not re.fullmatch(r"(INDICE|SOMMARIO)", text.upper()):
            # pagina dell'indice: ogni riga è una voce seguita da puntini e dal numero di pagina stampato
            title = re.split(r"\s*[.·]{2,}|\s+[.·]\s", text)[0].strip(" .·»")
            if len(title) >= 3:
                if para or rows or quote:
                    flush()
                index_rows.append([title])
                prev = ln
                continue
        if index_rows:
            flush()
        if not state["adventure"] and re.fullmatch(r"(INDICE|SOMMARIO)", text.upper()):
            flush()
            blocks.append(Block("h2", text=text.upper(), page=page_no))
            state["index_page"] = page_no
            prev = None
            continue
        if not state["magic"] and re.fullmatch(r"LIBRO DELLA MAGIA", text.upper()):
            flush()
            blocks.append(Block("h2", text=text.upper(), page=page_no))
            state["adventure"], state["magic"] = False, True
            prev = None
            continue
        # titoli (solo fuori dall'avventura numerata): centrati, in maiuscolo o in neretto
        letters = [ch for ch in text if ch.isalpha()]
        upper = bool(letters) and sum(ch.isupper() for ch in letters) / len(letters) > 0.8
        bold = ln.dens > 1.15 * med_dens and ln.x0 > xl + 0.05 * W
        if (not state["adventure"] or state["magic"]) and centered(ln, 0.04) and len(text) <= 60 and not is_row(ln) \
                and len(letters) >= 3 and ((upper and len(text) >= 4) or bold):
            flush()
            last = blocks[-1] if blocks else None
            if last and last.kind == "h2" and last.page == page_no and ln.y0 - state.get("title_y1", -1e9) < 1.6 * pitch:
                last.text += " " + text
            else:
                blocks.append(Block("h2", text=text, page=page_no))
            state["title_y1"] = ln.y1
            if re.search(r"libro della magia", blocks[-1].text, re.I):
                state["adventure"], state["magic"] = False, True
            prev = None
            continue
        if is_row(ln):
            if para or quote:
                flush()
            rows.append([cell_text(c) for c in ln.cells])
            prev = ln
            continue
        if rows:
            flush()
        if ln.x0 > xl + 95 * S and ln.x1 < xr - 40 * S and not LEAD_RE.match(text):
            if para or rows:
                flush()
            quote.append(text)
            prev = ln
            continue
        if quote:
            flush()
        numbered = not state["adventure"] and bool(re.match(r"^\d{1,2}\.\s", text))
        in_item = bool(para) and not state["adventure"] and bool(re.match(r"^\d{1,2}\.\s", tidy(para[0].text)))
        gap = prev is not None and ln.y0 - prev.y1 > 0.75 * pitch
        if numbered:
            new_par = True
        elif in_item:  # voce numerata con rientro sospeso e righe non giustificate
            new_par = gap
        else:
            new_par = (not para or ln.x0 > xl + 40 * S or gap
                       or (prev is not None and prev.x1 < xr - 110 * S))
        if new_par and para:
            flush()
        para.append(ln)
        prev = ln
    flush()
    return blocks


# ----------------------------------------------------------------------------
# Assemblaggio: numerazione, immagini, rendering
# ----------------------------------------------------------------------------
STAT_RE = re.compile(r"^(?P<name>.+?)\s+Abilit[àa]\s*(?P<ab>\d+)\s+Resistenza\s*(?P<re>\d+)$", re.I)


def number_sections(blocks: list[Block], report: Report, expected_total: int | None) -> None:
    """Rende la numerazione dei paragrafi strettamente sequenziale, correggendo gli errori di OCR."""
    secs = [b for b in blocks if b.kind == "section"]
    expected = 1
    for i, b in enumerate(secs):
        val = b.number
        nxt = secs[i + 1].number if i + 1 < len(secs) else None
        if val == expected:
            pass
        elif val > expected and nxt is not None and nxt != expected + 1 and val < expected + 20:
            report.warn(f"mancano i paragrafi {expected}-{val - 1} (intestazioni non riconosciute prima del {val})")
        elif val > expected and nxt == expected + 1:
            report.warn(f"intestazione «{val}» corretta in {expected} (OCR; il successivo è {expected + 1})")
            b.number = expected
        elif val < expected:
            report.warn(f"intestazione «{val}» duplicata o errata (atteso {expected}): corretta in {expected}")
            b.number = expected
        elif val > expected:
            report.warn(f"mancano i paragrafi {expected}-{val - 1}")
        expected = b.number + 1
        b.text = str(b.number)
    last = secs[-1].number if secs else 0
    if expected_total is not None and last != expected_total:
        report.warn(f"ultimo paragrafo riconosciuto: {last} (attesi {expected_total})")


def defer_midsection_images(blocks: list[Block]) -> list[Block]:
    """Le immagini che spezzano il testo di un paragrafo vanno dopo la fine del paragrafo."""
    out: list[Block] = []
    held: list[Block] = []
    for i, b in enumerate(blocks):
        if b.kind == "image":
            nxt = next((x for x in blocks[i + 1:] if x.kind != "image"), None)
            prv = next((x for x in reversed(out) if x.kind != "image"), None)
            mid = nxt is not None and nxt.kind in ("para", "quote", "list") and prv is not None and prv.kind in ("para", "list", "quote", "table") \
                and any(x.kind == "section" for x in out)
            if mid:
                held.append(b)
                continue
        elif b.kind in ("section", "h2", "h3") and held:
            out.extend(held)
            held = []
        out.append(b)
    out.extend(held)
    return out


def add_spread_headings(blocks: list[Block]) -> list[Block]:
    titles = [title for b in blocks if b.kind == "index" for (title,) in b.rows
              if re.match(r"\s*(mappa|foglio|scheda)\b", title, re.I)]
    headings = {slugify(b.text) for b in blocks if b.kind in ("h2", "h3")}
    spreads = [b for b in blocks[:next((i for i, b in enumerate(blocks) if b.kind == "section"), len(blocks))]
               if b.kind == "image" and b.figure and b.figure.role == "spread"]
    if not titles or len(titles) != len(spreads):
        return blocks
    titles_by_spread = {id(b): title for b, title in zip(spreads, titles) if slugify(title) not in headings}
    result = []
    for b in blocks:
        if id(b) in titles_by_spread:
            result.append(Block("h2", text=titles_by_spread[id(b)], page=b.page))
        result.append(b)
    return result


def slugify(title: str) -> str:
    s = title.lower()
    s = re.sub(r"[^\w\- ]", "", s)
    return s.replace(" ", "-")


def render_rows(rows: list[list[str]], src: int | None, targets: set[int], report: Report) -> list[str]:
    def lk(t: str) -> str:
        return linkify(t, src, targets, report) if src else t

    out: list[str] = []
    stats = [STAT_RE.match(" ".join(r)) for r in rows]
    if all(stats):
        return [f"- **{m.group('name')}** — Abilità {m.group('ab')}, Resistenza {m.group('re')}" for m in stats]
    width = len(rows[0])
    if width >= 3 and len(rows) >= 2 and all(len(r) <= width for r in rows) and not any(ch.isdigit() for ch in " ".join(rows[0])):
        # la prima riga è un'intestazione; le righe più corte vengono completate con celle vuote
        out.append("| " + " | ".join(rows[0]) + " |")
        out.append("|" + "|".join("---" for _ in rows[0]) + "|")
        out += ["| " + " | ".join(lk(c) for c in r + [""] * (width - len(r))) + " |" for r in rows[1:]]
        return out
    for r in rows:
        out.append("- " + " — ".join(lk(c) for c in r))
    return out


def render_blocks(blocks: list[Block], report: Report) -> tuple[list[str], dict[str, int]]:
    lines: list[str] = []
    cur: int | None = None
    targets = {b.number for b in blocks if b.kind == "section"}
    slugs_seen: dict[str, int] = {}
    heading_slug: dict[str, str] = {}
    for b in blocks:
        if b.kind in ("h2", "h3"):
            base = slugify(b.text)
            n = slugs_seen.get(base, 0)
            slugs_seen[base] = n + 1
            heading_slug.setdefault(re.sub(r"\W+", " ", b.text.lower()).strip(), base if n == 0 else f"{base}-{n}")

    for b in blocks:
        if b.kind == "section":
            cur = b.number
            lines += ["", f"### {b.number}", ""]
        elif b.kind == "h2":
            lines += ["", f"## {b.text}", ""]
            if re.search(r"libro della magia", b.text, re.I):
                cur = None
        elif b.kind == "h3":
            lines += ["", f"### {b.text}", ""]
        elif b.kind == "para":
            lines += [linkify(b.text, cur, targets, report) if cur else b.text, ""]
        elif b.kind == "quote":
            lines += ["> " + "  \n> ".join(b.rows), ""]
        elif b.kind == "list":
            lines += render_rows(b.rows, cur, targets, report) + [""]
        elif b.kind == "index":
            for (title,) in b.rows:
                key = re.sub(r"\W+", " ", title.lower()).strip()
                match = difflib.get_close_matches(key, list(heading_slug), n=1, cutoff=0.85)
                lines.append(f"- [{title}](#{heading_slug[match[0]]})" if match else f"- {title}")
            lines.append("")
        elif b.kind == "table":
            if b.text == "spells":
                codes, nums = b.rows
                lines.append("| " + " | ".join(codes) + " |")
                lines.append("|" + "|".join("---" for _ in codes) + "|")
                cells = [link_number(n, cur, targets, report) if cur else n for n in nums]
                lines += ["| " + " | ".join(cells) + " |", ""]
            else:
                rows = [[c.replace("|", "\\|") for c in r] for r in b.rows]
                if rows:
                    lines.append("| " + " | ".join(rows[0]) + " |")
                    lines.append("|" + "|".join("---" for _ in rows[0]) + "|")
                    lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
                    lines.append("")
        elif b.kind == "image" and b.figure:
            lines += [f"![{b.figure.alt}]({b.figure.file})", ""]
            if b.figure.caption:
                lines += [f"*{b.figure.caption}*", ""]
    return lines, heading_slug


def make_contact_sheets(figs: list[Figure], out: Path) -> list[str]:
    names = []
    cell, cols, rows = 280, 6, 4
    per = cols * rows
    for s in range(0, len(figs), per):
        sheet = Image.new("L", (cols * cell, rows * (cell + 24)), 255)
        dr = ImageDraw.Draw(sheet)
        for k, fig in enumerate(figs[s:s + per]):
            im = Image.open(out / fig.file).convert("L")
            im.thumbnail((cell - 12, cell - 12))
            x, y = (k % cols) * cell, (k // cols) * (cell + 24)
            sheet.paste(im, (x + (cell - im.width) // 2, y + 4 + (cell - 8 - im.height) // 2))
            dr.rectangle([x + 2, y + 2, x + cell - 3, y + cell + 20], outline=160)
            dr.text((x + 6, y + cell + 4), f"{Path(fig.file).name} {fig.width}x{fig.height}"[:44], fill=0)
        name = f"images/_contact_sheet_{s // per + 1:02d}.png"
        sheet.save(out / name)
        names.append(name)
    return names


# ----------------------------------------------------------------------------
# Programma principale
# ----------------------------------------------------------------------------
def parse_pages(spec: str | None, total: int) -> list[int]:
    if not spec:
        return list(range(total))
    pages: list[int] = []
    for part in spec.split(","):
        a, _, b = part.partition("-")
        lo = int(a) if a else 1
        hi = int(b) if b else (total if "-" in part else lo)
        pages += list(range(lo - 1, min(hi, total)))
    return pages


def detect_spreads(doc: fitz.Document, pages: list[int]) -> tuple[set[int], set[int]]:
    """Coppie di pagine consecutive la cui figura tocca il bordo interno di entrambe."""
    touch: dict[int, tuple[bool, bool]] = {}
    for i in pages:
        gray, rgb = load_page(doc, i)
        if rgb is not None:
            continue
        ink = binarize(gray)
        S = gray.shape[1] / REF_WIDTH
        w = int(30 * S)
        if ink[:, -w:].sum() < 300 and ink[:, :w].sum() < 300:
            continue  # prefiltro economico: niente di grande vicino ai bordi
        H, W = ink.shape
        big = [r.box for r in segment(ink, S)[0] if r.box[3] - r.box[1] >= 0.5 * H]
        touch[i] = (any(b[2] >= W - 25 * S for b in big), any(b[0] <= 25 * S for b in big))
    left, right = set(), set()
    for i in pages:
        if i in touch and i + 1 in touch and touch[i][0] and touch[i + 1][1] and i not in right:
            left.add(i)
            right.add(i + 1)
    return left, right


def clean_title(stem: str) -> str:
    return re.sub(r"^\[.*?\]\s*", "", stem).strip()


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("pdf", type=Path)
    ap.add_argument("-o", "--out", type=Path, help="cartella di output (default: references/md/<nome>)")
    ap.add_argument("--pages", help="intervallo di pagine PDF (1-based), es. 30-60 o 1-250")
    ap.add_argument("--workers", type=int, default=max(1, (os.cpu_count() or 2) // 2))
    ap.add_argument("--tesseract", help="percorso di tesseract")
    ap.add_argument("--lang", default="ita")
    ap.add_argument("--psm", type=int, default=4)
    ap.add_argument("--skip-ornaments", action="store_true", help="non inserire gli ornamenti decorativi nel Markdown")
    ap.add_argument("--debug", action="store_true", help="salva per ogni pagina la segmentazione in <out>/debug")
    ap.add_argument("--reuse-ocr", action="store_true", help="riusa i risultati di OCR e ritaglio dell'esecuzione precedente (utile per rifinire il layout)")
    args = ap.parse_args()

    stem = clean_title(args.pdf.stem)
    volume = re.match(r"Sortilegio\s*-\s*0?([1-4])\s*-", stem, re.IGNORECASE)
    expected_total = SECTION_COUNTS[int(volume[1])] if volume else None
    slug = re.sub(r"[^a-z0-9]+", "-", stem.lower()).strip("-")
    out = args.out or Path(__file__).resolve().parent.parent / "references" / "md" / slug
    cache = out / "pages.pickle"
    reuse = args.reuse_ocr and cache.exists()
    tess = ""
    if not reuse:
        tess = find_tesseract(args.tesseract)
        check_language(tess, args.lang)
    if out.exists() and not reuse:
        for p in ("images", "debug"):
            shutil.rmtree(out / p, ignore_errors=True)
    (out / "images").mkdir(parents=True, exist_ok=True)

    doc = fitz.open(args.pdf)
    pages = parse_pages(args.pages, len(doc))
    results: dict[int, PageResult] = {}
    if reuse:
        with open(cache, "rb") as fh:
            results = pickle.load(fh)
        left = {i for i in results if results[i].figures and results[i].figures[0].role == "spread"}
        for i, result in results.items():
            if result.n_dice and not any(f.role == "dice" and (out / f.file).is_file() for f in result.figures):
                result.figures = [f for f in result.figures if f.role != "dice"]
                gray, _ = load_page(doc, i)
                ink = binarize(gray)
                _, dice, _ = segment(ink, result.S)
                fig = dice_figure(ink, dice, i + 1, result.S, out)
                if fig:
                    result.figures.append(fig)
        print(f"riusati {len(results)} risultati di OCR da {cache.name}", file=sys.stderr)
    else:
        print(f"{len(pages)} pagine da elaborare…", file=sys.stderr)
        left, right = detect_spreads(doc, pages)
        for i in sorted(left):
            print(f"doppia pagina rilevata: {i + 1}-{i + 2}", file=sys.stderr)
        with tempfile.TemporaryDirectory() as tmpdir:
            ctx = Ctx(str(args.pdf), out, tess, args.lang, args.psm, Path(tmpdir), args.debug, left, right)
            with cf.ThreadPoolExecutor(args.workers) as ex:
                futs = {ex.submit(process_page, ctx, i): i for i in pages}
                for n, fut in enumerate(cf.as_completed(futs), 1):
                    results[futs[fut]] = fut.result()
                    print(f"\rpagine elaborate: {n}/{len(pages)}", end="", file=sys.stderr, flush=True)
            print(file=sys.stderr)
        with open(cache, "wb") as fh:
            pickle.dump(results, fh)

    # pagine finali di catalogo/pubblicità
    order = sorted(results)
    while order:
        r = results[order[-1]]
        text = r.plain_text.lower()
        if r.skipped or any(k in text for k in BACK_MATTER) or (not text.strip() and not any(f.caption for f in r.figures)):
            order.pop()
        else:
            break
    dropped_tail = [i + 1 for i in sorted(results) if i not in order and i > (order[-1] if order else -1)]

    report = Report()
    state = {"adventure": False, "magic": False}
    blocks: list[Block] = []
    page_dice: dict[int, int] = {}
    for i in order:
        r = results[i]
        page_dice[i + 1] = r.n_dice
        for b in build_blocks(r, state):
            # un paragrafo non concluso continua nella pagina successiva
            previous = next((x for x in reversed(blocks) if not (x.kind == "image" and x.figure.role == "dice")), None)
            if (b.kind == "para" and previous and previous.kind == "para" and previous.page == b.page - 1
                    and (previous.text.endswith("-") or not re.search(r"[.!?»…:;)]$", previous.text.rstrip()))):
                previous.text = join_lines([previous.text, b.text])
                previous.page = b.page
                continue
            blocks.append(b)

    # immagini: niente loghi prima dell'indice, ornamenti deduplicati
    index_page = next((i + 1 for i in order if any(l.text.strip().upper() == "INDICE" for l in results[i].lines)), 0)
    if index_page:  # copertina interna, colophon e frontespizio non fanno parte del gioco
        blocks = [b for b in blocks if b.page >= index_page or (b.kind == "image" and b.figure.role == "cover")]
    registry: list[dict] = []
    figures_used: list[Figure] = []
    final: list[Block] = []
    for b in blocks:
        if b.kind != "image":
            final.append(b)
            continue
        f = b.figure
        if f.role == "ornament":
            if args.skip_ornaments or b.page < index_page:
                continue
            sig, aspect = thumb_signature(f.ink), f.width / f.height
            hit = next((e for e in registry if abs(e["aspect"] / aspect - 1) < 0.15 and np.abs(e["sig"] - sig).mean() < 0.22), None)
            if hit is None:
                name = f"images/ornaments/ornament-{len(registry) + 1:02d}.png"
                if not (out / name).is_file():
                    save_ink(f.ink, out / name)
                hit = {"sig": sig, "aspect": aspect, "fig": Figure("ornament", f.page, 0, list(f.ops), file=name,
                                                                  width=f.width, height=f.height, alt="Ornamento"),
                       "pages": []}
                registry.append(hit)
            hit["pages"].append(f.page)
            f.file = hit["fig"].file
            f.ink = None
        elif f.role == "illustration" and b.page < index_page:
            continue
        final.append(b)
        figures_used.append(f)
    blocks = defer_midsection_images(add_spread_headings(final))

    number_sections(blocks, report, expected_total)
    md_lines, _ = render_blocks(blocks, report)
    body = [f"# {stem}", ""]
    text = "\n".join(body + md_lines)
    text = re.sub(r"\n{3,}", "\n\n", text).strip() + "\n"
    md_path = out / f"{slug}.md"
    md_path.write_text(text, encoding="utf-8")

    # file di immagini non referenziati
    referenced = set(re.findall(r"\]\((images/[^)]+)\)", text))
    for p in (out / "images").rglob("*.*"):
        rel = p.relative_to(out).as_posix()
        if rel not in referenced and not p.name.startswith("_"):
            p.unlink()
    for d in (out / "images" / "ornaments",):
        if d.is_dir() and not any(d.iterdir()):
            d.rmdir()

    uniq_figs: dict[str, Figure] = {}
    for f in figures_used:
        if f.role != "ornament":
            uniq_figs.setdefault(f.file, f)
    for e in registry:
        uniq_figs.setdefault(e["fig"].file, e["fig"])
    sheets = make_contact_sheets([f for f in uniq_figs.values() if f.role not in ("cover", "dice")], out)

    write_report(out / "report.md", stem, args, blocks, report, expected_total, page_dice, results, uniq_figs,
                 registry, sheets, dropped_tail, left)
    print(f"\nFatto: {md_path}\nVerifiche: {out / 'report.md'}", file=sys.stderr)


def write_report(path, stem, args, blocks, report, expected_total, page_dice, results, figs, registry, sheets, dropped_tail, spreads):
    sec_nums = [b.number for b in blocks if b.kind == "section"]
    present = set(sec_nums)
    total = expected_total if expected_total is not None else max(present, default=0)
    missing = [n for n in range(1, total + 1) if n not in present]
    inbound = {n for _, n in report.links}
    orphans = sorted(present - inbound - {1})
    bad_dice = {p: d for p, d in page_dice.items() if d not in (0, 2)}
    L = [f"# Report di conversione: {stem}", ""]
    L += ["## Riepilogo", "",
          f"- paragrafi riconosciuti: {len(present)}/{total}; mancanti: {missing or 'nessuno'}",
          f"- riferimenti incrociati collegati: {len(report.links)}",
          f"- dadi rilevati: {sum(page_dice.values())} in {sum(1 for d in page_dice.values() if d)} pagine",
          f"- immagini: {sum(1 for f in figs.values() if f.role not in ('ornament', 'cover', 'spread', 'dice'))} illustrazioni, "
          f"{len(registry)} ornamenti distinti, doppie pagine ricucite: {sum(1 for f in figs.values() if f.role == 'spread')}",
          f"- pagine di catalogo/pubblicità scartate in coda: {dropped_tail or 'nessuna'}", ""]
    L += ["## Avvisi", ""] + ([f"- {w}" for w in report.warnings] or ["- nessuno"]) + [""]
    L += ["## Paragrafi senza riferimenti in ingresso", "",
          "Alcuni sono legittimi (raggiunti con calcoli o incantesimi); gli altri possono indicare un numero letto male.", "",
          ", ".join(map(str, orphans)) or "nessuno", ""]
    L += ["## Riferimenti «al N» non collegati (da controllare)", ""] + ([f"- {x}" for x in report.loose] or ["- nessuno"]) + [""]
    L += ["## Riferimenti a paragrafi senza destinazione", ""]
    L += ([f"- {source} → {target}" for source, target in sorted(report.missing_links)] or ["- nessuno"]) + [""]
    L += ["## Pagine con un numero anomalo di dadi (1 o più di 2)", "",
          ", ".join(f"p.{p} ({d})" for p, d in sorted(bad_dice.items())) or "nessuna", ""]
    L += ["## Operazioni su ogni immagine (crop / allineamento)", "",
          "Anteprime per il controllo visivo: " + ", ".join(f"`{s}`" for s in sheets), ""]
    for f in figs.values():
        extra = ""
        if f.role == "ornament":
            pages = next(e["pages"] for e in registry if e["fig"].file == f.file)
            extra = f" — usato in {len(pages)} pagine ({', '.join(map(str, pages[:12]))}{'…' if len(pages) > 12 else ''})"
        L += [f"### {f.file} ({f.role}, pagina PDF {f.page}){extra}", ""] + [f"- {o}" for o in f.ops] + [""]
    path.write_text("\n".join(L), encoding="utf-8")


if __name__ == "__main__":
    main()

