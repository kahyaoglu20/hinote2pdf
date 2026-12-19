"""Tests for hinote2pdf.  Run:  python -m unittest discover -s tests"""
import os
import struct
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from pypdf import PdfReader  # noqa: E402

from hinote2pdf import pdfout, pencilengine  # noqa: E402
from hinote2pdf.container import open_hinote  # noqa: E402

SAMPLE = os.path.join(ROOT, "examples", "sample.hinote")


class _Page:
    def __init__(self, ratio, thumbnail_file=None):
        self.ratio, self.thumbnail_file = ratio, thumbnail_file


class _Note:
    def __init__(self, files):
        self.files = files

    def read(self, name):
        return self.files[name]


def _jpeg_header(width, height):
    sof = struct.pack(">BHHB", 8, height, width, 3) + b"\x01\x11\x00" * 3
    return b"\xff\xd8\xff\xe0\x00\x04\x00\x00\xff\xc0" + struct.pack(">H", 2 + len(sof)) + sof + b"\xff\xd9"


class ConvertSample(unittest.TestCase):
    def test_sample_converts(self):
        note = open_hinote(SAMPLE)
        with tempfile.TemporaryDirectory() as tmp:
            for opts in (pdfout.Options(), pdfout.Options(annotations=True, embed_source=True),
                         pdfout.Options(smooth=False, layers=False, background=False, weight=1.3)):
                out = os.path.join(tmp, "out.pdf")
                pdfout.convert(note, out, opts)
                pdf = PdfReader(out)
                self.assertEqual(len(pdf.pages), 2)
                for page in pdf.pages:            # A4 portrait
                    self.assertAlmostEqual(float(page.mediabox.width), 595.276, places=1)
                    self.assertAlmostEqual(float(page.mediabox.height), 841.89, places=1)
                if opts.background:               # the imported page keeps its text
                    self.assertIn("Fourier", pdf.pages[0].extract_text())
                if opts.annotations:
                    self.assertTrue(len(pdf.pages[0]["/Annots"]) > 50)
        note.close()

    def test_strokes_parsed(self):
        note = open_hinote(SAMPLE)
        counts = [len(note.canvas(p).strokes) for p in note.pages]
        note.close()
        self.assertTrue(all(c > 100 for c in counts), counts)


class Options(unittest.TestCase):
    def test_hq_is_smaller_and_complete(self):
        note = open_hinote(SAMPLE)
        with tempfile.TemporaryDirectory() as tmp:
            sizes = {}
            for q in ("lossless", "hq"):
                out = os.path.join(tmp, q + ".pdf")
                pdfout.convert(note, out, pdfout.Options(quality=q))
                self.assertEqual(len(PdfReader(out).pages), 2)
                sizes[q] = os.path.getsize(out)
        note.close()
        self.assertLess(sizes["hq"], sizes["lossless"] * 0.6, sizes)

    def test_without_background_is_ink_only(self):
        note = open_hinote(SAMPLE)
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "ink.pdf")
            pdfout.convert(note, out, pdfout.Options(background=False))
            page = PdfReader(out).pages[0]
            self.assertNotIn("Fourier", page.extract_text())
            self.assertGreater(len(page.get_contents().get_data()), 10000)     # the ink is there
        note.close()


class BackgroundPDF(unittest.TestCase):
    def test_shared_resources_are_pruned_per_page(self):
        """A page must not drag in the images of a whole book through a shared dictionary."""
        import io
        from pypdf import PdfWriter
        from pypdf.generic import (DecodedStreamObject, DictionaryObject, NameObject,
                                   NumberObject)
        w = PdfWriter()
        images = DictionaryObject()
        for i in range(3):
            im = DecodedStreamObject()
            im.set_data(bytes([i * 80]) * 16)
            im.update({NameObject("/Type"): NameObject("/XObject"), NameObject("/Subtype"): NameObject("/Image"),
                       NameObject("/Width"): NumberObject(4), NameObject("/Height"): NumberObject(4),
                       NameObject("/ColorSpace"): NameObject("/DeviceGray"),
                       NameObject("/BitsPerComponent"): NumberObject(8)})
            images[NameObject("/Im%d" % i)] = w._add_object(im)
        shared = w._add_object(DictionaryObject({NameObject("/XObject"): images}))
        for i in range(3):
            page = w.add_blank_page(100, 100)
            page[NameObject("/Resources")] = shared
            c = DecodedStreamObject()
            c.set_data(b"q 50 0 0 50 10 10 cm /Im%d Do Q" % i)
            page[NameObject("/Contents")] = w._add_object(c)
        buf = io.BytesIO()
        w.write(buf)
        reader = PdfReader(io.BytesIO(buf.getvalue()))
        page = reader.pages[1]
        used = pdfout._used_resources(page["/Resources"], page.get_contents().get_data(), reader)
        self.assertEqual(sorted(used["/XObject"].keys()), ["/Im1"])


class InkFile(unittest.TestCase):
    def test_empty_shape_registry(self):
        """A page without shapes may end with a shape registry that has no payload."""
        note = open_hinote(SAMPLE)
        data = bytearray(note.read(note.pages[1].ink_file))
        note.close()
        before = len(pencilengine.parse(bytes(data)).strokes)
        layer = struct.unpack_from(">I", data, 12)[0]
        shapes = len(data) - 48                   # 40-byte header + 8-byte payload
        self.assertEqual(struct.unpack_from(">I", data, shapes + 4)[0], 3)
        struct.pack_into(">I", data, layer + 12, struct.unpack_from(">I", data, layer + 12)[0] - 8)
        struct.pack_into(">I", data, shapes + 12, 0)
        canvas = pencilengine.parse(bytes(data[:-8]))
        self.assertEqual(len(canvas.strokes), before)
        self.assertEqual(canvas.shapes, [])


class Checksums(unittest.TestCase):
    def _note_bytes(self, content, hexdigest):
        import gzip
        import hashlib
        import io
        import json
        import zipfile
        name = "files/abc.png"
        md = {"customMdContents": [{
            "fileNameMdStr": hashlib.sha256(b"abc.png").hexdigest(),
            "fileMdStr": hexdigest,
        }]}
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(name, content)
            z.writestr("custom_md.jhinote", gzip.compress(json.dumps(md).encode()))
        return name, buf.getvalue()

    def test_uppercase_stored_hash_is_not_a_mismatch(self):
        import hashlib
        import io
        import zipfile
        from hinote2pdf import container
        content = b"not really a png"
        digest = hashlib.sha256(content).hexdigest().upper()
        name, data = self._note_bytes(content, digest)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            warnings = []
            container._verify_hashes(z, set(z.namelist()), {}, warnings)
        self.assertEqual(warnings, [])

    def test_real_mismatch_still_warns(self):
        import hashlib
        import io
        import zipfile
        from hinote2pdf import container
        content = b"not really a png"
        digest = hashlib.sha256(content).hexdigest().upper()
        name, data = self._note_bytes(b"changed", digest)
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            warnings = []
            container._verify_hashes(z, set(z.namelist()), {}, warnings)
        self.assertEqual(len(warnings), 1)
        self.assertIn(name, warnings[0])


def _make_hinote(path, page, files=None):
    """Write a minimal one-page .hinote archive for tests."""
    import gzip
    import json
    import zipfile
    note = {"customNoteContent": {"id": "note1", "noteTitle": "test", "pageRatio": 0.625,
                                  "pageOrientation": 0, "attachment": []}}
    pc = {"id": "page1", "pageNumber": 1, "pageRatio": 1.6, "pageOrientation": 0,
          "pageColor": -1, "background": "base1", "attachment": []}
    pc.update(page)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("note1.jhinote", gzip.compress(json.dumps(note).encode()))
        z.writestr("pages/page1.jhinote",
                   gzip.compress(json.dumps({"customNotePageContent": pc}).encode()))
        for name, data in (files or {}).items():
            z.writestr(name, data)


class PageElements(unittest.TestCase):
    def _png(self):
        import io
        from PIL import Image
        bio = io.BytesIO()
        Image.new("RGBA", (12, 8), (200, 30, 30, 160)).save(bio, format="PNG")
        return bio.getvalue()

    def test_inserted_image_is_embedded(self):
        el = {"id": "img1", "elementType": 1, "positionX": 0.1, "positionY": 0.2,
              "positionZ": 10, "width": 0.3, "height": 0.1, "angle": 0, "isDelete": 0,
              "filePath": "/data/user/0/com.huawei.hinote/files/image/pic.png"}
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "note.hinote")
            _make_hinote(src, {"pageElement": [el]}, {"files/pic.png": self._png()})
            out = os.path.join(tmp, "out.pdf")
            note = open_hinote(src)
            warnings = pdfout.convert(note, out, pdfout.Options(background=False))
            note.close()
            self.assertFalse([w for w in warnings if "inserted image" in w or "element" in w], warnings)
            page = PdfReader(out).pages[0]
            assert " Do " in page.get_contents().get_data().decode("latin-1")
            images = [o.get_object() for o in page["/Resources"]["/XObject"].values()
                      if o.get_object().get("/Subtype") == "/Image"]
            self.assertTrue(images)
            self.assertTrue(any("/SMask" in im for im in images))    # alpha preserved

    def test_typed_text_box_is_rendered(self):
        if pdfout._find_cjk_font() is None:
            self.skipTest("no Chinese font on this system")
        el = {"id": "txt1", "elementType": 0, "positionX": 0.1, "positionY": 0.4,
              "positionZ": 20, "width": 0.6, "height": 0.1, "angle": 0, "isDelete": 0,
              "contentText": "测试文本框",
              "html": '<note><element type="Text"><font color ="#FF000000">测试文本框</font></element></note>',
              "filePath": None, "scale": 0.5}
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "note.hinote")
            _make_hinote(src, {"pageElement": [el]})
            out = os.path.join(tmp, "out.pdf")
            note = open_hinote(src)
            warnings = pdfout.convert(note, out, pdfout.Options(background=False))
            note.close()
            self.assertFalse([w for w in warnings if "text" in w], warnings)
            page = PdfReader(out).pages[0]
            self.assertIn(" Do ", page.get_contents().get_data().decode("latin-1"))

    def test_deleted_element_is_ignored(self):
        el = {"id": "img1", "elementType": 1, "positionX": 0.1, "positionY": 0.2,
              "positionZ": 10, "width": 0.3, "height": 0.1, "angle": 0, "isDelete": 1,
              "filePath": "/data/user/0/com.huawei.hinote/files/image/missing.png"}
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "note.hinote")
            _make_hinote(src, {"pageElement": [el]})
            out = os.path.join(tmp, "out.pdf")
            note = open_hinote(src)
            warnings = pdfout.convert(note, out, pdfout.Options(background=False))
            note.close()
            self.assertFalse([w for w in warnings if "missing" in w], warnings)


class PaperTemplate(unittest.TestCase):
    def test_base6_dots_drawn_by_default_and_optional(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "note.hinote")
            _make_hinote(src, {"background": "base6"})
            note = open_hinote(src)
            on = os.path.join(tmp, "on.pdf")
            off = os.path.join(tmp, "off.pdf")
            pdfout.convert(note, on, pdfout.Options())
            pdfout.convert(note, off, pdfout.Options(template=False))
            note.close()
            on_ops = PdfReader(on).pages[0].get_contents().get_data()
            off_ops = PdfReader(off).pages[0].get_contents().get_data()
            self.assertGreater(len(on_ops), 10000)
            self.assertLess(len(off_ops), 1000)

    def test_unknown_template_warns(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = os.path.join(tmp, "note.hinote")
            _make_hinote(src, {"background": "base99"})
            out = os.path.join(tmp, "out.pdf")
            note = open_hinote(src)
            warnings = pdfout.convert(note, out, pdfout.Options())
            note.close()
            self.assertTrue(any("not supported" in w for w in warnings), warnings)


class PageRatio(unittest.TestCase):
    def test_ratio_read_from_preview(self):
        note = _Note({"t.jpg": _jpeg_header(763, 1080)})
        self.assertAlmostEqual(pdfout._page_ratio(note, _Page(0.70696, "t.jpg"), None), 1 / 0.70696)
        self.assertAlmostEqual(pdfout._page_ratio(note, _Page(1.41450, "t.jpg"), None), 1.41450)
        note = _Note({"t.jpg": _jpeg_header(1080, 763)})
        self.assertAlmostEqual(pdfout._page_ratio(note, _Page(1.41450, "t.jpg"), None), 1 / 1.41450)

    def test_ratio_from_ink_without_preview(self):
        pt = pencilengine.Point(500, 1300, 0, 0.5, 0, 0, 0.2, 4, 0)
        st = pencilengine.Stroke("u", 1, (0, 0, 0), 1, 1, 3, 0, 0, 0, 1, -1, 0, 0, 0, [pt])
        canvas = pencilengine.Canvas("c", 1000, 1000, [st])
        self.assertAlmostEqual(pdfout._page_ratio(_Note({}), _Page(0.70696), canvas), 1 / 0.70696)
        self.assertAlmostEqual(pdfout._page_ratio(_Note({}), _Page(1.41450), canvas), 1.41450)

    def test_ranges(self):
        self.assertEqual(pdfout._ranges([5, 1, 2, 3, 9, 10]), "1-3, 5, 9-10")


if __name__ == "__main__":
    unittest.main()
