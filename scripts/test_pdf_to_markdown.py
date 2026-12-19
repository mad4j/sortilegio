import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

from pdf_to_markdown import Block, Figure, Report, add_spread_headings, dice_figure, render_blocks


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


if __name__ == "__main__":
    unittest.main()
