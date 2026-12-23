"""PDF files and pictures as text (pdf.py): pages with words, pages that are pictures, locked and broken files, and what
Windows recognised put together again. The PDFs here are written by hand; the recognition itself is replaced."""
from __future__ import annotations

import io
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import documents, pdf

LATIN = b"<</Type/Font/Subtype/Type1/BaseFont/Helvetica/Encoding/WinAnsiEncoding>>"


def chinese(encoding: str) -> bytes:
    """A font that is not in the file, as invoices have it."""
    return (b"<</Type/Font/Subtype/Type0/BaseFont/STSong-Light/Encoding/" + encoding.encode() + b"/DescendantFonts[<</Type/Font/Subtype/CIDFontType0"
            b"/BaseFont/STSong-Light/CIDSystemInfo<</Registry(Adobe)/Ordering(GB1)/Supplement 4>>/DW 1000>>]>>")


def made(*pages: list[tuple[int, int, str]], font: bytes = LATIN, codec: str = "latin-1") -> bytes:
    """A PDF with these words at these places (x, y from the top); an empty page is a picture to the reader."""
    objects = [b"<</Type/Catalog/Pages 2 0 R>>", b"<</Type/Pages/Count %d/Kids[%s]>>" % (len(pages), b" ".join(b"%d 0 R" % (4 + 2 * i) for i in range(len(pages)))), font]
    for i, words in enumerate(pages):
        body = b"BT " + b"".join(b"1 0 0 1 %d %d Tm /F1 10 Tf <%s> Tj " % (x, 800 - y, s.encode(codec).hex().encode()) for x, y, s in words) + b"ET"
        objects += [b"<</Type/Page/Parent 2 0 R/MediaBox[0 0 600 800]/Contents %d 0 R/Resources<</Font<</F1 3 0 R>>>>>>" % (5 + 2 * i),
                    b"<</Length %d>>stream\n%s\nendstream" % (len(body), body)]
    out, at = io.BytesIO(b"%PDF-1.7\n"), []
    out.seek(0, 2)
    for i, o in enumerate(objects, 1):
        at.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (i, o))
    start = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1) + b"".join(b"%010d 00000 n \n" % x for x in at)
              + b"trailer<</Size %d/Root 1 0 R>>\nstartxref\n%d\n%%%%EOF" % (len(objects) + 1, start))
    return out.getvalue()


def lines(*texts: str, x: int = 50) -> list[tuple[int, int, str]]:
    return [(x, 40 + 20 * i, t) for i, t in enumerate(texts)]


class ReadTests(unittest.TestCase):
    def test_pages_and_how_to_go_on(self):
        data = made(*[lines(f"Page {i} begins here", "and says a few things") for i in range(1, 6)])
        text, shown = pdf.read(data)
        self.assertTrue(text.startswith("共 5 页\n## 第 1 页\nPage 1 begins here\nand says a few things\n\n## 第 2 页"))
        self.assertNotIn("接着读", text)
        self.assertEqual(shown, [])
        for asked, there, gone in (("2", "Page 2", "Page 3"), ("第2-3页", "Page 3", "Page 4"), ("4-", "Page 5", "Page 3"), ("4 到 9", "Page 5", "Page 3")):
            text = pdf.read(data, asked)[0]
            self.assertIn(there, text)
            self.assertNotIn(gone, text)
        self.assertIn('接着读用 pages="3-"', pdf.read(data, "2")[0])
        self.assertIn('接着读用 pages="2-"', pdf.read(data, limit=10)[0])
        for bad, why in (("7", "只有 5 页"), ("第一页", "pages 写成")):
            with self.assertRaisesRegex(ValueError, why):
                pdf.read(data, bad)

    def test_chinese_in_a_font_that_is_not_in_the_file(self):
        for encoding, codec in (("UniGB-UCS2-H", "utf-16-be"), ("UniGB-UTF16-H", "utf-16-be"), ("GBK-EUC-H", "gbk")):
            text = pdf.read(made(lines("增值税电子普通发票", "购买方：杭州某某科技有限公司"), font=chinese(encoding), codec=codec))[0]
            self.assertIn("增值税电子普通发票\n购买方：杭州某某科技有限公司", text, encoding)

    def test_the_columns_of_a_table_stay_apart(self):
        rows = [[(50, 40 + 20 * i, a), (250, 40 + 20 * i, b), (400, 40 + 20 * i, c)] for i, (a, b, c) in enumerate(
            (("Date", "Amount", "Total"), ("2026-12-01", "1,280.50", "3,841.50"), ("2026-12-02", "99.90", "1,198.80"), ("2026-12-03", "12.00", "7.00")))]
        self.assertIn("2026-12-01    1,280.50    3,841.50", pdf.read(made([w for r in rows for w in r]))[0])

    def test_locked_and_broken_files_say_what_to_do(self):
        lib = pdf._pypdf()
        for user, why in (("123", "加了密码"), ("", "")):
            w = lib.PdfWriter(clone_from=io.BytesIO(made(lines("A secret page of words"))))
            w.encrypt(user, "owner", algorithm="RC4-128")
            out = io.BytesIO()
            w.write(out)
            if why:
                with self.assertRaisesRegex(pdf.Unreadable, why):
                    pdf.read(out.getvalue())
            else:  # only printing is forbidden: every reader opens it
                self.assertIn("A secret page", pdf.read(out.getvalue())[0])
        with self.assertRaisesRegex(pdf.Unreadable, "不是完整的 PDF"):
            pdf.read(b"%PDF-1.7\n1 0 obj\n<<>>\n")

    def test_letters_without_names_count_as_a_picture(self):
        for text, bad in (("普通的一段话，里面有 English 和 123。", False), ("Façade, naïve, déjà vu: a page of ordinary French words", False), ("Привет, это обычный русский текст", False),
                          ("]æh{,1LÿÙÌf/ºevkceQ[¹NNN VÛ", True), ("\ue001\ue002\ue003\ue004 abc", True), ("ԣ᠁ሴ඄ཉᄑ᪂ᇹྠඓΑЖ" * 3, True), ("(cid:12)(cid:44)" * 12, True)):
            self.assertEqual(pdf._garbled(text), bad, text)

    def test_the_library_is_our_copy_and_is_kept_under_its_own_name(self):
        self.assertEqual(Path(pdf._pypdf().__file__).parent, pdf.VENDORED)
        self.assertTrue((pdf.VENDORED / "LICENSE").is_file())


class PictureTests(unittest.TestCase):
    def test_pages_that_are_pictures_are_recognised_ten_at_a_time(self):
        data = made(lines("Page one has words"), *[[] for _ in range(12)])
        asked = []

        def recognise(path, pages, out):
            asked.append((pages, out is not None))
            if out:
                from PIL import Image
                for i in pages:
                    Image.new("RGB", (30, 40), "white").save(out / f"page-{i}.png")
            return {i: f"第 {i} 张扫描件" if i != 3 else "" for i in pages}
        with mock.patch.object(pdf, "_recognise", recognise):
            text, shown = pdf.read(data)
            self.assertEqual((asked, shown), ([(list(range(2, 12)), False)], []))
            self.assertIn("## 第 2 页\n（这一页是图，下面是认出来的字：数字、“一”和标点可能有错）\n第 2 张扫描件", text)
            self.assertIn("## 第 3 页\n（这一页是图，没有认出字）", text)
            self.assertIn('接着读用 pages="12-"', text)
            text, shown = pdf.read(data, "2-7", eyes=True)
            self.assertEqual(len(shown), pdf.SHOWN)
            self.assertTrue(shown[0].startswith("data:image/png;base64,"))
        with mock.patch.object(pdf, "_recognise", side_effect=pdf.Unreadable(pdf.NO_LANGUAGE)):
            text = pdf.read(data)[0]
        self.assertIn("Page one has words", text)
        self.assertIn("这台电脑没有装中文的文字识别", text)

    def test_what_windows_says_put_together_again(self):
        def said(*words: tuple[int, int, int, int, int, str]) -> str:
            return "LANGUAGE\tzh-Hans-CN\n" + "".join("1\t" + "\t".join(map(str, w)) + "\n" for w in words) + "DONE\t1\n"
        # a word per Chinese letter, an English line, and a row in two lines of its own
        told = said((0, 100, 50, 40, 40, "合"), (0, 142, 50, 40, 40, "同"), (0, 200, 52, 60, 36, "Total"), (0, 275, 52, 40, 36, "due"),
                    (1, 100, 120, 80, 40, "2026"), (1, 180, 120, 38, 40, "一"), (1, 218, 120, 40, 40, "12"), (2, 600, 122, 90, 40, "1，280．50"), (2, 700, 122, 30, 40, "％"))
        self.assertEqual(pdf.laid_out(told), {1: "合同Total due\n2026-12    1,280.50%"})
        self.assertEqual(pdf.laid_out("LANGUAGE\tzh\nDONE\t4\n"), {4: ""})
        self.assertEqual(pdf._numbers("18：05：33 7，00 3，5 1，280 0 0 9 8 7"), "18:05:33 7.00 3,5 1,280 00987")

    def test_two_columns_are_read_one_after_the_other(self):
        rows = [(100, 50 + 50 * i, 600, 40, f"左边第{i}行写着正文的内容很长") for i in range(8)] + [(900, 50 + 50 * i, 600, 40, f"右边第{i}行接着往下写的内容") for i in range(8)]
        text = pdf._rows(rows).splitlines()
        self.assertEqual((len(text), text[0][:2], text[7][:2], text[8][:2]), (16, "左边", "左边", "右边"))

    def test_nothing_is_started_while_testing(self):
        with self.assertRaises(pdf.Unreadable):
            pdf.recognised(Path("a.png"))


class DocumentTests(unittest.TestCase):
    def test_a_pdf_is_a_document_by_what_is_in_it(self):
        with tempfile.TemporaryDirectory() as t:
            f = Path(t, "发票.pdf")
            f.write_bytes(made(lines("Invoice 0098765 of today"), lines("the second page")))
            self.assertEqual(documents.kind(f), "pdf")
            found = list(pdf.pages_of(f, time.monotonic() + 10))
            self.assertEqual(found, [(1, "Invoice 0098765 of today"), (2, "the second page")])
            with self.assertRaises(TimeoutError):
                list(pdf.pages_of(f, 0))
            f.write_text("只是名字叫 pdf", "utf-8")
            self.assertEqual(documents.kind(f), "")
        with self.assertRaisesRegex(ValueError, "PDF 改不了"):
            documents.edited(Path("a.pdf"), b"%PDF-1.7", {"old_text": "a", "new_text": "b"})


if __name__ == "__main__":
    unittest.main()
