"""WebP pages must survive the merged PDF export (PyMuPDF can't open WebP by itself).

Run from the repo root, with the backend requirements installed:

    python -m unittest discover tests
"""
import sys
import tempfile
import unittest
import uuid
from pathlib import Path

import fitz
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.services.pdf_service import PDFService  # noqa: E402

RED = (255, 0, 0)
BLUE = (0, 0, 255)
WHITE = (255, 255, 255)


def two_tone(mode="RGB", right=BLUE):
    """200x100 picture: left half red, right half `right`."""
    img = Image.new(mode, (200, 100), RED)
    img.paste(right, (100, 0, 200, 100))
    return img


class WebpPdfExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        (self.workspace / "uploads").mkdir()

    def add(self, img, ext, **save_args):
        name = f"{uuid.uuid4()}{ext}"
        img.save(self.workspace / "uploads" / name, **save_args)
        return name

    def export(self, *nodes):
        """Export (saved_name, rotation) pairs and return each page as a rendered picture."""
        path = PDFService.compile_pdf(
            self.workspace,
            [{"saved_name": name, "page_index": 0, "rotation": rotation} for name, rotation in nodes],
        )
        with fitz.open(path) as doc:
            pixmaps = [page.get_pixmap() for page in doc]
        return [Image.frombytes("RGB", (p.width, p.height), p.samples) for p in pixmaps]

    def assert_left_right(self, page, left, right):
        w, h = page.size
        self.assertEqual(page.getpixel((w // 4, h // 2)), left)
        self.assertEqual(page.getpixel((w * 3 // 4, h // 2)), right)

    def test_webp_page_matches_the_same_picture_as_png(self):
        webp = self.add(two_tone(), ".webp", lossless=True)
        png = self.add(two_tone(), ".png")
        webp_page, png_page = self.export((webp, 0), (png, 0))
        self.assert_left_right(webp_page, RED, BLUE)
        self.assertEqual(webp_page.size, png_page.size)
        self.assertEqual(webp_page.tobytes(), png_page.tobytes())

    def test_rotation_is_applied(self):
        webp = self.add(two_tone(), ".webp", lossless=True)
        upright, rotated = self.export((webp, 0), (webp, 90))
        self.assertEqual(rotated.size, upright.size[::-1])
        w, h = rotated.size
        self.assertEqual(rotated.getpixel((w // 2, h // 4)), RED)
        self.assertEqual(rotated.getpixel((w // 2, h * 3 // 4)), BLUE)

    def test_transparency_shows_the_white_page(self):
        webp = self.add(two_tone("RGBA", right=(0, 0, 0, 0)), ".webp", lossless=True)
        (page,) = self.export((webp, 0))
        self.assert_left_right(page, RED, WHITE)

    def test_animation_exports_its_first_frame(self):
        webp = self.add(
            two_tone(), ".webp", lossless=True, save_all=True, append_images=[Image.new("RGB", (200, 100), WHITE)]
        )
        pages = self.export((webp, 0))
        self.assertEqual(len(pages), 1)
        self.assert_left_right(pages[0], RED, BLUE)

    def test_webp_content_under_another_image_extension(self):
        # The upload check accepts any readable picture, whatever its extension says.
        name = self.add(two_tone(), ".jpg", format="WEBP", lossless=True)
        (page,) = self.export((name, 0))
        self.assert_left_right(page, RED, BLUE)


if __name__ == "__main__":
    unittest.main()
