"""Charts in the Excel and PowerPoint files that we make (office_charts.py, with office_make.py and office_slides.py) and in those that we read (office.py): the line that asks for one, what of
its table is drawn, where it stands, that every part of the file is in its place. What Office is strict about is held against the order that the standard gives. (Many ways to write the line,
and many small tables: test_chart_choice.py.)"""
from __future__ import annotations

import posixpath
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

from tests.test_documents import packed, parts_of
from voiceclaude import documents, office, office_edit, office_make, office_slides, office_wish

SHOPS = "| 店 | 一季度（万元） | 二季度（万元） |\n|---|---|---|\n| 人民路 | 120.5 | 132 |\n| 解放路 | 98 | 101.2 |\n| 开发区 | 64 | 77 |\n"
SALES = "| 店 | 销售额 | 成本 |\n|---|---|---|\n| 甲 | 120 | 70 |\n| 乙 | 98 | 60 |\n"
HEADS = "| 店 | 人数 |\n|---|---|\n| 甲 | 12 |\n| 乙 | 9 |\n"
C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
X = "{http://schemas.openxmlformats.org/drawingml/2006/spreadsheetDrawing}"
# what may stand in what, in this order (ISO 29500, dml-chart.xsd; only what we write)
ORDER = {"chartSpace": "date1904 lang roundedCorners chart spPr txPr externalData", "chart": "title autoTitleDeleted plotArea legend plotVisOnly dispBlanksAs", "title": "tx overlay txPr",
         "plotArea": "layout barChart catAx dTable spPr", "doughnutChart": "varyColors ser firstSliceAng holeSize", "areaChart": "grouping varyColors ser axId", "scatterChart": "scatterStyle varyColors ser axId", "errBars": "errBarType errValType noEndCap plus minus val", "radarChart": "radarStyle varyColors ser axId", "legend": "legendPos legendEntry layout overlay spPr txPr", "barChart": "barDir grouping varyColors ser gapWidth overlap axId",
         "lineChart": "grouping varyColors ser marker axId", "pieChart": "varyColors ser firstSliceAng", "ser": "idx order tx spPr invertIfNegative marker dPt dLbls trendline errBars cat val xVal yVal smooth", "trendline": "spPr trendlineType dispRSqr dispEq",
         "marker": "symbol size spPr", "dPt": "idx invertIfNegative bubble3D explosion spPr", "dLbls": "dLbl numFmt spPr txPr dLblPos showLegendKey showVal showCatName showSerName showPercent showBubbleSize separator showLeaderLines",
         "dLbl": "idx delete tx numFmt spPr txPr dLblPos showLegendKey showVal showCatName showSerName showPercent showBubbleSize", "scaling": "logBase orientation max min",
         "catAx": "axId scaling delete axPos title numFmt majorTickMark minorTickMark tickLblPos spPr txPr crossAx crosses auto lblAlgn lblOffset tickLblSkip noMultiLvlLbl",
         "valAx": "axId scaling delete axPos majorGridlines title numFmt majorTickMark minorTickMark tickLblPos spPr txPr crossAx crosses crossBetween majorUnit"}


def table(*rows: str) -> str:
    """table("店 销售额", "甲 3") -> Markdown"""
    cells = [r.split(" ") for r in rows]
    return "\n".join("| " + " | ".join(r) + " |" for r in [cells[0], ["---"] * len(cells[0]), *cells[1:]]) + "\n"


def charts(data: bytes) -> list[ET.Element]:
    parts = parts_of(data)
    return [ET.fromstring(parts[n]) for n in sorted((n for n in parts if re.search(r"/charts/chart\d+\.xml$", n)), key=lambda n: int(re.search(r"(\d+)\.xml", n)[1]))]


def shown(root: ET.Element) -> tuple[str, str, dict[str, dict[str, str]]]:
    """(kind, title, {series: {place: number}}) as the file keeps it"""
    kind, title, rows, *_ = office._chart(root)
    return kind, title, {name: {r[0]: r[i] for r in rows[1:]} for i, name in enumerate(rows[0][1:], 1)}


def refs(root: ET.Element) -> list[str]:
    return [e.text for s in root.iter(C + "ser") for e in s.iter(C + "f")]


def one(md: str, line: str = "图表：柱形图") -> dict[str, dict[str, str]]:
    root, = charts(office_make.workbook(f"{md}\n{line}\n"))
    return shown(root)[2]


def told(md: str, line: str = "图表：柱形图") -> str:
    some: list[str] = []
    office_make.workbook(f"{md}\n{line}\n", some)
    return some[0]


class Case(unittest.TestCase):
    def cannot(self, why: str, md: str, line: str = "图表：柱形图", make=lambda t: office_make.workbook(t)) -> None:
        with self.assertRaises(office_wish.Cannot) as e:
            make(f"{md}\n{line}\n")
        self.assertIn(why, str(e.exception))

    def whole(self, data: bytes) -> None:
        """Every part has a type, everything pointed to is there, nothing stands about, and what a chart is made of comes in its order."""
        parts = parts_of(data)
        types = ET.fromstring(parts["[Content_Types].xml"])
        ends, names = ({e.get(k).lstrip("/") for e in types if e.get(k)} for k in ("Extension", "PartName"))
        reached = {"[Content_Types].xml"}
        for name, raw in parts.items():
            self.assertTrue(name == "[Content_Types].xml" or name in names or name.rsplit(".", 1)[-1] in ends - {"xml"}, name)  # (.xml alone does not say what it is)
            if name.endswith(".rels"):
                folder = posixpath.dirname(posixpath.dirname(name))
                owner = posixpath.join(folder, posixpath.basename(name)[:-5]) if posixpath.basename(name) != ".rels" else ""
                its = {e.get("Id"): posixpath.normpath(posixpath.join(folder, e.get("Target"))) for e in ET.fromstring(raw) if e.get("TargetMode") != "External"}
                reached |= {name, *its.values()}
                self.assertTrue(not owner or set(re.findall(rb'r:(?:id|embed)="(\w+)"', parts[owner])) <= {k.encode() for k in its}, name)
            if "/charts/chart" in name and name.endswith(".xml"):
                for group in (x for x in ET.fromstring(raw).find(f".//{C}plotArea") if x.tag.endswith("Chart")):
                    for e in group.iter(C + "dLblPos"):  # another place, and PowerPoint says that the file is damaged
                        self.assertIn(e.get("val"), {"barChart": "outEnd", "lineChart": "t b", "pieChart": "bestFit outEnd", "scatterChart": "r t l b"}.get(group.tag[len(C):], "").split(), name)
                for e in ET.fromstring(raw).iter():
                    if e.tag.startswith(C) and (order := ORDER.get(e.tag[len(C):])):
                        said = [x.tag[len(C):] for x in e]
                        if e.tag == C + "plotArea":  # any kind of chart, then any kind of axis
                            said = ["barChart" if x.endswith("Chart") else "catAx" if x.endswith("Ax") else x for x in said]
                        self.assertEqual(said, sorted(said, key=order.split().index), f"{name}: {e.tag[len(C):]}")
            if name.endswith(".xlsx"):
                self.whole(raw)
        self.assertEqual((set(parts) - reached, names - set(parts), reached - set(parts)), (set(), set(), set()))


class TheLine(Case):
    def test_what_it_asks_for(self):
        for line, want in (("图表：柱形图", ("柱形图", "", [], "")), ("图表：柱状图，标题：各店销售额，数据：一月、二月，按行", ("柱形图", "各店销售额", ["一月", "二月"], "行")), ("**图表**: 趋势图", ("折线图", "", [], "")),
                           ("图表类型：饼状图", ("饼图", "", [], "")), ("- 图表：各店销售额对比柱状图", ("柱形图", "各店销售额对比", [], "")), ("> 图表：柱形图（堆积）", ("堆积柱形图", "", [], "")),
                           ("【图表：横向柱状图，标题：支出（万元）】", ("条形图", "支出（万元）", [], "")), ("图表：折线图，标题：2026 年，各店，数据：甲", ("折线图", "2026 年，各店", ["甲"], "")),
                           ("图表：条形图：各地人数", ("条形图", "各地人数", [], "")), ("图表：3D 柱形图 | 标题：「各店」 | 按列", ("柱形图", "各店", [], "列")), ("chart: line chart, title: Sales", ("折线图", "Sales", [], "")),
                           ("图表：柱形图，标题：按行业看", ("柱形图", "按行业看", [], "")), ("图表：分组柱状图", ("柱形图", "", [], "")), ("图表：横向堆积柱状图", ("堆积条形图", "", [], "")),
                           ("图表：折线图（堆积）", ("折线图", "", [], ""))):
            w = office_wish.wish(line)
            self.assertEqual((w.kind, w.title, w.only, w.by), want, line)
        w = office_wish.wish("图表：柱形图，全画，带表格，颜色：红")
        self.assertEqual((w.all, w.table, w.lost), (True, True, ["颜色：红"]))

    def test_other_lines_are_words(self):
        for line in ("图表：见附件", "图：公司大门", "图：各店销售额柱状图", "图表说明：柱形图", "这张图表：柱形图", "| 图表：柱形图 | 3 |", "柱形图", ""):
            self.assertFalse(office_wish.asks(line), line)
        for line in ("- 图表：柱形图", "图表：各店销售额对比柱状图"):  # an outline that somebody wrote, with no table by it
            self.assertEqual((office_wish.asks(line), office_wish.asks(line, alone=True)), (True, False), line)

    def test_kinds_that_are_not_drawn(self):
        for kind in ("雷达图", "气泡图", "百分比堆积面积图", "复合饼图", "百分比堆积柱形图", "瀑布图", "词云", "地图"):
            self.cannot(f"{kind}还画不了。能画的有柱形图、", SHOPS, f"图表：{kind}")
        for kind in ("饼图+折线图", "柱状图和折线图", "折线图、饼图"):  # (with 和 it may as well be two of them)
            self.cannot("两种图合在一张里，只会画「柱形图＋折线图」。", SHOPS, f"图表：{kind}")

    def test_to_which_table_it_belongs(self):
        for order, want in (("tc", [0]), ("tcc", [0, 0]), ("tctc", [0, 1]), ("ct", [0]), ("ctct", [0, 1]), ("cctc", [0, 0, 0]), ("ttc", [1]), ("c", [-1]),
                            ("tct", [0]), ("tc-t", [0]), ("t-ct", [1]), ("t-c-t", [0]), ("t-ctc", [0, 1]), ("t-cct", [0, 0]), ("-ct", [0])):  # -: words between
            self.assertEqual(office_make.whose([{"t": None, "-": ""}.get(x, x) for x in order], [[]] * order.count("t")), want, order)

    def test_where_a_table_ends(self):
        at = lambda *lines: office_make.table_at(["| 店 | 数 |", "|:---|---:|", "| 甲 | 3 |", *lines], 0)
        self.assertEqual(at("都涨了", "| 乙 | 5 |"), ([["店", "数"], ["甲", "3"]], ["left", "right"], 3))
        self.assertEqual(at("图表：柱形图，标题：线上|门店")[2], 3)
        self.assertEqual(at("| 图表：柱形图 | 5 | 6 |", "| 丙 |")[0][2:], [["图表：柱形图", "5"], ["丙", ""]])
        self.assertEqual(office_make.table_at(["a | b", ":-: | :--", "图表：柱形图 | 3"], 0), ([["a", "b"], ["图表：柱形图", "3"]], ["center", "left"], 3))

    def test_a_long_line_does_not_take_long(self):
        for line in ("图表：" + " " * 50000 + "x", " " * 50000 + "图", "图表：柱形图" + "，" * 50000, "图表：" + "各" * 50000 + "柱形图", "图表：柱形图，标题：" + "（" * 20000):
            office_wish.asks(line)


class WhatIsDrawn(Case):
    def test_sums_are_left_out(self):
        for name in ("合计", "总计", "合计（万元）", "本月小计", "Total"):
            self.assertEqual([*one(table("店 数", "甲 3", "乙 5", f"{name} 8"))["数"]], ["甲", "乙"], name)
            self.assertEqual([*one(table(f"店 线上 门店 {name}", "甲 3 4 7", "乙 5 1 6"))], ["线上", "门店"], name)
        self.assertEqual([*one(table("店 数", "甲 3", "乙 5", "合计 8"), "图表：柱形图，全画")["数"]], ["甲", "乙", "合计"])
        self.assertEqual([*one(table("店 数", "甲 3", "乙 5", "合计 8"), "图表：柱形图，数据：甲、合计")["数"]], ["甲", "合计"])
        self.assertEqual([*one(table("月 合计", "1月 3", "2月 5"))], ["合计"])  # nothing else is there
        self.assertEqual([*one(table("店 线上 门店 合计", "甲 3 4 7", "乙 5 1 6"), "图表：柱形图，数据：合计")], ["合计"])
        self.assertNotIn("没有画", told(table("店 线上 门店 合计", "甲 3 4 7", "乙 5 1 6"), "图表：柱形图，数据：线上"))  # that was asked for

    def test_sums_that_only_add_up(self):
        self.assertEqual([*one(table("产品 一季度 二季度 全年", "茶 3 4 7", "水 5 1 6"))], ["一季度", "二季度"])
        self.assertEqual([*one(table("店 数 均价", "甲 3 20", "乙 5 30", "全公司 8 26"))["数"]], ["甲", "乙"])  # an average does not add up
        self.assertEqual([*one(table("店 数", "总店 9", "甲 3", "乙 5"))["数"]], ["总店", "甲", "乙"])
        self.assertEqual([*one(table("月 收入 成本 利润", "1月 7 4 3", "2月 9 5 4"))], ["收入", "成本", "利润"])
        self.assertEqual([*one(table("地区 数", "华东 10", "华南 20", "小计 30", "全国 30"))["数"]], ["华东", "华南"])  # a sum is not added to its parts
        self.assertEqual([*one(table("店 数", "分店 10", "总部 10"))["数"]], ["分店", "总部"])  # one beside another is no sum

    def test_one_measure_in_one_chart(self):
        md = table("店 销售额 占比", "甲 30 60%", "乙 20 40%")
        self.assertEqual([*one(md)], ["销售额"])
        self.assertEqual(one(md, "图表：柱形图，数据：占比"), {"占比": {"甲": "60%", "乙": "40%"}})
        self.cannot("柱形图只有一个刻度，放不下两种。换成「柱形图＋折线图，折线：占比」，或者分成两张图", md, "图表：柱形图，数据：销售额、占比")
        self.assertEqual([*one(table("店 销售额 增长率", "甲 30 =B2/20-1", "乙 20 =B3/18-1"))], ["销售额"])  # a formula, told by its name
        md = table("项目 一月 二月", "收入 100 120", "成本 60 70", "毛利率 40% 42%")
        self.assertEqual(one(md), {"一月": {"收入": "100", "成本": "60"}, "二月": {"收入": "120", "成本": "70"}})
        self.assertIn("没有画：毛利率（不是一个刻度）", told(md))
        self.assertIn("没有画：毛利率（百分比，和别的不是一个刻度）", told(md, "图表：折线图"))

    def test_columns_that_are_no_numbers(self):
        md = table("序号 店 负责人 工号 销售额", "1 甲 陈一 1001 30", "2 乙 林二 1002 20")
        self.assertEqual(one(md), {"销售额": {"甲": "30", "乙": "20"}})
        self.assertEqual(one(md, "图表：柱形图，数据：店、销售额"), {"销售额": {"甲": "30", "乙": "20"}})
        self.assertEqual(one(table("序号 数", "1 3", "2 5")), {"数": {"1": "3", "2": "5"}})
        self.cannot("里没有数", md, "图表：柱形图，数据：负责人")
        self.cannot("列有：序号、负责人、工号、销售额；行有：甲、乙", md, "图表：柱形图，数据：利润")
        self.cannot("没有数，画不成图", table("店 负责人", "甲 陈一"))
        self.cannot("只有表头", "| 店 | 数 |\n|---|---|\n")
        self.cannot("「1200元」", table("店 数", "甲 1200元", "乙 900元"))  # in a sheet a word is a word
        self.assertIn("「押金」没有画：里面写着「1200元」，不算数", told(table("店 数 押金", "甲 3 1200元", "乙 4 900元")))
        self.assertIn("画的是数。「押金」没有画：里面写着「已退」", told(table("店 数 押金", "甲 3 1200", "乙 4 已退")))
        self.assertNotIn("押金", told(table("店 数 押金", "甲 3 1200", "乙 4 已退"), "图表：柱形图，数据：数"))
        self.cannot("「见附表」不算数", table("店 数", "甲 3", "乙 4", "合计 见附表"), "图表：柱形图，全画")
        self.cannot("或者都空着", table("店 数", "甲 -", "乙 -", "丙 4"), "图表：柱形图，数据：甲、乙")
        self.assertEqual([*one("| 店 | 数 |\n|---|---|\n| 甲 | 3 |\n|  |  |\n| 乙 | 5 |\n")["数"]], ["甲", "乙"])  # a line of nothing

    def test_named_by_a_part(self):
        self.assertEqual([*one(SHOPS, "图表：柱形图，数据：二季度")], ["二季度（万元）"])
        self.assertEqual([*one(SHOPS, "图表：柱形图，数据：一季度和二季度")], ["一季度（万元）", "二季度（万元）"])
        self.assertEqual(one(SHOPS, "图表：柱形图，数据：人民路、开发区")["一季度（万元）"], {"人民路": "120.5", "开发区": "64"})
        self.cannot("「季度」对得上好几个：一季度（万元）、二季度（万元）。写全名", SHOPS, "图表：柱形图，数据：季度")  # which of the two?

    def test_what_goes_on_in_time_stands_along_the_axis(self):
        md = table("产品 1月 2月 3月", "茶 3 4 7", "水 5 1 6", "酒 2 2 9", "奶 1 8 3")
        self.assertEqual(one(md, "图表：折线图")["茶"], {"1月": "3", "2月": "4", "3月": "7"})
        self.assertEqual([*one(md)], ["1月", "2月", "3月"])  # columns: more rows than months
        self.assertEqual([*one(table("产品 1月 2月 3月", "茶 3 4 7", "水 5 1 6"))], ["茶", "水"])
        self.assertEqual([*one(md, "图表：柱形图，按行")], ["茶", "水", "酒", "奶"])
        self.assertEqual([*one(md, "图表：折线图，按列")], ["1月", "2月", "3月"])
        self.assertEqual(one(table("名称 甲 乙 丙", "人数 3 4 7")), {"人数": {"甲": "3", "乙": "4", "丙": "7"}})  # a single row
        self.assertEqual(one("| 甲 | 乙 |\n|---|---|\n| 3 | 4 |\n"), {"": {"甲": "3", "乙": "4"}})  # and nothing before it
        self.assertEqual(one(table("年份 收入 成本", "2025 3 4")), {"2025": {"收入": "3", "成本": "4"}})
        self.assertEqual(one(table("月份 收入 成本", "3 7 4")), {"3": {"收入": "7", "成本": "4"}})

    def test_the_axis_that_was_asked_for(self):
        md = table("店 负责人 数", "甲 陈一 3", "乙 林二 5")
        self.assertEqual(one(md, "图表：柱形图，横轴：负责人"), {"数": {"陈一": "3", "林二": "5"}})
        self.assertIn("没有叫「城市」的列，横轴用的是「店」这一列", told(md, "图表：柱形图，横轴：城市"))
        self.assertNotIn("没有叫", told(table("产品 1月 2月 3月", "茶 3 4 7", "水 5 1 6"), "图表：折线图，横轴：月份"))  # so it is, without a column of that name

    def test_records_are_no_series(self):
        md = table("日期 项目 金额", "3月1日 打车 30", "3月1日 午饭 45", "3月2日 打车 28")
        self.cannot("另做一张汇总表", md)
        self.assertEqual(one(md, "图表：柱形图，横轴：项目")["金额"]["午饭"], "45")
        self.assertIn("画的是数", told(table("店 数 备注", "甲 3 正常", "甲 4 正常", "乙 5 正常")))  # nothing tells the two apart, and they stand beside each other

    def test_pies(self):
        self.assertEqual(one(SHOPS, "图表：饼图"), {"一季度（万元）": {"人民路": "120.5", "解放路": "98", "开发区": "64"}})
        self.assertIn("画的是一季度（万元）。饼图只画一组，画的是「一季度（万元）」。没有画：二季度（万元）", told(SHOPS, "图表：饼图"))
        pieces = lambda n: told(table("项目 数", *(f"第{i}项 {i}" for i in range(1, n + 1))), "图表：饼图")
        self.assertEqual([pieces(8).partition("画的是数")[2], pieces(9).partition("画的是数")[2]], ["", "。有 9 块，太碎，换成条形图更清楚"])
        self.assertIn("等 12 个", pieces(12))
        self.cannot("饼图只能画一组", SHOPS, "图表：饼图，数据：一季度、二季度")
        self.cannot("有负数", table("部门 结余", "甲 3", "乙 -4"), "图表：饼图")
        two = "| 区 | 店 | 1月 | 2月 |\n|---|---|---|---|\n| 华东 | 一店 | 3 | 4 |\n| 华东 | 二店 | 5 | 6 |\n| 合计 | | 8 | 10 |\n"  # its name stands beside those of the others
        self.assertEqual([[*one(two, line)] for line in ("图表：折线图，全画", "图表：折线图，全画，按列")], [["一店", "二店", "合计"], ["1月", "2月"]])
        self.assertEqual([*one(two, "图表：折线图，全画，按列")["1月"]], ["一店", "二店", "合计"])
        self.cannot("都是 0", table("部门 结余", "甲 0", "乙 0"), "图表：饼图")
        self.assertEqual(one(table("店 数", "甲 0", "乙 0")), {"数": {"甲": "0", "乙": "0"}})
        self.cannot("有 13 块", table("项目 数", *(f"第{i}项 {i}" for i in range(1, 14))), "图表：饼图")

    def test_too_much_and_too_little(self):
        many = lambda n: table("店 " + " ".join(f"组{i}" for i in range(n)), *(f"店{k} " + " ".join("3" * n) for k in range(20)))
        self.cannot("最多 12 组", many(13))
        self.assertEqual(len(one(many(12))), 12)
        self.assertIn("有 7 组，颜色不好分", told(many(7)))
        self.assertNotIn("颜色不好分", told(many(6)))
        self.cannot("只有一个数", table("店 数", "甲 3"))

    def test_what_is_told(self):
        self.assertEqual(told("# 各店\n" + table("店 销售额 占比", "甲 30 60%", "乙 - 40%", "合计 30 100%"), "图表：柱形图，标题：各店，颜色：红"),
                         "表「各店」，表格右边，从 E2 起：柱形图「各店」，横轴是店：甲、乙；画的是销售额。没有画：合计（行）、占比（百分比，和别的不是一个刻度）。"
                         "「颜色：红」没有用上：能写的有 标题、数据、横轴、单位、按行、按列、全画、带表格。1 个格子里写着「-」，不是数：格子留空了，图里也空着")
        self.assertIn("「乙」比「甲」小太多", told(table("店 甲 乙", "一 30000 20", "二 40000 30")))
        self.assertIn("：折线图，横轴：1月、2月、3月；画的是茶、水", told(table("产品 1月 2月 3月", "茶 3 4 7", "水 5 1 6"), "图表：折线图"))
        self.assertIn("名字只能用很小的字", told(table("店 数", *(f"店{i} {i}" for i in range(1, 200))), "图表：条形图"))
        self.assertNotIn("名字只能用很小的字", told(table("店 数", *(f"店{i} {i}" for i in range(1, 100))), "图表：条形图"))


class InASheet(Case):
    def test_it_is_made_of_the_cells(self):
        data = office_make.workbook(f"# 各店\n{SHOPS}\n图表：柱形图，标题：各店销售额\n图表：折线图，数据：二季度\n\n# 别的\n字\n")
        self.whole(data)
        first, second = charts(data)
        self.assertEqual(refs(first), ["'各店'!$B$1", "'各店'!$A$2:$A$4", "'各店'!$B$2:$B$4", "'各店'!$C$1", "'各店'!$A$2:$A$4", "'各店'!$C$2:$C$4"])
        self.assertEqual(shown(second), ("折线图", "二季度（万元）", {"二季度（万元）": {"人民路": "132", "解放路": "101.2", "开发区": "77"}}))
        parts = parts_of(data)
        self.assertIn(b'</sheetData><drawing r:id="rId1"/></worksheet>', parts["xl/worksheets/sheet1.xml"])
        self.assertNotIn("xl/worksheets/_rels/sheet2.xml.rels", parts)
        at = [(int(a[0][0].text), int(a[0][2].text), int(a[1].get("cy"))) for a in ET.fromstring(parts["xl/drawings/drawing1.xml"])]
        self.assertEqual([a[:2] for a in at][0], (4, 1))  # a column between, and under the row that stays in sight
        self.assertGreaterEqual((at[1][1] - at[0][1]) * 13.5 * 12700, at[0][2])  # one under the other
        self.assertTrue(documents.same(data, office_make.workbook(f"# 各店\n{SHOPS}\n图表：柱形图，标题：各店销售额\n图表：折线图，数据：二季度\n\n# 别的\n字\n")))

    def test_what_is_left_out_parts_the_cells(self):
        root, = charts(office_make.workbook(table("店 数", "甲 3", "本组小计 3", "乙 5", "丙 4", "合计 12") + "图表：柱形图"))
        self.assertEqual(refs(root), ["'Sheet1'!$B$1", "('Sheet1'!$A$2,'Sheet1'!$A$4:$A$5)", "('Sheet1'!$B$2,'Sheet1'!$B$4:$B$5)"])
        root, = charts(office_make.workbook(table("产品 1月 2月 小计 3月", "茶 3 4 7 7", "水 5 1 6 6") + "图表：折线图"))
        self.assertEqual(refs(root)[3:], ["'Sheet1'!$A$3", "('Sheet1'!$B$1:$C$1,'Sheet1'!$E$1)", "('Sheet1'!$B$3:$C$3,'Sheet1'!$E$3)"])

    def test_the_first_row(self):
        """Names, in bold and always in sight; not when it holds numbers, or nothing in one cell."""
        its = lambda text: [(m[1], m[2] == str(office_make.HEADER)) for m in re.finditer(r'<c r="(\w+)" s="(\d)"', parts_of(office_make.workbook(text))["xl/worksheets/sheet1.xml"].decode())]
        self.assertEqual(its("店,数\n甲,3"), [("A1", True), ("B1", True), ("A2", False), ("B2", False)])
        for text in ("1,2\n3,4", "| | 数 |\n|---|---|\n| 甲 | 3 |"):
            self.assertEqual({bold for _, bold in its(text)}, {False}, text)
        self.assertEqual(office_make.sheets_of("| 店 | `数` |\n|---|---|\n| **甲** | `3` |")[0].rows, [["店", "数"], ["甲", "3"]])

    def test_names_of_sheets(self):
        root, = charts(office_make.workbook("# 陈一's 店\n" + SHOPS + "图表：饼图"))
        self.assertEqual(refs(root)[0], "'陈一''s 店'!$B$1")

    def test_the_second_table_of_a_sheet(self):
        data = office_make.workbook(f"上半年\n\n{SHOPS}\n图表：柱形图\n\n{table('月 数', '1月 3', '2月 5')}\n图表：折线图\n")
        self.whole(data)
        self.assertEqual([refs(c)[1] for c in charts(data)], ["'Sheet1'!$A$4:$A$6", "'Sheet1'!$A$9:$A$10"])
        self.assertEqual([a[0][2].text for a in ET.fromstring(parts_of(data)["xl/drawings/drawing1.xml"])], ["2", "21"])  # beside its table; under the first chart

    def test_a_wide_sheet_has_it_below(self):
        data = office_make.workbook(table("产品 " + " ".join(f"{i}月" for i in range(1, 13)), "茶 " + " ".join("345678912345"), "水 " + " ".join("222233334444")) + "图表：折线图")
        anchor, = ET.fromstring(parts_of(data)["xl/drawings/drawing1.xml"])
        self.assertEqual((anchor[0][0].text, anchor[0][2].text), ("0", "4"))
        long = office_make.workbook(table("天 " + " ".join(f"第{i}家分店" for i in range(1, 13)), *(f"第{d}天 " + " ".join("345678912345") for d in range(1, 50))) + "图表：折线图")
        anchor, = ET.fromstring(parts_of(long)["xl/drawings/drawing1.xml"])
        self.assertEqual((anchor[0][0].text, anchor[0][2].text), ("14", "1"))  # under fifty rows nobody would find it

    def test_csv(self):
        root, = charts(office_make.workbook("三月的\n店,数\n甲,3\n乙,5\n\n图表：柱形图"))
        self.assertEqual((refs(root)[1], shown(root)[2]), ("'Sheet1'!$A$3:$A$4", {"数": {"甲": "3", "乙": "5"}}))
        self.cannot("这张工作表里没有表格", "只有一句话")

    def test_csv_with_more(self):
        its = lambda text: [(s.name, s.rows, len(s.charts)) for s in office_make.sheets_of(text)]
        self.assertEqual([(s.tables, s.charts) for text in ("店,数\n甲,3\n乙,5\n图表：柱形图", "图表：柱形图\n三月的\n店,数\n甲,3") for s in office_make.sheets_of(text)], [([(0, 3)], [("图表：柱形图", 0)]), ([(1, 2)], [("图表：柱形图", 0)])])
        rows = [["店", "数"], ["甲", "3"], ["乙", "5"]]
        for text in ("图表：柱形图\n店,数\n甲,3\n乙,5", "店,数\n甲,3\n乙,5\n图表：柱形图，标题：各店", "店,数\n甲,3\n乙,5\n\n图表：柱形图,标题：各店", "店,数\n甲,3\n乙,5\n图表：横着的柱形图\n标题：各店"):
            self.assertEqual(its(text), [("Sheet1", rows, 1)], text)
        self.assertEqual(its("名称,数\n图表：柱形图,3\n图表：饼图,4"), [("Sheet1", [["名称", "数"], ["图表：柱形图", "3"], ["图表：饼图", "4"]], 0)])  # rows of the table that begin so
        self.assertEqual(its("# 各店\n店,数\n甲,3\n乙,5\n\n## 图表：柱形图"), [("各店", rows, 1)])
        self.assertEqual(its(f"# 各店\n{HEADS}\n## 图表：柱形图\n三月,四月都涨了")[0][2], 1)  # one line with a comma is no table
        self.cannot("雷达图还画不了", "店,数\n甲,3", "图表：雷达图")

    def test_lines_under_the_line_belong_to_it(self):
        for more in ("标题：各店销售额\n数据：销售额", "- 标题：各店销售额\n- 数据：销售额", "**标题：各店销售额**\n**数据：销售额**"):
            some: list[str] = []
            text = f"# 各店\n{SALES}\n图表：柱形图\n{more}\n说明：都涨了\n"
            office_make.workbook(text, some)
            self.assertEqual((some, office_make.sheets_of(text)[0].rows[3:]), (["表「各店」，表格右边，从 E2 起：柱形图「各店销售额」，横轴是店：甲、乙；画的是销售额"], [["说明：都涨了"]]), more)

    def test_a_heading_that_asks(self):
        its = lambda text: [(s.name, len(s.rows), [(office_wish.wish(line).kind, t) for line, t in s.charts]) for s in office_make.sheets_of(text)]
        for text, want in ((f"# 各店\n{SALES}\n## 图表：柱形图，标题：各店销售额\n", [("各店", 3, [("柱形图", 0)])]),  # that of the table above
                           (f"# 各店\n{SALES}\n## 图表：饼图，标题：人数\n{HEADS}", [("各店", 3, []), ("人数", 3, [("饼图", 0)])]), (f"## 图表：各店销售额柱形图\n{SALES}\n图表：条形图\n", [("各店销售额", 3, [("条形图", 0)])]),
                           (f"# 经营数据\n## 各店\n{SALES}", [("各店", 3, [])]), (f"# 待填\n# 各店\n{SALES}", [("待填", 0, []), ("各店", 3, [])])):
            self.assertEqual(its(text), want, text)
        self.cannot("雷达图还画不了", f"## 图表：雷达图\n{HEADS}", "")

    def test_to_which_table_a_line_belongs(self):
        its = lambda text: [t for _, t in office_make.sheets_of(text)[0].charts]
        for text, want in ((f"{SALES}\n下面是人数\n\n图表：柱形图\n{HEADS}", [1]), (f"{SALES}图表：柱形图\n\n{HEADS}图表：条形图", [0, 1]), (f"图表：柱形图\n{SALES}图表：条形图\n{HEADS}", [0, 1]), (f"{SALES}\n说一句\n图表：柱形图\n", [0])):
            self.assertEqual(its(text), want, text)

    def test_when_a_table_may_have_been_forgotten(self):
        """Two charts are of the last table, and one before it has none."""
        def said(text: str) -> bool:
            some: list[str] = []
            office_make.workbook(text, some)
            return "几张图画的是同一张表格，上面有表格没画：要画它，把那一行「图表：…」放在它下面" in some
        two = "图表：柱形图\n图表：饼图\n"
        for text, want in ((f"{SALES}\n{HEADS}{two}", True), (f"# 甲\n{SALES}\n# 乙\n{HEADS}{two}", True), (f"# 甲\n{SALES}图表：柱形图\n# 乙\n{HEADS}{two}", False), (f"{SALES}\n{HEADS}图表：柱形图\n", False), (f"{SALES}{two}\n{HEADS}", False), (f"{SALES}{two}", False)):
            self.assertEqual(said(text), want, text)

    def test_a_row_that_begins_so(self):
        for text in ("| 名称 | 数 |\n|---|---|\n| 图表：柱形图 | 3 |\n| 图：饼图 | 4 |", "名称 | 数\n---|---\n图表：柱形图 | 3\n图：饼图 | 4\n"):
            self.assertEqual([(s.rows, s.charts) for s in office_make.sheets_of(text)], [([["名称", "数"], ["图表：柱形图", "3"], ["图：饼图", "4"]], [])], text)

    def test_what_the_numbers_are_in(self):
        """单位：万元 above the table, or in the line."""
        for unit in ("单位：万元", "（单位：万元）"):
            self.assertEqual([shown(*charts(office_make.workbook(f"{unit}\n\n{SALES}图表：柱形图{more}")))[1] for more in ("", "，标题：各店", "，标题：各店（万元）", "，数据：成本", "，单位：元")],
                             ["单位：万元", "各店（万元）", "各店（万元）", "成本（万元）", "单位：元"], unit)
        self.assertEqual(shown(*charts(office_make.workbook(f"单位：市场部\n{SALES}图表：柱形图")))[1], "")
        many = "| 店 | 销售额 | 客流 | 毛利率 |\n|---|---|---|---|\n| 甲 | 300 | 41 | 12% |\n| 乙 | 500 | 52 | 14% |\n"  # of these only one is in 元
        for what, title in (("销售额", "销售额（元）"), ("客流", "客流"), ("毛利率", "毛利率"), ("客流，单位：人次", "客流（人次）")):
            for make in (office_make.workbook, lambda t: office_make.word(t, None, []), lambda t: office_slides.make(t, None)):
                self.assertEqual(shown(*charts(make(f"## 一\n\n单位：元\n\n{many}\n图表：柱形图，数据：{what}\n")))[1], title)
        self.assertEqual(shown(*charts(office_make.workbook(f"{SHOPS}图表：柱形图，单位：万元，标题：各店")))[1], "各店")  # the names of the series say it already
        self.assertEqual(shown(*charts(office_make.workbook(f"单位：万元\n\n{HEADS}图表：饼图，标题：各店")))[1], "各店")  # its labels are per cents

    def test_long_names_of_sheets(self):
        """31 letters at most, as Windows counts them, and a chart has to find its sheet."""
        for name in ("很长的名字" * 9, "📊" * 20 + "各店", "a" * 40, "各店 / 销售 [三月]?*:"):
            parts = parts_of(office_make.workbook(f"# {name}\n{SALES}图表：柱形图\n# {name}\n{HEADS}图表：柱形图\n"))
            names = re.findall(r'<sheet name="([^"]*)"', parts["xl/workbook.xml"].decode())
            self.assertTrue(len({*names}) == 2 and all(0 < len(x.encode("utf-16-le")) <= 62 for x in names), names)
            self.assertEqual([refs(ET.fromstring(parts[f"xl/charts/chart{i}.xml"]))[0].rpartition("!")[0] for i in (1, 2)], [f"'{x}'" for x in names])

    def test_words_for_nothing_leave_the_cell_empty(self):
        data = office_make.workbook(table("店 数 备注", "甲 3 -", "乙 - 无", "丙 4 好") + "图表：柱形图")  # Excel draws a word as 0
        self.assertIn("| 3 | 乙 |  | 无 |", office.read(data))
        self.assertIn("| 2 | 甲 | 3 | - |", office.read(data))
        self.assertEqual(shown(*charts(data))[2]["数"], {"甲": "3", "乙": "", "丙": "4"})

    def test_formulas(self):
        """What comes out of them nobody knows here."""
        root, = charts(office_make.workbook(table("店 单价 数量 金额", "甲 3 4 =B2*C2", "乙 5 2 =B3*C3") + "图表：柱形图，数据：金额"))
        self.assertEqual((refs(root)[2], [e for e in root.iter(C + "v") if e.text == "0"]), ("'Sheet1'!$D$2:$D$3", []))
        self.assertEqual((root.find(f".//{C}dLbls"), root.find(f".//{C}valAx/{C}delete").get("val")), (None, "0"))  # 33.3333333333 at a mark

    def test_numbers_and_days_along_the_axis(self):
        root, = charts(office_make.workbook(table("年份 数", "2024 3", "2025 5") + "图表：柱形图"))
        self.assertEqual((shown(root)[2]["数"], root.find(f".//{C}cat/{C}numRef") is None), ({"2024": "3", "2025": "5"}, False))
        root, = charts(office_make.workbook(table("产品 2024 2025", "茶 3 4", "水 5 1") + "图表：折线图"))
        self.assertEqual((shown(root)[2]["茶"], root.find(f".//{C}cat/{C}numRef") is None), ({"2024": "3", "2025": "4"}, False))
        root, = charts(office_make.workbook(table("日期 数", "2026-03-01 3", "2026-03-02 5") + "图表：折线图"))
        self.assertEqual(shown(root)[2]["数"], {"2026-03-01": "3", "2026-03-02": "5"})
        look = lambda root: (root.find(f".//{C}cat/{C}numRef/{C}numCache/{C}formatCode").text, root.find(f".//{C}catAx/{C}numFmt").get("formatCode"), root.find(f".//{C}cat//{C}v").text)
        self.assertEqual(look(root), ("yyyy\\-mm\\-dd", "yyyy\\-mm\\-dd", "46082"))
        root, = charts(office_make.workbook("| 时间 | 数 |\n|---|---|\n| 2026-03-01 06:00 | 3 |\n| 2026-03-02 | 5 |\n图表：折线图"))
        self.assertEqual(look(root), ("yyyy\\-mm\\-dd\\ hh:mm", "yyyy\\-mm\\-dd\\ hh:mm", "46082.25"))

    def test_a_line_without_a_kind_stays(self):
        self.assertIn("图表：见下一页", office.read(office_make.workbook(SHOPS + "\n图表：见下一页\n")))
        self.assertEqual(office_wish.missed(SHOPS + "\n图表：见下一页\n\n字\n图表：随便\n"), [f"「图表：见下一页」没看出要画哪种图，当成文字写进去了。能画的有{office_wish.KINDS}"])
        self.assertEqual(office_wish.missed(SHOPS + "\n图表：柱形图\n"), [])


class HowItLooks(Case):
    def drawn(self, md: str, line: str) -> ET.Element:
        data = office_make.workbook(md + line)
        self.whole(data)
        return charts(data)[0]

    def test_columns_begin_at_nought(self):
        """Also when somebody has made the numbers more alike later. Where there may be some below 0, nothing is fixed: they have to be seen."""
        def lowest(md: str, line: str = "图表：柱形图") -> list[str | None]:
            root = self.drawn(md, line)
            return [x is not None and x.get("val") for x in (root.find(f".//{C}scaling/{C}min"), root.find(f".//{C}scaling/{C}max"))]
        far = lambda *some: table("店 数", *(f"店{i} {v}" for i, v in enumerate(some)))
        self.assertEqual([lowest(far(*some)) for some in ([9800] * 20 + [9900], [-9800] * 20 + [-9900], [-5] * 20 + [5], [98, 3, 64], [0, 0, 5])], [["0", False], [False, "0"], [False] * 2, ["0", False], ["0", False]])
        self.assertEqual(lowest(far(98, 97), "图表：折线图"), [False] * 2)
        profit = lambda *some: table("店 利润", *(f"店{i} {v}" for i, v in enumerate(some)))
        self.assertEqual([lowest(profit(98, 3, 64)), lowest(profit(98, 97)), lowest(profit(98, 3, 64), "图表：条形图，标题：各店")], [[False] * 2, ["0", False], [False] * 2])
        both = table("店 甲 乙", "一 900 10", "二 950 12")
        self.assertEqual([lowest(both), lowest(both, "图表：堆积柱形图")], [["0", False]] * 2)
        self.assertEqual([lowest(table("店 甲 乙 数", "一 9 1 =B2*C2", "二 8 2 =B3*C3"), "图表：柱形图，数据：数"), lowest(table("店 甲 乙 数", "一 9 1 =B2-C2", "二 8 2 =B3-C3"), "图表：柱形图，数据：数")],
                         [["0", False], [False] * 2])  # what comes out of a formula nobody knows here

    def test_numbers_stand_at_the_marks_when_there_is_room(self):
        few, many = self.drawn(SHOPS, "图表：柱形图"), self.drawn(table("店 数", *(f"店{i} {i + 1}" for i in range(20))), "图表：柱形图")
        self.assertEqual([len(root.findall(f".//{C}dLbls")) for root in (few, many)], [2, 0])
        self.assertEqual([root.find(f".//{C}valAx/{C}delete").get("val") for root in (few, many)], ["1", "0"])
        self.assertEqual([root.find(f".//{C}majorGridlines") is None for root in (few, many)], [True, False])
        self.assertEqual(self.drawn(SHOPS, "图表：堆积柱形图").findall(f".//{C}dLbls"), [])
        self.assertEqual([len(self.drawn(SHOPS, line).findall(f".//{C}dLbls")) for line in ("图表：折线图", "图表：折线图，数据：一季度")], [0, 1])  # two lines cross their numbers
        self.assertEqual(few.find(f".//{C}dLbls/{C}numFmt").get("formatCode"), "0.0")  # all alike: 132.0 beside 120.5
        long = self.drawn(table("店 甲 乙 丙", *(f"店{i} 1234567.25 2345678.5 3456789.75" for i in range(4))), "图表：柱形图")
        self.assertEqual(long.findall(f".//{C}dLbls"), [])

    def test_lines_have_the_low_ones_below(self):
        root = self.drawn(table("月 数", "1月 5", "2月 3", "3月 8", "4月 9"), "图表：折线图")
        low = lambda root: [(d.find(C + "idx").get("val"), d.find(C + "dLblPos").get("val")) for d in root.iter(C + "dLbl")]
        self.assertEqual(low(root), [("1", "b")])
        self.assertEqual(low(self.drawn(table("月 数", "1月 5", "2月 -", "3月 3", "4月 8", "5月 6"), "图表：折线图")), [("0", "b"), ("2", "b"), ("4", "b")])  # none beside it on one side

    def test_how_the_numbers_are_written(self):
        """At the marks as the table has them, along the axis as short as they can be."""
        def look(line: str, *rows: str) -> tuple[str | None, str, str]:
            root = self.drawn(table("店 数", *rows), line)
            marks, axis = root.find(f".//{C}dLbls/{C}numFmt"), root.find(f".//{C}valAx")
            return marks is not None and marks.get("formatCode"), axis is not None and axis.find(C + "numFmt").get("formatCode"), root.find(f".//{C}val//{C}formatCode").text
        many = lambda how: [f"店{i} " + how.format(i) for i in range(1, 21)]
        for line, rows, want in (("图表：柱形图", ["甲 1200", "乙 900"], ("#,##0", "#,##0", "#,##0")), ("图表：柱形图", ["甲 1200.5", "乙 900.25"], ("#,##0.00", "#,##0", "#,##0.00")),
                                 ("图表：柱形图", many("{}00"), (False, "#,##0", "#,##0")), ("图表：柱形图", many("{}0"), (False, "General", "General")), ("图表：柱形图", many("{}0%"), (False, "0%", "0%")),
                                 ("图表：柱形图", many("0.{}%"), (False, "0.0%", "0.00%")), ("图表：饼图", ["甲 30", "乙 70"], ("0%", False, "General")), ("图表：饼图", ["甲 3", "乙 97"], ("0.0%", False, "General"))):
            self.assertEqual(look(line, *rows), want, (line, rows[0]))

    def test_more_of_them_get_more_room(self):
        size = lambda kind, n: tuple(int(e.get(k)) / 914400 for e in ET.fromstring(parts_of(office_make.workbook(table("店 数", *(f"店{i} {i}" for i in range(1, n + 1))) + f"图表：{kind}"))["xl/drawings/drawing1.xml"]).iter(X + "ext") for k in ("cx", "cy"))
        self.assertEqual([size("条形图", 5), size("柱形图", 5), size("折线图", 5)], [(6.2, 3.3)] * 3)
        (a, b), (c, d), (e, f) = size("条形图", 40), size("柱形图", 30), size("折线图", 30)
        self.assertEqual((a, d, f), (6.2, 3.3, 3.3))
        self.assertTrue(b > 12 and c > 12 and e > 12, (b, c, e))

    def test_shares_in_a_pie_stand_there_as_in_the_table(self):
        """Not worked out again: 33.3% three times would become 33%."""
        def look(*rows: str) -> tuple[str, str, str]:
            of = self.drawn(table(*rows), "图表：饼图").find(f".//{C}dLbls")
            return of.find(C + "numFmt").get("formatCode"), of.find(C + "showVal").get("val"), of.find(C + "showPercent").get("val")
        self.assertEqual([look("店 占比", "甲 33.3%", "乙 66.7%"), look("店 占比（%）", "甲 30", "乙 70"), look("店 数", "甲 30", "乙 70")], [("0.0%", "1", "0"), ('General"%"', "1", "0"), ("0%", "0", "1")])
        self.cannot("加起来是 80%，不是一个整体的几份", table("店 占比", "甲 30%", "乙 50%"), "图表：饼图")
        self.cannot("加起来是 80%，不是一个整体的几份", table("店 占比（%）", "甲 30", "乙 50"), "图表：饼图")

    def test_small_shares_and_money(self):
        axis = lambda *rows: self.drawn(table("店 数", *rows), "图表：柱形图").find(f".//{C}valAx/{C}numFmt").get("formatCode")
        self.assertEqual([axis(*(f"店{i} {i * step:.2f}%" for i in range(1, 21))) for step in (0.01, 0.1, 5)], ["0.00%", "0.0%", "0%"])
        line = lambda *values: self.drawn(table("天 数", *(f"第{i}天 {v}" for i, v in enumerate(values))), "图表：折线图").find(f".//{C}valAx/{C}numFmt").get("formatCode")
        self.assertEqual([line(*(f"{98 + i / 20:.2f}%" for i in range(20))), line(*(f"{i + 1}%" for i in range(60)))], ["0.0%", "0%"])  # the axis begins near the numbers when they are nearly alike
        self.assertEqual([line("1,000.2", "1,000.6", "1,001.4"), line("1,000", "1,900", "1,400")], ["General", "#,##0"])
        of = lambda what: self.drawn(table("店 数 占比", "甲 3 " + what.format(2), "乙 2 " + what.format(3)), "图表：柱形图，数据：占比").find(f".//{C}valAx/{C}numFmt").get("formatCode")
        self.assertEqual([of("=B{}/B4"), of("=B{}/B4*100")], ["0%", "General"])
        self.assertEqual(self.drawn(table("店 甲 乙", *(f"店{i} 600 700" for i in range(9))), "图表：堆积柱形图").find(f".//{C}valAx/{C}numFmt").get("formatCode"), "#,##0")  # 1,300 together
        pie = lambda *rows: [e.get(k) for e, k in zip(self.drawn(table("店 数", *rows), "图表：饼图").findall(f".//{C}dLbls/*"), ("formatCode", "", "", "val")) if k]
        self.assertEqual([pie("甲 50", "乙 45", "丙 5"), pie("甲 50", "乙 47", "丙 3")], [["0%", "outEnd"], ["0.0%", "bestFit"]])
        self.drawn(table("店 占比", "甲 60%", "乙 37%"), "图表：饼图")
        self.cannot("加起来是 96.5%", table("店 占比", "甲 60%", "乙 36.5%"), "图表：饼图")
        marks = lambda *rows: self.drawn(table("店 数", *rows), "图表：柱形图").find(f".//{C}dLbls/{C}numFmt").get("formatCode")
        self.assertEqual([marks("甲 ¥1,200", "乙 ¥900"), marks("甲 ¥12", "乙 ￥9"), marks("甲 +5.2%", "乙 -3.1%"), marks("甲 0.012", "乙 0.003"), marks("甲 1.001", "乙 1.002"), marks("甲 1.234", "乙 5.678")],
                         ['"¥"#,##0', '"¥"General', "0.0%", "0.000", "0.000", "0.00"])

    def test_a_title_that_is_a_cell_goes_with_it(self):
        """In a sheet: when the head of the column is changed, so is the title. A slide has no cells to be seen."""
        at = lambda root: next(((e.tag.rpartition("}")[2], e.findtext(C + "f")) for e in root.find(f".//{C}title/{C}tx")), None)
        self.assertEqual([at(self.drawn(HEADS, "图表：柱形图")), at(self.drawn(HEADS, "图表：柱形图，标题：各店")), at(*charts(office_slides.make(f"## 页\n{HEADS}图表：柱形图", None)))], [("strRef", "'Sheet1'!$B$1"), ("rich", None), ("rich", None)])
        self.assertEqual(at(self.drawn(SALES, "图表：柱形图，标题：销售额，数据：销售额、成本")), ("rich", None))  # of both, not the head of one

    def test_many_bars_that_lie_keep_their_names(self):
        md = table("店 数", *(f"店{i} {i}" for i in range(1, 41)))
        size = lambda root: int(root.find(f".//{C}catAx/{C}txPr").find(".//{http://schemas.openxmlformats.org/drawingml/2006/main}defRPr").get("sz"))
        some: list[str] = []
        slide, = charts(office_slides.make(f"## 页\n{md}图表：条形图", None, some))
        self.assertEqual([(root.find(f".//{C}tickLblSkip").get("val"), size(root)) for root in (self.drawn(md, "图表：条形图"), slide)], [("1", 900), ("1", 700)])
        self.assertIn("有 40 条，名字只能用很小的字，只画一部分更清楚", some[0])
        self.assertIsNone(self.drawn(md, "图表：柱形图").find(f".//{C}tickLblSkip"))

    def test_what_the_title_says(self):
        for md, line, want in ((SHOPS, "图表：柱形图", ("", True)), (table("店 销售额（万元）", "甲 3", "乙 5"), "图表：柱形图", ("销售额（万元）", False)),
                               (table("店 销售额（万元）", "甲 3", "乙 5"), "图表：柱形图，标题：各店销售额", ("各店销售额（万元）", False)), (table("店 销售额", "甲 3", "乙 5"), "图表：柱形图，标题：三月", ("三月", True)),
                               (SHOPS, "图表：柱形图，标题：一季度和二季度", ("一季度和二季度", True)),
                               (table("店 销售额", "甲 3", "乙 5"), "图表：饼图，标题：三月", ("三月", False)), (SALES, "图表：饼图，标题：三月", ("三月（销售额）", False)), (SALES, "图表：饼图，标题：三月销售额", ("三月销售额", False))):
            root = self.drawn(md, line)
            self.assertEqual((shown(root)[1], root.find(f".//{C}legend") is not None), want, line)

    def test_more_series_than_colours(self):
        root = self.drawn(table("店 " + " ".join(f"组{i}" for i in range(8)), *(f"店{k} " + " ".join("3" * 8) for k in range(9))), "图表：堆积柱形图")
        fills = [ET.tostring(s.find(f"{C}spPr")) for s in root.iter(C + "ser")]
        self.assertEqual(len(set(fills)), 8)

    def test_bars_that_lie_have_the_first_on_top(self):
        root = self.drawn(SHOPS, "图表：条形图")
        self.assertEqual((root.find(f".//{C}catAx/{C}scaling/{C}orientation").get("val"), root.find(f".//{C}valAx/{C}crosses").get("val")), ("maxMin", "max"))

    def test_many_points_have_no_dots(self):
        dots = lambda n: {e.get("val") for e in self.drawn(table("天 数", *(f"第{i}天 {i}" for i in range(1, n + 1))), "图表：折线图").iter(C + "symbol")}
        self.assertEqual((dots(24), dots(25)), ({"circle"}, {"none"}))

    def test_paper(self):
        """A chart in a sheet covers the lines of the cells; on a slide it lies on the slide."""
        behind = lambda root: [e.tag.rpartition("}")[2] for e in root.find(C + "spPr")][0]
        slide, = charts(office_slides.make(f"## 页\n{SHOPS}图表：柱形图\n", None))
        self.assertEqual((behind(self.drawn(SHOPS, "图表：柱形图")), behind(slide)), ("solidFill", "noFill"))

    def test_what_is_read_out(self):
        said = lambda md: next(ET.fromstring(parts_of(office_make.workbook(md + "图表：柱形图"))["xl/drawings/drawing1.xml"]).iter(X + "cNvPr")).get("descr")
        self.assertEqual(said(table("店 数", "甲 3", "乙 5")), "柱形图：数。甲 3，乙 5")
        self.assertRegex(said(table("店 数", *(f"店{i} {i}" for i in range(1, 99)))), r"^.{300}…$")


class OnASlide(Case):
    def make(self, text: str) -> tuple[bytes, list[str]]:
        told: list[str] = []
        data = office_slides.make(text, None, told)
        self.whole(data)
        return data, told

    def test_it_takes_the_place_of_the_table(self):
        data, told = self.make(f"# 上半年\n\n## 各店\n{SHOPS}\n图表：柱形图\n\n- 都涨了\n\n## 别的\n- 没有了\n")
        self.assertEqual(told, ["第 2 页：柱形图，横轴是店：人民路、解放路、开发区；画的是一季度（万元）、二季度（万元）"])
        parts = parts_of(data)
        slide = parts["ppt/slides/slide2.xml"].decode()
        self.assertNotIn("<a:tbl>", slide)
        self.assertIn('descr="柱形图。一季度（万元）：人民路 120.5，解放路 98，开发区 64；二季度（万元）：人民路 132，', slide)
        self.assertEqual(office.read(parts["ppt/embeddings/Microsoft_Excel_Worksheet1.xlsx"]).splitlines()[1:],
                         ["| 行 | A | B | C |", "| --- | --- | --- | --- |", "| 1 | 店 | 一季度（万元） | 二季度（万元） |", "| 2 | 人民路 | 120.5 | 132 |", "| 3 | 解放路 | 98 | 101.2 |", "| 4 | 开发区 | 64 | 77 |"])
        root, = charts(data)
        self.assertEqual(refs(root)[:3], ["'Sheet1'!$B$1", "'Sheet1'!$A$2:$A$4", "'Sheet1'!$B$2:$B$4"])
        self.assertEqual(root.find(C + "externalData").get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"), "rId1")
        with mock.patch("time.localtime", return_value=(2031, 1, 1, 0, 0, 0, 0, 1, 0)):
            self.assertTrue(documents.same(data, self.make(f"# 上半年\n\n## 各店\n{SHOPS}\n图表：柱形图\n\n- 都涨了\n\n## 别的\n- 没有了\n")[0]))  # the workbook in it has no time

    def places(self, data: bytes, n: int = 1) -> list[tuple[float, ...]]:
        """Where charts, tables and texts stand on this slide, in inches."""
        out = []
        for e in ET.fromstring(parts_of(data)[f"ppt/slides/slide{n}.xml"]).iter():
            if office._name(e) in ("graphicFrame", "sp") and (at := next((x for x in e.iter() if office._name(x) in ("xfrm",)), None)) is not None:
                out.append(tuple(int(at[i].get(k)) / 914400 for i, k in ((0, "x"), (0, "y"), (1, "cx"), (1, "cy"))))
        return out

    def test_nothing_stands_over_anything(self):
        for text in (f"## 页\n{SHOPS}图表：柱形图\n图表：饼图\n", f"## 页\n{SHOPS}图表：柱形图\n图表：饼图\n图表：折线图\n- 一\n- 二\n", f"## 页\n{SHOPS}图表：柱形图，带表格\n- 说一句\n", f"{SHOPS}图表：条形图\n",
                     f"## 页\n{SHOPS}图表：柱形图\n图表：饼图\n图表：折线图\n图表：条形图\n图表：堆积柱形图\n"):
            some = self.places(self.make(text)[0])
            self.assertGreaterEqual(len(some), 1)
            for i, (x, y, w, h) in enumerate(some):
                self.assertTrue(x >= 0 and y >= 0 and x + w <= 13.34 and y + h <= 7.5, (text, some))
                for a, b, c, d in some[i + 1:]:
                    self.assertTrue(x + w <= a + 0.01 or a + c <= x + 0.01 or y + h <= b + 0.01 or b + d <= y + 0.01, (text, some))

    def test_how_the_room_is_shared(self):
        """Words beside a chart have less of the width than the chart; letters are larger in a large chart."""
        letters = lambda data: [int(c.find(f"{C}txPr").find(".//{http://schemas.openxmlformats.org/drawingml/2006/main}defRPr").get("sz")) for c in charts(data)]
        alone, words, table_, two, four = (self.make(f"## 页\n{SHOPS}{more}")[0] for more in ("图表：柱形图\n", "图表：柱形图\n- 都涨了\n", "图表：柱形图，带表格\n", "图表：柱形图\n图表：饼图\n", "图表：柱形图\n图表：饼图\n图表：折线图\n图表：条形图\n"))
        self.assertEqual([letters(x) for x in (alone, words, table_, two, four)], [[1400], [1200], [1200], [1200] * 2, [1050] * 4])
        wide = lambda data: [round(w / office_slides.ACROSS, 2) for _, _, w, h in self.places(data) if h > 2.4]  # (the chart comes first)
        self.assertEqual([wide(x)[0] for x in (alone, words, table_, two)], [1, 0.57, 0.51, 0.49])

    def test_the_table_may_stay(self):
        data, _ = self.make(f"## 页\n{SHOPS}\n图表：柱形图，带表格\n")
        self.assertEqual(office.read(data).count("| 人民路 | 120.5 | 132 |"), 2)

    def test_the_numbers_behind_it(self):
        """What 编辑数据 opens: names that look like numbers are words there, or Office would draw the years."""
        data, _ = self.make(f"## 页\n{table('年份 数 2024', '2025 3 4', '2026 5 6')}图表：柱形图，按列，全画\n")
        book = parts_of(next(x for name, x in parts_of(data).items() if name.endswith(".xlsx")))["xl/worksheets/sheet1.xml"].decode()
        self.assertEqual({m[1]: "t=" in m[2] for m in re.finditer(r'<c r="(\w+)"([^>]*)', book)}, {"A1": True, "B1": True, "C1": True, "A2": True, "B2": False, "C2": False, "A3": True, "B3": False, "C3": False})

    def test_each_under_its_own_heading(self):
        two = lambda a, b: [shown(c)[1] for c in charts(self.make(f"## 对比\n### 甲店\n- 一\n\n{SALES}图表：柱形图{a}\n\n### 乙店销售额\n- 二\n\n{HEADS}图表：饼图{b}\n")[0])]
        self.assertEqual([two("", ""), two("，标题：三月", "，标题：乙店")], [["甲店", "乙店销售额"], ["三月", "乙店销售额"]])
        one = lambda head: office.read(self.make(f"## {head}\n{SALES}")[0]).splitlines()[0]
        self.assertEqual([one(x) for x in ("图表：各店销售额", "图表1：各店销售额柱形图", "图：流程图")], [f"## 第 1 页：{x}" for x in ("图表：各店销售额", "图表1：各店销售额柱形图", "图：流程图")])  # captions, and no wish

    def test_a_heading_for_the_table_and_one_for_the_chart(self):
        for own, title in (("图表", ""), ("可视化", ""), ("销售额对比", "销售额对比")):
            data, told = self.make(f"## 各店\n### 数据\n{SALES}\n### {own}\n图表：柱形图\n")
            text = office.read(data)
            self.assertEqual((shown(*charts(data))[1] in (title, own), len(told), text.count("\n数据\n"), text.count("| 甲 | 120 | 70 |")), (True, 1, 1, 2), text)  # table and chart are both to be seen
        self.assertEqual(shown(*charts(self.make(f"## 各店\n### 数据\n{SALES}\n### 图表\n图表：柱形图，标题：各店对比\n")[0]))[1], "各店对比")

    def test_a_heading_that_asks(self):
        titles = lambda data: (re.findall(r"^## 第 \d+ 页：(.*)$", office.read(data), re.M), [shown(c)[:2] for c in charts(data)])
        for text, want in ((f"## 图表：柱形图，标题：各店人数\n{HEADS}", (["各店人数"], [("柱形图", "")])), (f"## 图表：各店人数柱形图\n{HEADS}\n图表：条形图\n", (["各店人数"], [("条形图", "")])), (f"## 图表\n{HEADS}\n图表：条形图\n", (["图表"], [("条形图", "人数")]))):
            self.assertEqual(titles(self.make(text)[0]), want, text)
        for text, why in ((f"## 各店\n{HEADS}\n## 图表：柱形图", "「图表：柱形图」是一页的标题，这一页没有表格，没有数可以画"), (f"## 图表：雷达图\n{HEADS}", "雷达图还画不了"), (f"## 各店\n- 说一句\n\n## 别的\n{HEADS}\n图表：雷达图\n", "「别的」这一页的「图表：雷达图」：雷达图还画不了")):
            self.cannot(why, text, "", make=self.make)

    def test_what_the_numbers_are_in(self):
        """单位：万元 above the table goes with the numbers, and is not left over as words."""
        for own, more, title in (("单位：万元", "", "单位：万元"), ("（单位：万元）", "，标题：对比", "对比（万元）")):
            data, _ = self.make(f"## 各店\n{own}\n\n{SALES}图表：柱形图{more}\n")
            self.assertEqual((shown(*charts(data))[1], own in re.sub("图表：.*", "", office.read(data))), (title, False))
        self.assertIn("\n单位：万元\n", office.read(self.make(f"## 各店\n单位：万元\n\n{SALES}图表：柱形图，带表格\n")[0]))  # there it belongs to the table as well

    def test_a_picture_that_is_not_there(self):
        """It leaves no hole: the words for it stand there, and the rest has the room."""
        for text, want in ((f"{SALES}图表：柱形图\n\n![店面](没有.png)\n", f"{SALES}图表：柱形图\n\n[店面]\n"), (f"- 一\n- 二\n\n![店面](没有.png)\n\n{SALES}图表：柱形图\n", f"- 一\n- 二\n\n{SALES}图表：柱形图\n\n[店面]\n"), ("![店面](没有.png)\n", "[店面]\n")):
            self.assertTrue(documents.same(self.make("## 页\n" + text)[0], self.make("## 页\n" + want)[0]), text)
        found = lambda src: (b"\x89PNG", "png", 400, 300) if src == "有.png" else None
        one, two = (office_slides.make(f"## 页\n- 一\n\n![店](有.png)\n{more}", found) for more in ("", "\n![街](没有.png)\n"))
        size = lambda data: re.search(r'<p:pic>.*?<a:ext cx="(\d+)" cy="(\d+)"', parts_of(data)["ppt/slides/slide1.xml"].decode()).groups()
        self.assertEqual(size(one), size(two))

    def test_when_a_table_may_have_been_forgotten(self):
        _, told = self.make(f"## 页\n{SALES}\n{HEADS}图表：柱形图\n图表：饼图\n")
        self.assertEqual(["上面有表格没画" in x for x in told], [True, False])

    def test_the_title_is_not_said_twice(self):
        for title, want in (("各店销售额", ""), ("各店销售额：都涨了", ""), ("三月", "各店销售额")):
            self.assertEqual(shown(*charts(self.make(f"## {title}\n{SHOPS}\n图表：柱形图，标题：各店销售额\n")[0]))[1], want, title)

    def test_a_heading_over_a_chart_is_its_title(self):
        part = lambda name, more="", line="图表：饼图": f"### {name}\n{more}{table('店 销售额（万元）', '甲 3', '乙 5')}{line}\n"
        titles = lambda text: [shown(c)[1] for c in charts(self.make(text)[0])]
        text = "## 各店\n" + part("一季度") + part("二季度")
        self.assertEqual(titles(text), ["一季度", "二季度"])
        some = self.places(self.make(text)[0])
        self.assertEqual((len(some), some[-2][1]), (2, some[-1][1]))  # beside each other, and no words left over
        self.assertEqual(titles("## 各店\n" + part("一季度", "- 涨了\n") + part("二季度", "- 跌了\n")), ["一季度", "二季度"])
        self.assertEqual(titles("## 各店\n" + part("看点", "- 涨了\n")), ["销售额（万元）"])  # that is the heading of the points
        for own, want in (("三月", "对比：三月"), ("各店对比", "各店对比"), ("对", "对比"), ("三月销售额", "对比：三月销售额（万元）")):
            self.assertEqual(titles("## 各店\n" + part("对比", line=f"图表：柱形图，标题：{own}")), [want], own)
        self.assertIn("\n对比\n", office.read(self.make("## 各店\n" + part("对比", line="图表：柱形图，带表格"))[0]))  # it stays with the table

    def test_right_after_what_the_speaker_says(self):
        data, told = self.make(f"## 各店\n{SHOPS}\n备注：先讲人民路\n图表：柱形图\n")
        self.assertEqual((len(told), len(charts(data))), (1, 1))
        self.assertIn("备注：先讲人民路\n", office.read(data))

    def test_units_in_the_cells(self):
        for md, want in ((table("店 销售额", "甲 120万元", "乙 98.5万元"), ("销售额（万元）", {"销售额（万元）": {"甲": "120", "乙": "98.5"}})),
                         (table("店 1月 2月", "甲 120万 90万", "乙 98万 -"), ("单位：万", {"1月": {"甲": "120", "乙": "98"}, "2月": {"甲": "90", "乙": ""}})),
                         (table("店 人数（人）", "甲 12人", "乙 9人"), ("人数（人）", {"人数（人）": {"甲": "12", "乙": "9"}})), ("| 店 | 销售额 |\n|---|---|\n| 甲 | 120万元 |\n| 乙 | |\n| 丙 | 3万元 |\n", ("销售额（万元）", {"销售额（万元）": {"甲": "120", "乙": "", "丙": "3"}}))):
            self.assertEqual(shown(*charts(self.make(f"## 页\n{md}图表：柱形图\n")[0]))[1:], want)
        self.cannot("各列的单位不一样（万元、元）", table("店 1月 2月", "甲 3万元 400元", "乙 5万元 600元"), make=lambda t: office_slides.make("## 页\n" + t, None))
        self.assertIn("1 个格子里写着「-」，不是数，图里空着", self.make(f"## 页\n{table('店 数', '甲 3', '乙 -', '丙 4')}图表：柱形图\n")[1][0])
        self.cannot("「120万元」", table("店 销售额", "甲 120万元", "乙 1.2亿元"), make=lambda t: self.make("## 页\n" + t))

    def test_what_cannot_be_drawn(self):
        page = lambda t: self.make("# 封面\n\n## 各店\n" + t)
        self.cannot("「各店」这一页的「图表：柱形图」：这一页没有表格", "- 一句话\n", make=page)
        self.cannot("公式，Word 和 PPT 不会算", table("店 数", "甲 =1+2", "乙 3"), make=page)
        self.cannot("雷达图还画不了", SHOPS, "图表：雷达图", make=page)

    def test_an_outline_stays_as_it_is(self):
        data, told = self.make("## 各店\n- 图表：柱状图\n- 图表：各店对比折线图\n\n## 走势\n图表：各月销售额折线图\n")
        self.assertEqual((charts(data), told), ([], []))
        self.assertIn("图表：各店对比折线图", office.read(data))

    def test_a_cover_keeps_its_words(self):
        text = office.read(self.make(f"# 上半年\n市场部\n\n{SHOPS}\n图表：柱形图\n\n## 别的\n- 没有了\n")[0])
        self.assertIn("## 第 1 页：上半年\n市场部\n\n## 第 2 页：上半年\n|  | 一季度（万元） |", text)

    def test_a_cover_with_too_many_words(self):
        """They go onto a page of their own: nothing is lost."""
        points = "\n".join(f"- 第{x}点" for x in "一二三四五六七")
        for text, pages in ((f"# 总标题\n\n总体可控。\n\n{points}\n\n## 明细\n\n- 见附件\n", ["总体可控。", "第一点", "见附件"]), (f"# 总标题\n\n## 一\n- 甲\n\n# 第二部分\n\n{points}\n", ["", "甲", "", "第一点"])):
            read = office.read(self.make(text)[0])
            self.assertTrue(all(f"第{x}点" in read for x in "一二三四五六七"), read)
            self.assertEqual([(x.split("\n")[1:2] or [""])[0] for x in read.split("## 第 ")[1:]], pages)
        self.assertEqual(office.read(self.make("# 总标题\n甲\n乙\n丙\n丁\n戊\n己\n\n## 明细\n- 一\n")[0]).count("## 第 "), 2)

    def test_options_under_a_heading_that_asks(self):
        data, told = self.make(f"## 图表：柱形图\n标题：各店收支\n数据：成本\n\n{SALES}\n- 都涨了\n")
        self.assertEqual(shown(*charts(data)), ("柱形图", "", {"成本": {"甲": "70", "乙": "60"}}))
        self.assertIn("各店收支", office.read(data).split("图表：")[0])  # the title of the page
        self.assertNotIn("\n数据：成本", office.read(data))

    def test_colours_go_with_the_theme(self):
        for theme in office_slides.THEMES:
            data, _ = self.make(f"主题：{theme}\n## 页\n{SHOPS}图表：柱形图\n")
            root, = charts(data)
            self.assertEqual([e.get("val") for s in root.iter(C + "ser") for e in s.find(C + "spPr").iter() if office._name(e) == "schemeClr"], ["accent1", "accent2"])
            self.assertEqual(len(set(re.findall(r'<a:accent\d><a:srgbClr val="(\w+)"', parts_of(data)["ppt/theme/theme1.xml"].decode()))), 6)


class ReadAgain(Case):
    def test_a_deck_written_once_more_keeps_its_charts(self):
        """The model reads it, changes a word and writes the whole again."""
        for md, line in ((SHOPS, "图表：柱形图，标题：三月"), (table("产品 1月 2月 3月", "茶 3 4 7", "水 5 1 6"), "图表：折线图"), (table("店 占比", "甲 60%", "乙 40%"), "图表：饼图"),
                         (table("店 1月 2月", "甲 3 4", "乙 5 1"), "图表：折线图，按列"), (table("名称 甲 乙", "人数 3 4"), "图表：条形图"), (table("店 数", "甲 3", "乙 -", "丙 4"), "图表：堆积柱形图")):
            data = office_slides.make(f"## 页\n{md}{line}\n", None)
            text = office.read(data)
            again = office_slides.make(text.replace("## 第 1 页：", "## "), None)
            self.assertEqual(shown(*charts(again)), shown(*charts(data)), text)

    def test_a_workbook(self):
        text = office.read(office_make.workbook(f"# 各店\n{SHOPS}\n图表：柱形图，标题：各店销售额\n"))
        self.assertIn("| 4 | 开发区 | 64 | 77 |\n图表：柱形图，标题：各店销售额，数据：一季度（万元）、二季度（万元）\n（这张图在 E2，用的是 A2:A4、B2:B4、C2:C4）", text)

    def other(self, plot: str, title: str = "") -> bytes:
        """A slide with a chart as another program may have written it."""
        ns = 'xmlns:c="http://schemas.openxmlformats.org/drawingml/2006/chart" xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
        rel = lambda what, target: f'<Relationships><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/{what}" Target="{target}"/></Relationships>'
        return packed({"_rels/.rels": rel("officeDocument", "ppt/presentation.xml"), "ppt/presentation.xml": f'<p:presentation xmlns:p="p" {ns}><p:sldIdLst><p:sldId id="256" r:id="rId1"/></p:sldIdLst></p:presentation>',
                       "ppt/_rels/presentation.xml.rels": rel("slide", "slides/slide1.xml"), "ppt/slides/_rels/slide1.xml.rels": rel("chart", "../charts/chart1.xml"),
                       "ppt/slides/slide1.xml": f'<p:sld xmlns:p="p" {ns}><p:cSld><p:spTree><p:graphicFrame><a:graphic><a:graphicData><c:chart r:id="rId1"/></a:graphicData></a:graphic></p:graphicFrame></p:spTree></p:cSld></p:sld>',
                       "ppt/charts/chart1.xml": f"<c:chartSpace {ns}><c:chart>{title}<c:plotArea>{plot}</c:plotArea></c:chart></c:chartSpace>"})

    def test_charts_of_other_programs(self):
        pts = lambda *some: "".join(f'<c:pt idx="{i}"><c:v>{x}</c:v></c:pt>' for i, x in enumerate(some) if x)
        ser = lambda name, *some: (f"<c:ser><c:tx><c:v>{name}</c:v></c:tx><c:cat><c:strLit><c:ptCount val=\"2\"/>{pts('甲', '乙')}</c:strLit></c:cat><c:val><c:numRef><c:f>S!$B$2:$B$3</c:f><c:numCache><c:formatCode>0.0%</c:formatCode>"
                                   f'<c:ptCount val="2"/>{pts(*some)}</c:numCache></c:numRef></c:val></c:ser>')
        both = f'<c:barChart><c:barDir val="col"/><c:grouping val="clustered"/>{ser("数", "0.25", "0.75")}</c:barChart><c:lineChart><c:grouping val="standard"/>{ser("率", "", "0.5")}</c:lineChart>'
        self.assertIn("|  | 数 | 率 |\n| --- | --- | --- |\n| 甲 | 25% |  |\n| 乙 | 75% | 50% |\n图表：柱形图＋折线图，标题：对比", office.read(self.other(both, "<c:title><c:tx><c:rich><a:p><a:r><a:t>对</a:t></a:r><a:r><a:t>比</a:t></a:r></a:p></c:rich></c:tx></c:title>")))
        self.assertIn("图表：圆环图", office.read(self.other(f"<c:doughnutChart>{ser('数', '0.25', '0.75')}</c:doughnutChart>")))
        self.assertIn("图表：百分比堆积条形图", office.read(self.other(f'<c:bar3DChart><c:barDir val="bar"/><c:grouping val="percentStacked"/>{ser("数", "1")}</c:bar3DChart>')))
        self.assertIn("图表：别的图", office.read(self.other("")))
        self.assertIn("图表：散点图\n", office.read(self.other(f'<c:scatterChart><c:scatterStyle val="line"/>{ser("数", "0.25", "0.75").replace("c:cat>", "c:xVal>").replace("c:val>", "c:yVal>")}</c:scatterChart><c:barChart><c:barDir val="bar"/></c:barChart>')))
        many = "".join(f'<c:pt idx="{i}"><c:v>{i}</c:v></c:pt>' for i in range(5000))
        text = office.read(self.other(f'<c:lineChart><c:ser><c:val><c:numRef><c:f>S!$A$1:$A$5000</c:f><c:numCache><c:ptCount val="5000"/>{many}</c:numCache></c:numRef></c:val></c:ser></c:lineChart>'))
        self.assertIn("（100 行以后的没有列出）", text)
        self.assertLess(len(text), 3000)

    def test_what_is_missing_in_it(self):
        """A series without names, or with fewer numbers; words with nothing in them; names that differ: those of the first hold. And the kinds that came with Office 2016."""
        pts = lambda *some: f'<c:ptCount val="{len(some)}"/>' + "".join(f'<c:pt idx="{i}"><c:v>{x}</c:v></c:pt>' for i, x in enumerate(some))
        cat, val = (lambda *some: f"<c:cat><c:strLit>{pts(*some)}</c:strLit></c:cat>"), (lambda *some: f"<c:val><c:numLit>{pts(*some)}</c:numLit></c:val>")
        bars = lambda *some: "<c:barChart>" + "".join(f"<c:ser><c:tx><c:v>{name}</c:v></c:tx>{its}</c:ser>" for name, its in some) + "</c:barChart>"
        for its, want in ((bars(("数", cat("甲", "乙") + val(3, 4)), ("量", val(5, 6))), "|  | 数 | 量 |\n| --- | --- | --- |\n| 甲 | 3 | 5 |\n| 乙 | 4 | 6 |\n图表：柱形图"),
                          (bars(("数", cat("甲", "乙") + val(3, 4)), ("量", cat("丙", "丁") + val(5, 6))), "| 甲 | 3 | 5 |\n| 乙 | 4 | 6 |\n图表：柱形图"),
                          (bars(("数", cat("甲", "乙") + val(3)), ("量", cat("甲", "乙") + val(5, 6))), "| 甲 | 3 | 5 |\n| 乙 |  | 6 |\n图表：柱形图"),
                          (bars(("数", cat("甲", "乙") + val(3, 4)), ("", val("", "")), ("量", val("", ""))), "|  | 数 | 量 |\n| --- | --- | --- |\n| 甲 | 3 |  |\n| 乙 | 4 |  |\n图表：柱形图"),
                          (bars(("", cat("甲", "") + val(3, 4))), "|  |  |\n| --- | --- |\n| 甲 | 3 |\n|  | 4 |\n图表：柱形图")):
            self.assertIn(want, office.read(self.other(its, "<c:title><c:tx><c:rich><a:p><a:r><a:t></a:t></a:r></a:p></c:rich></c:tx></c:title>")).replace("，按列", ""))
        self.assertIn("图表：瀑布图，标题：三月", office.read(self.other('<c:series layoutId="waterfall"/>', "<c:title><c:tx><c:rich><a:p><a:r><a:t>三月</a:t></a:r></a:p></c:rich></c:tx></c:title>")))

    def test_a_newer_kind_and_its_picture_for_older_programs(self):
        """PowerPoint keeps both of a waterfall or a funnel: they are one thing on the slide."""
        parts = parts_of(office_slides.make(f"## 页\n{SALES}图表：柱形图\n\n## 另一页\n说几句\n", None))
        slide, chart = parts["ppt/slides/slide1.xml"].decode("utf-8"), "ppt/charts/chart1.xml"
        frame = re.search(r"<p:graphicFrame>.*?</p:graphicFrame>", slide)[0]
        both = f'<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice Requires="cx1">{frame}</mc:Choice><mc:Fallback><p:pic/></mc:Fallback></mc:AlternateContent>'
        funnel = b'<cx:chartSpace xmlns:cx="http://schemas.microsoft.com/office/drawing/2014/chartex"><cx:chart><cx:plotArea><cx:plotAreaRegion><cx:series layoutId="funnel"/></cx:plotAreaRegion></cx:plotArea></cx:chart></cx:chartSpace>'
        text = office.read(packed({**parts, "ppt/slides/slide1.xml": slide.replace(frame, both).encode("utf-8"), chart: funnel}))
        self.assertIn("图表：漏斗图", text)
        self.assertNotIn("张图]", text)
        self.assertIn("[1 张图]", office.read(packed({**parts, "ppt/slides/slide1.xml": slide.replace(frame, both.replace(frame, "<p:other/>")).encode("utf-8")})))

    def test_what_somebody_has_filtered_out_is_not_drawn(self):
        """Excel keeps a series that is hidden by the filter of the chart (Office 2013) beside those that it draws."""
        parts = parts_of(office_make.workbook(f"{SALES}图表：柱形图，标题：各店\n"))
        name = "xl/charts/chart1.xml"
        xml = parts[name].decode("utf-8")
        *_, last = re.findall(r"<c:ser>.*?</c:ser>", xml)
        aside = f'<c:extLst><c:ext uri="{{02D57815-91ED-43cb-92C2-25804820EDAC}}" xmlns:c15="http://schemas.microsoft.com/office/drawing/2012/chart"><c15:filteredBarSeries>{last.replace("c:ser>", "c15:ser>")}</c15:filteredBarSeries></c:ext></c:extLst>'
        xml = xml.replace(last, "").replace("</c:barChart>", aside + "</c:barChart>")
        self.assertIn("\n图表：柱形图，标题：各店，数据：销售额\n", office.read(packed({**parts, name: xml.encode("utf-8")})))

    def test_which_way_round_it_is_made(self):
        """The line that is read makes the same chart of the same sheet again."""
        months = table("产品 1月 2月 3月", "茶 3 4 7", "水 5 1 6")
        for md, line, want in ((months, "图表：折线图", "图表：折线图，数据：茶、水"), (months, "图表：折线图，按列", "图表：折线图，数据：1月、2月、3月，按列"), (SALES, "图表：柱形图，按行", "图表：柱形图，数据：甲、乙，按行"),
                               (SALES, "图表：柱形图", "图表：柱形图，数据：销售额、成本"), (HEADS, "图表：柱形图", "图表：柱形图，标题：人数，数据：人数")):
            book = office_make.workbook(f"{md}{line}\n")
            self.assertIn(f"\n{want}\n（这张图在 ", office.read(book))
            self.assertEqual([refs(c) for c in charts(office_make.workbook(f"{md}{want}\n"))], [refs(c) for c in charts(book)])
        self.assertEqual([office._rows(x) for x in (["S!$B$2:$D$2", "S!$B$3:$D$3"], ["S!$B$2:$B$3"], ["S!$B$2", "S!$B$3"], ["S!$B$2", "S!$C$2"], ["S!$B$2"], ["'甲!A1:A9'!$B$2:$D$2"], [])], [True, False, True, False, False, True, False])

    def test_a_chart_of_no_cells_in_a_sheet(self):
        parts = parts_of(office_make.workbook(f"{HEADS}图表：柱形图\n"))
        name = "xl/charts/chart1.xml"
        own = re.sub(rb"<c:(str|num)Ref><c:f>[^<]*</c:f><c:(str|num)Cache>(.*?)</c:\2Cache></c:\1Ref>", rb"<c:\1Lit>\3</c:\1Lit>", parts[name])
        self.assertIn("\n图表：柱形图，标题：人数，数据：人数\n（这张图在 D2）", office.read(packed({**parts, name: own})))
        link = parts["xl/drawings/drawing1.xml"].replace(b"</xdr:wsDr>", b'<xdr:absoluteAnchor><h:hlinkClick xmlns:h="h" xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" r:id="rId1"/></xdr:absoluteAnchor></xdr:wsDr>')
        self.assertEqual(office.read(packed({**parts, "xl/drawings/drawing1.xml": link})).count("图表："), 1)

    def test_points_with_places_of_their_own(self):
        """Each series has its own numbers along the axis: they are not put beside those of the first."""
        pts = lambda some: "".join(f'<c:pt idx="{i}"><c:v>{x}</c:v></c:pt>' for i, x in enumerate(some))
        num = lambda some: f'<c:numRef><c:f>S!$B$2:$B$3</c:f><c:numCache><c:ptCount val="{len(some)}"/>{pts(some)}</c:numCache></c:numRef>'
        ser = lambda name, x, y, more="": f"<c:ser><c:tx><c:v>{name}</c:v></c:tx><c:xVal>{num(x)}</c:xVal><c:yVal>{num(y)}</c:yVal>{more}</c:ser>"
        dots = lambda *some: office.read(self.other(f"<c:scatterChart>{''.join(some)}</c:scatterChart>"))
        self.assertIn("|  | 甲 | 乙 |\n| --- | --- | --- |\n| 1 | 3 |  |\n| 2 | 4 |  |\n| 1 |  | 6 |\n| 5 |  | 7 |\n图表：散点图", dots(ser("甲", [1, 2], [3, 4]), ser("乙", [1, 5], [6, 7])))
        self.assertIn("| 1 | 3 | 6 |\n| 2 | 4 | 7 |\n图表：散点图", dots(ser("甲", [1, 2], [3, 4]), ser("乙", [1, 2], [6, 7])))
        text = office.read(self.other(f"<c:bubbleChart>{ser('甲', [1, 2], [3, 4], f'<c:bubbleSize>{num([9, 8])}</c:bubbleSize>')}</c:bubbleChart>"))
        self.assertIn("| 1 | 3 |\n| 2 | 4 |\n图表：气泡图\n（气泡的大小没有列出）", text)

    def test_names_on_two_levels(self):
        pts = lambda *some: "".join(f'<c:pt idx="{i}"><c:v>{x}</c:v></c:pt>' for i, x in enumerate(some) if x)
        cat = f"<c:multiLvlStrRef><c:multiLvlStrCache><c:ptCount val=\"4\"/><c:lvl>{pts('1月', '2月', '1月', '2月')}</c:lvl><c:lvl>{pts('2025年', '', '2026年')}</c:lvl></c:multiLvlStrCache></c:multiLvlStrRef>"
        plot = f'<c:barChart><c:barDir val="col"/><c:ser><c:cat>{cat}</c:cat><c:val><c:numLit><c:ptCount val="4"/>{pts(3, 4, 5, 6)}</c:numLit></c:val></c:ser></c:barChart>'
        text = office.read(self.other(plot, "<c:title><c:tx><c:rich><a:p><a:r><a:t>两年</a:t></a:r></a:p><a:p><a:r><a:t>对比</a:t></a:r></a:p></c:rich></c:tx></c:title>"))
        self.assertIn("| 2025年 1月 | 3 |\n| 2025年 2月 | 4 |\n| 2026年 1月 | 5 |\n| 2026年 2月 | 6 |\n图表：柱形图，标题：两年 对比", text)

    def test_what_is_damaged_is_named_and_the_rest_is_read(self):
        name = "ppt/charts/chart1.xml"
        deck, book = parts_of(office_slides.make(f"## 页\n{SALES}图表：柱形图\n\n- 都涨了\n", None)), parts_of(office_make.workbook(f"# 各店\n{SALES}图表：柱形图\n图表：饼图，数据：成本\n"))
        for how, raw in (("cut", deck[name][:600]), ("empty", b""), ("a place that is no number", deck[name].replace(b'idx="1"', b'idx="x"'))):
            self.assertRegex(office.read(packed({**deck, name: raw})), r"(?s)都涨了.*\[1 个图表，读不出来\]|\[1 个图表，读不出来\].*都涨了", how)
        self.assertIn("| 甲 | 120 | 70 |", office.read(packed({**deck, name: deck[name].replace(b'ptCount val="2"', b'ptCount val="99999999999"')})))
        for part, word in (("xl/charts/chart1.xml", "[1 个图表，读不出来]\n图表：饼图，标题：成本"), ("xl/drawings/drawing1.xml", "[这张表上的图，读不出来]"), ("xl/drawings/_rels/drawing1.xml.rels", "[这张表上的图，读不出来]")):
            self.assertIn(f"| 3 | 乙 | 98 | 60 |\n{word}", office.read(packed({**book, part: b"<x"})), part)


class ChangedLater(Case):
    def test_what_is_filled_beside_a_chart(self):
        """Its cells stay the ones that it was made of; that the new row is not in it is told."""
        book = office_make.workbook(f"# 各店\n{SALES}图表：柱形图，标题：各店销售额\n图表：饼图，数据：成本\n# 别的\n{HEADS}")
        total = office_make.workbook(f"# 各店\n{SALES}| 合计 | 218 | 130 |\n图表：柱形图\n")
        for data, cells, said in ((book, {"B2": "130"}, ""), (book, {"A4": "丙", "B4": "45"}, "新加的第 4 行不在图表「各店销售额」「成本」里"), (book, {"A4": "丙", "A5": "丁"}, "新加的第 4、5 行"), (book, {"D1": "利润", "D2": "50"}, "新加的 D 列不在图表「各店销售额」「成本」里"),
                                  (book, {"A4": "丙", "D1": "利润", "D2": "50"}, "新加的第 4 行和 D 列不在图表「各店销售额」「成本」里"), (book, {"D1": "利润"}, ""), (book, {"D2": "50", "E2": "60"}, "新加的 D、E 列不在图表「各店销售额」「成本」里"), (book, {"A4": ""}, ""), (book, {"D4": "备注"}, ""), (book, {"A9": "备注"}, ""), (book, {"B3": ""}, ""), (book, {"别的!A4": "丙"}, ""), (total, {"B4": "=SUM(B2:B3)"}, ""),
                                  (total, {"A5": "丙"}, "新加的第 5 行不在图表「柱形图」里")):
            notes = office_edit.left_out(data, office_edit.edit_cells(data, cells)[0], cells)
            self.assertTrue(len(notes) == bool(said) and "".join(notes).startswith(said), (cells, notes))
        self.assertTrue(notes[0].endswith("：图画的还是原来的格子。要画进来，在 charts 里写「改图：第 1 张图，区域：A1:C5」。"), notes)
        plain = {name: x.replace(b"'\xe5\x90\x84\xe5\xba\x97'!", b"\xe5\x90\x84\xe5\xba\x97!") for name, x in parts_of(book).items()}  # as Excel writes a name that needs no marks
        self.assertIn("第 4 行", "".join(office_edit.left_out(packed(plain), packed(plain), {"A4": "丙"})))

    def test_a_chart_that_has_a_sheet_to_itself(self):
        """F11 in Excel. It is read like any other, and what is filled in below its numbers is told too."""
        r = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
        parts = {name: x.decode("utf-8") for name, x in parts_of(office_make.workbook(f"# 各店\n{SALES}图表：柱形图，标题：各店销售额\n")).items()}
        parts["xl/chartsheets/sheet1.xml"] = f'<chartsheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{r}"><sheetViews><sheetView workbookViewId="0"/></sheetViews><drawing r:id="rId1"/></chartsheet>'
        parts["xl/chartsheets/_rels/sheet1.xml.rels"] = parts.pop("xl/worksheets/_rels/sheet1.xml.rels")
        parts["xl/worksheets/sheet1.xml"] = parts["xl/worksheets/sheet1.xml"].replace('<drawing r:id="rId1"/>', "")
        parts["xl/workbook.xml"] = parts["xl/workbook.xml"].replace("</sheets>", '<sheet name="图" sheetId="9" r:id="rId9"/></sheets>')
        parts["xl/_rels/workbook.xml.rels"] = parts["xl/_rels/workbook.xml.rels"].replace("</Relationships>", f'<Relationship Id="rId9" Type="{r}/chartsheet" Target="chartsheets/sheet1.xml"/></Relationships>')
        book = packed({name: x.encode("utf-8") for name, x in parts.items()})
        self.assertIn("## 表「图」\n图表：柱形图，标题：各店销售额，数据：销售额、成本\n（这张图在 E2，用的是 '各店'!A2:A3、'各店'!B2:B3、'各店'!C2:C3）", office.read(book))
        self.assertIn("新加的第 4 行不在图表「各店销售额」里", "".join(office_edit.left_out(book, book, {"各店!A4": "丙"})))

    def test_a_chart_that_cannot_be_read_is_in_nobodys_way(self):
        parts = parts_of(office_make.workbook(f"{SALES}图表：柱形图\n"))
        for name in ("xl/charts/chart1.xml", "xl/drawings/drawing1.xml"):
            data, notes = office_edit.edit_cells(damaged := packed({**parts, name: b"<x"}), {"A4": "丙"})
            self.assertEqual((notes, office_edit.left_out(damaged, data, {"A4": "丙"}), parts_of(data)[name]), ([], [], b"<x"))

    def test_words_of_a_chart(self):
        """The model wants to change its title the way it changes words."""
        deck, book = office_slides.make(f"## 页\n{SALES}图表：柱形图，标题：三月\n", None), office_make.workbook(f"{SALES}图表：柱形图，标题：三月\n")
        with self.assertRaisesRegex(ValueError, "图表的标题、种类和数写在 charts 里改，例如「改图：第 1 张图，标题：…」"):
            office_edit.edit_words(deck, "三月", "四月")
        for old, more in (("图表：柱形图", True), ("甲", False)):
            with self.assertRaises(ValueError) as e:
                documents.edited(Path("a.xlsx"), book, {"old_text": old, "new_text": "乙"})
            self.assertEqual("图表也用它，写 charts：「图表：…」是加一张，「改图：第 1 张图，标题：…」是改已有的" in str(e.exception), more, old)


if __name__ == "__main__":
    unittest.main()
