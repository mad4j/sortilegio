import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

from adventure import Report
from pdf_to_markdown import (
    Block, Ctx, Figure, Line, PageResult, Word, add_spread_headings, build_blocks, dice_figure, process_page,
    render_blocks,
)


class PdfToMarkdownTests(unittest.TestCase):
    def test_dice_crop_preserves_both_faces_and_reuses_existing_image(self):
        ink = np.zeros((100, 120), dtype=bool)
        ink[80:90, 20:30] = True
        ink[81:91, 50:60] = True
        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            fig = dice_figure(ink, [(50, 81, 60, 91), (20, 80, 30, 90)], 7, 1, out)
            path = out / fig.file
            image = np.array(Image.open(path).convert("L"))
            self.assertEqual(image.shape, (19, 48))
            self.assertEqual((image == 0).sum(), 200)
            self.assertEqual(fig.alt, "Dadi (pagina 7 del PDF)")
            original = path.read_bytes()
            dice_figure(np.zeros_like(ink), [(50, 81, 60, 91), (20, 80, 30, 90)], 7, 1, out)
            self.assertEqual(path.read_bytes(), original)
            self.assertIsNone(dice_figure(ink, [], 7, 1, out))

    def test_index_titles_link_to_spread_headings(self):
        index = Block("index", rows=[["Mappa del territorio"], ["Foglio Avventura"]])
        map_image = Block("image", page=28, figure=Figure("spread", 28, 0, [], file="images/map.png"))
        sheet_image = Block("image", page=30, figure=Figure("spread", 30, 0, [], file="images/sheet.png"))
        blocks = add_spread_headings([index, map_image, sheet_image, Block("section", number=1)])
        self.assertEqual([b.kind for b in blocks], ["index", "h2", "image", "h2", "image", "section"])
        text = "\n".join(render_blocks(blocks, Report())[0])
        self.assertIn("[Mappa del territorio](#mappa-del-territorio)", text)
        self.assertIn("[Foglio Avventura](#foglio-avventura)", text)
        self.assertIn("## Mappa del territorio\n\n![]", text)
        self.assertIn("## Foglio Avventura\n\n![]", text)

    def test_does_not_guess_when_spread_count_differs(self):
        blocks = [
            Block("index", rows=[["Mappa"], ["Scheda"]]),
            Block("image", figure=Figure("spread", 1, 0, [])),
        ]
        self.assertEqual(add_spread_headings(blocks), blocks)

    def test_existing_heading_does_not_prevent_heading_for_other_spread(self):
        blocks = [
            Block("index", rows=[["Mappa"], ["Scheda"]]),
            Block("h2", text="Mappa"),
            Block("image", figure=Figure("spread", 1, 0, [])),
            Block("image", figure=Figure("spread", 3, 0, [])),
        ]
        result = add_spread_headings(blocks)
        self.assertEqual([b.text for b in result if b.kind == "h2"], ["Mappa", "Scheda"])
        self.assertEqual(result[-2].text, "Scheda")

    def test_illustration_caption_is_read_separately_and_rendered_under_the_image(self):
        gray = np.full((1500, 1100), 255, np.uint8)
        gray[30:1250, 30:1070] = 0
        for y, right in ((1280, 700), (1315, 500), (1400, 700)):
            for x in range(100, right, 20):
                gray[y:y + 25, x:x + 12] = 0

        def ocr(ctx, image, name, psm=None):
            if psm == 6:
                self.assertEqual(image[30, 100], 0)
                return [Word("(fi2. 3) Una didascalia", 100, 30, 700, 55, 90),
                        Word("su due righe", 100, 65, 500, 90, 90)]
            self.assertTrue((image[1280:1340] == 255).all())
            self.assertEqual(image[1400, 100], 0)
            return [Word("Il testo della pagina rimane separato.", 100, 1400, 700, 1425, 90)]

        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            ctx = Ctx("test.pdf", out, "", "ita", 4, out, False, set(), set())
            with (patch("pdf_to_markdown.thread_doc"), patch("pdf_to_markdown.load_page", return_value=(gray, None)),
                  patch("pdf_to_markdown.ocr_words", side_effect=ocr)):
                page = process_page(ctx, 30)
        blocks = build_blocks(page, {"adventure": True, "magic": False})
        self.assertEqual([block.kind for block in blocks], ["image", "para"])
        text = "\n".join(render_blocks(blocks, Report())[0])
        self.assertIn("![Illustrazione](images/p031-illustration.png)\n\n*(fig. 3) Una didascalia su due righe*", text)
        self.assertEqual(text.count("Una didascalia"), 1)
        self.assertIn("Il testo della pagina rimane separato.", text)

    def test_caption_reunites_illustration_fragments(self):
        gray = np.full((1500, 1100), 255, np.uint8)
        gray[100:550, 100:700] = 0
        gray[750:1000, 500:950] = 0
        for x in range(100, 700, 20):
            gray[1370:1395, x:x + 12] = 0

        with tempfile.TemporaryDirectory() as directory:
            out = Path(directory)
            ctx = Ctx("test.pdf", out, "", "ita", 4, out, False, set(), set())
            caption = [Word("(fig. 4) Una scena", 100, 230, 700, 255, 90)]
            with (patch("pdf_to_markdown.thread_doc"), patch("pdf_to_markdown.load_page", return_value=(gray, None)),
                  patch("pdf_to_markdown.ocr_words", return_value=caption)):
                page = process_page(ctx, 30)
            self.assertEqual([(f.role, f.caption) for f in page.figures], [("illustration", "(fig. 4) Una scena")])
            with Image.open(out / page.figures[0].file) as image:
                self.assertGreater(image.height, 850)

    def test_ocr_uses_number_before_reference_to_start_avventura_and_ignores_bonus(self):
        def line(text, y, x0=510, x1=590):
            return Line([Word(text, x0, y, x1, y + 20, 95)])

        page = PageResult(28, W=1100, H=1200, lines=[
            line("1. (fig. 1)", 70),
            line("Vai al 511 o al 999. Testo lungo per il margine.", 120, 60, 1040),
            line("+ 1", 200),
            line("511 g. 42)", 300),
            line("Torna al 1. Altro testo lungo per il margine.", 350, 60, 1040),
        ])
        report = Report()
        blocks = build_blocks(page, {"adventure": False, "magic": False})
        self.assertEqual([block.number for block in blocks if block.kind == "section"], [1, 511])
        text = "\n".join(render_blocks(blocks, report)[0])
        self.assertIn("### 1\n\n*(fig. 1)*", text)
        self.assertIn("Vai al [511](#511) o al 999.", text)
        self.assertIn("Torna al [1](#1).", text)
        self.assertEqual(report.missing_links, {(1, 999)})

    def test_recovers_final_heading_with_corrupted_figure_reference(self):
        page = PageResult(382, W=1110, H=1889, lines=[
            Line([Word("799", 504, 1180, 570, 1211, 91)]),
            Line([Word("Ora vai all’800 per continuare.", 33, 1232, 1043, 1276, 95)]),
            Line([Word("800", 423, 1499, 489, 1531, 81),
                  Word("zz", 553, 1510, 569, 1540, 0),
                  Word("41)", 589, 1499, 653, 1540, 28)]),
            Line([Word("Qui si conclude la tua avventura.", 33, 1551, 1044, 1589, 95)]),
        ])

        report = Report()
        blocks = build_blocks(page, {"adventure": True, "magic": False})
        text = "\n".join(render_blocks(blocks, report)[0])

        self.assertIn("Ora vai all’[800](#800) per continuare.", text)
        self.assertIn("### 800\n\n*(fig. 41)*\n\nQui si conclude la tua avventura.", text)
        self.assertEqual(report.missing_links, set())


if __name__ == "__main__":
    unittest.main()
