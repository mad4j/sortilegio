import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from markdown_to_mdbook import create_book, split_book


BOOK = """# Il ponte

## Indice

[Introduzione](#introduzione) · [L'avventura](#lavventura) · [Magia](#libro-della-magia)

## Introduzione

Consulta l'[indice](#indice).

## L'avventura

### 1

![Ponte](images/ponte.svg)

[Avanti](#2)

### 2

[Indietro](#1) · [Indice](#indice)

## Libro della magia

[Inizia](#1)
"""

OCR_BOOK = """# Sortilegio - Il bosco

## Indice

[Ingresso](#ingresso) · [Magia](#libro-della-magia)

## INTRODUZIONE

Istruzioni di prova.

## Ingresso

> 1 (fig. 1)

![Bosco](images/ponte.svg)

## Libro della magia

[Torna](#ingresso)
"""


class MarkdownToMdbookTests(unittest.TestCase):
    def test_moves_sections_shared_by_all_volumes_into_one_rulebook(self):
        combat = " ".join(f"parola{n}" for n in range(30))
        spell = "Crea un dardo di luce che si sprigiona dalla punta delle dita e colpisce il nemico " * 2
        advert = "Acquista anche gli altri libri della collana e scopri nuove avventure incredibili"

        def volume(title: str, rules: str, extra: str = "") -> str:
            return (
                f"# Sortilegio - {title}\n\n## Indice\n\n"
                "[Combattimenti](#combattimenti) · [Libra](#libra) · [Magia](#libro-della-magia) · [Zap](#zap)\n\n"
                f"## Introduzione\n\nBenvenuto in {title}.\n\n"
                f"## Combattimenti\n\n{rules}\n\n![Ornamento](images/ornaments/o.svg)\n\n{extra}"
                f"## Libra\n\nAiuto specifico di {title}.\n\n"
                "### 1\n\n[Avanti](#2)\n\n### 2\n\nFine.\n\n"
                f"## Libro della magia\n\nStudia le formule con cura e attenzione.\n\n### ZAP\n\n{spell}\n"
            )

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = root / "markdown"
            texts = {
                "01-ponte": volume("Il ponte", f"1 {combat}", f"{advert}\n\n"),
                "02-bosco": volume("Il bosco", f"I {combat}"),
            }
            for name, text in texts.items():
                (sources / name / "images" / "ornaments").mkdir(parents=True)
                (sources / name / f"{name}.md").write_text(text, encoding="utf-8")
                (sources / name / "images" / "ornaments" / "o.svg").write_text(name, encoding="utf-8")
            output = root / "lettore"

            create_book(sources, output)

            src = output / "src"
            self.assertEqual((src / "SUMMARY.md").read_text(encoding="utf-8").splitlines()[2:], [
                "[Sortilegio](volumi.md)",
                "",
                "- [Introduzione](regolamento/introduzione.md)",
                "    - [Regolamento](regolamento/regole.md)",
                "    - [Libro della magia](regolamento/magia.md)",
                "- [Il ponte](01-ponte/inizio.md)",
                "    - [Introduzione](01-ponte/regole.md)",
                "    - [Avventura](01-ponte/avventura.md)",
                "- [Il bosco](02-bosco/inizio.md)",
                "    - [Introduzione](02-bosco/regole.md)",
                "    - [Avventura](02-bosco/avventura.md)",
            ])
            rules = (src / "regolamento" / "regole.md").read_text(encoding="utf-8")
            self.assertEqual(rules.count("## Combattimenti {#combattimenti}"), 1)
            self.assertIn(f"I {combat}", rules)
            self.assertNotIn("Libra", rules)
            self.assertNotIn(advert, rules)
            self.assertIn("![Ornamento](images/02-bosco/ornaments/o.svg)", rules)
            self.assertEqual((src / "regolamento" / "images" / "02-bosco" / "ornaments" / "o.svg").read_text(), "02-bosco")
            magic = (src / "regolamento" / "magia.md").read_text(encoding="utf-8")
            self.assertIn("### ZAP {#zap}", magic)
            self.assertIn("## Libro della magia {#libro-della-magia}", magic)

            for name, title in (("01-ponte", "Il ponte"), ("02-bosco", "Il bosco")):
                volume_rules = (src / name / "regole.md").read_text(encoding="utf-8")
                self.assertIn(f"Benvenuto in {title}.", volume_rules)
                self.assertIn(f"Aiuto specifico di {title}.", volume_rules)
                self.assertNotIn(combat, volume_rules)
                self.assertFalse((src / name / "magia.md").exists())
                self.assertFalse((src / name / "appendice.md").exists())
                self.assertFalse((src / name / "images").exists())
                start = (src / name / "inizio.md").read_text(encoding="utf-8")
                self.assertIn("[Combattimenti](../regolamento/regole.md#combattimenti)", start)
                self.assertIn("[Magia](../regolamento/magia.md#libro-della-magia)", start)
                self.assertIn("[Zap](../regolamento/magia.md#zap)", start)
                self.assertIn("[Libra](regole.md#libra)", start)
            self.assertIn(advert, (src / "01-ponte" / "regole.md").read_text(encoding="utf-8"))
            landing = (src / "volumi.md").read_text(encoding="utf-8")
            self.assertTrue(landing.startswith(
                "# Sortilegio\n\n## [Introduzione](regolamento/introduzione.md)\n\n- [Regolamento](regolamento/regole.md)\n"
            ))
            self.assertEqual(
                (src / "regolamento" / "introduzione.md").read_text(encoding="utf-8"),
                "# Introduzione\n\n- [Regolamento](regole.md)\n- [Libro della magia](magia.md)\n",
            )

    def test_creates_book_start_and_three_chapters_with_links_and_assets(self):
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
            start = (src / "inizio.md").read_text(encoding="utf-8")
            rules = (src / "regole.md").read_text(encoding="utf-8")
            adventure = (src / "avventura.md").read_text(encoding="utf-8")
            magic = (src / "magia.md").read_text(encoding="utf-8")
            self.assertEqual(summary.splitlines()[2:], [
                "- [Il ponte](inizio.md)",
                "    - [Introduzione](regole.md)",
                "    - [Avventura](avventura.md)",
                "    - [Libro della magia](magia.md)",
            ])
            self.assertIn("(regole.md#introduzione)", start)
            self.assertIn("(avventura.md#lavventura)", start)
            self.assertIn("(magia.md#libro-della-magia)", start)
            self.assertTrue(rules.startswith("## Introduzione {#introduzione}\n"))
            self.assertIn("(inizio.md#indice)", rules)
            self.assertTrue(adventure.startswith("## L'avventura {#lavventura}"))
            self.assertIn("### 1 {#1}", adventure)
            self.assertIn("### 2 {#2}", adventure)
            self.assertIn("[Avanti](#2)", adventure)
            self.assertIn("(inizio.md#indice)", adventure)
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

    def test_rejects_missing_or_ambiguous_introduction(self):
        for heading in ("## Premessa", "## Introduzione\n\n## Introduzione"):
            with self.subTest(heading=heading):
                with self.assertRaisesRegex(ValueError, "un solo titolo .*Introduzione"):
                    split_book(BOOK.replace("## Introduzione", heading))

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
                "[Sortilegio](volumi.md)",
                "",
                "- [Il ponte](01-ponte/inizio.md)",
                "    - [Introduzione](01-ponte/regole.md)",
                "    - [Avventura](01-ponte/avventura.md)",
                "    - [Libro della magia](01-ponte/magia.md)",
                "- [Il bosco](02-bosco/inizio.md)",
                "    - [Introduzione](02-bosco/regole.md)",
                "    - [Avventura](02-bosco/avventura.md)",
                "    - [Libro della magia](02-bosco/magia.md)",
            ])
            start = (src / "01-ponte" / "inizio.md").read_text(encoding="utf-8")
            forest_start = (src / "02-bosco" / "inizio.md").read_text(encoding="utf-8")
            forest_adventure = (src / "02-bosco" / "avventura.md").read_text(encoding="utf-8")
            magic = (src / "02-bosco" / "magia.md").read_text(encoding="utf-8")
            self.assertIn("[Magia](magia.md#libro-della-magia)", start)
            self.assertIn("[Magia](magia.md#libro-della-magia)", forest_start)
            self.assertIn("[Ingresso](avventura.md#ingresso)", forest_start)
            self.assertTrue(forest_adventure.startswith("## Ingresso {#ingresso}"))
            self.assertIn("[Torna](avventura.md#ingresso)", magic)
            landing = (src / "volumi.md").read_text(encoding="utf-8")
            self.assertIn("## [Il ponte](01-ponte/inizio.md)\n\n- [Introduzione](01-ponte/regole.md)", landing)
            self.assertIn("## [Il bosco](02-bosco/inizio.md)\n\n- [Introduzione](02-bosco/regole.md)", landing)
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
        rules = "# Volume\n\n## Indice\n\n- 1\n\n## Introduzione\n\nRegole di prova.\n\n"
        for opening in ("- 1 — 1)", "> 1 fig 1)"):
            with self.subTest(opening=opening):
                chapters = split_book(f"{rules}{opening}\n\nTesto.\n\n## Libro della magia\n")
                self.assertEqual(tuple(chapters), ("inizio.md", "regole.md", "avventura.md", "magia.md"))
                self.assertIn("Regole di prova.", chapters["regole.md"])
                self.assertTrue(chapters["avventura.md"].startswith("### 1 {#1}\n\n*(fig. 1)*"))

    def test_moves_first_captioned_illustration_to_adventure(self):
        figures = (
            "![Illustrazione](images/frontispiece.png)\n\n"
            "![Illustrazione](images/figure-1.png)\n\n"
            "*(fig. 1) Didascalia della prima figura*\n\n"
        )
        chapters = split_book(BOOK.replace("## L'avventura", figures + "## L'avventura"))

        self.assertIn("![Illustrazione](images/frontispiece.png)", chapters["regole.md"])
        self.assertNotIn("figure-1.png", chapters["regole.md"])
        self.assertIn(
            "## L'avventura {#lavventura}\n\n"
            "![Illustrazione](images/figure-1.png)\n\n"
            "*(fig. 1) Didascalia della prima figura*\n\n"
            "### 1 {#1}",
            chapters["avventura.md"],
        )

    def test_moves_first_illustration_without_caption_to_adventure(self):
        figure = "![Illustrazione](images/first.png)\n\n"
        chapters = split_book(BOOK.replace("## L'avventura", figure + "## L'avventura"))

        self.assertNotIn("first.png", chapters["regole.md"])
        self.assertIn(
            "## L'avventura {#lavventura}\n\n![Illustrazione](images/first.png)\n\n### 1 {#1}",
            chapters["avventura.md"],
        )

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
    def test_build_exposes_all_three_chapters_for_each_volume(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            sources = root / "markdown"
            for index in range(1, 5):
                name = f"{index:02d}-volume"
                volume = sources / name
                (volume / "images").mkdir(parents=True)
                text = (
                    BOOK.replace("# Il ponte", "# Sortilegio - 01 - Volume 1").replace(
                        "## Indice", "![Copertina](images/ponte.svg)\n\n## Indice"
                    )
                    if index == 1
                    else OCR_BOOK.replace("Il bosco", f"{index:02d} - Volume {index}").replace(
                        "[Ingresso](#ingresso) · ", ""
                    )
                )
                (volume / f"{name}.md").write_text(text, encoding="utf-8")
                (volume / "images" / "ponte.svg").write_text("<svg/>", encoding="utf-8")
            output = root / "lettore"
            create_book(sources, output)

            subprocess.run(["mdbook", "build", str(output)], check=True, capture_output=True)

            site = output / "book"
            home = (site / "index.html").read_text(encoding="utf-8")
            self.assertIn('const default_light_theme = "light";', home)
            self.assertIn('const default_dark_theme = "light";', home)
            self.assertRegex(home, r"#theme-toggle,\s*#theme-list\s*\{\s*display:\s*none;")
            self.assertLess(home.index('localStorage.removeItem("mdbook-theme")'), home.index("const default_theme ="))
            toc = (site / "toc.html").read_text(encoding="utf-8")
            links = re.findall(r'<a href="([^"]+)"[^>]*>(?:<strong[^>]*>[^<]+</strong>\s*)?([^<]+)</a>', toc)
            expected = [("volumi.html", "Sortilegio")]
            self.assertNotIn('src="images/ponte.svg"', home)
            for index in range(1, 5):
                name = f"{index:02d}-volume"
                with self.subTest(volume=name):
                    volume_links = [
                        (f"{name}/inizio.html", f"Volume {index}"),
                        (f"{name}/regole.html", "Introduzione"),
                        (f"{name}/avventura.html", "Avventura"),
                        (f"{name}/magia.html", "Libro della magia"),
                    ]
                    expected.extend(volume_links)
                    self.assertNotIn(f"{index:02d} - ", toc)
                    self.assertNotIn(f"{index:02d} - ", home)
                    for path, label in volume_links:
                        self.assertIn(f'href="{path}">{label}</a>', home)
                        self.assertTrue((site / path).is_file())
                    chapter = site / name
                    rules = (chapter / "regole.html").read_text(encoding="utf-8")
                    self.assertRegex(rules, r'<main>\s*<h2 id="introduzione">')
                    self.assertIn('href="avventura.html">Inizia', rules)
                    self.assertIn('id="1"', (chapter / "avventura.html").read_text(encoding="utf-8"))
            self.assertEqual(links, expected)
            first = site / "01-volume" / "inizio.html"
            start = first.read_text(encoding="utf-8")
            self.assertIn('src="images/ponte.svg"', start)
            self.assertIn('href="regole.html#introduzione"', start)
            self.assertIn('href="avventura.html#lavventura"', start)
            self.assertTrue((first.parent / "images" / "ponte.svg").is_file())
