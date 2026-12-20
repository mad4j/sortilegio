"""Crea un progetto mdBook da uno o più volumi di pdf_to_markdown.py."""

import argparse
from collections import Counter
from dataclasses import dataclass
from difflib import SequenceMatcher
import itertools
import json
from pathlib import Path
import posixpath
import re
import shutil
import unicodedata
from urllib.parse import unquote
import warnings

from adventure import OCR_CAPTION, Report, link_number, linkify


START_PAGE = "inizio.md"
CHAPTERS = {
    "regole.md": "Introduzione",
    "avventura.md": "Avventura",
    "magia.md": "Libro della magia",
}
APPENDIX_PAGE = "appendice.md"
LABELS = {**CHAPTERS, APPENDIX_PAGE: "Appendice"}
COMMON_FOLDER = Path("regolamento")
COMMON_TITLE = "Introduzione"
COMMON_START_PAGE = "introduzione.md"
COMMON_PAGES = {"regole.md": "Regolamento", "magia.md": "Libro della magia"}
HEADING = re.compile(r"^(#{1,3}) ([^\n]+)$", re.MULTILINE)
ANCHOR_TAG = re.compile(r"[ \t]*\{#[^}\s]+\}")
ANCHORED_HEADING = re.compile(r"^#{1,3} [^\n]*\{#([^}\s]+)\}[ \t]*$", re.MULTILINE)
SECTION_START = re.compile(r"^(?=#{1,3} )", re.MULTILINE)
WORD = re.compile(r"\w+")
TABLE_ROW = re.compile(r"^\|.*$", re.MULTILINE)
IMAGE_TAG = re.compile(r"!\[(?P<alt>[^\]\n]*)\]\((?P<path>images/[^\s)]+)\)")
LINK_TARGET = re.compile(r"\]\([^)]*\)")
# Confusioni tipiche dell'OCR (1/l/| per i, 0 per o), ignorate nel confronto tra volumi.
OCR_CONFUSIONS = str.maketrans("1l|!0", "iiiio")
MAX_SECTION_RUN = 3
OCR_MARKER = re.compile(r"^(?P<kind>##|>|-)[ \t]+(?P<label>[^\n]+)$", re.MULTILINE)
NUMBERED_PARAGRAPH = re.compile(r"^### [0-9]{1,3}[ \t]*$", re.MULTILINE)
SPELL_TABLE = re.compile(
    r"^(?P<header>\|(?: [A-Z]{3} \|){2,}\n\|(?:---\|){2,}\n)"
    r"(?P<numbers>\|(?: [0-9]{3} \|){2,})$(?!\n\|)",
    re.MULTILINE,
)
FRAGMENT = re.compile(r"(?<!!)\]\(#([^\s)]+)\)")
IMAGE = re.compile(r"!\[[^\]\n]*\]\((images/[^\s)]+)\)")


def chapter_starts(text: str, headings: list[re.Match[str]]) -> tuple[int, int, int, int]:
    magic = [
        h.start() for h in headings
        if h.group(1) == "##" and h.group(2).strip().casefold() == "libro della magia"
    ]
    if len(magic) != 1:
        raise ValueError("Atteso un solo titolo «## Libro della magia».")

    end = magic[0]
    first = next(
        (h.start() for h in headings
         if h.start() < end and h.group(1) == "###" and h.group(2).strip() == "1"),
        None,
    )
    if first is None:
        # Nei volumi non numerati dall'OCR, il paragrafo 1 è rimasto unito alla didascalia.
        openings = [
            marker.start()
            for marker in OCR_MARKER.finditer(text, 0, end)
            if (caption := OCR_CAPTION.fullmatch(marker["label"].strip())) and caption["number"] == "1"
        ]
        if len(openings) != 1:
            raise ValueError("Inizio dell'avventura non riconosciuto o ambiguo prima del Libro della magia.")
        first = openings[0]

    previous = next((h for h in reversed(headings) if h.start() < first), None)
    if previous is not None and previous.group(1) == "##" and not text[previous.end():first].strip():
        first = previous.start()
    introductions = [
        h.start() for h in headings
        if h.start() < first and h.group(1) == "##" and h.group(2).strip().casefold() == "introduzione"
    ]
    if len(introductions) != 1 or not text[:introductions[0]].strip():
        raise ValueError("Atteso un solo titolo «## Introduzione» tra l'inizio del libro e l'avventura.")
    return 0, introductions[0], first, end


def link_spell_tables(text: str, src: int, targets: set[int], report: Report) -> str:
    def replace_table(match: re.Match[str]) -> str:
        codes, separator = match["header"].splitlines()
        numbers = match["numbers"]
        if codes.count("|") != separator.count("|") or codes.count("|") != numbers.count("|"):
            return match[0]
        return match["header"] + re.sub(r"[0-9]{3}", lambda m: link_number(m[0], src, targets, report), numbers)

    return SPELL_TABLE.sub(replace_table, text)


def restore_ocr_paragraphs(text: str, report: Report) -> str:
    candidates: list[tuple[int, re.Match[str], str | None]] = []
    for marker in OCR_MARKER.finditer(text):
        label = marker["label"].strip()
        if caption := OCR_CAPTION.fullmatch(label):
            candidates.append((int(caption["number"]), marker, caption["figure"]))
        elif marker["kind"] == ">" and re.fullmatch(r"[0-9]{1,3}", label):
            candidates.append((int(label), marker, None))
        elif marker["kind"] == ">" and re.fullmatch(r"[0-9]{1,2}%", label):
            candidates.append((int(label[:-1]) * 10, marker, None))

    # Il simbolo % vale 0 solo se i due paragrafi adiacenti confermano il numero.
    sections = [
        (number, marker, figure)
        for i, (number, marker, figure) in enumerate(candidates)
        if not marker["label"].strip().endswith("%")
        or (0 < i < len(candidates) - 1 and candidates[i - 1][0] == number - 1 and candidates[i + 1][0] == number + 1)
    ]
    numbers = [number for number, _, _ in sections]
    targets = set(numbers)
    if not numbers or numbers[0] != 1 or numbers != sorted(targets):
        raise ValueError("Numerazione OCR dei paragrafi ambigua.")
    missing = sorted(set(range(1, numbers[-1])) - targets)
    if missing:
        report.warn("Paragrafi senza intestazione: " + ", ".join(map(str, missing)))

    output = [text[:sections[0][1].start()]]
    ends = [marker.start() for _, marker, _ in sections[1:]] + [len(text)]
    for (number, marker, figure), end in zip(sections, ends):
        output.append(f"### {number}")
        if figure is not None:
            output.append(f"\n\n*(fig. {figure})*")
        body = linkify(text[marker.end():end], number, targets, report)
        output.append(link_spell_tables(body, number, targets, report))
    return "".join(output)


def anchor_book(text: str, *, source: Path | None = None) -> dict[str, str]:
    if not text.strip():
        raise ValueError("Il Markdown è vuoto.")
    starts = chapter_starts(text, list(HEADING.finditer(text)))
    pieces = {
        filename: text[start:end]
        for filename, start, end in zip((START_PAGE, *CHAPTERS), starts, (*starts[1:], len(text)))
    }
    if not NUMBERED_PARAGRAPH.search(pieces["avventura.md"]):
        report = Report()
        pieces["avventura.md"] = restore_ocr_paragraphs(pieces["avventura.md"], report)
        if report.missing_links:
            targets = sorted({number for _, number in report.missing_links})
            report.warn("Riferimenti senza destinazione lasciati come testo: " + ", ".join(map(str, targets)))
        if report.warnings:
            warnings.warn(f"{source or 'Avventura'}: {'; '.join(report.warnings)}", stacklevel=2)
    pieces["regole.md"], pieces["avventura.md"] = move_first_illustration(
        pieces["regole.md"], pieces["avventura.md"]
    )
    seen: Counter[str] = Counter()

    for filename, body in pieces.items():
        def assign_anchor(match: re.Match[str]) -> str:
            title = match.group(2).strip()
            # Riproduce gli ID generati dall'indice OCR, anche per titoli ripetuti.
            base = heading_id(title)
            if not base:
                return match.group(0)
            repeat = seen[base]
            seen[base] += 1
            anchor = f"{base}-{repeat}" if repeat else base
            return f"{match.group(1)} {title} {{#{anchor}}}"

        pieces[filename] = HEADING.sub(assign_anchor, body)

    anchors: dict[str, str] = {}
    for filename, body in pieces.items():
        for anchor in ANCHORED_HEADING.findall(body):
            if anchor in anchors:
                raise ValueError(f"ID di titolo ambiguo: #{anchor}")
            anchors[anchor] = filename
    missing = {unquote(link) for body in pieces.values() for link in FRAGMENT.findall(body)} - anchors.keys()
    if missing:
        raise ValueError("Link senza destinazione: " + ", ".join(f"#{link}" for link in sorted(missing)))
    return pieces


def move_first_illustration(rules: str, adventure: str) -> tuple[str, str]:
    paragraphs = list(re.finditer(r"\S(?:.*?\S)?(?=\n[ \t]*\n|\Z)", rules, re.S))
    illustrations = [
        i for i, paragraph in enumerate(paragraphs)
        if (image := IMAGE_TAG.fullmatch(paragraph[0].strip())) and image["alt"] == "Illustrazione"
    ]
    if not illustrations:
        return rules, adventure

    caption = re.compile(r"\*\(fig\.\s*\d+\).*?\*", re.S)
    captioned = [
        (i, i + 1) for i in illustrations
        if i + 1 < len(paragraphs) and caption.fullmatch(paragraphs[i + 1][0].strip())
    ]
    image_index, end_index = captioned[0] if captioned else (illustrations[0], illustrations[0])
    image = paragraphs[image_index]
    end = paragraphs[end_index]
    moved = rules[image.start():end.end()]
    rules = rules[:image.start()] + rules[end.end():]
    rules = re.sub(r"\n{3,}", "\n\n", rules)

    title = re.match(r"## [^\n]+", adventure)
    insertion = title.end() if title else 0
    adventure = adventure[:insertion] + "\n\n" + moved.strip() + "\n\n" + adventure[insertion:].lstrip()
    return rules, adventure


def heading_id(title: str) -> str:
    return re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")


def split_book(text: str, *, source: Path | None = None) -> dict[str, str]:
    pieces = anchor_book(text, source=source)
    routes = routes_for(pieces, Path())
    return {
        filename: route_links(body, Path(filename), routes).strip() + "\n"
        for filename, body in pieces.items()
    }


def routes_for(pieces: dict[str, str], folder: Path) -> dict[str, tuple[Path, str]]:
    return {
        anchor: (folder / filename, anchor)
        for filename, body in pieces.items()
        for anchor in ANCHORED_HEADING.findall(body)
    }


def route_links(text: str, page: Path, routes: dict[str, tuple[Path, str]]) -> str:
    def replace_link(match: re.Match[str]) -> str:
        old = unquote(match.group(1))
        target, anchor = routes[old]
        fragment = match.group(1) if anchor == old else anchor
        if target == page:
            return f"](#{fragment})"
        return f"]({posixpath.relpath(target.as_posix(), page.parent.as_posix())}#{fragment})"

    return FRAGMENT.sub(replace_link, text)


@dataclass
class Volume:
    title: str
    pieces: dict[str, str]
    images: dict[Path, Path]


def read_volume(source: Path) -> Volume:
    text = source.read_text(encoding="utf-8-sig")
    pieces = anchor_book(text, source=source)
    heading = HEADING.match(text.lstrip())
    title = heading.group(2).strip() if heading and heading.group(1) == "#" else source.stem

    images_root = (source.parent / "images").resolve()
    images: dict[Path, Path] = {}
    for image in sorted(set(IMAGE.findall(text))):
        relative = Path(unquote(image))
        original = (source.parent / relative).resolve()
        if ".." in relative.parts or not original.is_relative_to(images_root) or not original.is_file():
            raise ValueError(f"Immagine mancante o percorso non valido: {image}")
        images[relative] = original
    return Volume(title, pieces, images)


@dataclass
class Section:
    text: str
    words: list[str]
    prose: list[str]
    table: list[str]
    counts: Counter[str]
    anchors: list[str]


@dataclass
class Common:
    # pagina comune -> (volume da cui proviene il testo, testo con ID rigenerati)
    pages: dict[str, list[tuple[int, str]]]
    # per volume: ID originale -> (pagina comune, nuovo ID)
    moved: list[dict[str, tuple[str, str]]]


def words_of(text: str) -> list[str]:
    plain = ANCHOR_TAG.sub(" ", LINK_TARGET.sub(" ", IMAGE_TAG.sub(" ", text)))
    decomposed = unicodedata.normalize("NFD", plain.casefold())
    return WORD.findall("".join(char for char in decomposed if not unicodedata.combining(char)))


def make_section(text: str) -> Section:
    table = "\n".join(TABLE_ROW.findall(text))
    words = words_of(text)
    return Section(
        text, words, words_of(TABLE_ROW.sub("", text)), words_of(table), Counter(words),
        ANCHORED_HEADING.findall(text),
    )


def parse_sections(body: str) -> list[Section]:
    return [make_section(part) for part in SECTION_START.split(body) if part.strip()]


def word_differences(reference: list[str], candidate: list[str], *, tail_ok: bool = False) -> int:
    """Conta le parole davvero diverse, ignorando gli errori di OCR su singole parole."""
    differences = 0
    for op, i1, i2, j1, j2 in SequenceMatcher(None, reference, candidate, autojunk=False).get_opcodes():
        if op == "equal" or (tail_ok and i1 >= len(reference)):
            continue
        left, right = "".join(reference[i1:i2]), "".join(candidate[j1:j2])
        if left and right and SequenceMatcher(
            None, left.translate(OCR_CONFUSIONS), right.translate(OCR_CONFUSIONS)
        ).ratio() >= 0.7:
            continue
        differences += max(i2 - i1, j2 - j1)
    return differences


def match_difference(reference: Section, candidate: Section) -> int | None:
    """Differenze reali tra due versioni della stessa sezione, o None se sono sezioni diverse."""
    shorter = min(len(reference.words), len(candidate.words))
    if not shorter or sum((reference.counts & candidate.counts).values()) < 0.6 * shorter:
        return None
    # La versione candidata può proseguire oltre il riferimento (pubblicità in fondo al volume);
    # una tabella che l'OCR ha lasciato come figura in una sola versione non conta come differenza.
    differences = word_differences(reference.prose, candidate.prose, tail_ok=True)
    if reference.table and candidate.table:
        differences += word_differences(reference.table, candidate.table)
    return differences if differences <= round(0.02 * len(reference.words)) else None


def find_variant(reference: Section, sections: list[Section], free: set[int]) -> tuple[int, int, Section] | None:
    # Un titolo falso dell'OCR può spezzare una sezione: provo anche con sezioni consecutive.
    for length in range(1, MAX_SECTION_RUN + 1):
        best: tuple[int, int, Section] | None = None
        best_differences = 0
        for start in range(len(sections) - length + 1):
            if not free.issuperset(range(start, start + length)):
                continue
            parts = sections[start:start + length]
            candidate = parts[0] if length == 1 else make_section("".join(part.text for part in parts))
            differences = match_difference(reference, candidate)
            if differences is not None and (best is None or differences < best_differences):
                best, best_differences = (start, start + length, candidate), differences
        if best:
            return best
    return None


def extra_paragraphs(variant: Section, reference: Section) -> str:
    """Paragrafi e figure di una variante assenti nella versione comune."""
    alts = {match["alt"] for match in IMAGE_TAG.finditer(reference.text)}
    extras = []
    for paragraph in re.split(r"\n[ \t]*\n", variant.text.strip()):
        if paragraph.startswith("#"):
            paragraph = paragraph.partition("\n")[2].strip()
        words = make_section(paragraph).words
        if words:
            matched = sum(block.size for block in SequenceMatcher(
                None, words, reference.words, autojunk=False).get_matching_blocks())
            extra = matched < 0.5 * len(words)
        else:
            extra = any(
                "/ornaments/" not in image["path"] and image["alt"] not in alts
                for image in IMAGE_TAG.finditer(paragraph)
            )
        if extra:
            extras.append(paragraph)
    return "\n\n".join(extras)


def ocr_penalties(first: list[str], second: list[str]) -> tuple[float, int, int]:
    """Somiglianza e, per ciascuna versione, parole con cifre dove l'altra ha lettere (errori OCR)."""
    matcher = SequenceMatcher(None, first, second, autojunk=False)
    penalties = [0, 0]
    for op, i1, i2, j1, j2 in matcher.get_opcodes():
        if op != "replace" or i2 - i1 != j2 - j1:
            continue
        for left, right in zip(first[i1:i2], second[j1:j2]):
            if left.translate(OCR_CONFUSIONS) == right.translate(OCR_CONFUSIONS):
                penalties[0] += bool(re.search(r"[01]", left)) and not re.search(r"[01]", right)
                penalties[1] += bool(re.search(r"[01]", right)) and not re.search(r"[01]", left)
    return matcher.ratio(), penalties[0], penalties[1]


def choose_variant(variants: dict[int, tuple[int, int, Section]]) -> int:
    """Sceglie la versione più fedele: senza coda aggiuntiva, con meno errori OCR evidenti, poi più vicina alle altre."""
    noise = dict.fromkeys(variants, 0)
    closeness = dict.fromkeys(variants, 0.0)
    for a, b in itertools.combinations(variants, 2):
        ratio, first, second = ocr_penalties(variants[a][2].words, variants[b][2].words)
        noise[a] += first
        noise[b] += second
        closeness[a] += ratio
        closeness[b] += ratio
    shortest = min(len(section.words) for _, _, section in variants.values())
    return min(variants, key=lambda v: (
        variants[v][1] - variants[v][0] > 1,
        len(variants[v][2].words) > 1.2 * shortest,
        noise[v],
        -closeness[v],
        v,
    ))


def has_content(text: str) -> bool:
    return bool(re.sub(r"!\[[^\]\n]*\]\(images/ornaments/[^)]*\)", "", text).strip())


def extract_common(volumes: list[Volume]) -> Common | None:
    """Sposta in pagine comuni le sezioni identiche in tutti i volumi e lascia nei volumi il resto."""
    pages: dict[str, list[tuple[int, str]]] = {}
    moved: list[dict[str, tuple[str, str]]] = [{} for _ in volumes]
    leftovers: list[dict[str, str]] = [{} for _ in volumes]
    for filename in COMMON_PAGES:
        sections = [parse_sections(volume.pieces[filename]) for volume in volumes]
        free = [set(range(len(parts))) for parts in sections]
        replacements: list[dict[int, str]] = [{} for _ in volumes]
        found: list[tuple[int, str]] = []
        ids: Counter[str] = Counter()
        for index, parts in enumerate(sections):
            for position in sorted(free[index]):
                if position not in free[index] or not parts[position].words:
                    continue
                reference = parts[position]
                variants = {index: (position, position + 1, reference)}
                for other in range(len(volumes)):
                    if other == index:
                        continue
                    match = find_variant(reference, sections[other], free[other])
                    if match is None:
                        break
                    variants[other] = match
                else:
                    best = choose_variant(variants)
                    source = variants[best][2]
                    new_ids: list[str] = []

                    def assign_id(match: re.Match[str]) -> str:
                        title = ANCHOR_TAG.sub("", match[2]).strip()
                        base = heading_id(title)
                        if not base:
                            return f"{match[1]} {title}"
                        repeat = ids[base]
                        ids[base] += 1
                        new_ids.append(f"{base}-{repeat}" if repeat else base)
                        return f"{match[1]} {title} {{#{new_ids[-1]}}}"

                    found.append((best, HEADING.sub(assign_id, source.text).strip()))
                    for other, (start, end, variant) in variants.items():
                        free[other].difference_update(range(start, end))
                        replacements[other][start] = "" if other == best else extra_paragraphs(variant, source)
                        for k, old in enumerate(variant.anchors):
                            moved[other][old] = (filename, new_ids[min(k, len(new_ids) - 1)] if new_ids else "")
        if not found:
            continue
        pages[filename] = found
        for index, parts in enumerate(sections):
            kept = [
                replacements[index][i] if i in replacements[index] else part.text
                for i, part in enumerate(parts)
                if i in replacements[index] or i in free[index]
            ]
            leftovers[index][filename] = "\n\n".join(text.strip() for text in kept if text.strip())

    if not pages:
        return None
    for index, volume in enumerate(volumes):
        volume.pieces = {
            (APPENDIX_PAGE if filename == "magia.md" and filename in pages else filename):
                leftovers[index].get(filename, body)
            for filename, body in volume.pieces.items()
            if has_content(leftovers[index].get(filename, body))
        }
    return Common(pages, moved)


def namespace_images(text: str, volume: Volume, folder: str, images: dict[Path, Path]) -> str:
    """Le figure del regolamento restano nella cartella del volume da cui è stato scelto il testo."""
    def replace_image(match: re.Match[str]) -> str:
        relative = Path(unquote(match["path"]))
        images[COMMON_FOLDER / "images" / folder / relative.relative_to("images")] = volume.images[relative]
        return f"![{match['alt']}](images/{folder}/{match['path'].removeprefix('images/')})"

    return IMAGE_TAG.sub(replace_image, text)


def link_to_adventure(rules: str) -> str:
    link = "**[Inizia l'avventura](avventura.md)**\n\n"
    heading = HEADING.match(rules)
    if heading is None:
        return link + rules
    body = rules[heading.end():].lstrip("\n")
    return f"{heading[0]}\n\n{link}{body}"


def create_book(source: Path, output: Path) -> None:
    collection = source.is_dir()
    if collection:
        if output.resolve().is_relative_to(source.resolve()):
            raise ValueError("La destinazione deve essere esterna alla cartella dei Markdown.")
        sources = sorted(
            path for path in source.rglob("*.md") if path.name.casefold() != "report.md" and path.is_file()
        )
        if not sources:
            raise ValueError(f"Nessun volume Markdown in {source}.")
    else:
        sources = [source]

    entries: list[tuple[Path, Volume]] = []
    folders: set[str] = set()
    for markdown in sources:
        folder = Path()
        if collection:
            slug = re.sub(r"[^a-z0-9]+", "-", markdown.stem.lower()).strip("-")
            if not slug or slug in folders:
                raise ValueError(f"Nome di volume vuoto o ambiguo: {markdown}")
            folders.add(slug)
            folder = Path(slug)
        try:
            entries.append((folder, read_volume(markdown)))
        except (OSError, ValueError) as error:
            raise ValueError(f"{markdown}: {error}") from error

    volumes = [volume for _, volume in entries]
    common = extract_common(volumes) if len(volumes) > 1 else None
    route_table = []
    for index, (folder, volume) in enumerate(entries):
        routes = routes_for(volume.pieces, folder)
        if common:
            routes.update({
                old: (COMMON_FOLDER / page, new) for old, (page, new) in common.moved[index].items()
            })
        route_table.append(routes)

    title = "Sortilegio"
    summary = ["# Summary", ""]
    landing = [f"# {title}", ""]
    if collection:
        summary.extend([f"[{title}](volumi.md)", ""])
    chapters: dict[Path, str] = {}
    images: dict[Path, Path] = {}
    if common:
        pages = [(COMMON_FOLDER / filename, COMMON_PAGES[filename]) for filename in common.pages]
        intro = COMMON_FOLDER / COMMON_START_PAGE
        summary.append(f"- [{COMMON_TITLE}]({intro.as_posix()})")
        summary.extend(f"    - [{label}]({page.as_posix()})" for page, label in pages)
        landing.extend([f"## [{COMMON_TITLE}]({intro.as_posix()})", ""])
        landing.extend(f"- [{label}]({page.as_posix()})" for page, label in pages)
        landing.append("")
        chapters[intro] = "\n".join([
            f"# {COMMON_TITLE}", "", *(f"- [{label}]({page.name})" for page, label in pages),
        ]) + "\n"
        for filename, sections in common.pages.items():
            page = COMMON_FOLDER / filename
            parts = []
            for index, text in sections:
                folder, volume = entries[index]
                text = route_links(text, page, route_table[index])
                parts.append(namespace_images(text, volume, folder.name, images))
            body = "\n\n".join(parts)
            chapters[page] = (f"# {COMMON_PAGES[filename]}\n\n{body}" if filename == "regole.md" else body) + "\n"

    for index, (folder, volume) in enumerate(entries):
        volume_title = volume.title.removeprefix("Sortilegio - ")
        if not collection:
            title = volume_title
        toc_title = re.sub(r"^0\d+\s+-\s*", "", volume_title)
        toc_label = toc_title.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        start_path = (folder / START_PAGE).as_posix()
        volume_link = f"[{toc_label}]({start_path})"
        summary.append(f"- {volume_link}")
        if collection:
            landing.extend([f"## {volume_link}", ""])
        used: set[Path] = set()
        for filename, body in volume.pieces.items():
            relative = folder / filename
            body = route_links(body, relative, route_table[index]).strip() + "\n"
            used.update(Path(unquote(image)) for image in IMAGE.findall(body))
            chapters[relative] = link_to_adventure(body) if filename == "regole.md" else body
            if filename == START_PAGE:
                continue
            entry = f"- [{LABELS[filename]}]({relative.as_posix()})"
            summary.append(f"    {entry}")
            if collection:
                landing.append(entry)
        if collection:
            landing.append("")
        images.update((folder / relative, original) for relative, original in volume.images.items() if relative in used)

    if collection:
        chapters[Path("volumi.md")] = "\n".join(landing)
    output.mkdir(parents=True, exist_ok=False)
    src = output / "src"
    src.mkdir()
    for relative, body in chapters.items():
        destination = src / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(body, encoding="utf-8")
    (src / "SUMMARY.md").write_text("\n".join(summary).rstrip() + "\n", encoding="utf-8")
    for relative, original in images.items():
        destination = src / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, destination)

    (output / "book.toml").write_text(
        f'[book]\ntitle = {json.dumps(title, ensure_ascii=False)}\nlanguage = "it"\nsrc = "src"\n\n'
        '[build]\ncreate-missing = false\n\n[output.html]\n'
        'default-theme = "light"\npreferred-dark-theme = "light"\nadditional-js = ["dadi.js"]\n',
        encoding="utf-8",
    )
    theme = output / "theme"
    theme.mkdir()
    shutil.copyfile(Path(__file__).with_name("mdbook-head.hbs"), theme / "head.hbs")
    shutil.copyfile(Path(__file__).with_name("dadi.js"), output / "dadi.js")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("markdown", type=Path, help="cartella dei volumi Markdown o singolo file")
    parser.add_argument("-o", "--out", type=Path, help="cartella nuova (default: mdbook o <nome>-mdbook per un file)")
    args = parser.parse_args()
    source = args.markdown
    default = Path("mdbook") if source.is_dir() else source.with_name(f"{source.stem}-mdbook")
    output = args.out if args.out is not None else default
    try:
        create_book(source, output)
    except FileExistsError:
        parser.exit(1, f"Errore: la destinazione esiste già: {output}\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"Errore: {error}\n")
    print(f'Progetto creato. Anteprima: mdbook serve "{output}" --open')


if __name__ == "__main__":
    main()
