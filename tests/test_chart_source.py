"""Charts in Word and PowerPoint that take their numbers straight from an Excel file: 图表：柱形图，文件：费用.xlsx，表：六月 (office_source.py, office_charts.copied). Which file and which table is meant, that the
numbers are as exact as they are there, and what the model is told: they are a copy."""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape

from tests.test_chart_added import MONEY, MONTH, PERCENT, STYLES, V, book, parts, sheet
from tests.test_chart_words import order
from tests.test_charts import SALES, C, Case, charts, shown
from tests.test_documents import packed, parts_of
from voiceclaude import documents, office, office_source, office_wish

COSTS = [["费用", "预算", "实际"], ["房租", 4.2, 4.2], ["工资", 8.5, 8.65], ["推广", 1.5, 1.52]]
JUNE = "预算：房租 4.2、工资 8.5、推广 1.5；实际：房租 4.2、工资 8.65、推广 1.52"
COPIED = "图里的数是从 Excel 抄过来的，那份 Excel 以后改了，图不会跟着变"


def looks(sheets: dict[str, list]) -> bytes:
    """A workbook in which a cell V(3, "0.0%") has a look of its own."""
    codes = [*dict.fromkeys(x.s for rows in sheets.values() for r in rows for x in r if isinstance(x, V) and isinstance(x.s, str))]
    own = "".join(f'<numFmt numFmtId="{200 + i}" formatCode="{escape(c, {chr(34): "&quot;"})}"/>' for i, c in enumerate(codes))
    styles = STYLES.replace('<numFmts count="2">', f'<numFmts count="{2 + len(codes)}">{own}').replace('<cellXfs count="7">', f'<cellXfs count="{7 + len(codes)}">').replace(
        "</cellXfs>", "".join(f'<xf numFmtId="{200 + i}" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>' for i in range(len(codes))) + "</cellXfs>")
    return book({n: [[x._replace(s=7 + codes.index(x.s)) if isinstance(x, V) and isinstance(x.s, str) else x for x in r] for r in rows] for n, rows in sheets.items()}, more={"xl/styles.xml": styles})


def brief(root: ET.Element) -> str:
    kind, _, its = shown(root)
    return "；".join(f"{n}：" + "、".join(f"{p} {v}".strip() for p, v in s.items()) for n, s in its.items())


class Source(Case):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = Path(d.name)
        self.put("费用.xlsx", {"五月": [["费用", "预算"], ["房租", 4.2], ["工资", 8]], "六月": COSTS})

    def put(self, name: str, what: dict | bytes | str) -> Path:
        p = self.dir / name
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(what if isinstance(what, bytes) else what.encode("utf-8") if isinstance(what, str) else book(what))
        return p

    def make(self, text: str, name: str = "报告.docx", find=None) -> tuple[bytes, list[str]]:
        told: list[str] = []
        data = documents.made(self.dir / name, text, told, find)
        self.whole(data)
        return data, told

    def says(self, line: str, name: str = "报告.docx") -> str:
        """What a chart by this line shows, or why there is none."""
        try:
            return "|".join(map(brief, charts(self.make(f"## 费用\n\n{line}\n", name)[0])))
        except office_wish.Cannot as e:
            return f"cannot: {e}"

    def test_in_word_and_on_a_slide(self):
        for name, head in (("报告.docx", "图 1（「各项费用」下面）："), ("报告.pptx", "第 1 页：")):
            data, told = self.make("## 各项费用\n\n工资超了一点。\n\n图表：柱形图，文件：费用.xlsx，表：六月，标题：六月费用，单位：万元\n\n下个月再看。\n", name)
            root, = charts(data)
            self.assertEqual((shown(root)[:2], brief(root)), (("柱形图", "六月费用（万元）"), JUNE))
            self.assertEqual(told, [f"{head}柱形图「六月费用（万元）」，横轴是费用：房租、工资、推广；画的是预算、实际。数取自「费用.xlsx」的表「六月」A1:C4", COPIED])
        self.assertEqual(order(self.make("## 各项费用\n\n先说一句。\n\n图表：柱形图，文件：费用.xlsx，表：六月\n\n下个月再看。\n")[0]), "H-C-")

    def test_the_workbook_that_goes_with_it(self):
        """编辑数据 in Word: every address in the chart leads to the cells that hold what it shows."""
        self.put("各月.xlsx", {"一": [["店", "1月", "2月"], ["甲", V(3.25, MONEY), 4], ["乙", 5, 6]]})
        for name in ("报告.docx", "报告.pptx"):
            for line, rows in (("费用.xlsx，表：六月", 4), ("各月.xlsx，按行", 3), ("各月.xlsx，按列", 3)):
                data, _ = self.make(f"图表：柱形图，文件：{line}\n", name)
                root, = charts(data)
                own = next(x for n, x in parts_of(data).items() if n.endswith(".xlsx"))
                cells = {f"{c}{r}": x for r, row in enumerate((x[2:-2].split(" | ")[1:] for x in office.read(own).splitlines()[3:]), 1) for c, x in zip("ABC", row)}
                self.assertEqual([e.text for e in root.iter(C + "f")], [x for c in "BC" for x in (f"'Sheet1'!${c}$1", f"'Sheet1'!$A$2:$A${rows}", f"'Sheet1'!${c}$2:${c}${rows}")])
                for e in root.iter(C + "f"):
                    c, first, last = re.fullmatch(r"'Sheet1'!\$(\w)\$(\d)(?::\$\w\$(\d))?", e.text).groups()
                    self.assertEqual([x.text for x in root.iter() if x.tag == C + "v" and any(x in [*y.iter()] for y in root.iter() if e in [*y])], [cells[f"{c}{r}"] for r in range(int(first), int(last or first) + 1)], (line, e.text))

    def test_ways_to_name_the_file(self):
        self.put("子目录/2026 年 费用（6月、带表格）.xlsx", {"六月": COSTS})
        for line in ("文件：费用.xlsx，表：六月", "表：六月，文件：费用.xlsx", "数据来源：费用.xlsx，表：六月", "数据：费用.xlsx!六月!A1:C4", "数据源：「费用.xlsx」，表：「六月」", "数据：[费用.xlsx]六月!A1:C4", "数据：'[费用.xlsx]六月'!$A$1:$C$4",
                     "Excel：费用.xlsx，工作表：六月", "工作簿：费用.xlsx 的六月表", "费用.xlsx，表：六月", "文件：费用，表：六月", f"文件：{self.dir / '费用.xlsx'}，表：六月", "文件：`费用.xlsx`，表：六月，区域：A1:C4", "文件：费用.XLSX（六月）", "取自：费用.xlsx，表：六月",
                     "文件：子目录/2026 年 费用（6月、带表格）.xlsx", "文件：子目录\\2026 年 费用（6月、带表格）.xlsx，表：六月，标题：六月", "文件：费用.xlsx 表：六月 标题：六月费用", "文件：费用.xlsx，表：六月，数据：预算、实际", "文件：费用.xlsx，区域：六月!A1:C4"):
            for name in ("报告.docx", "报告.pptx"):
                self.assertEqual(self.says(f"图表：柱形图，{line}", name), JUNE, line)
        self.put("费用，六月.xlsx", {"六月": COSTS})
        for line in (f"文件：file:///{(self.dir / '费用，六月.xlsx').as_posix()}", "文件：费用，六月.xlsx，数据：预算、实际", *(f"文件：费用，六月.xlsx {x}" for x in ("里的数据", "这张表", "这份工作表", "中的全部数据", "里的六月表"))):
            data, told = self.make(f"图表：柱形图，{line}\n")
            self.assertEqual((brief(*charts(data)), "没有用上" in told[0]), (JUNE, False), line)
        for line in ("文件：费用，六月.xlsx!A1:B4", "费用.xlsx!六月!A1:B4", "标题：预算，来自 费用.xlsx!六月!A1:B4"):
            self.assertEqual(self.says(f"图表：柱形图，{line}"), JUNE.partition("；")[0], line)
        data, told = self.make("图表：柱形图，文件：费用.xlsx 花了不少，表：六月\n")
        self.assertIn("「花了不少」没有用上", told[0])
        for line in ("文件：费用.xlsx 和 别的.xlsx", "文件：费用.xlsx、别的.xlsx", "文件：费用.xlsx，文件：别的.xlsx", "费用.xlsx，数据来源：别的.xlsx"):
            self.assertIn("一张图只能从一份文件取数，这里写了「费用.xlsx」和「别的.xlsx」。", self.says(f"图表：柱形图，{line}"), line)
        self.assertEqual(self.says("图表：饼图，文件：费用.xlsx，表：六月，数据：实际"), "实际：房租 4.2、工资 8.65、推广 1.52")
        self.assertEqual(self.says("图表：柱形图\n文件：费用.xlsx\n表：六月\n数据：实际"), "实际：房租 4.2、工资 8.65、推广 1.52")
        self.assertEqual(self.says("- 图表：柱形图，文件：费用.xlsx，表：六月"), JUNE)

    def test_the_heading_asks(self):
        for name in ("报告.docx", "报告.pptx"):
            data, _ = self.make("## 图表：柱形图，文件：费用.xlsx，表：六月，标题：六月费用\n\n说一句。\n", name)
            self.assertEqual(brief(*charts(data)), JUNE)
            self.assertIn("六月费用\n", office.read(data))
            self.assertNotIn("费用.xlsx", office.read(data))

    def test_which_file_is_meant(self):
        self.assertIn("cannot: 「费用」下面的「图表：柱形图，文件：六月费用.xlsx」：没有找到「六月费用.xlsx」。", self.says("图表：柱形图，文件：六月费用.xlsx"))
        self.assertIn("旁边有：费用.xlsx", self.says("图表：柱形图，文件：六月费用.xlsx"))
        self.assertIn("「费用」这一页的「图表：柱形图，文件：没有.xlsx」：没有找到「没有.xlsx」", self.says("图表：柱形图，文件：没有.xlsx", "报告.pptx"))
        self.put("~$费用.xlsx", "x")
        self.put("说明.txt", "x")
        self.assertIn("旁边有：费用.xlsx。写它的完整路径", self.says("图表：柱形图，文件：没有.xlsx"))  # neither what Excel keeps while it is open nor other files
        with mock.patch.object(office_source.os, "listdir", side_effect=PermissionError):
            self.assertIn("没有找到「没有.xlsx」。写它的完整路径", self.says("图表：柱形图，文件：没有.xlsx"))
        other = self.put("别处/费用.xlsx", {"六月": [["费用", "数"], ["甲", 1], ["乙", 2]]})
        root, = charts(self.make("图表：柱形图，文件：费用.xlsx\n", find=lambda raw: other)[0])  # where the conversation works comes first
        self.assertEqual(brief(root), "数：甲 1、乙 2")
        told: list[str] = []
        documents.made(self.dir / "报告.docx", "图表：柱形图，文件：费用.xlsx\n", told, lambda raw: other)
        self.assertIn(f"数取自「{other}」的表「六月」A1:B3", told[0])  # there are two of that name: which one it was
        for why in ("没有这样的文件夹", "没有这样的文件夹。"):
            with self.assertRaisesRegex(office_wish.Cannot, "：没有这样的文件夹。$"):
                documents.made(self.dir / "报告.docx", "图表：柱形图，文件：费用.xlsx\n", [], mock.Mock(side_effect=ValueError(why)))
        self.assertEqual(brief(*charts(self.make("图表：柱形图，文件：费用.xlsx，表：六月\n", find=lambda raw: self.dir / "没有" / raw)[0])), JUNE)  # then beside the new file

    def test_files_that_cannot_be_read(self):
        self.put("旧.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600))
        self.put("坏.xlsx", b"PK\x03\x04" + bytes(50))
        self.put("字.xlsx", "不是表格")
        self.put("网页.xls", "<html><table><tr><td>店</td><td>数</td></tr></table></html>")
        self.put("文字.xls", "店\t数\n甲\t3\n".encode("utf-16"))
        self.put("空.xlsx", b"")
        self.put("id_rsa", "a,b\n1,2\n")
        self.put("说明.docx", documents.made(Path("a.docx"), "# 说明\n"))
        for name, part, much in (("半截.xlsx", "xl/worksheets/sheet1.xml", 200), ("半截书.xlsx", "xl/workbook.xml", 100)):
            its = parts({"六月": COSTS})
            self.put(name, packed({**its, part: its[part][:much]}))
        for name, why in (("旧.xls", "「旧.xls」是旧格式，读不了。请用户用 Excel 或 WPS 打开，另存为 .xlsx。"), ("坏.xlsx", "「坏.xlsx」不是完整的 Office 文件。"), ("空.xlsx", "「空.xlsx」不是完整的 Office 文件。"),
                          *((x, f"「{x}」里面是网页或者文字，不是 Excel 的格式（有的系统导出来就是这样）。请用户用 Excel 或 WPS 打开它，另存为 .xlsx。") for x in ("字.xlsx", "网页.xls", "文字.xls")),
                          ("id_rsa", "「id_rsa」不能读：这个文件里是密钥"), ("说明.docx", "「说明.docx」不是 Excel 文件，没有表格可以取数。"), ("半截.xlsx", "「半截.xlsx」文件坏了，读不出来。"), ("半截书.xlsx", "「半截书.xlsx」文件坏了，读不出来。")):
            said = self.says(f"图表：柱形图，文件：{name}")
            self.assertTrue(said.startswith("cannot: 「费用」下面的") and why in said, said)
        with mock.patch.object(Path, "read_bytes", side_effect=PermissionError(13, "拒绝访问")):
            self.assertIn("「费用.xlsx」读不出来（拒绝访问）。", self.says("图表：柱形图，文件：费用.xlsx"))

    def test_which_table_is_meant(self):
        for line in ("费用.xlsx 的六月", "费用.xlsx 里六月的数"):
            self.assertEqual(self.says(f"图表：柱形图，文件：{line}"), JUNE)
        for line, why in (("", "有 2 块数据，不知道画哪一块：表「五月」A1:B3（费用、预算）；表「六月」A1:C4（费用、预算、实际）。"), ("，表：七月", "没有叫「七月」的工作表。文件里有：五月、六月。"), ("，表：六月，数据：利润", "表里没有叫「利润」的列或行"),
                          ("，区域：六月!H1:K9", "里没有内容"), ("，表：五月、六月", "没有叫"), ("，区域：五月!A1:B3，表：六月", "一张图只能画一张工作表里的数")):
            said = self.says(f"图表：柱形图，文件：费用.xlsx{line}")
            self.assertIn(why, said)
            self.assertNotIn("cells", said)

    def test_what_cannot_be_drawn_says_what_to_do_here(self):
        """In a new document nothing can be written into the Excel file: the advice of edit_sheet would lead nowhere."""
        many = [["店", "数"], *([f"店{i}", i] for i in range(1, 260))]
        for rows in ([["店", "数"], ["甲", 3], ["甲", 5], ["乙", 4]], [["店", "月", "数"], ["甲", "1月", 3], ["甲", "2月", 5], ["乙", "1月", 4]], [["店", "数"], ["甲", 3], ["乙", "四个"], ["丙", 5]], [["数"], [3], [5]], many):
            self.put("表.xlsx", {"一": rows})
            said = self.says("图表：柱形图，文件：表.xlsx")
            self.assertTrue(said.startswith("cannot: "), said)
            self.assertNotRegex(said, "cells|同一次里|SUMIF")
            self.assertRegex(said, "写成一张表格|写成表格|区域：")

    def test_as_exact_as_there(self):
        long = 1234.56789012345
        self.put("细.xlsx", {"一": [["店", "数", "占比"], ["甲", V(long, MONEY), V(0.123456789, PERCENT)], ["乙", V(0.1 + 0.2, MONEY), V(1 / 3, PERCENT)]]})
        for name in ("报告.docx", "报告.pptx"):
            data, _ = self.make("图表：柱形图，文件：细.xlsx，数据：数\n", name)
            root, = charts(data)
            self.assertEqual([float(e.text) for e in root.find(f".//{C}val").iter(C + "v")], [long, 0.3])
            self.assertEqual(root.find(f".//{C}val//{C}formatCode").text, "#,##0.00")
            own = next(x for n, x in parts_of(data).items() if n.endswith(".xlsx"))
            self.assertEqual(re.findall(rb"<v>([^<]*)</v>", parts_of(own)["xl/worksheets/sheet1.xml"]), [b"1234.56789012345", b"0.30000000000000004"])
            self.assertIn(b'<numFmt numFmtId="171" formatCode="#,##0.00"/>', parts_of(own)["xl/styles.xml"])  # and they look as in the chart
        root, = charts(self.make("图表：条形图，文件：细.xlsx，数据：占比\n")[0])
        self.assertEqual(root.find(f".//{C}val//{C}formatCode").text, "0.00%")

    def test_days_along_the_axis(self):
        self.put("日.xlsx", {"一": [["日期", "销量"], [V(46000, MONTH), 3], [V(46031, MONTH), 5]]})
        data, _ = self.make("图表：折线图，文件：日.xlsx\n")
        root, = charts(data)
        self.assertEqual([e.text for e in root.find(f".//{C}cat").iter(C + "v")], ["46000", "46031"])
        self.assertEqual(root.find(f".//{C}cat//{C}formatCode").text, 'yyyy"年"m"月"')
        own = next(x for n, x in parts_of(data).items() if n.endswith(".xlsx"))
        self.assertIn(b'formatCode="yyyy&quot;', parts_of(own)["xl/styles.xml"])
        its = parts({"一": [["日期", "销量"], [V(46000, MONTH), 3], [V(46031, MONTH), 5]]})  # from a Mac: days are counted from 1904 there, and from 1900 in the copy
        its["xl/workbook.xml"] = re.sub(r"(?:<workbookPr[^>]*/>)?<sheets>", '<workbookPr date1904="1"/><sheets>', its["xl/workbook.xml"])
        self.put("苹果.xlsx", packed(its))
        data, _ = self.make("图表：折线图，文件：苹果.xlsx\n")
        root, = charts(data)
        self.assertEqual([e.text for e in root.find(f".//{C}cat").iter(C + "v")], ["47462", "47493"])
        self.assertIn("| 2029-12-10 | 3 |", office.read(data))

    def test_formulas(self):
        self.put("算好.xlsx", {"一": [["店", "收入", "成本", "利润"], ["甲", 9, 5, V(4, f="B2-C2")], ["乙", 7, 4, V(3, f="B3-C3")]]})
        self.assertEqual(self.says("图表：柱形图，文件：算好.xlsx，数据：利润"), "利润：甲 4、乙 3")
        self.put("没算.xlsx", {"一": [["店", "收入", "成本", "利润"], ["甲", 9, 5, V(None, f="B2-C2")], ["乙", 7, 4, V(None, f="B3-C3")]]})
        said = self.says("图表：柱形图，文件：没算.xlsx，数据：利润")
        self.assertIn("「利润」是公式，「没算.xlsx」里没有存算好的结果。请用户用 Excel 或 WPS 打开它，保存一次；或者把算好的数写成一张表格，这一行放在它下面", said)
        self.assertEqual(self.says("图表：柱形图，文件：没算.xlsx，数据：收入"), "收入：甲 9、乙 7")  # the others are there
        self.assertEqual(self.says("图表：柱形图，文件：没算.xlsx，数据：收入、成本"), "收入：甲 9、乙 7；成本：甲 5、乙 4")
        self.put("头没算.xlsx", {"一": [["店", V(None, f="B9")], ["甲", 3], ["乙", 5]]})
        self.assertIn("：表头是公式，「头没算.xlsx」里没有存算好的结果。", self.says("图表：柱形图，文件：头没算.xlsx"))
        self.put("空的.xlsx", {"一": [["店", "数"], ["甲", 3], ["乙", V("无", f='IF(1,"无")')], ["丙", 4]]})
        self.assertEqual(self.says("图表：柱形图，文件：空的.xlsx"), "数：甲 3、乙、丙 4")  # it has a result, and that is no number

    def test_a_zero_that_is_no_result(self):
        """XlsxWriter writes 0 beside every formula and says that all has to be worked out when the file is opened."""
        rows = [["店", "收入", "成本", "利润"], ["甲", 9, 5, V(0, f="B2-C2")], ["乙", 7, 4, V(0, f="B3-C3")]]
        its = parts({"一": rows})
        its["xl/workbook.xml"] = its["xl/workbook.xml"].replace("</workbook>", '<calcPr calcId="124519" fullCalcOnLoad="1"/></workbook>')
        self.put("零.xlsx", packed(its))
        self.assertIn("「利润」是公式，「零.xlsx」里没有存算好的结果", self.says("图表：柱形图，文件：零.xlsx，数据：利润"))
        self.assertIn("| 2 | 甲 | 9 | 5 | =B2-C2 |", office.read(self.dir / "零.xlsx"))
        self.put("真零.xlsx", {"一": rows[:2] + [["乙", 7, 4, V(3, f="B3-C3")]]})  # Excel's own file: a 0 is a 0
        self.assertEqual(self.says("图表：柱形图，文件：真零.xlsx，数据：利润"), "利润：甲 0、乙 3")

    def test_the_title_above_the_table(self):
        self.put("题.xlsx", {"一": [["2026 年 6 月费用（元）"], ["项目", "金额"], ["房租", 42000], ["工资", 96500]]})
        for line, want in (("", "2026 年 6 月费用（元）"), ("，标题：六月费用", "六月费用（元）"), ("，标题：无", "单位：元")):
            root, = charts(self.make(f"图表：柱形图，文件：题.xlsx{line}\n")[0])
            self.assertEqual(shown(root)[1], want)
            self.assertEqual(root.find(f".//{C}legend") is not None, True)  # 金额 has to stand somewhere
        self.put("年.xlsx", {"一": [["2026"], ["项目", "金额"], ["房租", 42000], ["工资", 96500]]})
        self.assertEqual(shown(charts(self.make("图表：柱形图，文件：年.xlsx\n")[0])[0])[1], "金额")

    def test_a_file_that_is_open(self):
        with mock.patch.object(office_source.native_files, "open_in_office", lambda p: p.name == "费用.xlsx"):
            self.assertIn("数取自「费用.xlsx」的表「六月」A1:C4（它正开着，没保存的改动不在图里）", self.make("图表：柱形图，文件：费用.xlsx，表：六月\n")[1][0])
        self.assertNotIn("正开着", self.make("图表：柱形图，文件：费用.xlsx，表：六月\n")[1][0])

    def test_numbers_that_are_words(self):
        """Excel would draw them as 0; a copy can be numbers."""
        self.put("字.xlsx", {"一": [["店", "数", "占比"], ["甲", "1,200", "12%"], ["乙", "980", "8.5%"]]})
        self.assertEqual(self.says("图表：柱形图，文件：字.xlsx"), "数：甲 1200、乙 980")
        self.assertEqual(self.says("图表：柱形图，文件：字.xlsx，数据：占比"), "占比：甲 12%、乙 8.5%")
        self.put("元.xlsx", {"一": [["店", "数"], ["甲", "1200元"], ["乙", "980元"]]})
        self.assertEqual(self.says("图表：柱形图，文件：元.xlsx"), "数（元）：甲 1200、乙 980")
        self.put("空.xlsx", {"一": [["店", "数"], ["甲", 3], ["乙", "-"], ["丙", 5]]})
        data, told = self.make("图表：折线图，文件：空.xlsx\n")
        self.assertEqual(brief(*charts(data)), "数：甲 3、乙、丙 5")
        self.assertIn("1 个格子里写着「-」，不是数，图里空着", told[0])
        self.put("注.xlsx", {"一": [["店", "备注（元）", "数"], ["甲", "160", 3], ["乙", "好", 5], ["丙", "不错", 7]]})
        self.assertEqual(self.says("图表：柱形图，文件：注.xlsx"), "数：甲 3、乙 5、丙 7")  # a number among remarks stays a remark

    def test_without_a_header(self):
        self.put("无头.xlsx", {"一": [["甲", 3, 4], ["乙", 5, 6], ["丙", 7, 8]], "二": [["甲", 3], ["乙", 5]]})
        self.assertIn("那张表没有表头，图例里只有「系列1」「系列2」", self.make("图表：柱形图，文件：无头.xlsx，表：一\n")[1][0])
        self.assertNotIn("表头", self.make("图表：柱形图，文件：无头.xlsx，表：二\n")[1][0])

    def test_what_is_hidden_there(self):
        rows = [["店", "数", "成本"], ["甲", 3, 1], ["乙", 5, 2], ["丙", 4, 3]]
        self.put("藏.xlsx", {"一": sheet(rows, '<cols><col min="3" max="3" width="9" hidden="1"/></cols>', hidden=(3,))})
        data, told = self.make("图表：柱形图，文件：藏.xlsx\n")
        self.assertEqual(brief(*charts(data)), "数：甲 3、丙 4")
        self.assertIn("有 1 行在 Excel 里是隐藏的，没有画。隐藏的列没有画：成本", told[0])
        self.assertIn("这一列是隐藏的", self.says("图表：柱形图，文件：藏.xlsx，数据：成本"))
        xml = sheet([["地区", "店", "数"], ["华东", "甲", 1], ["华东", "乙", 2], ["华东 汇总", None, 3], ["华南", "丙", 3], ["华南", "丁", 4], ["华南 汇总", None, 7]])
        for r in (2, 3, 5, 6):
            xml = xml.replace(f'<row r="{r}">', f'<row r="{r}" hidden="1" outlineLevel="2">')
        self.put("折.xlsx", {"一": xml})
        data, told = self.make("图表：柱形图，文件：折.xlsx\n")
        self.assertEqual(brief(*charts(data)), "数：华东 汇总 3、华南 汇总 7")
        self.assertIn("折叠起来的 4 行明细没有画", told[0])

    def test_what_stands_below_an_empty_line(self):
        self.put("隔.xlsx", {"一": [["店", "数"], ["甲", 3], ["乙", 4], [], ["汇率", 7.1]]})
        data, told = self.make("图表：柱形图，文件：隔.xlsx\n")
        self.assertEqual(brief(*charts(data)), "数：甲 3、乙 4")
        self.assertIn("隔着空行的第 5 行「汇率」没有算进来", told[0])

    def test_with_its_table(self):
        data, _ = self.make("## 费用\n\n图表：柱形图，文件：费用.xlsx，表：六月，标题：六月费用，带表格\n")
        self.assertEqual(order(data), "HTC")
        self.assertIn("| 费用 | 预算 | 实际 |\n| --- | --- | --- |\n| 房租 | 4.2 | 4.2 |\n| 工资 | 8.5 | 8.65 |\n| 推广 | 1.5 | 1.52 |\n\n图表：柱形图，标题：六月费用\n", office.read(data))
        data, _ = self.make("## 费用\n\n图表：柱形图，文件：费用.xlsx，表：六月，标题：六月费用，带表格\n", "报告.pptx")
        self.assertEqual(len(charts(data)), 1)
        self.assertEqual(sum(b"<a:tbl>" in x for n, x in parts_of(data).items() if n.startswith("ppt/slides/slide")), 1)

    def test_a_heading_right_above_it_on_a_slide(self):
        for end, title, head in (("", "各项", False), ("，标题：六月", "各项：六月", False), ("，带表格", "六月", True)):  # it is the title of the chart, or it stays with the table
            data, _ = self.make(f"## 费用\n- 一条\n### 各项\n图表：柱形图，文件：费用.xlsx，表：六月{end}\n", "报告.pptx")
            self.assertEqual((shown(*charts(data))[1], "\n各项\n" in office.read(data), "\n一条\n" in office.read(data)), (title, head, True))

    def test_beside_tables_of_its_own(self):
        """A line with a file is no line for the table above it."""
        for name in ("报告.docx", "报告.pptx"):
            data, told = self.make(f"## 一\n{SALES}\n图表：柱形图，数据：销售额\n图表：饼图，文件：费用.xlsx，表：六月，数据：实际\n", name)
            self.assertEqual([brief(x) for x in charts(data)], ["销售额：甲 120、乙 98", "实际：房租 4.2、工资 8.65、推广 1.52"])
            self.assertEqual(len(told), 3)
        data, told = self.make("## 一\n\n图表：柱形图，文件：费用.xlsx，表：五月\n图表：饼图，文件：费用.xlsx，表：六月，数据：实际\n")
        self.assertEqual((len(charts(data)), told[2:]), (2, [COPIED]))

    def test_csv(self):
        self.put("数.csv", "店,数\n甲,3\n乙,5\n")
        self.put("旧数.csv", "店,数\n甲,\"1,300\"\n乙,5\n".encode("gbk"))
        self.put("数.tsv", "店\t数\n甲\t3\n乙\t5\n")
        for name, want in (("数.csv", "数：甲 3、乙 5"), ("旧数.csv", "数：甲 1300、乙 5"), ("数.tsv", "数：甲 3、乙 5")):
            self.assertEqual(self.says(f"图表：柱形图，文件：{name}"), want)
        self.assertIn("数取自「数.csv」", self.make("图表：柱形图，文件：数.csv\n")[1][0])

    def test_not_in_a_new_workbook(self):
        self.cannot("新做的 Excel 里只能画它自己的表。要给「费用.xlsx」加图，用 edit_sheet 的 charts；要画在这里，先把数写成表格。", f"# 一\n{SALES}", "图表：柱形图，文件：费用.xlsx，表：六月")

    def test_not_into_the_file_itself(self):
        raw = (self.dir / "费用.xlsx").read_bytes()
        with self.assertRaisesRegex(office_wish.Cannot, "加在 Excel 里的图只能画这份文件自己的表，不能从「别的.xlsx」取数"):
            documents.with_cells(self.dir / "费用.xlsx", raw, None, "图表：柱形图，文件：别的.xlsx，表：六月")
        after, _ = documents.with_cells(self.dir / "费用.xlsx", raw, None, "图表：柱形图，文件：费用.xlsx，表：六月")  # it only says it again
        self.assertEqual(brief(*charts(after)), JUNE)

    def test_words_with_the_name_of_a_file(self):
        """No order to draw: a sentence, a source below a chart, a title."""
        for text in ("图表见 费用.xlsx\n", "图表：见附件 费用.xlsx\n", "数据来源：费用.xlsx\n", "- 图表：费用.xlsx 里的那张\n"):
            data, told = self.make(text)
            self.assertEqual((charts(data), told), ([], []), text)
        for line in ("见附件 费用.xlsx", "数据见 费用.xlsx"):
            data, told = self.make(f"{SALES}\n图表：柱形图，{line}\n")
            self.assertEqual((brief(*charts(data)), shown(*charts(data))[1]), ("销售额：甲 120、乙 98；成本：甲 70、乙 60", ""), line)
            self.assertIn(f"「{line}」没有用上", told[0])
        data, _ = self.make(f"{SALES}\n图表：柱形图，标题：各店\n数据来源：费用.xlsx\n")
        self.assertEqual((brief(*charts(data)), order(data)), ("销售额：甲 120、乙 98；成本：甲 70、乙 60", "TC-"))

    def test_names_as_they_are_written(self):
        """A name may hold spaces, brackets, 用 and 来自, and its ending twice; the kind may stand behind the file."""
        for name in ("用 (1).xlsx", "费用 (1).xlsx", "费用 2026.xlsx", "来自门店.xlsx", "引用 数据.xlsx", "五月.xlsx.xlsx"):
            self.put(name, {"一": COSTS})
            for said in (name, f"「{name}」", str(self.dir / name), name.removesuffix(".xlsx")):
                self.assertEqual(self.says(f"图表：柱形图，文件：{said}"), JUNE, said)
        for line in ("图表：费用.xlsx 的六月柱形图", "图表：柱形图，文件：费用.xlsx，表：六月，数据来源：费用.xlsx", "图表：柱形图，来自：费用.xlsx 的六月"):
            self.assertEqual(self.says(line), JUNE, line)
        for said in (r"\\\\server\\share\\费用.xlsx", "//server/share/费用.xlsx", "/data/费用.xlsx"):  # (only read here, and not looked for)
            self.assertEqual(office_wish.wish(f"图表：柱形图，文件：{said}").file, said)

    def test_a_title_that_looks_like_an_address(self):
        self.put("季.xlsx", {"一": [["楼", "Q3", "Q4"], ["B1", 3, 4], ["B2", 5, 7]]})
        for line, title, want in (("标题：Q3", "Q3", "Q3：B1 3、B2 5；Q4：B1 4、B2 7"), ("标题：FY2026", "FY2026", "Q3：B1 3、B2 5；Q4：B1 4、B2 7"), ("数据：Q3", "Q3", "Q3：B1 3、B2 5"), ("数据：B1", "B1", "B1：Q3 3、Q4 4")):
            root, = charts(self.make(f"图表：柱形图，文件：季.xlsx，{line}\n")[0])
            self.assertEqual((shown(root)[1], brief(root)), (title, want), line)

    def test_names_that_begin_with_a_number(self):
        """1车间 and 38码 are names, 120万元 is a number."""
        for n, (rows, want) in enumerate((([["序号", "车间", "产量"], [1, "1车间", 520], [2, "2车间", 480]], "产量：1车间 520、2车间 480"), ([["产品", "规格", "销量"], ["可乐", "500ml", 120], ["雪碧", "330ml", 80]], "销量：可乐 120、雪碧 80"),
                                          ([["序号", "楼栋", "户数"], [1, "3栋", "60户"], [2, "5栋", "72户"]], "户数：3栋 60、5栋 72"), ([["店", "尺码", "双"], ["甲", "38", 3], ["乙", "39", 5]], "双：甲 3、乙 5"),
                                          ([["店", "销售额", "客流"], ["甲", "120万元", "30人"], ["乙", "98万元", "25人"]], "销售额（万元）：甲 120、乙 98"), ([["设备", "功率"], ["甲", "1.5kw"], ["乙", "2.2kw"]], "功率（kw）：甲 1.5、乙 2.2"),
                                          ([["品种", "收成"], ["甲", "12 颗"], ["乙", "8 颗"]], "收成（颗）：甲 12、乙 8"), ([["饮料", "容量"], ["甲", "500ml"], ["乙", "330ml"]], "容量（ml）：甲 500、乙 330"))):
            self.put(f"名{n}.xlsx", {"一": rows})
            self.assertEqual(self.says(f"图表：柱形图，文件：名{n}.xlsx"), want)
            md = "\n".join(["| " + " | ".join(rows[0]) + " |", "|" + "---|" * len(rows[0]), *("| " + " | ".join(map(str, r)) + " |" for r in rows[1:])])
            self.assertEqual(brief(*charts(self.make(f"{md}\n\n图表：柱形图\n")[0])), want if n != 3 else "尺码：甲 38、乙 39；双：甲 3、乙 5")  # (38 in Markdown is a number like any other)

    def test_rows_without_a_number_before_the_first(self):
        """东店 | - below 门店 | 销售额 is no header, whatever stands there for nothing."""
        rows = lambda *first: [["门店", "销售额"], *first, ["西店", 980], ["南店", 800]]
        for n, (its, want) in enumerate(((rows(["东店", "-"]), "销售额：东店、西店 980、南店 800"), (rows(["东店", "/"], ["北店", "暂无"]), "销售额：东店、北店、西店 980、南店 800"), (rows(["东店", "nan"], ["北店", "<NA>"]), "销售额：东店、北店、西店 980、南店 800"), ([["月份", "新增"], ["1月", None], ["2月", 98], ["3月", 80]], "新增：1月、2月 98、3月 80"),
                                         (rows(["Store", "Sales"]), "Sales：西店 980、南店 800"), ([["店", "销售额", "客流"], [None, "万元", "人"], ["甲", 3, 20], ["乙", 5, 40]], "销售额（万元）：甲 3、乙 5"),
                                         ([["店", "2025年", None], [None, "收入", "成本"], ["甲", 3, 2], ["乙", 5, 4]], "收入：甲 3、乙 5；成本：甲 2、乙 4"), ([["门店", 6.1, 6.2, 6.3], ["东店", 10, 8, 12], ["西店", 9, 7, 10]], "6.1：东店 10、西店 9；6.2：东店 8、西店 7；6.3：东店 12、西店 10"))):
            self.put(f"首{n}.xlsx", {"一": its})
            self.assertEqual(self.says(f"图表：柱形图，文件：首{n}.xlsx"), want, its)
        self.assertEqual(self.says("图表：柱形图，文件：首0.xlsx，数据：销售额"), "销售额：东店、西店 980、南店 800")
        self.assertIn("1 个格子里写着「-」，不是数，图里空着", self.make("图表：柱形图，文件：首0.xlsx\n")[1][0])
        for n, word in enumerate(("停业", "未开业", "(350)", "盘点中")):
            self.put(f"停{n}.xlsx", {"一": rows(["东店", word])})
            self.assertRegex(self.says(f"图表：柱形图，文件：停{n}.xlsx"), rf"^cannot: .*B2 写着「{re.escape(word)}」，不算数")

    def test_cells_that_show_less_than_they_hold(self):
        """0!.0, shows 1234567 as 123.5: the chart, its table and what is told say the same."""
        for n, (code, head, want) in enumerate((("0!.0,", "销售额（万元）", ("123.5", "98.8")), ('0"."0000', "销售额（万元）", ("123.4567", "98.7654")), ("#,##0,", "销售额（千元）", ("1235", "988")))):
            self.put(f"万{n}.xlsx", looks({"一": [["店", head], ["甲", V(1234567, code)], ["乙", V(987654, code)]]}))
            for name in ("报告.docx", "报告.pptx"):
                data, _ = self.make(f"图表：柱形图，文件：万{n}.xlsx，带表格\n", name)
                root, = charts(data)
                self.assertEqual((shown(root)[1], brief(root)), (head, f"{head}：甲 {want[0]}、乙 {want[1]}"))
                self.assertEqual([x.text for x in root.iter(C + "v")][-2:], ["1234567", "987654"])
                self.assertEqual({x.get("formatCode") for x in root.iter(C + "numFmt")} - {"General"}, {code})
                self.assertIn(f"| 乙 | {want[1] if code[0] != '#' else '988'} |", office.read(data))
            after, _ = documents.with_cells(self.dir / f"万{n}.xlsx", (self.dir / f"万{n}.xlsx").read_bytes(), None, "图表：柱形图")
            self.assertEqual({x.get("formatCode") for x in charts(after)[0].iter(C + "numFmt")} - {"General"}, {code})

    def test_other_ways_to_write_numbers_and_days(self):
        self.put("式.xlsx", looks({"一": [["店", "销售额", "同期变化"], ["甲", 12, V(0.125, '0.0%;-0.0%;"-"')], ["乙", 9, V(-0.03, '0.0%;-0.0%;"-"')]]}))
        data, told = self.make("图表：柱形图，文件：式.xlsx\n")
        self.assertEqual(brief(*charts(data)), "销售额：甲 12、乙 9")
        self.assertIn("没有画：同期变化（百分比，和别的不是一个刻度）", told[0])
        self.put("周.xlsx", looks({"一": [["日期", "客流"], [V(46174, "[$-804]aaaa;@"), 100], [V(46175, "[$-804]aaaa;@"), 101]]}))
        data, told = self.make("图表：柱形图，文件：周.xlsx，带表格\n")
        self.assertIn("横轴是日期：星期一、星期二", told[0])
        self.assertIn("| 星期二 | 101 |", office.read(data))
        self.put("时.xlsx", looks({"一": [["员工", "加班时长"], ["甲", V(1.2604166666666667, "[h]:mm")], ["乙", V(0.3333333333333333, "[h]:mm")]]}))
        self.assertEqual(self.says("图表：柱形图，文件：时.xlsx"), "加班时长：甲 30:15、乙 8:00")

    def test_times_are_no_numbers(self):
        """And no other column stands under their name."""
        self.put("班.xlsx", looks({"一": [["员工", "加班时长", "加班次数"], ["甲", V(0.13541666666666666, "h:mm"), 2], ["乙", V(0.3333333333333333, "h:mm"), 3]], "二": [["员工", "加班时长"], ["甲", "3:15"], ["乙", "8:00"]]}))
        why = "「加班时长」，?这一列里，B2 写着「0?3:15」，是时间，不是数。画时长就换算成小时或者分钟：把要画的数写成一张表格，这一行放在它下面"
        self.assertRegex(self.says("图表：柱形图，文件：班.xlsx，表：一，标题：加班时长"), "标题说的是" + why)
        self.assertRegex(self.says("图表：柱形图，文件：班.xlsx，表：一，数据：加班时长"), why.replace("，?", ""))
        self.assertRegex(self.says("图表：柱形图，文件：班.xlsx，表：二"), "B2 写着「3:15」，是时间，不是数")
        data, told = self.make("图表：柱形图，文件：班.xlsx，表：一\n")
        self.assertEqual(brief(*charts(data)), "加班次数：甲 2、乙 3")
        self.assertIn("没有画：加班时长（列，是时间，不是数）", told[0])

    def test_the_unit_over_the_table(self):
        """It is said of what can be counted in it."""
        for n, (rows, title, want) in enumerate((([["单位：万元"], ["店", "销售额", "销售量"], ["甲", 120, 350], ["乙", 98, 280]], "销售额（万元）", "销售额：甲 120、乙 98"), ([["单位：吨"], ["车间", "产量", "人数"], ["一", 520, 45], ["二", 480, 38]], "产量（吨）", "产量：一 520、二 480"),
                                                 ([["6月销售情况（单位：万元）"], ["店", "销售额", "成本"], ["甲", 120, 80], ["乙", 98, 60]], "6月销售情况（万元）", "销售额：甲 120、乙 98；成本：甲 80、乙 60"),
                                                 ([["6月销售情况   金额单位：人民币万元"], ["店", "销售额", "成本"], ["甲", 120, 80], ["乙", 98, 60]], "6月销售情况（万元）", "销售额：甲 120、乙 98；成本：甲 80、乙 60"),
                                                 ([["金额单位：万元"], ["店", "合同额", "合同数"], ["甲", 1200, 15], ["乙", 980, 12]], "合同额（万元）", "合同额：甲 1200、乙 980"))):
            self.put(f"位{n}.xlsx", {"一": rows})
            root, = charts(self.make(f"图表：柱形图，文件：位{n}.xlsx\n")[0])
            self.assertEqual((shown(root)[1], brief(root)), (title, want))
        self.assertEqual(shown(*charts(self.make("图表：柱形图，文件：位4.xlsx，数据：合同数\n")[0]))[1], "合同数")

    def test_numbers_as_programs_write_them(self):
        self.put("浓.csv", "样品,浓度\n甲,1.5E-05\n乙,2.25e-05\n")
        self.assertEqual(self.says("图表：柱形图，文件：浓.csv"), "浓度：甲 1.5e-05、乙 2.25e-05")
        self.put("长.csv", "样品,比值,数\n甲,0.30000000000000004,1 200\n乙,0.12345678901234567,2 300\n")
        self.assertEqual(self.says("图表：柱形图，文件：长.csv，数据：比值"), "比值：甲 0.3、乙 0.123456789")
        self.assertEqual(self.says("图表：柱形图，文件：长.csv，数据：数"), "数：甲 1200、乙 2300")
        self.put("号.csv", "货号,数\n2E10,3\n3E5,5\n")  # no numbers
        self.assertEqual(self.says("图表：柱形图，文件：号.csv"), "数：2E10 3、3E5 5")

    def test_names_with_signs_in_the_table(self):
        self.put("号.xlsx", {"一": [["规格（长*宽）", "数"], ["箱子*大*", 12], ["__init__", 4], ["型号[备用](库)", 7], ["a<br>b", 3]]})
        for name in ("报告.docx", "报告.pptx"):
            text = office.read(self.make("图表：柱形图，文件：号.xlsx，带表格\n", name)[0])
            for x in ("规格（长*宽）", "箱子*大*", "__init__", "型号[备用](库)", "a<br>b"):
                self.assertIn(f"| {x} |", text, name)

    def test_two_sheets_without_a_title(self):
        data, _ = self.make("# 报告\n\n图表：柱形图，文件：费用.xlsx，表：六月\n\n图表：柱形图，文件：费用.xlsx，表：六月，标题：无\n\n## 六月\n\n图表：柱形图，文件：费用.xlsx，表：六月\n")
        self.assertEqual([shown(x)[1] for x in charts(data)], ["六月", "", ""])  # the heading says it already

    def test_only_read(self):
        before = (self.dir / "费用.xlsx").read_bytes()
        self.says("图表：柱形图，文件：费用.xlsx，表：六月")
        self.assertEqual((self.dir / "费用.xlsx").read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["费用.xlsx"])


if __name__ == "__main__":
    unittest.main()
