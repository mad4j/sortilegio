"""Crea un progetto mdBook da uno o più volumi di pdf_to_markdown.py."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shutil
from urllib.parse import unquote


CHAPTERS = {
    "testo.md": "Testo",
    "regole.md": "Regole e indice",
    "avventura.md": "Avventura",
    "magia.md": "Libro della magia",
}
HEADING = re.compile(r"^(#{1,3}) ([^\n]+)$", re.MULTILINE)
FRAGMENT = re.compile(r"(?<!!)\]\(#([^\s)]+)\)")
IMAGE = re.compile(r"!\[[^\]\n]*\]\((images/[^\s)]+)\)")


def chapter_starts(text: str, headings: list[re.Match[str]]) -> list[tuple[str, int]]:
    magic = [
        h.start() for h in headings
        if h.group(1) == "##" and h.group(2).strip().casefold() == "libro della magia"
    ]
    if len(magic) > 1:
        raise ValueError("Più di un titolo «## Libro della magia».")

    end = magic[0] if magic else len(text)
    first = next(
        (i for i, h in enumerate(headings)
         if h.start() < end and h.group(1) == "###" and h.group(2).strip() == "1"),
        None,
    )
    starts = [("testo.md", 0)]
    if first is not None:
        start = headings[first].start()
        if first > 0:
            previous = headings[first - 1]
            if previous.group(1) == "##" and not text[previous.end():start].strip():
                start = previous.start()
        starts = [("regole.md", 0), ("avventura.md", start)] if text[:start].strip() else [("avventura.md", 0)]
    if magic and text[:end].strip():
        starts.append(("magia.md", end))
    return starts


def split_book(text: str) -> dict[str, str]:
    if not text.strip():
        raise ValueError("Il Markdown è vuoto.")
    starts = chapter_starts(text, list(HEADING.finditer(text)))
    ends = [start for _, start in starts[1:]] + [len(text)]
    pieces = {
        filename: text[start:end]
        for (filename, start), end in zip(starts, ends)
    }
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

    missing = {unquote(link) for link in FRAGMENT.findall(text)} - anchors.keys()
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
    chapters = split_book(text)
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
        if not collection:
            title = volume_title
        for index, (filename, body) in enumerate(volume_chapters.items()):
            relative = folder / filename
            chapters[relative] = body
            label = volume_title if collection and index == 0 else CHAPTERS[filename]
            label = label.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")
            indent = "    " if collection and index > 0 else ""
            summary.append(f"{indent}- [{label}]({relative.as_posix()})")
        images.update((folder / relative, original) for relative, original in volume_images.items())

    output.mkdir(parents=True, exist_ok=False)
    src = output / "src"
    src.mkdir()
    for relative, body in chapters.items():
        destination = src / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(body, encoding="utf-8")
    (src / "SUMMARY.md").write_text("\n".join(summary) + "\n", encoding="utf-8")
    for relative, original in images.items():
        destination = src / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(original, destination)

    (output / "book.toml").write_text(
        f'[book]\ntitle = {json.dumps(title, ensure_ascii=False)}\nlanguage = "it"\nsrc = "src"\n\n'
        '[build]\ncreate-missing = false\n\n[output.html]\nadditional-js = ["dadi.js"]\n',
        encoding="utf-8",
    )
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
