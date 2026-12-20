import shutil
import subprocess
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

OCR_BOOK = """# Il bosco

## Regole

[Ingresso](#ingresso) · [Magia](#libro-della-magia)

## Ingresso

> 1 (fig. 1)

![Bosco](images/ponte.svg)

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
            for name, text in (("02-bosco", OCR_BOOK), ("01-ponte", BOOK)):
                volume = sources / name
                (volume / "images").mkdir(parents=True)
                (volume / f"{name}.md").write_text(text, encoding="utf-8")
                (volume / "images" / "ponte.svg").write_text(f"<svg id='{name}'/>", encoding="utf-8")
                (volume / "report.md").write_text("[Ignora](#mancante)", encoding="utf-8")

            create_book(sources, output)

            src = output / "src"
            summary = (src / "SUMMARY.md").read_text(encoding="utf-8")
            self.assertEqual(summary.splitlines()[2:], [
                "[Volumi](volumi.md)",
                "",
                "- [Il ponte](01-ponte/regole.md)",
                "    - [Avventura](01-ponte/avventura.md)",
                "    - [Libro della magia](01-ponte/magia.md)",
                "- [Il bosco](02-bosco/regole.md)",
                "    - [Avventura](02-bosco/avventura.md)",
                "    - [Libro della magia](02-bosco/magia.md)",
            ])
            rules = (src / "01-ponte" / "regole.md").read_text(encoding="utf-8")
            forest_rules = (src / "02-bosco" / "regole.md").read_text(encoding="utf-8")
            forest_adventure = (src / "02-bosco" / "avventura.md").read_text(encoding="utf-8")
            magic = (src / "02-bosco" / "magia.md").read_text(encoding="utf-8")
            self.assertIn("[Magia](magia.md#libro-della-magia)", rules)
            self.assertIn("[Magia](magia.md#libro-della-magia)", forest_rules)
            self.assertIn("[Ingresso](avventura.md#ingresso)", forest_rules)
            self.assertTrue(forest_adventure.startswith("## Ingresso {#ingresso}"))
            self.assertIn("[Torna](avventura.md#ingresso)", magic)
            self.assertIn("[Il ponte](01-ponte/regole.md)", (src / "volumi.md").read_text(encoding="utf-8"))
            self.assertFalse(list(src.rglob("report.md")))
            for name in ("01-ponte", "02-bosco"):
                image = src / name / "images" / "ponte.svg"
                self.assertEqual(image.read_text(encoding="utf-8"), f"<svg id='{name}'/>")

    def test_identifies_invalid_volume_without_creating_partial_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = root / "markdown"
            sources.mkdir()
            (sources / "01.md").write_text(BOOK.replace("![Ponte](images/ponte.svg)\n\n", ""), encoding="utf-8")
            (sources / "02.md").write_text(OCR_BOOK.replace("#ingresso)", "#99)"), encoding="utf-8")
            output = root / "lettore"

            with self.assertRaisesRegex(ValueError, r"02\.md: .*#99"):
                create_book(sources, output)
            self.assertFalse(output.exists())

    def test_splits_at_ocr_caption_without_adjacent_heading(self):
        rules = "# Volume\n\n## Indice\n\n- 1\n\nRegole di prova.\n\n"
        for opening in ("- 1 — 1)", "> 1 fig 1)"):
            with self.subTest(opening=opening):
                chapters = split_book(f"{rules}{opening}\n\nTesto.\n\n## Libro della magia\n")
                self.assertEqual(tuple(chapters), ("regole.md", "avventura.md", "magia.md"))
                self.assertIn("Regole di prova.", chapters["regole.md"])
                self.assertTrue(chapters["avventura.md"].startswith("### 1 {#1}\n\n*(fig. 1)*"))

    def test_rejects_missing_or_ambiguous_adventure_start(self):
        for marker in ("", "> 1 (fig. 1)\n\n> 1 fig 1)"):
            with self.subTest(marker=marker):
                with self.assertRaisesRegex(ValueError, "Inizio dell'avventura"):
                    split_book(OCR_BOOK.replace("> 1 (fig. 1)", marker))

    def test_legacy_paragraphs_get_anchors_and_only_existing_targets_get_links(self):
        markers = "\n\n".join([*(f"> {n}" for n in range(2, 10)), "> 1%", "## 11 g. 2)"])
        text = OCR_BOOK.replace(
            "![Bosco](images/ponte.svg)", f"Vai al 2 o al 10. Vai al 12.\n\n> 25%\n\n{markers}"
        )
        with self.assertWarnsRegex(UserWarning, "senza destinazione.*12"):
            adventure = split_book(text)["avventura.md"]
        self.assertIn("### 1 {#1}", adventure)
        self.assertIn("### 10 {#10}", adventure)
        self.assertIn("### 11 {#11}\n\n*(fig. 2)*", adventure)
        self.assertIn("Vai al [2](#2) o al [10](#10). Vai al 12.", adventure)
        self.assertIn("> 25%", adventure)

    def test_legacy_spell_table_links_paragraphs_but_leaves_other_tables_alone(self):
        text = OCR_BOOK.replace(
            "![Bosco](images/ponte.svg)",
            "| ABC | DEF |\n|---|---|\n| 001 | 002 |\n\n"
            "| ORO | Dadi |\n|---|---|\n| 001 | 002 |\n\n> 2",
        )
        adventure = split_book(text)["avventura.md"]
        self.assertIn("| ABC | DEF |\n|---|---|\n| [1](#1) | [2](#2) |", adventure)
        self.assertIn("| ORO | Dadi |\n|---|---|\n| 001 | 002 |", adventure)

    @unittest.skipUnless(shutil.which("mdbook"), "mdBook non installato")
    def test_build_resolves_first_volume_links_from_a_root_landing_page(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            volume = root / "markdown" / "ponte"
            (volume / "images").mkdir(parents=True)
            (volume / "ponte.md").write_text(
                BOOK.replace("## Indice", "![Copertina](images/ponte.svg)\n\n## Indice"), encoding="utf-8"
            )
            (volume / "images" / "ponte.svg").write_text("<svg/>", encoding="utf-8")
            output = root / "lettore"
            create_book(volume.parent, output)

            subprocess.run(["mdbook", "build", str(output)], check=True, capture_output=True)

            site = output / "book"
            home = (site / "index.html").read_text(encoding="utf-8")
            first = site / "ponte" / "regole.html"
            rules = first.read_text(encoding="utf-8")
            self.assertIn('href="ponte/regole.html"', home)
            self.assertNotIn('src="images/ponte.svg"', home)
            self.assertIn('src="images/ponte.svg"', rules)
            self.assertIn('href="avventura.html#lavventura"', rules)
            self.assertTrue((first.parent / "images" / "ponte.svg").is_file())
            self.assertTrue((first.parent / "avventura.html").is_file())
