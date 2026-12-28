"""Word, Excel and PowerPoint files (documents.py, office*.py): what is read, what a new file holds, and that a change
touches only what it is about. The files here are made by hand, with the things real ones have: words split over several
runs, numbers Word counts, merged cells, comments, revisions, shared formulas."""
from __future__ import annotations

import io
import re
import tempfile
import unittest
import zipfile
from datetime import datetime
from pathlib import Path
from unittest import mock

from voiceclaude import documents, office, office_edit, office_make, office_slides, session_store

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


TICK = '<w:r><w:rPr><w:b/></w:rPr><w:sym w:font="Wingdings" w:char="F0{}"/></w:r>'
ART = '<x:dataModel xmlns:x="x"><x:pt><x:t>先申请</x:t></x:pt><x:pt/><x:pt><x:t>后</x:t><x:t>审批</x:t></x:pt></x:dataModel>'
DRAWN = '<w:r><w:drawing><x:relIds r:dm="d1"/></w:drawing></w:r>'


def with_drawings(body: str) -> bytes:
    return packed({"_rels/.rels": rels(rId1="officeDocument|word/document.xml"), "word/document.xml": f"<w:document {W} xmlns:x='x' xmlns:r='r'><w:body>{body}</w:body></w:document>",
                   "word/_rels/document.xml.rels": rels(d1="diagramData|diagrams/data1.xml"), "word/diagrams/data1.xml": ART})


def table_in_a_cell() -> bytes:
    inner = "<w:tbl>" + "".join(f"<w:tr>{tc(a)}{tc(b)}</w:tr>" for a, b in (("子甲", "1"), ("子乙", "2"))) + "</w:tbl>"
    return with_drawings(f"<w:tbl><w:tr>{tc('项目')}{tc('明细')}</w:tr><w:tr>{tc('一')}<w:tc>{p('共两项')}{inner}</w:tc></w:tr><w:tr>{tc('二')}{tc('无')}</w:tr></w:tbl>")


def with_feet() -> bytes:
    """Slides with the same words below each, and a SmartArt on the second."""
    foot = '<p:sp><p:nvSpPr><p:nvPr><p:ph type="ftr"/></p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>内部资料</a:t></a:r></a:p></p:txBody></p:sp></p:spTree>'
    parts = {n: b.decode() if n.endswith((".xml", ".rels")) else b for n, b in parts_of(slides()).items()}
    for n in (1, 2):
        parts[f"ppt/slides/slide{n}.xml"] = parts[f"ppt/slides/slide{n}.xml"].replace("</p:spTree>", foot)
    return packed(parts | {"ppt/slides/_rels/slide2.xml.rels": rels(d="diagramData|../diagrams/data1.xml"), "ppt/diagrams/data1.xml": ART})


def with_hours() -> bytes:
    """[h]:mm, [h]:mm:ss (the built-in one), a date, minutes, a time of the day; the last one is a plain number."""
    ns = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    cells = "".join(f'<row r="{r}"><c r="A{r}" s="{s}"><v>{v}</v></c></row>' for r, (s, v) in enumerate(((0, 2.25), (0, 0.5), (1, 1.0001), (0, -0.125), (2, 2.25), (3, 0.05), (4, 0.5), (5, 7)), 1))
    return packed(parts_of(workbook()) | {"xl/worksheets/sheet1.xml": f"<worksheet {ns}><sheetData>{cells}</sheetData></worksheet>",
        "xl/styles.xml": f'<styleSheet {ns}><numFmts><numFmt numFmtId="170" formatCode="[h]:mm"/><numFmt numFmtId="171" formatCode="[mm]:ss"/></numFmts><cellXfs>'
                         + "".join(f'<xf numFmtId="{n}"/>' for n in (170, 46, 14, 171, 20, 0)) + "</cellXfs></styleSheet>"})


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

    def test_signs_and_boxes_and_what_stands_in_a_cell(self):
        """A tick is a letter of a font of signs; boxes put together, and again for older programs; a table in a cell."""
        self.assertEqual(office.read(with_drawings(p("同意", TICK.format("FE"), " 不同意", TICK.format("A8")) + p("见", TICK.format("46")))).strip(), "同意☑ 不同意□\n见[符号 F046]")
        box = "<x:sp><w:txbxContent>{}</w:txbxContent></x:sp>"
        group = f"<x:grp>{box.format(p('总经理'))}<x:grp>{box.format(p('财务部'))}</x:grp>{box.format(p('人事部'))}</x:grp>"
        drawn = f"<w:r><x:AlternateContent><x:Choice><w:drawing>{group}</w:drawing></x:Choice><x:Fallback><w:pict>{group}</w:pict></x:Fallback></x:AlternateContent></w:r>"
        self.assertEqual(office.read(with_drawings(p("架构", drawn))).strip(), "架构[总经理 财务部 人事部]")
        self.assertEqual(office.read(with_drawings(p("流程", DRAWN))).strip(), "流程[先申请 后审批]")
        self.assertEqual(office.read(table_in_a_cell()).strip(), "| 项目 | 明细 |\n| --- | --- |\n| 一 | 共两项 子甲，1；子乙，2 |\n| 二 | 无 |")

    def test_hours_that_go_on_after_a_day(self):
        self.assertEqual(re.findall(r"^\| \d \| (\S[^|]*) \|$", office.read(with_hours()), re.M)[:8], ["54:00", "12:00", "24:00:09", "-3:00", "1900-01-02 06:00", "72:00", "12:00", "7"])

    def test_what_stands_below_every_slide_and_in_its_drawings(self):
        """Once, and not on each of them."""
        self.assertEqual(office.read(with_feet()), "## 第 1 页：季度总结\n收入 120 万\n成本 80 万\n备注：先讲收入\n\n## 第 2 页：谢谢\n先申请\n后审批\n\n每页下面的字：内部资料\n")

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


class ColumnTests(unittest.TestCase):
    """How wide the columns of a table in Word are: twips, of a character of 10.5 points 210, and 200 for the margins of a cell."""
    NEEDS = staticmethod(lambda words: 210 * len(words) + 200)

    def test_short_ones_beside_a_long_one(self):
        head, *rows = [["序号", "做什么", "谁", "什么时候", "录音里"], ["10", "预约消防检查，约不上的话，周三之前说一声，再找人去问" * 3, "没说", "今天下午", "01:01:12"]]
        got = office_make._columns([head, *rows], 8306)
        self.assertTrue(abs(sum(got) - 8306) < 5, got)
        for w, words in zip(got, ("序号", None, "没说", "什么时候", "录音里")):
            self.assertGreaterEqual(w, self.NEEDS(words or "字" * 20), words)

    def test_several_long_ones(self):
        got = office_make._columns([["编号", "原来的写法", "现在的写法", "为什么"], ["3", "字" * 60, "字" * 200, "字" * 22]], 8306)
        self.assertTrue(abs(sum(got) - 8306) < 5 and got[0] >= self.NEEDS("编号"), got)
        self.assertTrue(min(got[1:]) > 8306 / 8 and got[2] >= got[1] >= got[3], got)

    def test_room_for_all(self):
        self.assertEqual(office_make._columns([["一", "二"], ["甲", "乙"]], 8306), [4153, 4153])
        a, b = office_make._columns([["名称", "数量说明一下"], ["甲", "2"]], 8306)
        self.assertTrue(a < b and abs(a + b - 8306) < 3)

    def test_marks_do_not_count(self):
        plain, marked = (office_make._columns([["名称", "说明"], [x, "字" * 60]], 8306) for x in ("说明书", "**[说明书](https://example.com/a/very/long/address)**"))
        self.assertEqual(plain, marked)
        self.assertEqual(office_make._columns([["字" * 60, "一行<br>两行"]], 8306), office_make._columns([["字" * 60, "一行"]], 8306))
        self.assertEqual(office_make.bare("\\*星\\* 和 `代码`，![图](x.png)，~~旧~~ **粗 *斜* 完**"), "*星* 和 代码，图，旧 粗 斜 完")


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

    def test_made_once_more(self):
        """The time that is written in it makes no other document of it; a word does."""
        for name, words, others in (("x.docx", "# 通知\n\n放假", "# 通知\n\n放假。"), ("x.xlsx", "名字,数\n甲,1", "名字,数\n甲,2"), ("x.pptx", "# 一\n- 二", "# 一\n- 三")):
            with mock.patch.object(office_make, "datetime", mock.Mock(now=lambda tz: datetime(2026, 1, 1))):
                before = documents.made(Path(name), words)
            again = documents.made(Path(name), words)
            self.assertEqual((before == again, documents.same(before, again), documents.same(before, documents.made(Path(name), others))), (False, True, False), name)
        self.assertFalse(documents.same(b"", again) or documents.same(before[:90], again) or documents.same(before + b"x" * 90000, again[:-9]))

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

    def test_boxes_to_tick(self):
        """A sign stays a letter of its font: the one that is not named byte for byte, the one that is ticked now as the others are."""
        for body, old, new, shown in (
                (p("同意", TICK.format("FE"), " 不同意", TICK.format("A8")), "同意☑ 不同意□", "同意□ 不同意☑", "同意□ 不同意☑"),
                (p("同意", TICK.format("FE"), " 不同意", TICK.format("A8")), "□", "☑", "同意☑ 不同意☑"),
                (f"<w:tbl><w:tr>{tc('发票')}<w:tc>{p(TICK.format('FE'), '要 ', TICK.format('A8'), '不要')}</w:tc></w:tr></w:tbl>", "| 发票 | ☑要 □不要 |", "| 发票 | ☑要（专票） □不要 |", "| 发票 | ☑要（专票） □不要 |\n| --- | --- |")):
            text, parts = self.edited(with_drawings(body), old, new)
            self.assertEqual(text.strip(), shown)
            xml = parts["word/document.xml"].decode()
            self.assertEqual((xml.count(TICK.format("FE")), xml.count(TICK.format("A8"))), (shown.count("☑"), shown.count("□")))
        body = p("见", TICK.format("46"), "项")
        self.assertIn(TICK.format("46"), self.edited(with_drawings(body), "见[符号 F046]项", "见[符号 F046]条")[1]["word/document.xml"].decode())
        self.assertEqual(self.edited(with_drawings(body), "[符号 F046]", "[第 3]")[0].strip(), "见[第 3]项")
        self.assertEqual(self.edited(with_drawings(body), "[符号 F046]", "")[0].strip(), "见项")
        text, parts = self.edited(with_drawings(p("要", TICK.format("A8"))), "要□", "要☑", track=True)
        self.assertRegex(parts["word/document.xml"].decode(), r'<w:del [^>]+><w:r><w:rPr><w:b/></w:rPr><w:sym w:font="Wingdings" w:char="F0A8"/></w:r></w:del>'
                                                              r'<w:ins [^>]+><w:r><w:rPr><w:b/></w:rPr><w:sym w:font="Wingdings" w:char="F0FE"/></w:r></w:ins>')

    def test_a_table_in_a_cell(self):
        """It is shown in one line; its words can be changed there, its rows as rows."""
        line = "| 一 | 共两项 子甲，1；子乙，2 |"
        for old, new, shown in ((line, "| 一 | 共两项 子甲，10；子乙，20 |", "共两项 子甲，10；子乙，20"), ("子甲，1", "子甲，大1", "共两项 子甲，大1；子乙，2"), ("共两项 子甲", "共 2 项 子甲", "共 2 项 子甲，1；子乙，2"),
                                ("| 子乙 | 2 |", "| 子乙 | 2 |\n| 子丙 | 3 |", "共两项 子甲，1；子乙，2；子丙，3"), (line, line + "\n| 一半 | 没有 |", line + "\n| 一半 | 没有 |\n| 二 |"), (line, line.replace("一", "壹"), "| 壹 | 共两项")):
            self.assertIn(shown, self.edited(table_in_a_cell(), old, new)[0])
        for old, new in ((line, "| 一 | 没有了 |"), ("子乙，2", "子乙，2；子丙，3"), ("子甲，1", "子甲，含税，1"), ("；子乙，2", "")):  # a row more, or a comma in this cell?
            with self.assertRaisesRegex(ValueError, "照它自己的行写"):
                office_edit.edit_words(table_in_a_cell(), old, new)

    def test_a_cell_with_two_paragraphs(self):
        """What is changed in one of them stays in it."""
        two, row = with_drawings(f"<w:tbl><w:tr><w:tc>{p('  第一段，甲')}{p('第二段')}</w:tc>{tc('乙')}</w:tr></w:tbl>"), "| 第一段，甲 第二段 | 乙 |"
        for old, new, paragraphs in ((row, "| 第一段，甲 第二节 | 乙 |", 3), (row, "| 第一段，甲，丙 第二段 | 乙 |", 3), (row, "| 新第一段，甲 第二段 | 乙 |", 3), ("甲 第二", "丁 第二", 3), (row, "| 别的 | 乙 |", 2)):
            text, parts = self.edited(two, old, new)
            self.assertEqual((text.split("\n")[0], parts["word/document.xml"].decode().count("<w:p>")), (row.replace(old, new), paragraphs))
        with self.assertRaisesRegex(ValueError, "不在同一段"):
            office_edit.edit_words(two, "段，甲 第二", "一")
        self.assertEqual(office_edit.edit_words(two, row, row), two)  # nothing to do

    def test_what_a_picture_says(self):
        """It can stand in what is given back, but it is not changed. What was not shown like this is looked for as it is."""
        self.assertEqual(self.edited(with_drawings(p("流程", DRAWN, "，共两步")), "流程[先申请 后审批]，共两步", "流程[先申请 后审批]，共 2 步")[0].strip(), "流程[先申请 后审批]，共 2 步")
        with self.assertRaisesRegex(ValueError, "读得出来"):  # is the picture to go?
            office_edit.edit_words(with_drawings(p("流程", DRAWN, "，共两步")), "流程[先申请 后审批]，共两步", "流程，共 2 步")
        one = with_drawings(p("见[附件]第一", DRAWN) + p("见第一"))
        for old, why in (("先申请 后审批", "读得出来"), ("后审批", "读得出来"), ("见[附件]第一[先申请 后审批]", "最像的一段是：见.附件.第一"), ("见[图]第一", "没有找到 old_text。最像"), ("没有的话", "看一眼原文")):
            with self.assertRaisesRegex(ValueError, why):
                office_edit.edit_words(one, old, old + "x")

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

    def test_lines_of_slides_as_they_are_shown(self):
        for old, new in (("## 第 1 页：季度总结", "## 第 1 页：年度总结"), ("备注：先讲收入", "备注：先讲成本"), ("## 第 1 页：季度总结\n收入 120 万", "## 第 1 页：年度总结\n收入 130 万")):
            self.assertIn(new, self.edited(with_feet(), old, new)[0])
        with self.assertRaisesRegex(ValueError, "有 2 处"):
            office_edit.edit_words(with_feet(), "每页下面的字：内部资料", "每页下面的字：公开")
        self.assertTrue(office.read(office_edit.edit_words(with_feet(), "每页下面的字：内部资料", "每页下面的字：公开", every=True)).endswith("每页下面的字：公开\n"))
        with self.assertRaisesRegex(ValueError, "SmartArt"):
            office_edit.edit_words(with_feet(), "先申请\n后审批", "先申请\n后付款")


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

    def test_hours_stay_numbers(self):
        """So that a sum still counts them. In a cell for something else 9:30 is what it was: words."""
        for ref, value, put in (("A1", "55:30", '<c r="A1"><v>2.3125</v></c>'), ("A3", "25:00:10", '<c r="A3" s="1"><v>1.0417824074</v></c>'), ("A4", "-2:30", '<c r="A4"><v>-0.1041666667</v></c>'),
                                ("A6", "90:00", '<c r="A6" s="3"><v>0.0625</v></c>'), ("A7", "8:30", '<c r="A7" s="4"><v>0.3541666667</v></c>'), ("A7", "25:30", '<c r="A7" s="6"><v>1.0625</v></c>'),
                                ("A7", "'8:30", '<c r="A7" s="4" t="inlineStr"'), ("A5", "8:30", '<c r="A5" s="2" t="inlineStr"'), ("A8", "9:30", '<c r="A8" s="5" t="inlineStr"')):
            out = office_edit.edit_cells(with_hours(), {ref: value})[0]
            self.assertIn(put, parts_of(out)["xl/worksheets/sheet1.xml"].decode())
            self.assertIn(f"| {value.strip(chr(39)).replace('8:30', '08:30') if put.endswith('</c>') else value.strip(chr(39))} |", office.read(out))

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
            old = contract()  # (made once: the time is in it)
            new = office_edit.edit_words(old, "租期一年", "租期两年")
            f.write_bytes(new)
            turn = store.begin_turn("改")
            rec = store.record_file_diff(turn["id"], str(f), old, new, existed=True)
            self.assertIn("-第二条 租期一年。\n+第二条 租期两年。", rec["diff"])
            self.assertTrue(store.rollback_turn()["ok"])
            self.assertEqual(f.read_bytes(), old)


if __name__ == "__main__":
    unittest.main()
