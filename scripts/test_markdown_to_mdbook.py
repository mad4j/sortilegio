import tempfile
import unittest
from pathlib import Path

from markdown_to_mdbook import create_book, split_book


BOOK = """# Il ponte

## Indice

[L'avventura](#lavventura) · [Magia](#libro-della-magia)

## L'avventura

### 1

![Ponte](images/ponte.svg)

[Avanti](#2)

### 2

[Indietro](#1) · [Indice](#indice)

## Libro della magia

[Inizia](#1)
"""

UNNUMBERED_BOOK = """# Il bosco

## Ingresso

![Bosco](images/ponte.svg)

[Magia](#libro-della-magia)

## Libro della magia

[Torna](#ingresso)
"""


class MarkdownToMdbookTests(unittest.TestCase):
    def test_creates_three_chapters_with_working_link_targets_and_assets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "libro.md"
            source.write_text(BOOK, encoding="utf-8")
            images = root / "images"
            images.mkdir()
            (images / "ponte.svg").write_text("<svg/>", encoding="utf-8")
            (images / "non-usata.svg").write_text("<svg/>", encoding="utf-8")
            output = root / "lettore"

            create_book(source, output)

            src = output / "src"
            summary = (src / "SUMMARY.md").read_text(encoding="utf-8")
            rules = (src / "regole.md").read_text(encoding="utf-8")
            adventure = (src / "avventura.md").read_text(encoding="utf-8")
            magic = (src / "magia.md").read_text(encoding="utf-8")
            self.assertEqual(summary.splitlines()[2:], [
                "- [Regole e indice](regole.md)",
                "- [Avventura](avventura.md)",
                "- [Libro della magia](magia.md)",
            ])
            self.assertIn("(avventura.md#lavventura)", rules)
            self.assertIn("(magia.md#libro-della-magia)", rules)
            self.assertTrue(adventure.startswith("## L'avventura {#lavventura}"))
            self.assertIn("### 1 {#1}", adventure)
            self.assertIn("### 2 {#2}", adventure)
            self.assertIn("[Avanti](#2)", adventure)
            self.assertIn("(regole.md#indice)", adventure)
            self.assertIn("(avventura.md#1)", magic)
            self.assertEqual((src / "images" / "ponte.svg").read_text(encoding="utf-8"), "<svg/>")
            self.assertFalse((src / "images" / "non-usata.svg").exists())
            self.assertTrue((output / "dadi.js").is_file())
            self.assertEqual(source.read_text(encoding="utf-8"), BOOK)
            with self.assertRaises(FileExistsError):
                create_book(source, output)

    def test_rejects_missing_target(self):
        with self.assertRaisesRegex(ValueError, r"#99"):
            split_book(BOOK.replace("[Avanti](#2)", "[Avanti](#99)"))

    def test_rejects_missing_image_before_writing(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "libro.md"
            source.write_text(BOOK, encoding="utf-8")
            output = source.with_suffix("")
            with self.assertRaisesRegex(ValueError, "images/ponte.svg"):
                create_book(source, output)
            self.assertFalse(output.exists())

    def test_collects_volumes_with_independent_assets_and_anchors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = root / "markdown"
            output = root / "lettore"
            for name, text in (("02-bosco", UNNUMBERED_BOOK), ("01-ponte", BOOK)):
                volume = sources / name
                (volume / "images").mkdir(parents=True)
                (volume / f"{name}.md").write_text(text, encoding="utf-8")
                (volume / "images" / "ponte.svg").write_text(f"<svg id='{name}'/>", encoding="utf-8")
                (volume / "report.md").write_text("[Ignora](#mancante)", encoding="utf-8")

            create_book(sources, output)

            src = output / "src"
            summary = (src / "SUMMARY.md").read_text(encoding="utf-8")
            self.assertEqual(summary.splitlines()[2:], [
                "- [Il ponte](01-ponte/regole.md)",
                "    - [Avventura](01-ponte/avventura.md)",
                "    - [Libro della magia](01-ponte/magia.md)",
                "- [Il bosco](02-bosco/testo.md)",
                "    - [Libro della magia](02-bosco/magia.md)",
            ])
            rules = (src / "01-ponte" / "regole.md").read_text(encoding="utf-8")
            text = (src / "02-bosco" / "testo.md").read_text(encoding="utf-8")
            magic = (src / "02-bosco" / "magia.md").read_text(encoding="utf-8")
            self.assertIn("[Magia](magia.md#libro-della-magia)", rules)
            self.assertIn("[Magia](magia.md#libro-della-magia)", text)
            self.assertIn("[Torna](testo.md#ingresso)", magic)
            self.assertFalse(list(src.rglob("report.md")))
            for name in ("01-ponte", "02-bosco"):
                image = src / name / "images" / "ponte.svg"
                self.assertEqual(image.read_text(encoding="utf-8"), f"<svg id='{name}'/>")

    def test_identifies_invalid_volume_without_creating_partial_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = root / "markdown"
            sources.mkdir()
            (sources / "01.md").write_text("# Primo\n", encoding="utf-8")
            (sources / "02.md").write_text(UNNUMBERED_BOOK.replace("#ingresso)", "#99)"), encoding="utf-8")
            output = root / "lettore"

            with self.assertRaisesRegex(ValueError, r"02\.md: .*#99"):
                create_book(sources, output)
            self.assertFalse(output.exists())
