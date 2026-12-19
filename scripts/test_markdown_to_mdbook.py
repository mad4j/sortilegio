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
