"""Images whose Pillow mode cannot be written straight to PNG (CMYK, YCbCr,
LAB, 32-bit I/F, etc.) must survive thumbnails, PNG ZIP export, and merged PDF
export with correct dimensions and non-inverted colors.

Run from the repo root, with the backend requirements installed:

    python -m unittest discover tests
"""
import io
import sys
import tempfile
import unittest
import uuid
import zipfile
from pathlib import Path

import fitz
from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "backend"))

from app.services.pdf_service import PDFService  # noqa: E402

RED = (255, 0, 0)
BLUE = (0, 0, 255)
WHITE = (255, 255, 255)
BLACK = (0, 0, 0)


def two_tone_rgb(left=RED, right=BLUE, size=(400, 200)):
    w, h = size
    img = Image.new("RGB", size, left)
    img.paste(right, (w // 2, 0, w, h))
    return img


class ImageModesExportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        (self.workspace / "uploads").mkdir()
        (self.workspace / "thumbnails").mkdir()

    def add_image(self, img, ext, **save_args):
        name = f"{uuid.uuid4()}{ext}"
        path = self.workspace / "uploads" / name
        img.save(path, **save_args)
        return name, path

    def render_thumb(self, path):
        target = self.workspace / "thumbnails" / f"{path.name}_p0.png"
        out = PDFService.render_thumbnail(path, 0, target)
        self.assertTrue(out.exists())
        with Image.open(out) as im:
            self.assertEqual(im.format, "PNG")
            im.load()
            return im.copy()

    def export_zip(self, *nodes):
        zip_path = PDFService.compile_images_zip(
            self.workspace,
            [{"saved_name": name, "page_index": 0, "rotation": rot} for name, rot in nodes],
        )
        self.assertTrue(zip_path.exists())
        images = []
        with zipfile.ZipFile(zip_path) as zf:
            for member in sorted(zf.namelist()):
                with Image.open(io.BytesIO(zf.read(member))) as im:
                    im.load()
                    images.append(im.copy())
        return images

    def export_pdf(self, *nodes):
        pdf_path = PDFService.compile_pdf(
            self.workspace,
            [{"saved_name": name, "page_index": 0, "rotation": rot} for name, rot in nodes],
        )
        self.assertTrue(pdf_path.exists())
        with fitz.open(pdf_path) as doc:
            pixmaps = [page.get_pixmap() for page in doc]
        return [Image.frombytes("RGB", (p.width, p.height), p.samples) for p in pixmaps]

    def assert_red(self, rgb):
        r, g, b = rgb[:3]
        self.assertGreater(r, 180, f"expected reddish pixel, got {rgb}")
        self.assertLess(g, 80, f"expected reddish pixel, got {rgb}")
        self.assertLess(b, 80, f"expected reddish pixel, got {rgb}")

    def assert_blue(self, rgb):
        r, g, b = rgb[:3]
        self.assertGreater(b, 120, f"expected bluish pixel, got {rgb}")
        self.assertLess(r, 80, f"expected bluish pixel, got {rgb}")
        self.assertLess(g, 80, f"expected bluish pixel, got {rgb}")

    def test_cmyk_jpeg_with_adobe_marker_thumbnail_zip_and_pdf(self):
        cmyk = two_tone_rgb(RED, BLUE, (400, 200)).convert("CMYK")
        name, path = self.add_image(cmyk, ".jpg", format="JPEG", quality=95)

        with Image.open(path) as check:
            self.assertEqual(check.mode, "CMYK")
            self.assertIn("adobe", check.info)

        # 1. Thumbnail (resized from 400x200 to 300x150)
        thumb = self.render_thumb(path)
        self.assertEqual(thumb.size, (300, 150))
        thumb_rgb = thumb.convert("RGB")
        self.assert_red(thumb_rgb.getpixel((75, 75)))
        self.assert_blue(thumb_rgb.getpixel((225, 75)))

        # 2. PNG ZIP export (0 and 90 degrees clockwise)
        upright, rotated = self.export_zip((name, 0), (name, 90))
        self.assertEqual(upright.size, (400, 200))
        self.assert_red(upright.convert("RGB").getpixel((100, 100)))
        self.assert_blue(upright.convert("RGB").getpixel((300, 100)))

        self.assertEqual(rotated.size, (200, 400))
        self.assert_red(rotated.convert("RGB").getpixel((100, 100)))
        self.assert_blue(rotated.convert("RGB").getpixel((100, 300)))

        # 3. Merged PDF export (0 and 90 degrees clockwise)
        pdf_upright, pdf_rotated = self.export_pdf((name, 0), (name, 90))
        pw, ph = pdf_upright.size
        self.assertGreater(pw, ph)
        self.assert_red(pdf_upright.getpixel((pw // 4, ph // 2)))
        self.assert_blue(pdf_upright.getpixel((pw * 3 // 4, ph // 2)))

        self.assertEqual(pdf_rotated.size, (ph, pw))
        rw, rh = pdf_rotated.size
        self.assert_red(pdf_rotated.getpixel((rw // 2, rh // 4)))
        self.assert_blue(pdf_rotated.getpixel((rw // 2, rh * 3 // 4)))

    def test_cmyk_jpeg_polarity_not_inverted(self):
        cmyk = two_tone_rgb(WHITE, BLACK, (400, 200)).convert("CMYK")
        name, path = self.add_image(cmyk, ".jpg", format="JPEG", quality=95)

        thumb = self.render_thumb(path).convert("RGB")
        self.assertGreater(min(thumb.getpixel((75, 75))), 200)
        self.assertLess(max(thumb.getpixel((225, 75))), 60)

        (zipped,) = self.export_zip((name, 0))
        zipped_rgb = zipped.convert("RGB")
        self.assertGreater(min(zipped_rgb.getpixel((100, 100))), 200)
        self.assertLess(max(zipped_rgb.getpixel((300, 100))), 60)

        (pdf_page,) = self.export_pdf((name, 0))
        pw, ph = pdf_page.size
        self.assertGreater(min(pdf_page.getpixel((pw // 4, ph // 2))), 200)
        self.assertLess(max(pdf_page.getpixel((pw * 3 // 4, ph // 2))), 80)

    def test_ycbcr_mode_thumbnail_and_zip(self):
        ycbcr = two_tone_rgb(RED, BLUE, (400, 200)).convert("YCbCr")
        name, path = self.add_image(ycbcr, ".jpg", format="TIFF")
        with Image.open(path) as check:
            self.assertEqual(check.mode, "YCbCr")

        thumb = self.render_thumb(path)
        self.assertEqual(thumb.size, (300, 150))
        self.assert_red(thumb.convert("RGB").getpixel((75, 75)))
        self.assert_blue(thumb.convert("RGB").getpixel((225, 75)))

        (rotated,) = self.export_zip((name, 90))
        self.assertEqual(rotated.size, (200, 400))
        self.assert_red(rotated.convert("RGB").getpixel((100, 100)))
        self.assert_blue(rotated.convert("RGB").getpixel((100, 300)))

    def test_lab_mode_thumbnail_and_zip(self):
        # CIE LAB red: L*=53 (~136/255), a*=+80 (128+80=208), b*=+67 (128+67=195)
        lab = Image.new("LAB", (400, 200), (136, 208, 195))
        name, path = self.add_image(lab, ".jpg", format="TIFF")
        with Image.open(path) as check:
            self.assertEqual(check.mode, "LAB")

        thumb = self.render_thumb(path)
        self.assertEqual(thumb.size, (300, 150))
        self.assertEqual(thumb.mode, "RGB")
        self.assert_red(thumb.getpixel((150, 75)))

        (rotated,) = self.export_zip((name, 90))
        self.assertEqual(rotated.size, (200, 400))
        self.assertEqual(rotated.mode, "RGB")
        self.assert_red(rotated.getpixel((100, 200)))

    def test_32bit_int_and_float_modes_thumbnail_and_zip(self):
        for mode, val in (("I", 120), ("F", 120.0)):
            with self.subTest(mode=mode):
                img = Image.new(mode, (400, 200), val)
                name, path = self.add_image(img, ".png", format="TIFF")
                with Image.open(path) as check:
                    self.assertEqual(check.mode, mode)

                thumb = self.render_thumb(path)
                self.assertEqual(thumb.size, (300, 150))
                (zipped,) = self.export_zip((name, 90))
                self.assertEqual(zipped.size, (200, 400))

    def test_16bit_grayscale_png_preserves_tone(self):
        img16 = Image.new("I;16", (400, 200), 30000)
        name, path = self.add_image(img16, ".png", format="PNG")
        with Image.open(path) as check:
            self.assertEqual(check.mode, "I;16")

        thumb = self.render_thumb(path)
        self.assertEqual(thumb.size, (300, 150))
        # Ensure 16-bit mid-gray (30000/65535 ~= 117/255) is not clipped to 255
        if thumb.mode == "I;16":
            self.assertAlmostEqual(thumb.getpixel((150, 75)), 30000, delta=500)
        else:
            self.assertLess(thumb.convert("L").getpixel((150, 75)), 200)

        (rotated,) = self.export_zip((name, 90))
        self.assertEqual(rotated.size, (200, 400))
        (pdf_page,) = self.export_pdf((name, 0))
        pw, ph = pdf_page.size
        gray = pdf_page.getpixel((pw // 2, ph // 2))[0]
        self.assertTrue(90 < gray < 150, f"expected mid-gray in PDF, got {gray}")

    def test_rgba_transparency_preserved(self):
        rgba = Image.new("RGBA", (400, 200), (255, 0, 0, 128))
        name, path = self.add_image(rgba, ".png", format="PNG")

        thumb = self.render_thumb(path)
        self.assertEqual(thumb.mode, "RGBA")
        self.assertEqual(thumb.getpixel((150, 75))[3], 128)

        (zipped,) = self.export_zip((name, 0))
        self.assertEqual(zipped.mode, "RGBA")
        self.assertEqual(zipped.getpixel((200, 100))[3], 128)


if __name__ == "__main__":
    unittest.main()
