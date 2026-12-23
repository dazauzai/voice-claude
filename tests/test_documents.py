"""Word, Excel and PowerPoint files (documents.py, office*.py): what is read, what a new file holds, and that a change
touches only what it is about. The files here are made by hand, with the things real ones have: words split over several
runs, numbers Word counts, merged cells, comments, revisions, shared formulas."""
from __future__ import annotations

import io
import re
import tempfile
import unittest
import zipfile
from pathlib import Path

from voiceclaude import documents, office, office_edit, office_slides, session_store

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
A = ('xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
     'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


def rels(**targets: str) -> str:
    return "<Relationships>" + "".join(f'<Relationship Id="{i}" Type="{R}{t.split("|")[0]}" Target="{t.split("|")[1]}"/>'
                                       for i, t in targets.items()) + "</Relationships>"


def packed(parts: dict[str, str]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text)
    return out.getvalue()


def parts_of(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return {n: z.read(n) for n in z.namelist()}


def p(*runs: str, ppr: str = "") -> str:
    return f"<w:p>{f'<w:pPr>{ppr}</w:pPr>' if ppr else ''}" + "".join(r if r.startswith("<") else f"<w:r><w:t>{r}</w:t></w:r>" for r in runs) + "</w:p>"


def tc(text: str, props: str = "") -> str:
    return f"<w:tc><w:tcPr>{props}</w:tcPr>{p(text) if text else '<w:p/>'}</w:tc>"


LISTED = '<w:numPr><w:ilvl w:val="0"/><w:numId w:val="1"/></w:numPr>'
BOLD = "<w:r><w:rPr><w:b/></w:rPr><w:t>{}</w:t></w:r>"


def contract() -> bytes:
    """A contract as people make them."""
    body = (p("房屋租赁合同", ppr='<w:pStyle w:val="a3"/>') + p("甲方：", BOLD.format("张"), BOLD.format("三"), ppr="") + p("乙方：李四")
            + p("租金", "每月", BOLD.format("3000"), "元，", "按季支付。", ppr=LISTED) + p("租期一年。", ppr=LISTED)
            + '<w:tbl><w:tblPr/><w:tblGrid><w:gridCol/><w:gridCol/><w:gridCol/></w:tblGrid><w:tr>' + tc("项目", '<w:gridSpan w:val="2"/>') + tc("金额") + "</w:tr><w:tr>"
            + tc("房租", '<w:vMerge w:val="restart"/>') + tc("一月") + tc("3000") + "</w:tr><w:tr>" + tc("", "<w:vMerge/>") + tc("二月") + tc("3000") + "</w:tr></w:tbl>"
            + '<w:p><w:r><w:t>押金</w:t></w:r><w:r><w:commentReference w:id="0"/></w:r><w:del w:id="5" w:author="x"><w:r><w:delText>两千</w:delText></w:r></w:del>'
              '<w:ins w:id="6" w:author="x"><w:r><w:t>三千</w:t></w:r></w:ins></w:p>')
    return packed({
        "[Content_Types].xml": "<Types/>",
        "_rels/.rels": rels(rId1="officeDocument|word/document.xml"),
        "word/document.xml": f"<w:document {W}><w:body>{body}<w:sectPr/></w:body></w:document>",
        "word/_rels/document.xml.rels": rels(a="styles|styles.xml", b="numbering|numbering.xml", c="comments|comments.xml", d="header|header1.xml"),
        "word/styles.xml": f'<w:styles {W}><w:style w:styleId="a3"><w:name w:val="Title"/></w:style></w:styles>',
        "word/numbering.xml": f'<w:numbering {W}><w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:start w:val="1"/><w:numFmt w:val="chineseCountingThousand"/>'
                              '<w:lvlText w:val="第%1条"/></w:lvl></w:abstractNum><w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num></w:numbering>',
        "word/comments.xml": f'<w:comments {W}><w:comment w:id="0" w:author="王五">{p("要不要写明退还时间？")}</w:comment></w:comments>',
        "word/header1.xml": f"<w:hdr {W}>{p('某某公司')}</w:hdr>",
        "word/media/seal.bin": "picture"})


def slides() -> bytes:
    def box(words: str, holder: str = "") -> str:
        ps = "".join(f'<a:p><a:r><a:rPr lang="zh-CN" b="1"/><a:t>{w}</a:t></a:r></a:p>' for w in words.split("\n"))
        return f'<p:sp><p:nvSpPr><p:nvPr>{f"<p:ph type={chr(34)}{holder}{chr(34)}/>" if holder else ""}</p:nvPr></p:nvSpPr><p:txBody>{ps}</p:txBody></p:sp>'
    return packed({
        "[Content_Types].xml": "<Types/>", "_rels/.rels": rels(rId1="officeDocument|ppt/presentation.xml"),
        "ppt/presentation.xml": f'<p:presentation {A}><p:sldIdLst><p:sldId id="256" r:id="s1"/><p:sldId id="257" r:id="s2"/></p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": rels(s1="slide|slides/slide1.xml", s2="slide|slides/slide2.xml"),
        "ppt/slides/slide1.xml": f"<p:sld {A}><p:cSld><p:spTree>{box('季度总结', 'title')}{box('收入 120 万' + chr(10) + '成本 80 万')}</p:spTree></p:cSld></p:sld>",
        "ppt/slides/_rels/slide1.xml.rels": rels(n="notesSlide|../notesSlides/notesSlide1.xml"),
        "ppt/slides/slide2.xml": f"<p:sld {A}><p:cSld><p:spTree>{box('谢谢', 'title')}</p:spTree></p:cSld></p:sld>",
        "ppt/notesSlides/notesSlide1.xml": f"<p:notes {A}><p:cSld><p:spTree>{box('先讲收入', 'body')}</p:spTree></p:cSld></p:notes>"})


def workbook(extra: str = "") -> bytes:
    """Two sheets: words kept once for all, a date, a percentage, formulas filled down (stored once), an order to work them out in."""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
    one = (f'<worksheet {ns}><dimension ref="A1:D4"/><sheetData><row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c><c r="C1"/><c r="D1" t="s"><v>2</v></c></row>'
           '<row r="2"><c r="A2" s="1"><v>45292</v></c><c r="B2" s="2"><v>100</v></c><c r="C2"><v>3</v></c><c r="D2"><f t="shared" ref="D2:D4" si="0">B2*$C$2</f><v>300</v></c></row>'
           '<row r="3"><c r="A3" s="1"><v>45293</v></c><c r="B3" s="2"><v>200</v></c><c r="D3"><f t="shared" si="0"/><v>600</v></c></row>'
           f'<row r="4"><c r="B4" s="3"><v>0.125</v></c><c r="D4"><f t="shared" si="0"/><v>0.375</v></c></row></sheetData>{extra}</worksheet>')
    return packed({
        "[Content_Types].xml": '<Types><Override PartName="/xl/calcChain.xml" ContentType="x"/></Types>', "_rels/.rels": rels(rId1="officeDocument|xl/workbook.xml"),
        "xl/workbook.xml": f'<workbook {ns}><sheets><sheet name="一月" sheetId="1" r:id="a"/><sheet name="汇 总" sheetId="2" r:id="b"/></sheets></workbook>',
        "xl/_rels/workbook.xml.rels": rels(a="worksheet|worksheets/sheet1.xml", b="worksheet|worksheets/sheet2.xml", c="sharedStrings|sharedStrings.xml",
                                           d="styles|styles.xml", e="calcChain|calcChain.xml"),
        "xl/sharedStrings.xml": f"<sst {ns}><si><t>日期</t></si><si><r><t>单</t></r><r><t>价</t></r></si><si><t>合计</t></si></sst>",
        "xl/styles.xml": f'<styleSheet {ns}><cellXfs count="4"><xf numFmtId="0"/><xf numFmtId="14" applyNumberFormat="1"/><xf numFmtId="4" fontId="1"/><xf numFmtId="10"/></cellXfs></styleSheet>',
        "xl/calcChain.xml": "<calcChain/>", "xl/worksheets/sheet1.xml": one,
        "xl/worksheets/sheet2.xml": f'<worksheet {ns}><sheetData><row r="1"><c r="A1"><f>SUM(一月!D2:D4)</f><v>900.375</v></c></row></sheetData></worksheet>'})


class ReadTests(unittest.TestCase):
    def test_a_word_file(self):
        text = office.read(contract())
        self.assertIn("# 房屋租赁合同\n甲方：张三\n乙方：李四\n第一条 租金每月3000元，按季支付。\n第二条 租期一年。", text)
        self.assertIn("| 项目 |  | 金额 |\n| --- | --- | --- |\n| 房租 | 一月 | 3000 |\n|  | 二月 | 3000 |", text)
        self.assertIn("押金[批注1]三千\n", text)  # as it is with the revisions accepted
        self.assertIn("批注1（王五）：要不要写明退还时间？", text)
        self.assertIn("页眉页脚：某某公司", text)
        self.assertIn("修订", text)

    def test_a_workbook(self):
        text = office.read(workbook())
        self.assertIn("## 表「一月」\n| 行 | A | B | C | D |\n| --- | --- | --- | --- | --- |\n| 1 | 日期 | 单价 |  | 合计 |\n| 2 | 2024-01-01 | 100 | 3 | 300 |", text)
        self.assertIn("| 4 |  | 12.5% |  | 0.375 |", text)
        self.assertIn("公式：D2 =B2*$C$2", text)
        self.assertIn("## 表「汇 总」", text)

    def test_slides(self):
        self.assertEqual(office.read(slides()), "## 第 1 页：季度总结\n收入 120 万\n成本 80 万\n备注：先讲收入\n\n## 第 2 页：谢谢\n")

    def test_what_cannot_be_read_says_what_to_do(self):
        old = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 600
        with tempfile.TemporaryDirectory() as t:
            for name, data, words in (("a.doc", old, ".docx"), ("a.et", old, ".xlsx"), ("a.docx", old + "EncryptedPackage".encode("utf-16-le"), "密码"),
                                      ("b.docx", contract()[:300], "不是完整的")):
                f = Path(t, name)
                f.write_bytes(data)
                with self.assertRaises(documents.Unreadable) as e:
                    documents.text(f)
                self.assertIn(words, str(e.exception))
            page = Path(t, "导出.xls")  # what many websites call Excel
            page.write_text("<html><table><tr><td>1</td></tr></table></html>", "utf-8")
            self.assertEqual(documents.kind(page), "")

    def test_numbers_as_chinese_offices_write_them(self):
        self.assertEqual([office.chinese_number(n) for n in (1, 10, 11, 20, 105, 110, 1001, 1010)],
                         ["一", "十", "十一", "二十", "一百零五", "一百一十", "一千零一", "一千零一十"])


class MakeTests(unittest.TestCase):
    TEXT = """# 关于放假的通知

各部门：

现将放假安排通知如下，请**认真阅读**：

1. 时间：10 月 1 日至 7 日
2. 值班
   - 张三
   - 李四

| 日期 | 值班 |
| --- | ---: |
| 1 日 | 张三 \\| 王五 |

## 其他

```
代码 <a> & b
```
> 引用

![图](seal.png)
"""

    def test_a_word_file_reads_back_as_what_was_written(self):
        with tempfile.TemporaryDirectory() as t:
            from PIL import Image
            Image.new("RGB", (40, 20), "red").save(Path(t, "seal.png"))
            data = documents.made(Path(t, "通知.docx"), self.TEXT)
        text = office.read(data)
        for want in ("# 关于放假的通知", "各部门：", "请认真阅读：", "1. 时间：10 月 1 日至 7 日", "2. 值班", "  - 张三", "| 日期 | 值班 |", "| 1 日 | 张三 \\| 王五 |",
                     "# 其他", "代码 <a> & b", "引用", "[图]"):
            self.assertIn(want, text)
        parts = parts_of(data)
        self.assertIn("word/media/image1.png", parts)
        for name in parts:
            if name.endswith((".xml", ".rels")):
                office.ET.fromstring(parts[name])
        self.assertIn("<w:b/>", parts["word/document.xml"].decode())

    def test_blanks_to_fill_in_and_sizes_stay_as_they_are(self):
        for line in ("甲方：____________（盖章）　乙方：________", "尺寸 10*20*30 厘米", "____年__月__日", "文件名 a_b_c.txt"):
            self.assertIn(line, office.read(documents.made(Path("a.docx"), line)).splitlines(), line)
        data = documents.made(Path("a.docx"), "**加粗** *斜体* __也粗__ _也斜_")
        self.assertIn("加粗 斜体 也粗 也斜", office.read(data))
        xml = parts_of(data)["word/document.xml"].decode()
        self.assertEqual((xml.count("<w:b/>"), xml.count("<w:i/>")), (2, 2))

    def test_a_workbook_holds_numbers_dates_and_formulas(self):
        data = documents.made(Path("x.xlsx"), "# 销售\n| 日期 | 数量 | 单价 | 合计 | 占比 | 电话 |\n|---|---|---|---|---|---|\n"
                                              "| 2026-01-02 | 1,200 | ¥3.5 | =B2*C2 | 12.5% | 13800000000 |\n# 备注\n工号,姓名\n007,张三\n")
        text = office.read(data)
        self.assertIn("## 表「销售」", text)
        self.assertIn("| 2 | 2026-01-02 | 1200 | 3.5 | =B2*C2 | 12.5% | 13800000000 |", text)
        self.assertIn("## 表「备注」", text)
        self.assertIn("| 2 | 007 | 张三 |", text)  # a number that begins with 0 stays as it is
        sheet = parts_of(data)["xl/worksheets/sheet1.xml"].decode()
        self.assertRegex(sheet, r'<c r="B2" s="\d+"><v>1200</v>')
        self.assertRegex(sheet, r'<c r="F2" s="\d+" t="inlineStr">')
        self.assertIn('state="frozen"', sheet)

    def test_pictures_come_from_beside_the_file_and_never_from_key_files(self):
        with tempfile.TemporaryDirectory() as t:
            self.assertIsNone(documents._picture(Path(t), "none.png"))
            Path(t, "a.txt").write_text("x")
            self.assertIsNone(documents._picture(Path(t), "a.txt"))


class SlideTests(unittest.TestCase):
    def slides(self, text: str, folder: str = ".") -> tuple[list[str], dict[str, bytes]]:
        """The XML of the slides in their order, and all parts (each one well-formed, each link leading somewhere)."""
        parts = parts_of(documents.made(Path(folder, "x.pptx"), text))
        for name, data in parts.items():
            if name.endswith((".xml", ".rels")):
                office.ET.fromstring(data)
            if name.endswith(".rels"):
                base = Path(name).parent.parent
                for target in re.findall(r'Target="([^"]+)"(?! TargetMode)', data.decode()):
                    self.assertIn((base / target).as_posix() if ".." not in target else (base.parent / target[3:]).as_posix(), parts)
        n = sum(re.fullmatch(r"ppt/slides/slide\d+\.xml", x) is not None for x in parts)
        return [parts[f"ppt/slides/slide{i}.xml"].decode() for i in range(1, n + 1)], parts

    def test_a_cover_parts_points_and_what_the_speaker_says(self):
        slides, parts = self.slides("# 总结\n市场部\n\n## 要点\n- 收入 **1284** 万\n  - 上海\n\n备注：讲一分钟\n重点是收入\n\n# 第二部分\n\n## 链接\n见 [表](https://a.cn/x?a=1&b=2)\n")
        self.assertEqual(len(slides), 4)
        for x, layout in zip(range(1, 5), (1, 3, 2, 3)):
            self.assertIn(f"slideLayout{layout}.xml", parts[f"ppt/slides/_rels/slide{x}.xml.rels"].decode())
        self.assertIn('type="ctrTitle"', slides[0])
        self.assertIn(' b="1"', slides[1])
        self.assertIn('lvl="1"', slides[1])
        self.assertIn("讲一分钟", parts["ppt/notesSlides/notesSlide2.xml"].decode())
        self.assertIn("重点是收入", parts["ppt/notesSlides/notesSlide2.xml"].decode())
        self.assertIn("a=1&amp;b=2", parts["ppt/slides/_rels/slide4.xml.rels"].decode())
        text = office.read(documents.made(Path("x.pptx"), "# 总结\n\n## 要点\n- 甲\n  - 乙\n\n备注：说这个\n"))
        self.assertIn("## 第 2 页：要点\n甲\n  乙\n备注：说这个", text)

    def test_tables_pictures_and_groups_beside_each_other(self):
        with tempfile.TemporaryDirectory() as t:
            from PIL import Image
            Image.new("RGB", (400, 200), "red").save(Path(t, "图.png"))
            slides, parts = self.slides("## 表\n| 项目 | 金额 |\n|---|---:|\n| 甲 | 3 |\n\n## 图\n- 说明\n\n![样子](图.png)\n\n## 对比\n### 好\n- 快\n### 不好\n- 贵\n\n"
                                        "## 找不到\n![流程图](没有.png)\n", t)
        self.assertIn("<a:tbl>", slides[0])
        self.assertIn('algn="r"', slides[0])
        self.assertIn("ppt/media/image1.png", parts)
        self.assertIn('descr="样子"', slides[1])
        self.assertEqual(slides[2].count("<p:txBody>"), 4)  # the title, two groups, the number of the page
        self.assertIn("[流程图]", slides[3])

    def test_what_does_not_fit_goes_on_the_next_slide(self):
        rows = "\n".join(f"| {i} | 第 {i} 项，写得比较长的一段说明，要占去不少地方 |" for i in range(1, 41))
        slides, _ = self.slides(f"## 清单\n| 序号 | 内容 |\n|---|---|\n{rows}\n\n## 长文\n" + "\n".join(f"- 第 {i} 点：" + "很长的一句话" * 14 for i in range(1, 25)))
        titles = [re.search(r"<a:t>([^<]*)</a:t>", x)[1] for x in slides]
        self.assertGreater(len(slides), 4)
        self.assertEqual(titles[:2], ["清单", "清单（2）"])
        self.assertIn("长文（2）", titles)
        for i in range(1, 41):
            self.assertEqual(sum(f"第 {i} 项，" in x for x in slides), 1)
        for x, title in zip(slides, titles):
            if title.startswith("清单"):
                self.assertIn("<a:t>序号</a:t>", x)  # the header again on every page
                tall = int(re.search(r"<p:graphicFrame>.*?<a:ext cx=\"\d+\" cy=\"(\d+)\"", x)[1])
                self.assertLess(tall, office_slides._emu(office_slides.DOWN + 0.3))

    def test_numbers_go_on_after_words_in_between(self):
        slides, _ = self.slides("## 步骤\n1. 甲\n2. 乙\n   说明\n\n3. 丙\n4. 丁\n")
        self.assertEqual(re.findall(r'<a:buAutoNum type="arabicPeriod"([^/]*)/>', slides[0]), ["", "", ' startAt="3"', ' startAt="3"'])

    def test_colours_and_what_other_makers_of_slides_write_first(self):
        for text, colour in (("主题：红\n\n# 汇报\n", "8C1C13"), ("---\nmarp: true\ntheme: gaia\n---\n\n# 汇报\n", "1E3A5F"), ("# 汇报\n主题：红色的花\n", "1E3A5F")):
            slides, parts = self.slides(text)
            self.assertEqual(len(slides), 1, text)
            self.assertIn(f'<a:dk2><a:srgbClr val="{colour}"/>', parts["ppt/theme/theme1.xml"].decode())
        self.assertIn("主题：红色的花", slides[0])

    def test_every_slide_with_one_hash_and_lines_between_them(self):
        slides, _ = self.slides("# 第一页\n- 甲\n- 乙\n\n# 第二页\n- 丙\n")
        self.assertTrue(all('<p:ph idx="1"/>' in x for x in slides[:1]))
        self.assertEqual(len(self.slides("## 甲\n- 一\n\n---\n\n- 二\n\n---\n\n## 乙\n")[0]), 3)
        self.assertEqual(len(self.slides("")[0]), 1)
        code, _ = self.slides("## 码\n```\n# 不是标题\n## 也不是\n```\n")
        self.assertEqual(len(code), 1)


class EditTests(unittest.TestCase):
    def edited(self, data: bytes, old: str, new: str, **kw) -> tuple[str, dict[str, bytes]]:
        out = office_edit.edit_words(data, old, new, **kw)
        before, after = parts_of(data), parts_of(out)
        self.assertEqual(list(before), list(after))
        self.assertLessEqual(len([n for n in before if before[n] != after[n]]), 1)  # only the part with the words
        return office.read(out), after

    def test_words_split_over_runs_keep_their_looks(self):
        text, parts = self.edited(contract(), "租金每月3000元", "租金每月3500元")
        self.assertIn("第一条 租金每月3500元，按季支付。", text)
        xml = parts["word/document.xml"].decode()
        self.assertRegex(xml, r"<w:rPr><w:b/></w:rPr><w:t[^>]*>3500</w:t>")
        self.assertIn(BOLD.format("张") + BOLD.format("三"), xml)  # what was not named is as it was

    def test_what_the_reader_shows_can_be_given_back(self):
        """With the numbers Word counts, with several lines, and with a line more."""
        text, _ = self.edited(contract(), "第一条 租金每月3000元，按季支付。\n第二条 租期一年。", "第一条 租金每月3000元，按月支付。\n第二条 租期一年。\n第三条 不得转租。")
        self.assertIn("第一条 租金每月3000元，按月支付。\n第二条 租期一年。\n第三条 不得转租。", text)

    def test_rows_of_a_table(self):
        text, _ = self.edited(contract(), "|  | 二月 | 3000 |", "|  | 二月 | 2800 |\n|  | 三月 | 2800 |")
        self.assertIn("|  | 二月 | 2800 |\n|  | 三月 | 2800 |", text)
        text, _ = self.edited(contract(), "| 房租 | 一月 | 3000 |\n|  | 二月 | 3000 |", "| 房租 | 一月 | 3000 |")
        self.assertNotIn("二月", text)
        with self.assertRaisesRegex(ValueError, "3 格"):
            office_edit.edit_words(contract(), "| 房租 | 一月 | 3000 |", "| 房租 | 一月 |")

    def test_a_paragraph_taken_out_and_one_in_the_header(self):
        text, _ = self.edited(contract(), "乙方：李四", "")
        self.assertIn("甲方：张三\n第一条", text)
        text, parts = self.edited(contract(), "某某公司", "某某有限公司")
        self.assertIn("页眉页脚：某某有限公司", text)

    def test_a_template_copied_to_a_docx_opens_again_once_it_is_filled_in(self):
        template = office_edit.rezipped(documents.made(Path("a.docx"), "合同编号：____"), {
            "[Content_Types].xml": parts_of(documents.made(Path("a.docx"), "x"))["[Content_Types].xml"].decode().replace("document.main+xml", "template.main+xml")})
        change = {"old_text": "编号：____", "new_text": "编号：7"}
        for name, called in (("合同.docx", "wordprocessingml.document.main"), ("合同.dotx", "wordprocessingml.template.main")):
            after = documents.edited(Path(name), template, change)
            self.assertIn(called, parts_of(after)["[Content_Types].xml"].decode())
            self.assertIn("编号：7", office.read(after))

    def test_changes_marked_as_revisions(self):
        text, parts = self.edited(contract(), "乙方：李四", "乙方：李四光", track=True)
        self.assertIn("乙方：李四光", text)
        xml = parts["word/document.xml"].decode()
        self.assertRegex(xml, r'<w:ins w:id="\d+" w:author="voice-claude" w:date="[^"]+"><w:r><w:t[^>]*>光</w:t></w:r></w:ins>')
        ids = re.findall(r'<w:(?:ins|del) w:id="(\d+)"', xml)
        self.assertEqual(len(ids), len(set(ids)))

    def test_more_than_one_place(self):
        with self.assertRaisesRegex(ValueError, "有 3 处"):
            office_edit.edit_words(contract(), "3000", "3500")
        text, _ = self.edited(contract(), "3000", "3500", every=True)
        self.assertEqual((text.count("3500"), text.count("3000")), (3, 0))
        with self.assertRaisesRegex(ValueError, "最像的一段是：乙方：李四"):
            office_edit.edit_words(contract(), "乙方：李四四", "x")

    def test_slides(self):
        text, parts = self.edited(slides(), "成本 80 万", "成本 75 万\n利润 45 万")
        self.assertIn("收入 120 万\n成本 75 万\n利润 45 万\n备注：先讲收入", text)
        self.assertEqual(parts["ppt/slides/slide1.xml"].decode().count('b="1"'), 4)
        self.assertIn("备注：先讲成本", self.edited(slides(), "先讲收入", "先讲成本")[0])


class CellTests(unittest.TestCase):
    def test_cells_keep_their_looks_and_the_rest_its_formulas(self):
        out, notes = office_edit.edit_cells(workbook(), {"B2": "120.5", "D2": "300", "A4": "2024-01-05", "'汇 总'!A2": "小计", "F6": "=B2+1"})
        text, parts = office.read(out), parts_of(out)
        self.assertIn("| 2 | 2024-01-01 | 120.5 | 3 | 300 |", text)
        self.assertIn("| 4 | 2024-01-05 | 12.5% |", text)
        sheet = parts["xl/worksheets/sheet1.xml"].decode()
        self.assertIn('<c r="B2" s="2"><v>120.5</v></c>', sheet)
        self.assertIn('<c r="D3"><f>B3*$C$2</f></c>', sheet)  # was filled down from D2, which is a number now
        self.assertIn('<c r="D4"><f>B4*$C$2</f></c>', sheet)
        self.assertIn("小计", parts["xl/worksheets/sheet2.xml"].decode())
        self.assertNotIn("<v>900.375</v>", parts["xl/worksheets/sheet2.xml"].decode())  # a sum of before
        self.assertIn('fullCalcOnLoad="1"', parts["xl/workbook.xml"].decode())
        self.assertNotIn("xl/calcChain.xml", parts)
        self.assertNotIn("calcChain", parts["[Content_Types].xml"].decode() + parts["xl/_rels/workbook.xml.rels"].decode())
        self.assertEqual(len(notes), 1)

    def test_a_date_in_a_plain_cell_gets_the_look_of_one(self):
        text = office.read(office_edit.edit_cells(workbook(), {"C3": "2024-02-29", "C4": "5%", "D1": "", "C1": "'0012"})[0])
        self.assertIn("| 3 | 2024-01-02 | 200 | 2024-02-29 |", text)
        self.assertIn("| 4 |  | 12.5% | 5% |", text)
        self.assertIn("| 1 | 日期 | 单价 | 0012 |  |", text)

    def test_what_would_break_the_file_is_refused(self):
        for extra, ref, why in (('<sheetProtection sheet="1"/>', "B2", "保护"), ('<mergeCells><mergeCell ref="B2:C3"/></mergeCells>', "C3", "写到 B2"),
                                ("", "无!A1", "有：一月、汇 总"), ("", "ZZZZ1", "没有 ZZZZ1")):
            with self.assertRaisesRegex(ValueError, why):
                office_edit.edit_cells(workbook(extra), {ref: "1"})

    def test_cells_as_the_model_may_write_them(self):
        for cells in ({"B2": 7}, "B2=7", {"B2": "7"}):
            self.assertIn("| 7 |", office.read(documents.with_cells(Path("a.xlsx"), workbook(), cells)[0]))
        for cells in ({}, "", None, ["B2"]):
            with self.assertRaisesRegex(ValueError, "cells"):
                documents.with_cells(Path("a.xlsx"), workbook(), cells)

    def test_formulas_moved(self):
        self.assertEqual([office_edit.shift(f, 1, 2) for f in ("A1+$B$2", "SUM(A1:B2)", "'A1 表'!A1&\"A1\"", "LOG10(A1)")],
                         ["B3+$B$2", "SUM(B3:C4)", "'A1 表'!B3&\"A1\"", "LOG10(B3)"])


class ShownTests(unittest.TestCase):
    def test_what_changed_in_a_document_is_shown_in_words(self):
        with tempfile.TemporaryDirectory() as t:
            store, f = session_store.SessionStore("d", path=Path(t) / "d.json"), Path(t, "合同.docx")
            new = office_edit.edit_words(contract(), "租期一年", "租期两年")
            f.write_bytes(new)
            turn = store.begin_turn("改")
            rec = store.record_file_diff(turn["id"], str(f), contract(), new, existed=True)
            self.assertIn("-第二条 租期一年。\n+第二条 租期两年。", rec["diff"])
            self.assertTrue(store.rollback_turn()["ok"])
            self.assertEqual(f.read_bytes(), contract())


if __name__ == "__main__":
    unittest.main()
