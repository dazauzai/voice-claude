"""Charts in Word and PowerPoint that take their numbers straight from an Excel file: 图表：柱形图，文件：费用.xlsx，表：六月 (office_source.py, office_charts.copied). Which file and which table is meant, that the
numbers are as exact as they are there, and what the model is told: they are a copy."""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

from tests.test_chart_added import MONEY, MONTH, PERCENT, V, book, parts, sheet
from tests.test_chart_words import order
from tests.test_charts import SALES, C, Case, charts, shown
from tests.test_documents import packed, parts_of
from voiceclaude import documents, office, office_source, office_wish

COSTS = [["费用", "预算", "实际"], ["房租", 4.2, 4.2], ["工资", 8.5, 8.65], ["推广", 1.5, 1.52]]
JUNE = "预算：房租 4.2、工资 8.5、推广 1.5；实际：房租 4.2、工资 8.65、推广 1.52"
COPIED = "图里的数是从 Excel 抄过来的，那份 Excel 以后改了，图不会跟着变"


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

    def test_ways_to_name_the_file(self):
        self.put("子目录/2026 年 费用（6月、带表格）.xlsx", {"六月": COSTS})
        for line in ("文件：费用.xlsx，表：六月", "表：六月，文件：费用.xlsx", "数据来源：费用.xlsx，表：六月", "数据：费用.xlsx!六月!A1:C4", "数据源：「费用.xlsx」，表：「六月」", "数据：[费用.xlsx]六月!A1:C4", "数据：'[费用.xlsx]六月'!$A$1:$C$4",
                     "Excel：费用.xlsx，工作表：六月", "工作簿：费用.xlsx 的六月表", "费用.xlsx，表：六月", "文件：费用，表：六月", f"文件：{self.dir / '费用.xlsx'}，表：六月", "文件：`费用.xlsx`，表：六月，区域：A1:C4", "文件：费用.XLSX（六月）", "取自：费用.xlsx，表：六月",
                     "文件：子目录/2026 年 费用（6月、带表格）.xlsx", "文件：子目录\\2026 年 费用（6月、带表格）.xlsx，表：六月，标题：六月", "文件：费用.xlsx 表：六月 标题：六月费用", "文件：费用.xlsx，表：六月，数据：预算、实际", "文件：费用.xlsx，区域：六月!A1:C4"):
            for name in ("报告.docx", "报告.pptx"):
                self.assertEqual(self.says(f"图表：柱形图，{line}", name), JUNE, line)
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
        other = self.put("别处/费用.xlsx", {"六月": [["费用", "数"], ["甲", 1], ["乙", 2]]})
        root, = charts(self.make("图表：柱形图，文件：费用.xlsx\n", find=lambda raw: other)[0])  # where the conversation works comes first
        self.assertEqual(brief(root), "数：甲 1、乙 2")
        self.assertEqual(brief(*charts(self.make("图表：柱形图，文件：费用.xlsx，表：六月\n", find=lambda raw: self.dir / "没有" / raw)[0])), JUNE)  # then beside the new file

    def test_files_that_cannot_be_read(self):
        self.put("旧.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(600))
        self.put("坏.xlsx", b"PK\x03\x04" + bytes(50))
        self.put("字.xlsx", "不是表格")
        self.put("id_rsa", "a,b\n1,2\n")
        for name, why in (("旧.xls", "「旧.xls」是旧格式，读不了。请用户用 Excel 或 WPS 打开，另存为 .xlsx。"), ("坏.xlsx", "「坏.xlsx」不是完整的 Office 文件。"), ("字.xlsx", "「字.xlsx」不是完整的 Office 文件。"),
                          ("id_rsa", "「id_rsa」不能读：这个文件里是密钥")):
            said = self.says(f"图表：柱形图，文件：{name}")
            self.assertTrue(said.startswith("cannot: 「费用」下面的") and why in said, said)

    def test_which_table_is_meant(self):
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

    def test_formulas(self):
        self.put("算好.xlsx", {"一": [["店", "收入", "成本", "利润"], ["甲", 9, 5, V(4, f="B2-C2")], ["乙", 7, 4, V(3, f="B3-C3")]]})
        self.assertEqual(self.says("图表：柱形图，文件：算好.xlsx，数据：利润"), "利润：甲 4、乙 3")
        self.put("没算.xlsx", {"一": [["店", "收入", "成本", "利润"], ["甲", 9, 5, V(None, f="B2-C2")], ["乙", 7, 4, V(None, f="B3-C3")]]})
        said = self.says("图表：柱形图，文件：没算.xlsx，数据：利润")
        self.assertIn("「利润」是公式，「没算.xlsx」里没有存算好的结果。请用户用 Excel 或 WPS 打开它，保存一次；或者把算好的数写成一张表格，这一行放在它下面", said)
        self.assertEqual(self.says("图表：柱形图，文件：没算.xlsx，数据：收入"), "收入：甲 9、乙 7")  # the others are there
        self.assertEqual(self.says("图表：柱形图，文件：没算.xlsx，数据：收入、成本"), "收入：甲 9、乙 7；成本：甲 5、乙 4")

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

    def test_what_is_hidden_there(self):
        rows = [["店", "数", "成本"], ["甲", 3, 1], ["乙", 5, 2], ["丙", 4, 3]]
        self.put("藏.xlsx", {"一": sheet(rows, '<cols><col min="3" max="3" width="9" hidden="1"/></cols>', hidden=(3,))})
        data, told = self.make("图表：柱形图，文件：藏.xlsx\n")
        self.assertEqual(brief(*charts(data)), "数：甲 3、丙 4")
        self.assertIn("有 1 行在 Excel 里是隐藏的，没有画。隐藏的列没有画：成本", told[0])
        self.assertIn("这一列是隐藏的", self.says("图表：柱形图，文件：藏.xlsx，数据：成本"))

    def test_with_its_table(self):
        data, _ = self.make("## 费用\n\n图表：柱形图，文件：费用.xlsx，表：六月，标题：六月费用，带表格\n")
        self.assertEqual(order(data), "HTC")
        self.assertIn("| 费用 | 预算 | 实际 |\n| --- | --- | --- |\n| 房租 | 4.2 | 4.2 |\n| 工资 | 8.5 | 8.65 |\n| 推广 | 1.5 | 1.52 |\n\n图表：柱形图，标题：六月费用\n", office.read(data))
        data, _ = self.make("## 费用\n\n图表：柱形图，文件：费用.xlsx，表：六月，标题：六月费用，带表格\n", "报告.pptx")
        self.assertEqual(len(charts(data)), 1)
        self.assertEqual(sum(b"<a:tbl>" in x for n, x in parts_of(data).items() if n.startswith("ppt/slides/slide")), 1)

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
        data, _ = self.make(f"{SALES}\n图表：柱形图，标题：各店\n数据来源：费用.xlsx\n")
        self.assertEqual((brief(*charts(data)), order(data)), ("销售额：甲 120、乙 98；成本：甲 70、乙 60", "TC-"))

    def test_only_read(self):
        before = (self.dir / "费用.xlsx").read_bytes()
        self.says("图表：柱形图，文件：费用.xlsx，表：六月")
        self.assertEqual((self.dir / "费用.xlsx").read_bytes(), before)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["费用.xlsx"])


if __name__ == "__main__":
    unittest.main()
