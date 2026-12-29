"""Markdown → 带图 docx（makedocx.py）"""
import os as _os, sys as _sys; _sys.path.insert(0, _os.path.dirname(_os.path.abspath(__file__)))
import _isolate  # noqa: E402,F401
import os
import struct
import tempfile
import unittest
import zipfile
import zlib

from odo import makedocx  # noqa: E402


def png(w, h):
    raw = b"".join(b"\x00" + b"\xff\x00\x80" * w for _ in range(h))
    ch = lambda t, d: struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xffffffff)  # noqa: E731
    return b"\x89PNG\r\n\x1a\n" + ch(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + ch(b"IDAT", zlib.compress(raw)) + ch(b"IEND", b"")


class MakeDocxTest(unittest.TestCase):
    def test_build_with_image_and_missing(self):
        d = tempfile.mkdtemp()
        open(os.path.join(d, "a.png"), "wb").write(png(1200, 600))
        md = "# 标题\n**加粗** 和 [链接](https://x.com)\n![镜头 1](a.png)\n- 一条\n1. 第一步\n![没有](b.png)\n"
        r = makedocx.build(md, os.path.join(d, "o.docx"), title="Brief", base_dir=d)
        self.assertEqual((r["images"], r["missing_images"]), (1, ["b.png"]))
        z = zipfile.ZipFile(r["path"])
        doc = z.read("word/document.xml").decode()
        self.assertIn("word/media/image1.png", z.namelist())
        self.assertIn('cx="5715000"', doc)   # 1200px 缩到 600px 版心
        self.assertIn("<w:b/>", doc)
        self.assertIn("链接（https://x.com）", doc)
        self.assertIn("［图：没有（没取到）］", doc)

    def test_image_size(self):
        self.assertEqual(makedocx.image_size(png(3, 2)), (3, 2, "png"))
        self.assertIsNone(makedocx.image_size(b"GIF89a"))


if __name__ == "__main__":
    unittest.main()
