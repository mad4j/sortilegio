import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from adventure import Report
from pdf_to_markdown import (
    Block, Figure, Line, PageResult, Word, add_spread_headings, build_blocks, dice_figure, render_blocks,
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

    def test_ocr_uses_number_before_caption_to_start_avventura_and_ignores_bonus(self):
        def line(text, y, x0=510, x1=590):
            return Line([Word(text, x0, y, x1, y + 20, 95)])

        page = PageResult(28, W=1100, H=1200, lines=[
            line("1 (fig. 1)", 70),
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


if __name__ == "__main__":
    unittest.main()
