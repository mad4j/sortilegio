"""Crea un progetto mdBook da uno o più volumi di pdf_to_markdown.py."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shutil
from urllib.parse import unquote
import warnings

from adventure import OCR_CAPTION, Report, link_number, linkify


START_PAGE = "inizio.md"
CHAPTERS = {
    "regole.md": "Introduzione",
    "avventura.md": "Avventura",
    "magia.md": "Libro della magia",
}
HEADING = re.compile(r"^(#{1,3}) ([^\n]+)$", re.MULTILINE)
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


def split_book(text: str, *, source: Path | None = None) -> dict[str, str]:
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
    anchors: dict[str, str] = {}
    seen: Counter[str] = Counter()

    for filename, body in pieces.items():
        def assign_anchor(match: re.Match[str]) -> str:
            title = match.group(2).strip()
            # Riproduce gli ID generati dall'indice OCR, anche per titoli ripetuti.
            base = re.sub(r"[^\w\- ]", "", title.lower()).replace(" ", "-")
            if not base:
                return match.group(0)
            repeat = seen[base]
            seen[base] += 1
            anchor = f"{base}-{repeat}" if repeat else base
            if anchor in anchors:
                raise ValueError(f"ID di titolo ambiguo: #{anchor}")
            anchors[anchor] = filename
            return f"{match.group(1)} {title} {{#{anchor}}}"

        pieces[filename] = HEADING.sub(assign_anchor, body)

    missing = {unquote(link) for body in pieces.values() for link in FRAGMENT.findall(body)} - anchors.keys()
    if missing:
        raise ValueError("Link senza destinazione: " + ", ".join(f"#{link}" for link in sorted(missing)))

    for filename, body in pieces.items():
        def replace_link(match: re.Match[str]) -> str:
            target = anchors[unquote(match.group(1))]
            if target == filename:
                return match.group(0)
            return f"]({target}#{match.group(1)})"

        pieces[filename] = FRAGMENT.sub(replace_link, body).strip() + "\n"
    return pieces


def read_volume(source: Path) -> tuple[str, dict[str, str], dict[Path, Path]]:
    text = source.read_text(encoding="utf-8-sig")
    chapters = split_book(text, source=source)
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
    return title, chapters, images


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

    title = "Sortilegio"
    summary = ["# Summary", ""]
    landing = [f"# {title}", ""]
    if collection:
        summary.extend([f"[{title}](volumi.md)", ""])
    chapters: dict[Path, str] = {}
    images: dict[Path, Path] = {}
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
            volume_title, volume_chapters, volume_images = read_volume(markdown)
        except (OSError, ValueError) as error:
            raise ValueError(f"{markdown}: {error}") from error
        volume_title = volume_title.removeprefix("Sortilegio - ")
        if not collection:
            title = volume_title
        toc_title = re.sub(r"^0\d+\s+-\s*", "", volume_title)
        toc_label = toc_title.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
        start_path = (folder / START_PAGE).as_posix()
        volume_link = f"[{toc_label}]({start_path})"
        summary.append(f"- {volume_link}")
        if collection:
            landing.extend([f"## {volume_link}", ""])
        for filename, body in volume_chapters.items():
            relative = folder / filename
            chapters[relative] = link_to_adventure(body) if filename == "regole.md" else body
            if filename == START_PAGE:
                continue
            entry = f"- [{CHAPTERS[filename]}]({relative.as_posix()})"
            summary.append(f"    {entry}")
            if collection:
                landing.append(entry)
        if collection:
            landing.append("")
        images.update((folder / relative, original) for relative, original in volume_images.items())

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
