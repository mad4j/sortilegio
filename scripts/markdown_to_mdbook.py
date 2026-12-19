"""Crea un progetto mdBook dal Markdown di pdf_to_markdown.py."""

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import shutil
from urllib.parse import unquote


CHAPTERS = (
    ("regole.md", "Regole e indice"),
    ("avventura.md", "Avventura"),
    ("magia.md", "Libro della magia"),
)
HEADING = re.compile(r"^(#{1,3}) ([^\n]+)$", re.MULTILINE)
FRAGMENT = re.compile(r"(?<!!)\]\(#([^\s)]+)\)")
IMAGE = re.compile(r"!\[[^\]\n]*\]\((images/[^\s)]+)\)")


def chapter_starts(text: str, headings: list[re.Match[str]]) -> tuple[int, int, int]:
    first = next(
        (i for i, h in enumerate(headings) if h.group(1) == "###" and h.group(2).strip() == "1"),
        None,
    )
    magic = [
        h.start() for h in headings
        if h.group(1) == "##" and h.group(2).strip().casefold() == "libro della magia"
    ]
    if first is None or len(magic) != 1 or headings[first].start() >= magic[0]:
        raise ValueError("Attesi il paragrafo «### 1» e, dopo l'avventura, «## Libro della magia».")

    start = headings[first].start()
    if first > 0:
        previous = headings[first - 1]
        if previous.group(1) == "##" and not text[previous.end():start].strip():
            start = previous.start()
    if not text[:start].strip():
        raise ValueError("Non ci sono regole o indice prima dell'avventura.")
    return 0, start, magic[0]


def split_book(text: str) -> dict[str, str]:
    headings = list(HEADING.finditer(text))
    starts = chapter_starts(text, headings)
    pieces = {
        filename: text[start:end]
        for (filename, _), start, end in zip(CHAPTERS, starts, (*starts[1:], len(text)))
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


def create_book(source: Path, output: Path) -> None:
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

    output.mkdir(parents=True, exist_ok=False)
    src = output / "src"
    src.mkdir()
    for filename, body in chapters.items():
        (src / filename).write_text(body, encoding="utf-8")
    summary = "# Indice\n\n" + "".join(f"- [{label}]({filename})\n" for filename, label in CHAPTERS)
    (src / "SUMMARY.md").write_text(summary, encoding="utf-8")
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
    parser.add_argument("markdown", type=Path, help="Markdown completo prodotto dal convertitore PDF")
    parser.add_argument("-o", "--out", type=Path, help="cartella nuova (default: <nome>-mdbook accanto al Markdown)")
    args = parser.parse_args()
    source = args.markdown
    output = args.out if args.out is not None else source.with_name(f"{source.stem}-mdbook")
    try:
        create_book(source, output)
    except FileExistsError:
        parser.exit(1, f"Errore: la destinazione esiste già: {output}\n")
    except (OSError, ValueError) as error:
        parser.exit(1, f"Errore: {error}\n")
    print(f'Progetto creato. Anteprima: mdbook serve "{output}" --open')


if __name__ == "__main__":
    main()
