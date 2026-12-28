"""Columns with lines, rings, areas and scattered points: how somebody asks for one, which column becomes what, how it stands in the three kinds of file, how it is read back, and how the charts of a file
become one of these. (What all charts have in common: test_charts.py, test_chart_choice.py, test_chart_change.py.)"""
from __future__ import annotations

import re
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from tests.test_chart_change import AXES, IDS, PLACES, Base, bars, change, graph, lines, part, ser, theirs, two, with_
from tests.test_charts import C, Case, charts, refs, shown
from tests.test_documents import parts_of
from voiceclaude import changed, documents, office, office_add, office_choice, office_redraw, office_wish
from voiceclaude.office_order import order
from voiceclaude.office_wish import Cannot

MONTHS = "| 月 | 销售额（万元） | 成本（万元） | 增长率 |\n|---|---|---|---|\n| 1月 | 120 | 70 | 12.5% |\n| 2月 | 98 | 60 | 8% |\n| 3月 | 130 | 75 | 15% |\n"
COSTS = "| 项目 | 金额（万元） |\n|---|---|\n| 房租 | 45 |\n| 人工 | 35 |\n| 水电 | 20 |\n"
SHOPS = "| 店 | 广告费（万元） | 销售额（万元） |\n|---|---|---|\n| 甲 | 12 | 130 |\n| 乙 | 15 | 152 |\n| 丙 | 20 | 171 |\n"
BOTH, RING, AREA, DOTS = "柱形图＋折线图", "圆环图", "面积图", "散点图"
KINDS = ("xlsx", "docx", "pptx")
G = lambda e: e.tag[len(C):]


def made(kind: str, *some: tuple[str, str], told: list[str] | None = None) -> bytes:
    """some: (table, line), each on a sheet, under a heading, on a slide of its own"""
    text = "\n".join(f"## 第{'一二三四五六'[i]}\n\n{md}\n{line}\n" for i, (md, line) in enumerate(some))
    return documents.made(Path(f"a.{kind}"), text, [] if told is None else told)


def plot(root: ET.Element) -> list[ET.Element]:
    return list(root.find(f".//{C}plotArea"))


def groups(root: ET.Element) -> list[str]:
    return [G(x) for x in plot(root) if x.tag.endswith("Chart")]


def title(e: ET.Element) -> str:
    return "".join(x.text for x in e.find(C + "title").iter() if x.tag == C + "v" or x.tag.endswith("main}t"))


def names(group: ET.Element) -> list[str]:
    return [s.find(f"{C}tx//{C}v").text for s in group.iter(C + "ser")]


class TheLine(unittest.TestCase):
    def read(self, line: str) -> str:
        try:
            w = office_wish.wish(line)
        except Cannot as e:
            return f"cannot: {e}"
        some = [(k, getattr(w, k)) for k in ("title", "bars", "lines", "second", "axis", "up", "marks", "unmarked", "trend", "only", "unit", "lost")]
        return " ".join([w.kind, *(f"{k}={'、'.join(v) if isinstance(v, list) else v}" for k, v in some if v not in (None, "", [], False) or k == "second" and v is False)])

    def test_the_kinds(self):
        for want, some in ((BOTH, ("柱形图＋折线图", "柱形图+折线图", "折线图+柱状图", "柱状图加折线图", "柱线图", "柱线组合图", "组合图", "双轴图", "柱形图和折线图的组合图", "柱形折线组合图", "combo chart")), (f"堆积{BOTH}", ("堆积柱形图＋折线图", "柱形图＋折线图，堆积")),
                           (RING, ("圆环图", "环形图", "环图", "甜甜圈图", "空心饼图", "donut chart")), (AREA, ("面积图", "area chart")), (f"堆积{AREA}", ("堆积面积图", "面积图（堆积）", "堆叠面积图")), (DOTS, ("散点图", "散布图", "XY图", "scatter plot"))):
            for x in some:
                self.assertEqual(self.read(f"图表：{x}"), want, x)

    def test_what_is_a_line_and_what_a_column(self):
        for want, some in (
                (f"{BOTH} lines=增长率", ("柱形图＋折线图，折线：增长率", "柱形图，折线：增长率", "柱形图，增长率用折线", "柱形图，增长率画成折线图", "柱线图，折线表示增长率", "柱线图，折线：增长率，柱子：其他", "柱形图＋折线图，增长率画折线，其他画柱子")),
                (f"{BOTH} bars=销售额 lines=增长率", ("柱形图＋折线图，柱子：销售额，折线：增长率", "柱形图（销售额）＋折线图（增长率）", "折线图（增长率）+柱形图（销售额）", "销售额用柱形图，增长率用折线图", "组合图，销售额柱形图，增长率折线图", "柱线图，增长率用折线，销售额用柱子")),
                (f"{BOTH} lines=增长率 second=True", ("柱形图＋折线图，右轴：增长率", "柱线图，增长率放在右轴", "柱线图，增长率用右边的刻度", "柱线图，折线：增长率，右轴：增长率", "柱形图，增长率用折线，放在右轴", "柱线图，折线：增长率，用次坐标轴", "柱形图，右轴是增长率")),
                (f"{BOTH} bars=销售额 lines=增长率 second=True", ("双轴图，左轴：销售额，右轴：增长率", "柱线图，左轴是销售额，右轴是增长率")), (f"{BOTH} second=True", ("柱形图＋折线图，双坐标轴", "柱形图，用右轴")),
                (f"{BOTH} title=各店 lines=增长率 second=False", ("柱形图＋折线图，折线：增长率，右轴：无，标题：各店",)), (f"{BOTH} title=销售额和增长率 lines=增长率", ("柱线图，标题：销售额和增长率，增长率用折线",)),
                (f"{BOTH} title=甲，乙用折线", ("柱线图，标题：「甲，乙用折线」",)), ("柱形图 title=为什么用折线", ("柱形图，标题：为什么用折线",)), ("折线图 only=增长率", ("折线图，折线：增长率", "折线图，数据：增长率"))):
            for x in some:
                self.assertEqual(self.read(f"图表：{x}"), want, x)

    def test_more_ways_to_say_the_same(self):
        for want, some in (
                (f"{BOTH} bars=目标 lines=实际", ("柱形图＋折线图，目标：柱形图，实际：折线图", "柱形图＋折线图，目标（柱形）、实际（折线）", "柱形图＋折线图，目标（柱形图）和实际（折线图）", "目标柱形图＋实际折线图", "实际折线图＋目标柱形图", "组合图，目标使用柱形图，实际使用折线图",
                                                   "组合图，目标采用柱形，实际采用折线", "组合图，目标显示为柱形，实际显示为折线", "组合图，目标作为柱形，实际作为折线", "条形图，目标用条形，实际用折线")),
                (f"{BOTH}", ("柱形图+折线图组合图", "组合图（柱形图+折线图）")), (f"堆积{BOTH} bars=目标 lines=实际", ("目标堆积柱形图＋实际折线图",)), (f"{BOTH} title=各店销售额", ("各店销售额柱形图＋折线图",)), (f"{BOTH} title=甲 second=True", ("柱形图+折线图（双轴），标题：甲",)),
                (f"{BOTH} lines=增长率 second=True", ("组合图，增长率使用次坐标轴", "组合图，用双轴，折线：增长率", "条形图，用右轴，折线：增长率")), (f"{BOTH} second=True", ("组合图，使用次坐标轴", "组合图，折线用次坐标轴", "组合图，折线图用右轴，柱形图用左轴", "组合图，右轴")),
                (f"{BOTH} lines=增长率", ("条形图，折线：增长率", "条形图，增长率用折线")), ("条形图 only=销售额", ("条形图，柱子：销售额",)), (f"{BOTH} second=True unit=万元", ("柱形图＋折线图，左轴：万元，右轴：%",)),
                ("柱形图 title=标题改为折线", ("柱形图，标题改为折线",)), ("柱形图 title=各店销售额（柱形图）", ("柱形图，各店销售额（柱形图）",)), (f"{BOTH} title=目标：柱形图", ("柱形图＋折线图，标题：目标：柱形图",)), ("柱形图 lost=说明：折线", ("柱形图，说明：折线",))):
            for x in some:
                self.assertEqual(self.read(f"图表：{x}"), want, x)

    def test_handed_over_as_fields(self):
        """Under the names that other tools have for them."""
        for one, line in (({"type": "柱形图＋折线图", "secondary_axis": True}, "柱形图＋折线图，右轴"), ({"type": "combo", "bars": ["销售额"], "lines": ["增长率"], "secondary_axis": ["增长率"]}, "combo，柱子：销售额，折线：增长率，右轴：增长率"),
                          ({"type": "scatter", "x": "广告费", "y": "销售额", "trendline": True, "labels": "城市"}, "scatter，横轴：广告费，纵轴：销售额，趋势线，标签：城市"), ({"type": "scatter", "labels": "城市", "x_axis": "广告费"}, "scatter，标签：城市，横轴：广告费"),
                          ({"type": "bar", "labels": "城市", "y": "销售额"}, "bar，横轴：城市，纵轴：销售额"), ({"type": "area", "stacked": True}, "area，堆积"), ({"type": "doughnut", "title": "构成"}, "doughnut，标题：构成")):
            self.assertEqual(office_add.lines_of(one), [f"图表：{line}"])
        self.assertEqual(self.read("图表：柱形图＋折线图，右轴"), self.read("图表：柱形图＋折线图，用右轴"))

    def test_on_lines_of_their_own(self):
        for some, want in ((["图表：柱形图＋折线图", "柱子：销售额", "折线：增长率", "右轴：增长率"], f"{BOTH} bars=销售额 lines=增长率 second=True"), (["图表：散点图", "- X轴：广告费", "- Y轴：销售额", "- 趋势线：有"], "散点图 axis=广告费 up=销售额 trend=True"),
                           (["图表：组合图", "柱形图：销售额", "折线图：增长率"], f"{BOTH} bars=销售额 lines=增长率"), (["图表：散点图", "横坐标：广告费", "纵坐标：销售额", "标签：城市"], "散点图 axis=广告费 up=销售额 marks=城市")):
            line, n = office_wish.gathered(some, 0)
            self.assertEqual((self.read(line), n), (want, len(some)), some)

    def test_what_lies_along_which_axis(self):
        for x in ("散点图，横轴：广告费，纵轴：销售额", "散点图，X轴：广告费，Y轴：销售额", "散点图，横轴是广告费，纵轴是销售额", "散点图，广告费在横轴，销售额在纵轴", "散点图，以广告费为横轴，销售额为纵轴", "散点图，横坐标：广告费，纵坐标：销售额", "散点图，以广告费为横坐标，销售额为纵坐标", "散点图，Ｘ轴：广告费，Ｙ 轴：销售额",
                  "散点图，横坐标：广告费，纵坐标：销售额，趋势线：无"):
            self.assertEqual(self.read(f"图表：{x}"), "散点图 axis=广告费 up=销售额", x)
        for want, some in (("散点图 trend=True", ("散点图，加趋势线", "散点图，带一条趋势线", "散点图，画上回归线", "散点图，趋势线：有", "散点图，趋势线：线性", "散点图，添加趋势线", "散点图，并添加一条线性趋势线")), ("散点图", ("散点图，不要趋势线", "散点图，不画趋势线", "散点图，趋势线：无")), ("散点图 lost=趋势线：指数", ("散点图，趋势线：指数",)), ("散点图 marks=店", ("散点图，标签：店",)), ("散点图 unmarked=True", ("散点图，标签：无",)),
                           ("折线图 axis=月份", ("折线图，横轴是月份",)), ("折线图 lost=加趋势线", ("折线图，加趋势线",)), ("饼图 lost=折线：增长率", ("饼图，增长率用折线",)), ("柱形图 lost=图例放在右边", ("柱形图，图例放在右边",))):
            for x in some:
                self.assertEqual(self.read(f"图表：{x}"), want, x)

    def test_what_is_not_drawn(self):
        for x, why in (("折线图，右轴：增长率", "左右各一个刻度的，只会画「柱形图＋折线图」"), ("双轴折线图", "左右各一个刻度的，只会画「柱形图＋折线图」"), ("折线图，双坐标轴", "左右各一个刻度的，只会画「柱形图＋折线图」"), ("柱形图和折线图", "要两张图就写两行「图表：…」"),
                       ("饼图＋折线图", "两种图合在一张里，只会画「柱形图＋折线图」"), ("百分比堆积面积图", "百分比堆积面积图还画不了"), ("气泡图", "气泡图还画不了")):
            self.assertIn(f"cannot: {why}", re.sub("^(cannot: )两种图合在一张里，只会画「柱形图＋折线图」。要合在一张里就这样写，(?=要两张)", r"\1", self.read(f"图表：{x}")) if x == "柱形图和折线图" else self.read(f"图表：{x}"), x)


class TheChoice(unittest.TestCase):
    def picked(self, table: str, line: str) -> str:
        """甲 乙 | 折线 乙 右轴 | a note"""
        rows = [["" if x == "." else x for x in r.split(" ")] for r in table.split("; ")]
        try:
            c = office_choice.choose(rows, office_wish.wish(f"图表：{line}"))
        except Cannot as e:
            return f"cannot: {e}"
        name = lambda i: rows[i + 1][c.names] if c.across else rows[0][i]
        return " | ".join([" ".join(map(name, c.series)), *([f"折线 {' '.join(map(name, c.lines))}{' 右轴' * c.two}"] if c.lines else []), *([f"横轴 {rows[0][c.along]}"] if c.along is not None else []),
                           *([f"点名 {'没有' if c.names is None else rows[0][c.names]}"] if c.along is not None and c.names else ["点名 没有"] if c.along is not None and c.names is None else []), *c.notes])

    M = "月 销售额 成本 增长率; 1月 120 70 12%; 2月 98 60 8%; 3月 130 75 15%"
    N = "店 广告费 销售额 人数; 甲 12 130 5; 乙 15 152 6; 丙 20 171 9; 丁 9 95 4"

    def test_columns_and_lines(self):
        for table, line, want in (
                (self.M, BOTH, "销售额 成本 增长率 | 折线 增长率 右轴"), (self.M, f"{BOTH}，折线：增长率，柱子：销售额", "销售额 增长率 | 折线 增长率 右轴"), (self.M, f"{BOTH}，折线：成本", "销售额 成本 | 折线 成本 | 没有画：增长率（和「销售额」不是一种数）"),
                (self.M, f"{BOTH}，数据：销售额、成本，右轴：成本", "销售额 成本 | 折线 成本 右轴"), (self.M, "柱形图，增长率用折线", "销售额 成本 增长率 | 折线 增长率 右轴"),
                ("店 目标 实际; 甲 100 90; 乙 80 95; 丙 60 58", BOTH, "实际 目标 | 折线 目标"), ("月 销售额（万元） 客流（人）; 1月 120 3200; 2月 98 2800", BOTH, "销售额（万元） 客流（人） | 折线 客流（人） 右轴"),
                ("指标 1月 2月 3月; 销售额 120 98 130; 增长率 12% 8% 15%", BOTH, "销售额 增长率 | 折线 增长率 右轴")):
            self.assertEqual(self.picked(table, line), want, line)

    SAME = "店 甲 乙 丙; 一月 3 4 5; 二月 4 5 6; 三月 5 6 7"

    def test_which_is_the_line(self):
        for table, line, want in (
                (self.SAME, "柱子：甲", "甲 乙 丙 | 折线 乙 丙"), (self.SAME, "柱子：甲，折线：丙", "甲 丙 | 折线 丙"), (self.M, "按行，柱子：1月，右轴：无", "1月 2月 3月 | 折线 2月 3月 | 没有画：增长率（不是一个刻度）"),
                ("月 甲 乙; 1月 1000 3; 2月 1200 4", "", "甲 乙 | 折线 乙 右轴"), ("月 甲 乙; 1月 1000 300; 2月 1200 400", "", "甲 乙 | 折线 乙"), ("月 甲 乙; 1月 1000 300; 2月 1200 400", "用右轴", "甲 乙 | 折线 乙 右轴"),
                ("月 甲 乙; 1月 1000 3; 2月 1200 4", "右轴：无", "甲 乙 | 折线 乙"), (self.M, "数据：销售额、增长率", "销售额 增长率 | 折线 增长率 右轴"), (self.M, "数据：销售额、成本，折线：增长率", "销售额 成本 增长率 | 折线 增长率 右轴"),
                ("月 销售额（万元） 客流（人） 增长率; 1月 120 3200 5%; 2月 98 2800 6%", "", "销售额（万元） 增长率 | 折线 增长率 右轴 | 没有画：客流（人）（和「销售额（万元）」不是一种数）"),
                ("店 目标 实际 完成率; 甲 100 90 90%; 乙 80 95 119%", "", "目标 实际 完成率 | 折线 完成率 右轴"), ("店 今年 去年; 甲 100 90; 乙 80 95", "", "今年 去年 | 折线 去年"), ("店 销售额 平均; 甲 100 87; 乙 74 87", "", "销售额 平均 | 折线 平均"),
                ("月 销售额 占比 增长率; 1月 120 30% 5%; 2月 98 40% 6%", "", "销售额 占比 增长率 | 折线 占比 增长率 右轴"),
                ("月 销售额 占比 增长率; 1月 120 30% 5%; 2月 98 40% 6%", "折线：增长率", "销售额 增长率 | 折线 增长率 右轴 | 没有画：占比（和「销售额」不是一种数）"),
                ("指标 1月 2月; 销售额 120 98; 成本 70 60; 增长率 12% 8%", "折线：增长率，柱子：销售额", "销售额 增长率 | 折线 增长率 右轴")):
            self.assertEqual(self.picked(table, f"{BOTH}，{line}" if line else BOTH), want, f"{table[:40]} {line}")
        for table, line, why in ((self.M, "按列，柱子：1月", "「1月」是一行，现在一列画成一组。写「按行」"), (self.M, "按行，折线：增长率", "「增长率」是一列，现在一行画成一组。写「按列」"), (self.SAME, "折线：甲、乙、丙", "都画成折线，就没有柱子了"),
                                 (self.SAME, "柱子：甲、乙、丙", "都画成柱子，就没有折线了"), (self.M, "数据：销售额、成本、增长率，折线：成本", "「销售额」和「增长率」不是一种数，都画成柱子"), (self.M, "柱子：1月，折线：增长率", "有的是一列，有的是一行")):
            self.assertIn(why, self.picked(table, f"{BOTH}，{line}"), line)

    def test_years_and_months_along_the_top(self):
        """The times are what lies along the axis, but not when a column is named, or when one of them is a share."""
        Y, U = "产品 2023年 2024年 同比增长率; 手机 1200 1350 12.5%; 电脑 980 900 -8.2%; 平板 600 720 20%", "产品 2023年（万元） 2024年（万元） 增长率; 手机 1200 1350 12.5%; 电脑 980 900 -8.2%"
        Q, X = "店 一季度 二季度 三季度 四季度 完成率; 甲 10 12 14 16 95%; 乙 20 21 22 23 102%", "指标 2023年 2024年; 销售额（万元） 100 120; 客流（人） 3000 3300"
        for table, line, want in ((Y, "", "2023年 2024年 同比增长率 | 折线 同比增长率 右轴"), (Y, "折线：同比增长率", "2023年 2024年 同比增长率 | 折线 同比增长率 右轴"), (Y, "柱子：2023年、2024年", "2023年 2024年 同比增长率 | 折线 同比增长率 右轴"), (U, "", "2023年（万元） 2024年（万元） 增长率 | 折线 增长率 右轴"),
                                  (Q, "折线：完成率", "一季度 二季度 三季度 四季度 完成率 | 折线 完成率 右轴"), (X, "", "销售额（万元） 客流（人） | 折线 客流（人） 右轴")):
            self.assertEqual(self.picked(table, f"{BOTH}，{line}" if line else BOTH), want, f"{table[:30]} {line}")

    def test_a_sum_is_the_line(self):
        for table, line, want in (("月 线上 线下 合计; 1月 3 4 7; 2月 5 6 11; 3月 4 4 8", BOTH, "线上 线下 合计 | 折线 合计"), ("月 线上 线下 合计; 1月 3 4 7; 2月 5 6 11; 3月 4 4 8", f"堆积{BOTH}", "线上 线下 合计 | 折线 合计"),
                                  ("月 线上 线下 合计; 1月 3 4 7; 2月 5 6 11; 3月 4 4 8", f"堆积{BOTH}，折线：合计", "线上 线下 合计 | 折线 合计"), ("月 线上 线下 合计; 1月 3 4 7; 2月 5 6 11; 3月 4 4 8", "柱形图", "线上 线下 | 没有画：合计（列）")):
            self.assertEqual(self.picked(table, line), want, line)

    def test_a_name_inside_another(self):
        R = "月 销售额（万元） 销售额增长率; 1月 120 12%; 2月 98 8%; 3月 130 15%"
        for table, line, want in ((R, f"{BOTH}，柱子：销售额，折线：增长率", "销售额（万元） 销售额增长率 | 折线 销售额增长率 右轴"), (R, f"{DOTS}，横轴：销售额，纵轴：增长率", "销售额增长率 | 横轴 销售额（万元）"), (R, "柱形图，数据：销售额", "销售额（万元）"),
                                  ("城市 广告费（万元） 广告费占比 销售额（万元）; 甲 12 5% 130; 乙 15 6% 152; 丙 20 8% 171", f"{DOTS}，横轴：广告费，纵轴：销售额", "销售额（万元） | 横轴 广告费（万元）")):
            self.assertEqual(self.picked(table, line), want, line)
        self.assertIn("「甲」对得上好几个：甲（万元）、甲（件）。写全名", self.picked("月 甲（万元） 甲（件）; 1月 3 4; 2月 5 6", "柱形图，数据：甲"))

    def test_which_two_columns(self):
        years = "年份 广告费 销售额; 2021 12 130; 2022 15 152; 2023 20 171"
        for table, line, want in (
                (self.N, "横轴：广告费，纵轴：销售额，标签：人数", "销售额 | 横轴 广告费 | 点名 人数"), (self.N, "横轴：人数，纵轴：广告费、销售额", "广告费 销售额 | 横轴 人数"), (self.N, "标题：销售额随广告费的变化", "销售额 | 横轴 广告费 | 没有画：人数（列）"),
                (self.N, "标题：广告费对销售额的影响", "销售额 | 横轴 广告费 | 没有画：人数（列）"), (self.N, "横轴：广告费，标题：广告费和人数", "人数 | 横轴 广告费 | 没有画：销售额（列）"), (self.N, "纵轴：人数，标题：人数和广告费", "人数 | 横轴 广告费 | 没有画：销售额（列）"),
                (self.N, "数据：广告费、人数", "人数 | 横轴 广告费"), (self.N, "数据：广告费、销售额，横轴：广告费", "销售额 | 横轴 广告费"), (years, "", "销售额 | 横轴 广告费"), (years, "横轴：年份，纵轴：销售额", "销售额 | 横轴 年份 | 点名 没有"),
                ("年份 销售额; 2021 120; 2022 130; 2023 128", "", "销售额 | 横轴 年份 | 点名 没有"), ("工号 身高 体重; 101 170 65; 102 165 52; 103 180 77", "", "体重 | 横轴 身高"), ("身高 体重; 170 65; 165 52; 180 77", "", "体重 | 横轴 身高 | 点名 没有"),
                ("店 广告费 销售额; 甲 12 130; 乙 15 152; 合计 27 282", "", "销售额 | 横轴 广告费 | 没有画：合计（行）"), ("店 广告费 销售额; 甲 12 130; 乙 15 152; 合计 27 282", "全画", "销售额 | 横轴 广告费"),
                ("店 广告费 销售额 城市; 甲 12 130 杭州; 乙 15 152 宁波; 丙 9 80 温州", "标签：城市", "销售额 | 横轴 广告费 | 点名 城市"), ("店 广告费 销售额; 甲 12 130; 乙 15 152; 丙 9 80", "标签：城市", "销售额 | 横轴 广告费 | 没有叫「城市」的列，点的名字用的是「店」这一列")):
            self.assertEqual(self.picked(table, f"{DOTS}，{line}" if line else DOTS), want, f"{table[:40]} {line}")
        for table, line, why in ((self.N, "横轴：甲，纵轴：销售额", "「甲」是一行。散点图的横轴和纵轴都要是一整列数"), (self.N, "横轴：广告费，纵轴：销售额、人数", "「销售额」和「人数」不是一种数，纵轴只有一个刻度"), (self.N, "横轴：广告费", "写明是哪两列：「横轴：广告费，纵轴：销售额」"),
                                 (self.N, "数据：广告费、人数、销售额", "写明是哪两列：「横轴：广告费，纵轴：人数」"), (self.N, "横轴：利润，纵轴：销售额", "表里没有叫「利润」的列。整列都是数的有：「广告费」、「销售额」、「人数」"),
                                 ("店 广告费 销售额; 甲 12 130; 乙 . 152", "", "能画的点只有 1 个"), ("店 广告费 销售额; 甲 12元 130; 乙 不详 152; 丙 9 80", "", "「广告费」画不了")):
            self.assertIn(why, self.picked(table, f"{DOTS}，{line}" if line else DOTS), f"{table[:40]} {line}")

    def test_refused(self):
        for table, line, why in (
                (self.M, f"{BOTH}，折线：成本、增长率", "「成本」和「增长率」不是一种数，都画成折线就要用同一个刻度，没法比"), (self.M, f"{BOTH}，右轴：无", "放在一个刻度上，小的那种就看不见了"), (self.M, f"{BOTH}，折线：利润", "表里没有叫「利润」的列或行"),
                ("店 销售额; 甲 3; 乙 4", BOTH, "柱形图＋折线图要两组数，这里只有「销售额」一组"), ("店 甲 乙 丙; 一月 3 4 5; 二月 4 5 6; 三月 5 6 7", BOTH, "看不出哪一组画成折线。写明白：「折线：丙」"),
                (self.N, DOTS, "这张表里有 3 列：「广告费」、「销售额」、「人数」。写明是哪两列：「横轴：广告费，纵轴：销售额」"), (self.N, f"{DOTS}，纵轴：人数", "写明是哪两列：「横轴：广告费，纵轴：人数」"), (self.N, f"{DOTS}，横轴：店", "「店」这一列不是数"),
                ("店 销售额; 甲 3; 乙 4", DOTS, "散点图要两列数，一列当横轴，一列当纵轴，这张表里只有「销售额」一列")):
            self.assertIn(why, self.picked(table, line), line)

    def test_points_and_pieces(self):
        for table, line, want in ((self.N, f"{DOTS}，横轴：人数，纵轴：销售额", "销售额 | 横轴 人数"), ("月 广告费 销售额; 1月 3 .; 2月 4 9; 3月 5 11", DOTS, "销售额 | 横轴 广告费 | 1月少了一个数，没有画"), (self.N, f"{DOTS}，标题：人数和销售额的关系", "销售额 | 横轴 人数 | 没有画：广告费（列）"),
                                  ("类 一月 二月; 房租 45 40; 人工 35 30", RING, "一月 | 圆环图只画一组，画的是「一月」 | 没有画：二月"), (self.M, AREA, "销售额 成本 | 没有画：增长率（百分比，和别的不是一个刻度）")):
            self.assertEqual(self.picked(table, line), want, line)


class InTheFile(Case):
    """In all three kinds of file, whole and in the order of the standard."""
    def each(self, md: str, line: str) -> list[tuple[str, ET.Element]]:
        out = []
        for kind in KINDS:
            data = made(kind, (md, f"图表：{line}"))
            self.whole(data)
            out += [(kind, x) for x in charts(data)]
        self.assertEqual(len(out), 3)
        return out

    def test_columns_and_lines(self):
        for kind, root in self.each(MONTHS, f"{BOTH}，折线：增长率"):
            self.assertEqual((groups(root), [names(x) for x in plot(root)[1:3]]), (["barChart", "lineChart"], [["销售额（万元）", "成本（万元）"], ["增长率"]]))
            ids = [[e.get("val") for e in x.findall(C + "axId")] for x in plot(root)[1:3]]
            self.assertEqual(len({*ids[0], *ids[1]}), 4)
            axes = {x.find(C + "axId").get("val"): x for x in plot(root) if x.tag.endswith("Ax")}
            self.assertEqual([[G(axes[i]) for i in its] for its in ids], [["catAx", "valAx"]] * 2)
            up, right = (axes[its[1]] for its in ids)
            self.assertEqual([(x.find(C + "axPos").get("val"), x.find(C + "delete").get("val"), x.find(C + "crosses").get("val"), x.find(C + "majorGridlines") is not None) for x in (up, right)], [("l", "0", "autoZero", True), ("r", "0", "max", False)])
            self.assertEqual((axes[ids[1][0]].find(C + "delete").get("val"), title(right), right.find(C + "numFmt").get("formatCode")[-1]), ("1", "增长率", "%"))
            self.assertEqual([s.find(C + "idx").get("val") for s in root.iter(C + "ser")], ["0", "1", "2"])
            self.assertEqual(shown(root)[2]["增长率"], {"1月": "12.5%", "2月": "8%", "3月": "15%"})
        for kind, root in self.each(MONTHS, f"{BOTH}，折线：成本，柱子：销售额"):  # the same measure: one axis for both
            its = [[e.get("val") for e in x.findall(C + "axId")] for x in plot(root)[1:3]]
            self.assertEqual((its[0], sum(x.tag == C + "valAx" for x in plot(root))), (its[1], 1))

    def test_a_ring(self):
        for kind, root in self.each(COSTS, f"{RING}，标题：费用构成"):
            ring = plot(root)[1]
            self.assertEqual((G(ring), [G(x) for x in plot(root)]), ("doughnutChart", ["layout", "doughnutChart", "spPr"]))
            self.assertTrue(50 <= int(ring.find(C + "holeSize").get("val")) <= 75)
            self.assertEqual((len(ring.findall(f".//{C}dPt")), ring.find(f".//{C}dLbls/{C}showPercent").get("val"), [*ring.iter(C + "dLblPos")]), (3, "1", []))
            self.assertEqual(shown(root), (RING, "费用构成", {"金额（万元）": {"房租": "45", "人工": "35", "水电": "20"}}))
            self.assertIsNotNone(root.find(f".//{C}legend"))

    def test_areas(self):
        for line, piled in ((AREA, "standard"), (f"堆积{AREA}", "stacked")):
            for kind, root in self.each(MONTHS, f"{line}，数据：销售额、成本"):
                area = plot(root)[1]
                self.assertEqual((G(area), area.find(C + "grouping").get("val"), names(area), [*root.iter(C + "dLbls")]), ("areaChart", piled, ["销售额（万元）", "成本（万元）"], []))
                self.assertEqual(root.find(f".//{C}crossBetween").get("val"), "midCat")  # from edge to edge
                low = root.find(f".//{C}valAx/{C}scaling/{C}min")
                self.assertEqual(low.get("val"), "0")  # an area says how much

    def test_what_is_not_piled_or_not_a_piece(self):
        for md, line, why in ((COSTS.replace("35", "-35"), RING, "有负数"), (COSTS.replace("35", "-35"), "饼图", "有负数"), (MONTHS.replace("| 70 |", "| -70 |"), f"堆积{AREA}", "负数")):
            for kind in KINDS:
                with self.assertRaises(Cannot, msg=line) as e:
                    made(kind, (md, f"图表：{line}"))
                self.assertIn(why, str(e.exception))

    def test_points(self):
        for kind, root in self.each(SHOPS, f"{DOTS}，加趋势线"):
            dots = plot(root)[1]
            self.assertEqual([G(x) for x in plot(root)], ["layout", "scatterChart", "valAx", "valAx", "spPr"])
            self.assertEqual([[e.text for e in dots.iter(C + x) for e in e.iter(C + "v")] for x in ("xVal", "yVal")], [["12", "15", "20"], ["130", "152", "171"]])
            self.assertEqual((dots.find(f".//{C}trendlineType").get("val"), dots.find(f".//{C}ser/{C}spPr/*/*").tag.rsplit("}")[-1]), ("linear", "noFill"))  # no line from point to point
            titles = [title(x) for x in plot(root) if G(x) == "valAx"]
            self.assertEqual((titles, [x.find(C + "axPos").get("val") for x in plot(root) if G(x) == "valAx"], office._chart(root).points), (["广告费（万元）", "销售额（万元）"], ["b", "l"], ["甲", "乙", "丙"]))
            self.assertIsNone(root.find(f".//{C}legend"))
        for kind, root in self.each(SHOPS, f"{DOTS}，标签：无"):
            self.assertEqual((office._chart(root).points, [*root.iter(C + "trendline")]), ([], []))

    def scale(self, axis: ET.Element) -> str | None:
        low = axis.find(f"{C}scaling/{C}min")
        return None if low is None else low.get("val")

    def test_where_the_axes_begin(self):
        up = lambda root: [x for x in plot(root) if x.tag == C + "valAx"]
        minus = MONTHS.replace("| 70 |", "| -70 |").replace("| 60 |", "| -60 |")
        for md, line, want in ((MONTHS, f"堆积{BOTH}", ["0", None]), (minus, f"堆积{BOTH}", [None, None]), (minus, "堆积柱形图，数据：销售额、成本", [None]), (MONTHS.replace("| 12.5% |", "| -12.5% |"), BOTH, ["0", None]),  # what goes down does so by itself, on the axis at its own side
                               ("| 月 | 甲 | 乙 | 丙 |\n|---|---|---|---|\n| 1月 | 3 | 4 | -2 |\n| 2月 | 5 | 6 | 1 |\n", f"堆积{BOTH}，折线：丙", [None]), (SHOPS, DOTS, ["10", "120"]), (SHOPS.replace("| 12 |", "| 1 |"), DOTS, [None, "120"])):
            for kind, root in self.each(md, line):
                self.assertEqual([self.scale(x) for x in up(root)], want, f"{kind} {line}")

    def test_what_is_written_at_the_axes(self):
        for md, line, want in (("| 店 | 销售额 | 利润率 |\n|---|---|---|\n| 甲 | 120 | 12% |\n| 乙 | 98 | 8% |\n| 丙 | 130 | 15% |\n", f"{DOTS}，横轴：销售额，纵轴：利润率，单位：万元", ["销售额（万元）", "利润率"]),
                               ("| 店 | 客流 | 销售额 |\n|---|---|---|\n| 甲 | 3200 | 120 |\n| 乙 | 2800 | 98 |\n", f"{BOTH}，折线：销售额，单位：万元", ["客流", "销售额（万元）"]), ("| 店 | 销售额 | 客流 |\n|---|---|---|\n| 甲 | 120 | 3200 |\n| 乙 | 98 | 2800 |\n", f"{BOTH}，单位：万元", ["销售额（万元）", "客流"])):
            for kind, root in self.each(md, line):
                self.assertEqual([title(x) for x in plot(root) if x.tag == C + "valAx"], want, f"{kind} {line}")
        years = "| 年份 | 销量 |\n|---|---|\n" + "".join(f"| {2005 + i} | {300 + i * 7} |\n" for i in range(12))
        for kind, root in self.each(years, f"{DOTS}，横轴：年份，纵轴：销量"):
            self.assertEqual([x.find(C + "numFmt").get("formatCode") for x in plot(root) if x.tag == C + "valAx"][0], "0")  # not 2,005

    def test_shares_that_are_written_as_fractions(self):
        for kind, root in self.each("| 项目 | 占比 |\n|---|---|\n| 房租 | 0.4 |\n| 人工 | 0.35 |\n| 水电 | 0.25 |\n", RING):
            self.assertEqual(shown(root), (RING, "占比", {"占比": {"房租": "40%", "人工": "35%", "水电": "25%"}}), kind)

    def test_what_cannot_stand_at_the_points_is_told(self):
        md = "| 店 | 城市 | 客流 | 广告费 | 销售额 |\n|---|---|---|---|---|\n| 甲 | 杭州 | 700 | 12 | 130 |\n| 乙 | 宁波 | 800 | 15 | 152 |\n| 丙 | 温州 | 900 | 20 | 171 |\n"
        for kind in KINDS:
            made(kind, (md, f"图表：{DOTS}，横轴：客流，纵轴：广告费、销售额，标签：城市，加趋势线"), told=(told := []))
            self.assertIn("纵轴有 2 列，点上不标名字：要标就只写一列", told[0], kind)
            self.assertIn("每组带一条趋势线", told[0], kind)
        data = made("xlsx", (md.replace("| 130 |", "| =D2*10 |").replace("| 152 |", "| =D3*10 |").replace("| 171 |", "| =D4*10 |"), f"图表：{DOTS}，横轴：广告费，纵轴：销售额，标签：城市"), told=(told := []))
        self.assertNotIn("挨得太近", told[0])  # nobody knows yet where they are
        self.assertEqual([x.get("val") for x in charts(data)[0].iter(C + "dLblPos")][:3], ["r"] * 3)

    def test_many_points_have_no_names(self):
        md = "| 姓名 | 身高 | 体重 |\n|---|---|---|\n" + "".join(f"| 员工{i} | {150 + i} | {45 + i * 7 % 31} |\n" for i in range(40))
        for kind, root in self.each(md, DOTS):
            self.assertEqual((len(office._chart(root).points), len([*root.iter(C + "xVal")][0].findall(f".//{C}pt"))), (0, 40))

    def test_in_excel_they_are_the_cells(self):
        for md, line, want in ((MONTHS, f"{BOTH}，折线：增长率，柱子：销售额", ["$B$1", "$A$2:$A$4", "$B$2:$B$4", "$D$1", "$A$2:$A$4", "$D$2:$D$4"]), (COSTS, RING, ["$B$1", "$A$2:$A$4", "$B$2:$B$4"]), (MONTHS, f"{AREA}，数据：成本", ["$C$1", "$A$2:$A$4", "$C$2:$C$4"]),
                               (SHOPS, DOTS, ["$C$1", "$A$2", "$A$3", "$A$4", "$B$2:$B$4", "$C$2:$C$4"])):
            root, = charts(made("xlsx", (md, f"图表：{line}")))
            self.assertEqual([x.split("!")[1] for x in refs(root)], want)

    def test_what_is_told(self):
        for md, line, want in ((MONTHS, BOTH, "增长率（折线，刻度在右边）"), (SHOPS, DOTS, "广告费"), (COSTS, RING, "圆环图")):
            for kind in KINDS:
                made(kind, (md, f"图表：{line}"), told=(told := []))
                self.assertIn(want, "".join(told), kind)


class ReadBack(Case):
    def test_the_line_makes_the_same_chart_again(self):
        some = ((MONTHS, f"图表：{BOTH}，柱子：销售额，折线：增长率，标题：销售额和增长率"), (MONTHS, f"图表：{BOTH}，折线：成本，柱子：销售额，标题：甲"), (COSTS, f"图表：{RING}，标题：费用构成"), (MONTHS, f"图表：堆积{AREA}，标题：乙"), (SHOPS, f"图表：{DOTS}，加趋势线，标题：丙"), (SHOPS, f"图表：{DOTS}，标题：丁"))
        for kind in KINDS:
            data = made(kind, *some)
            with tempfile.TemporaryDirectory() as d:
                (path := Path(d, f"a.{kind}")).write_bytes(data)
                text = documents.text(path)
            said = [x for x in text.split("\n") if x.startswith("图表：")]
            self.assertEqual(len(said), 6, text)
            all_of = lambda data: [(shown(x), groups(x), office._chart(x).lines, office._chart(x).second, office._chart(x).trend, office._chart(x).points) for x in charts(data)]
            again = documents.made(Path("b.pptx"), text, []) if kind == "pptx" else made(kind, *((md, x) for (md, _), x in zip(some, said)))  # (on a slide the numbers stand by the line)
            self.assertEqual(all_of(data), all_of(again), kind)

    def test_what_the_line_says_of_it(self):
        city = "| 店 | 城市 | 广告费 | 销售额 |\n|---|---|---|---|\n| 甲 | 杭州 | 12 | 130 |\n| 乙 | 宁波 | 15 | 152 |\n| 丙 | 温州 | 20 | 171 |\n"
        for kind in KINDS:
            for md, line, want in ((city, f"{DOTS}，标签：城市", "，标签：城市"), (city, f"{DOTS}，标签：无", "，标签：无"), (city, DOTS, ""), (city, f"{DOTS}，加趋势线", "，加趋势线"), (MONTHS, f"{BOTH}，柱子：销售额", ""),
                                   ("| 店 | 销售额 | 客流 |\n|---|---|---|\n| 甲 | 120 | 3200 |\n| 乙 | 98 | 2800 |\n", f"{BOTH}，单位：万元", "，单位：万元")):
                with tempfile.TemporaryDirectory() as d:
                    (path := Path(d, f"a.{kind}")).write_bytes(made(kind, (md, f"图表：{line}")))
                    text = documents.text(path)
                said = next(x for x in text.split("\n") if x.startswith("图表："))
                self.assertEqual("".join(re.findall("，(?:标签|单位)：[^，]*|，加趋势线", said)), want if kind != "pptx" or "标签" not in want else "", f"{kind} {line}: {said}")  # (on a slide its numbers stand with the names that it shows)

    def test_points_of_another_program_in_excel(self):
        """What stands above its cells says what lies along which axis; some programs keep no numbers in the chart."""
        at = lambda name, ref, some: f"<c:{name}><c:numRef><c:f>'第一'!{ref}</c:f>" + (f'<c:numCache><c:formatCode>General</c:formatCode><c:ptCount val="{len(some)}"/>{"".join(f"""<c:pt idx="{i}"><c:v>{x}</c:v></c:pt>""" for i, x in enumerate(some))}</c:numCache>' if some else "") + f"</c:numRef></c:{name}>"
        data = made("xlsx", ("| 店 | 广告费 | 客流 | 销售额 |\n|---|---|---|---|\n| 甲 | 12 | 700 | 130 |\n| 乙 | 15 | 800 | 152 |\n| 丙 | 20 | 900 | 171 |\n", f"图表：{DOTS}，横轴：广告费，纵轴：客流"))
        for kept in (True, False):
            for x, y, ref in (([130, 152, 171], [12, 15, 20], ("$D$2:$D$4", "$B$2:$B$4")), ([700, 800, 900], [130, 152, 171], ("$C$2:$C$4", "$D$2:$D$4"))):
                dots = f'<c:scatterChart><c:scatterStyle val="lineMarker"/><c:varyColors val="0"/><c:ser><c:idx val="0"/><c:order val="0"/>{at("xVal", ref[0], x * kept)}{at("yVal", ref[1], y * kept)}<c:smooth val="0"/></c:ser>{IDS}</c:scatterChart>' + AXES.replace("catAx", "valAx").replace('<c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/><c:noMultiLvlLbl val="0"/>', "")
                with tempfile.TemporaryDirectory() as d:
                    (path := Path(d, "a.xlsx")).write_bytes(with_(data, {part(data): re.sub("<c:externalData.*?</c:externalData>", "", graph(dots, "投放"))}))
                    said = next(x for x in documents.text(path).split("\n") if x.startswith("图表："))
                    name = {"B": "广告费", "C": "客流", "D": "销售额"}
                    self.assertEqual(said, f"图表：{DOTS}，标题：投放（表），横轴：{name[ref[0][1]]}，纵轴：{name[ref[1][1]]}，标签：无", kept)
                    new, _ = documents.with_cells(path, path.read_bytes(), None, [said])
                self.assertEqual([x.split("!")[1] for x in refs(charts(new)[1])], [f"${ref[1][1]}$1", *ref])  # put in again, it draws the same cells

    def test_as_others_write_them(self):
        xy = lambda at, some: f'<c:{at}><c:numRef><c:f>S!$A$1</c:f><c:numCache><c:formatCode>General</c:formatCode><c:ptCount val="{len(some)}"/>' + "".join(f'<c:pt idx="{i}"><c:v>{x}</c:v></c:pt>' for i, x in enumerate(some)) + f"</c:numCache></c:numRef></c:{at}>"
        dots = f'<c:scatterChart><c:scatterStyle val="lineMarker"/><c:varyColors val="0"/><c:ser><c:idx val="0"/><c:order val="0"/>{xy("xVal", [1, 2.5])}{xy("yVal", [3, 4])}<c:smooth val="0"/></c:ser>{IDS}</c:scatterChart>'
        ring = f'<c:doughnutChart><c:varyColors val="1"/>{ser(0, "占比", PLACES, [3, 2, 1])}<c:firstSliceAng val="0"/><c:holeSize val="50"/></c:doughnutChart>'
        area = f'<c:areaChart><c:grouping val="percentStacked"/><c:varyColors val="0"/>{two()}{IDS}</c:areaChart>{AXES}'
        both = bars(ser(0, "一月", PLACES, [1, 2, 3])) + lines(ser(1, "二月", PLACES, [2, 3, 4])) + AXES
        for plot_, want in ((dots, (DOTS, "", {"系列 1": {"1": "3", "2.5": "4"}})), (ring, (RING, "", {"占比": {"一店": "3", "二店": "2", "三店": "1"}})), (area, ("百分比堆积面积图", "", None)), (both, (BOTH, "", {"一月": {"一店": "1", "二店": "2", "三店": "3"}, "二月": {"一店": "2", "二店": "3", "三店": "4"}}))):
            its = shown(ET.fromstring(graph(plot_)))
            self.assertEqual(its[:2], want[:2])
            if want[2] and want[0] != DOTS:
                self.assertEqual(its[2], want[2])
            elif want[2]:
                self.assertEqual([*its[2].values()], [*want[2].values()])


class IntoAFile(Case):
    """Into files that are there."""
    def into(self, kind: str, *some: str) -> tuple[bytes, list[str]]:
        data = made(kind, (MONTHS, ""), (COSTS, ""), (SHOPS, ""))
        path = Path(f"a.{kind}")
        new, notes = documents.with_cells(path, data, None, list(some)) if kind == "xlsx" else documents.with_charts(path, data, {"charts": list(some)}, lambda n: Path(n))
        self.whole(new)
        for name, raw in parts_of(data).items():  # what was there is there
            self.assertIn(name, parts_of(new))
            if "/media/" in name or name.endswith(("styles.xml", "theme1.xml")):
                self.assertEqual(raw, parts_of(new)[name], name)
        return new, notes

    def test_all_four(self):
        where = {"xlsx": ("表：第一", "表：第二", "表：第三"), "docx": ("表：第 1 张", "表：第 2 张", "表：第 3 张"), "pptx": ("位置：第 1 页", "位置：第 2 页", "位置：第 3 页")}
        for kind in KINDS:
            a, b, c = where[kind]
            new, notes = self.into(kind, f"图表：{BOTH}，{a}，柱子：销售额，折线：增长率", f"图表：{RING}，{b}", f"图表：{DOTS}，{c}，加趋势线")
            its = {tuple(groups(x)): x for x in charts(new)}
            self.assertEqual(set(its), {("barChart", "lineChart"), ("doughnutChart",), ("scatterChart",)}, kind)
            self.assertEqual(shown(its["barChart", "lineChart"])[2]["增长率"], {"1月": "12.5%", "2月": "8%", "3月": "15%"})
            self.assertEqual([x in y for x, y in zip((BOTH, RING, DOTS), notes)], [True] * 3, notes)
            new, _ = self.into(kind, f"图表：堆积{AREA}，{a}，数据：销售额、成本")
            self.assertEqual([groups(x) for x in charts(new)], [["areaChart"]], kind)

    def test_one_that_cannot_be_drawn_spoils_none(self):
        for kind in KINDS:
            with self.assertRaises(ValueError) as e:
                self.into(kind, f"图表：{RING}，表：第{'二' if kind == 'xlsx' else ' 2 张'}", f"图表：{DOTS}，表：第{'二' if kind == 'xlsx' else ' 2 张'}")
            self.assertIn("散点图要两列数", str(e.exception))


class TheChange(unittest.TestCase):
    """改图：…, what it asks for."""
    def test_one_series_of_it(self):
        for line, want in (("改图：第 3 页的图，增长率改成折线", ("第 3 页的图，增长率", "折线图", [("增长率", "折线图")])), ("把第 3 页图里的增长率改成折线图", ("第 3 页图，增长率", "折线图", [("增长率", "折线图")])), ("改图：第 3 页的图，成本改成柱子", ("第 3 页的图，成本", "柱形图", [("成本", "柱形图")])),
                           ("改图：第 3 页的图，销售额画柱子，增长率画折线", ("第 3 页的图，销售额，增长率", "", [("销售额", "柱形图"), ("增长率", "折线图")])), ("改图：第 3 页的图，增长率用折线，其他用柱子", ("第 3 页的图，增长率", "", [("增长率", "折线图"), ("", "柱形图")])),
                           ("改图：第 3 页的图，换成折线图", ("第 3 页的图", "折线图", [])), ("第 3 页的图改成折线图", ("第 3 页的图", "折线图", [])), ("改图：销售额那张图，改成柱形图", ("销售额那张图", "柱形图", []))):
            o = order(line)
            self.assertEqual((o.which, o.kind, o.parts), want, line)

    def test_both_kinds(self):
        for line, want in (("换成柱形图＋折线图", (BOTH, [], [], None)), ("换成柱线图，折线：增长率", (BOTH, [], ["增长率"], None)), ("换成柱形图（销售额）＋折线图（增长率）", (BOTH, ["销售额"], ["增长率"], None)), ("折线：增长率", ("＋", [], ["增长率"], None)), ("增长率用右轴", ("＋", [], ["增长率"], True)),
                           ("右轴：无", ("", [], [], False)), ("换成堆积柱形图，折线：增长率", (f"堆积{BOTH}", [], ["增长率"], None)), ("换成面积图，堆积", (f"堆积{AREA}", [], [], None)), ("换成环形图", (RING, [], [], None))):
            o = order(f"改图：第 3 页的图，{line}")
            self.assertEqual((o.kind, o.wish.bars, o.wish.lines, o.wish.second), want, line)

    def test_long_lines_take_no_time(self):
        import time
        begun = time.perf_counter()
        for x in (" ", "图", "用", "的 ", "右轴", "（", "折线", "增长率用"):
            for head in ("图表：柱形图＋折线图，", "改图：第 3 页的图，", "改图：第 3 页的图"):
                for read in (office_wish.wish, order):
                    try:
                        read(head + x * 3000 + "y")
                    except Cannot:
                        pass
        self.assertLess(time.perf_counter() - begun, 5)


class Changed(Base):
    """The charts of a file become one of these, and these become others."""
    SALE = bars(ser(0, "销售额", PLACES, [120, 98, 76]) + ser(1, "增长率", PLACES, [0.12, 0.08, 0.15], ("Sheet1!$C$1", "Sheet1!$A$2:$A$4", "Sheet1!$C$2:$C$4"), '<c:spPr><a:solidFill><a:srgbClr val="00B050"/></a:solidFill></c:spPr>').replace("<c:formatCode>General", "<c:formatCode>0.0%")) + AXES

    def now(self, data: bytes, n: int = 1) -> ET.Element:
        return ET.fromstring(parts_of(data)[part(data, n)])

    def test_one_of_its_series_becomes_a_line(self):
        for kind in ("docx", "pptx"):
            data = theirs(kind, graph(self.SALE, "销售"))
            for line in ("改图：第 1 张图，增长率改成折线", "改图：第 1 张图，折线：增长率", "改图：第 1 张图，换成柱形图＋折线图", "改图：第 1 张图，增长率用折线，销售额用柱子", "改图：第 1 张图，增长率用右轴"):
                new, notes = change(data, line)
                self.whole(new)
                root = self.now(new)
                self.assertEqual((groups(root), [names(x) for x in plot(root)[1:3]], office._chart(root).second), (["barChart", "lineChart"], [["销售额"], ["增长率"]], True), line)
                self.assertIn("增长率画成折线，刻度在右边，别的画成柱子", notes[0])
                self.assertIn("00B050", ET.tostring(plot(root)[2], "unicode"))  # its colour stays with it
                self.assertIn("楷体", parts_of(new)[part(new)].decode())
            before = change(data, "改图：第 1 张图，增长率改成折线")[0]
            self.no("没有要改的", before, "改图：第 1 张图，增长率改成折线")

    def test_a_whole_chart_that_is_called_so(self):
        """各店销售额 is its title, and 销售额 one of its series."""
        data = theirs("pptx", graph(self.SALE.replace("销售额", "一月").replace("增长率", "二月").replace("0.0%", "General"), "一月"))
        self.assertEqual(groups(self.now(change(data, "改图：一月（表）改成折线图")[0])), ["lineChart"])
        self.assertEqual(groups(self.now(change(data, "改图：第 1 张图，二月改成折线图")[0])), ["barChart", "lineChart"])
        self.assertEqual(groups(self.now(change(data, "改图：第 1 张图，一月和二月改成折线图")[0])), ["lineChart"])

    CITY = "| 店 | 城市 | 客流 | 广告费 | 销售额 |\n|---|---|---|---|---|\n| 甲 | 杭州 | 700 | 12 | 130 |\n| 乙 | 宁波 | 800 | 15 | 152 |\n| 丙 | 温州 | 900 | 20 | 171 |\n"
    THREE = "| 月 | 销售额（万元） | 成本（万元） | 利润（万元） |\n|---|---|---|---|\n| 1月 | 120 | 70 | 50 |\n| 2月 | 98 | 60 | 38 |\n| 3月 | 130 | 75 | 55 |\n"

    def drawn(self, data: bytes, line: str, n: int = 1) -> tuple[str, str]:
        """柱 甲 乙 线 丙 右轴 | 1月 2月 3月, and what is told."""
        new, notes = change(data, line)
        self.whole(new)
        root = self.now(new, n)
        its = office._chart(root)
        what = {"barChart": "柱", "lineChart": "线", "areaChart": "面", "scatterChart": "点", "pieChart": "饼", "doughnutChart": "环"}
        return " ".join(f"{what[G(x)]} {' '.join(names(x))}" for x in plot(root) if x.tag.endswith("Chart")) + " 右轴" * its.second + " | " + " ".join(its.points if "点" in its[0] else [r[0] for r in its[2][1:]]), " ".join(notes)

    def test_many_words_for_the_same(self):
        for kind in KINDS:
            data = made(kind, (MONTHS, "图表：柱形图，数据：销售额、成本，标题：各月"))
            for line in ("改为折线图", "类型改成折线图", "全部改成折线图", "图表类型：折线图", "用折线图", "改用折线图"):
                self.assertEqual(self.drawn(data, f"改图：第 1 张图，{line}")[0], "线 销售额（万元） 成本（万元） | 1月 2月 3月", (kind, line))
            both = made(kind, (MONTHS, f"图表：{BOTH}，折线：成本，柱子：销售额，标题：甲"))
            for line in ("柱子和折线换过来", "柱子和折线对调", "把柱子和折线换一下"):
                self.assertEqual(self.drawn(both, f"改图：第 1 张图，{line}"), ("柱 成本（万元） 线 销售额（万元） | 1月 2月 3月", self.drawn(both, "改图：第 1 张图，柱子：成本")[1]), (kind, line))
            self.no("没有柱子和折线两种，没有可以对调的", data, "改图：第 1 张图，柱子和折线换过来")
            for line in ("右轴：成本", "成本用右轴"):
                self.assertEqual(self.drawn(both, f"改图：第 1 张图，{line}")[0], "柱 销售额（万元） 线 成本（万元） 右轴 | 1月 2月 3月", (kind, line))
            self.no("本来就只有一个刻度，没有要改的", data, "改图：第 1 张图，右轴：无")
            self.assertEqual(self.drawn(data, "改图：第 1 张图，换成折线图，右轴：无")[0], "线 销售额（万元） 成本（万元） | 1月 2月 3月")
            back = change(both, "改图：第 1 张图，右轴：成本")[0]
            self.assertEqual(self.drawn(back, "改图：第 1 张图，右轴：无")[0], "柱 销售额（万元） 线 成本（万元） | 1月 2月 3月", kind)
            self.assertEqual(self.drawn(back, "改图：第 1 张图，换成柱形图")[0], "柱 销售额（万元） 成本（万元） | 1月 2月 3月", kind)

    def test_nothing_goes_without_a_word(self):
        for kind in KINDS:
            data = made(kind, (self.THREE, "图表：柱形图，标题：各月"))
            its, told = self.drawn(data, f"改图：第 1 张图，换成{BOTH}，柱子：销售额，折线：成本")
            self.assertEqual(its, "柱 销售额（万元） 利润（万元） 线 成本（万元） | 1月 2月 3月", kind)
            self.assertIn("成本（万元）画成折线，别的画成柱子", told)
            self.assertEqual(self.drawn(data, "改图：第 1 张图，去掉「成本」")[0], "柱 销售额（万元） 利润（万元） | 1月 2月 3月", kind)  # what it is called without its unit
            both = made(kind, (MONTHS, f"图表：{BOTH}，折线：增长率"))
            for line, want in (("数据：1月、2月", "柱 销售额（万元） 成本（万元） 线 增长率 右轴 | 1月 2月"), ("去掉「3月」", "柱 销售额（万元） 成本（万元） 线 增长率 右轴 | 1月 2月"), ("数据：1月、2月，折线：增长率", "柱 销售额（万元） 成本（万元） 线 增长率 右轴 | 1月 2月"),
                               ("去掉「成本」", "柱 销售额（万元） 线 增长率 右轴 | 1月 2月 3月"), ("去掉「增长率」", "柱 销售额（万元） 成本（万元） | 1月 2月 3月"), ("数据：增长率", "线 增长率 | 1月 2月 3月")):
                self.assertEqual(self.drawn(both, f"改图：第 1 张图，{line}")[0], want, (kind, line))
            self.no("放在一个刻度上，小的那种就看不见了", both, "改图：第 1 张图，右轴：无")
        nobody = re.sub(r"<c:tx>.*?</c:tx>", "", ser(0, "", PLACES, [1, 2, 3]), count=1) + ser(1, "二月", PLACES, [2, 3, 4], ("Sheet1!$C$1", "Sheet1!$A$2:$A$4", "Sheet1!$C$2:$C$4"))
        for kind in ("pptx", "docx"):  # one of them has no name
            data = theirs(kind, graph(bars(nobody) + AXES))
            self.no("分不清哪一组画成折线", data, f"改图：第 1 张图，换成{BOTH}，折线：二月")
            self.assertEqual(len([*self.now(change(data, "改图：第 1 张图，换成折线图")[0]).iter(C + "ser")]), 2, kind)

    def test_points_go_on_being_what_they_are(self):
        """更新数 with other columns beside: the same two are taken, and the points are called by the same column."""
        more = self.CITY.replace("130", "131").replace("杭州", "金华") + "| 丁 | 台州 | 950 | 22 | 180 |\n"
        for mark, called in (("标签：城市", "金华 宁波 温州 台州"), ("标签：无", ""), ("标签：店", "甲 乙 丙 丁")):
            data = made("docx", (self.CITY, f"图表：{DOTS}，横轴：广告费，纵轴：销售额，{mark}，加趋势线"), (more, ""))
            new, _ = change(data, "改图：第 1 张图，更新数，表：第 2 张")
            its = office._chart(self.now(new))
            self.assertEqual((" ".join(its.points), its[2][0], [r[1] for r in its[2][1:]], its.trend), (called, ["广告费", "销售额"], ["131", "152", "171", "180"], True), mark)
            for line, want in (("标签：店", "甲 乙 丙 丁"), ("标签：城市", "金华 宁波 温州 台州"), ("标签：无", "")):
                self.assertEqual(self.drawn(data, f"改图：第 1 张图，更新数，表：第 2 张，{line}")[0], f"点 销售额 | {want}")
            for line, new_ in (("纵轴：客流", "广告费和客流"), ("横轴：客流", "客流和销售额")):
                self.assertIn(f"标题还是「广告费和销售额」，新的数是「{new_}」：要一起改就写「标题：…」", self.drawn(data, f"改图：第 1 张图，更新数，表：第 2 张，{line}")[1])
        data = made("xlsx", (self.CITY, f"图表：{DOTS}，横轴：广告费，纵轴：销售额，标签：城市"))
        for line, want in (("纵轴：客流", "点 客流 | 杭州 宁波 温州"), ("标签：店", "点 销售额 | 甲 乙 丙"), ("标签：无", "点 销售额 | "), ("区域：A1:E3", "点 销售额 | 杭州 宁波"), ("去掉「宁波」", "点 销售额 | 杭州 温州"), ("数据：杭州、宁波", "点 销售额 | 杭州 宁波")):
            self.assertEqual(self.drawn(data, f"改图：第 1 张图，{line}")[0], want, line)
        self.no("能改的有标题、数、横轴、纵轴、标签", data, "改图：第 1 张图，去掉「甲」")
        self.no("「标签：城市」改不了", made("xlsx", (MONTHS, "图表：柱形图，数据：成本")), "改图：第 1 张图，标签：城市")

    def test_what_belongs_to_a_place_goes_with_it(self):
        """The colour of a piece, a number written by hand, the ends of a bar of errors, a name left out below."""
        paint = lambda i, c: f'<c:dPt><c:idx val="{i}"/><c:bubble3D val="0"/><c:spPr><a:solidFill><a:srgbClr val="{c}"/></a:solidFill></c:spPr></c:dPt>'
        by_hand = '<c:dLbls>' + "".join(f'<c:dLbl><c:idx val="{i}"/><c:tx><c:rich><a:bodyPr/><a:p><a:r><a:rPr lang="zh-CN"/><a:t>{x}</a:t></a:r></a:p></c:rich></c:tx><c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/><c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbl>' for i, x in ((0, "最多"), (2, "最少"))) \
            + '<c:showLegendKey val="0"/><c:showVal val="1"/><c:showCatName val="0"/><c:showSerName val="0"/><c:showPercent val="0"/><c:showBubbleSize val="0"/></c:dLbls>'
        pie = f'<c:pieChart><c:varyColors val="1"/>{ser(0, "占比", PLACES, [3, 2, 1], more=paint(0, "C00000") + paint(1, "00B050") + paint(2, "0070C0") + by_hand)}<c:firstSliceAng val="0"/></c:pieChart>'
        for kind in ("pptx", "docx", "xlsx"):
            data = theirs(kind, graph(pie, "占比").replace('<c:legendPos val="b"/>', '<c:legendPos val="b"/><c:legendEntry><c:idx val="2"/><c:delete val="1"/></c:legendEntry>'))
            new, notes = change(data, "改图：第 1 张图，去掉「二店」")
            self.whole(new)
            root = self.now(new)
            self.assertEqual((shown(root)[2]["占比"], [(e.find(C + "idx").get("val"), next(e.iter("{http://schemas.openxmlformats.org/drawingml/2006/main}srgbClr")).get("val")) for e in root.iter(C + "dPt")]), ({"一店": "3", "三店": "1"}, [("0", "C00000"), ("1", "0070C0")]), kind)
            self.assertEqual([(e.find(C + "idx").get("val"), "".join(e.itertext())) for e in root.iter(C + "dLbl")], [("0", "最多"), ("1", "最少")])
            self.assertEqual([e.find(C + "idx").get("val") for e in root.iter(C + "legendEntry")], ["1"])
            self.assertEqual([x.split("!", 1)[1] for x in refs(root)][1:], ["$A$2,'Sheet1'!$A$4)", "$B$2,'Sheet1'!$B$4)"])
            self.assertEqual(notes[0].split("：")[-1], "去掉了二店。")
            again, _ = change(new, "改图：第 1 张图，去掉「一店」")  # and once more, from two areas
            self.assertEqual(([x.split("!", 1)[1] for x in refs(self.now(again))][1:], shown(self.now(again))[2]), (["$A$4", "$B$4"], {"占比": {"三店": "1"}}))
            self.assertEqual([[e.find(C + "idx").get("val") for e in self.now(again).iter(C + x)] for x in ("dPt", "dLbl", "legendEntry")], [["0"], ["0"], ["0"]])
        ends = '<c:errBars><c:errBarType val="both"/><c:errValType val="cust"/><c:noEndCap val="0"/>' + "".join(f'<c:{x}><c:numRef><c:f>Sheet1!${c}$2:${c}$4</c:f><c:numCache><c:formatCode>General</c:formatCode><c:ptCount val="3"/><c:pt idx="0"><c:v>7</c:v></c:pt><c:pt idx="1"><c:v>8</c:v></c:pt><c:pt idx="2"><c:v>9</c:v></c:pt></c:numCache></c:numRef></c:{x}>' for x, c in (("plus", "D"), ("minus", "E"))) + "</c:errBars>"
        root = self.now(change(theirs("pptx", graph(bars(ser(0, "一月", PLACES, [120, 98, 76], more=ends)) + AXES)), "改图：第 1 张图，去掉「一店」")[0])
        self.assertEqual([([p.get("idx") for p in e.iter(C + "pt")], [v.text for v in e.iter(C + "v")], e.find(f".//{C}f").text) for x in ("plus", "minus") for e in root.iter(C + x)], [(["0", "1"], ["8", "9"], "'Sheet1'!$D$3:$D$4"), (["0", "1"], ["8", "9"], "'Sheet1'!$E$3:$E$4")])
        named = graph(bars(ser(0, "一月", PLACES, [120, 98, 76], ("Sheet1!$B$1", "各店", "一月的数"))) + AXES)
        for kind in ("pptx", "docx"):  # its cells are not known one by one
            self.no("要加别的数，写「更新数」和从哪里取", theirs(kind, named), "改图：第 1 张图，去掉「一店」")
        self.no("画的就是这些，没有要改的", theirs("pptx", graph(pie)), "改图：第 1 张图，数据：一店、二店、三店")

    def test_saved_once_by_another_program(self):
        """It is not ours any more, and goes on being both: its numbers are changed in their places."""
        for kind, at in (("docx", 2), ("pptx", 1)):  # (on a slide with a chart its table is not there)
            data = made(kind, (MONTHS, f"图表：{BOTH}，折线：增长率"), (MONTHS.replace("| 98 |", "| 198 |").replace("| 8% |", "| 18% |"), ""))
            data = with_(data, {part(data): parts_of(data)[part(data)].decode().replace('<c:roundedCorners val="0"/>', "")})
            self.assertFalse(office_redraw.ours(parts_of(data)[part(data)].decode()))
            line = f"改图：第 1 张图，更新数，表：第 {at} 张"
            self.assertEqual(self.drawn(data, line)[0], "柱 销售额（万元） 成本（万元） 线 增长率 右轴 | 1月 2月 3月", kind)
            root = self.now(change(data, line)[0])
            self.assertEqual((shown(root)[2]["增长率"]["2月"], shown(root)[2]["销售额（万元）"]["2月"]), ("18%", "198"), kind)
            self.assertEqual(self.drawn(data, "改图：第 1 张图，去掉「2月」")[0], "柱 销售额（万元） 成本（万元） 线 增长率 右轴 | 1月 3月")

    def test_one_of_two_with_new_numbers(self):
        data = made("docx", (MONTHS, f"图表：{BOTH}，折线：增长率"), (MONTHS.replace("| 98 |", "| 198 |"), ""))
        for line, want in (("数据：增长率", "线 增长率 | 1月 2月 3月"), ("数据：销售额", "柱 销售额（万元） | 1月 2月 3月"), ("数据：销售额、增长率", "柱 销售额（万元） 线 增长率 右轴 | 1月 2月 3月"), ("数据：1月、2月", "柱 销售额（万元） 成本（万元） 线 增长率 右轴 | 1月 2月"), ("", "柱 销售额（万元） 成本（万元） 线 增长率 右轴 | 1月 2月 3月")):
            self.assertEqual(self.drawn(data, f"改图：第 1 张图，更新数，表：第 2 张{'，' * bool(line)}{line}")[0], want, line)

    def test_numbers_that_an_area_cannot_show(self):
        below, hole = MONTHS.replace("| 70 |", "| -70 |"), MONTHS.replace("| 60 |", "|  |")
        for kind in KINDS:
            for md, now, why in ((below, f"堆积{AREA}", "负数"), (hole, AREA, "2月"), (hole, f"堆积{AREA}", "2月")):
                data = made(kind, (md, "图表：折线图，数据：销售额、成本"))
                self.no(why, data, f"改图：第 1 张图，换成{now}")
            self.assertEqual(self.drawn(made(kind, (below, "图表：折线图，数据：销售额、成本")), f"改图：第 1 张图，换成{AREA}")[0], "面 销售额（万元） 成本（万元） | 1月 2月 3月", kind)

    def test_the_axes_of_another_program(self):
        """Its columns stand on 0, the axis of the lines is at the right, and says it in percent; what has no legend gets one."""
        share = ser(1, "增长率", PLACES, [0.12, 0.08, 0.15], ("Sheet1!$C$1", "Sheet1!$A$2:$A$4", "Sheet1!$C$2:$C$4")).replace("<c:formatCode>General", "<c:formatCode>0.0%")
        for inner in (lines(ser(0, "销售额", PLACES, [120, 98, 99]) + share), self.SALE.removesuffix(AXES)):
            root = self.now(change(theirs("pptx", graph(inner + AXES, "销售")), "改图：第 1 张图，折线：增长率")[0])
            left, right = (x for x in plot(root) if x.tag == C + "valAx")
            self.assertEqual([(x.find(C + "axPos").get("val"), x.find(C + "crosses").get("val"), (x.find(f"{C}scaling/{C}min") if x.find(f"{C}scaling/{C}min") is not None else {}).get("val"), x.find(C + "majorGridlines") is not None) for x in (left, right)],
                             [("l", "autoZero", "0" if "lineChart" in inner else None, True), ("r", "max", None, False)])
            self.assertEqual(right.find(C + "numFmt").get("formatCode")[-1], "%")
            self.assertEqual([[e.get("val") for e in x.findall(C + "axId")][1] for x in plot(root)[1:3]], [left.find(C + "axId").get("val"), right.find(C + "axId").get("val")])
        for name, legend in (("饼图", False), (RING, True)):  # (the names stand at the pieces of a pie; a ring is too thin for them)
            root = self.now(change(made("pptx", (COSTS, "图表：柱形图")), f"改图：第 1 张图，换成{name}")[0])
            self.assertEqual((root.find(f".//{C}legend") is not None, root.find(f".//{C}dLbls/{C}showCatName").get("val")), (legend, str(int(not legend))), name)
        data = made("xlsx", ("| 店 | 一月 | 二月 |\n|---|---|---|\n| 一店 | 100 | 99 |\n| 二店 | 98 | 101 |\n| 三店 | 97 | 102 |\n", "图表：折线图"))
        bare = re.sub("<c:externalData.*?</c:externalData>|<c:(num|str)Cache>.*?</c:\\1Cache>", "", graph(lines(two("第一")) + AXES))
        root = self.now(change(with_(data, {part(data): bare}), "改图：第 1 张图，折线：二月")[0])  # its numbers are in the cells alone
        self.assertEqual((groups(root), [x.find(f"{C}scaling/{C}min").get("val") for x in plot(root) if x.tag == C + "valAx"]), (["barChart", "lineChart"], ["0"]))

    def test_the_same_numbers_and_something_else(self):
        """更新数 finds nothing to do; the rest of the line is done all the same, in Excel too."""
        for kind in KINDS[:2]:
            for some, its in (((MONTHS, f"图表：{BOTH}，折线：增长率，标题：甲"), "柱 销售额（万元） 成本（万元） 线 增长率 右轴 | 1月 2月 3月"), ((self.CITY, f"图表：{DOTS}，横轴：广告费，纵轴：销售额，标题：甲"), "点 销售额 | 甲 乙 丙"), ((COSTS, f"图表：{RING}，标题：甲"), None)):
                data = made(kind, some)
                self.no("一样", data, "改图：第 1 张图，更新数")
                new, told = change(data, "改图：第 1 张图，更新数，标题：乙")
                self.assertEqual(shown(self.now(new))[1], "乙")
                self.assertIn("标题改成「乙」", told[0])
                if its:
                    self.assertEqual(self.drawn(new, "改图：第 1 张图，标题：丙")[0], its, kind)
        self.no("没有要更新的。要换一块格子", made("xlsx", (COSTS, "图表：柱形图")), "改图：第 1 张图，更新数")
        for line in ("更新数", "更新数，表：第 1 张", "更新数，区域：A1:B4"):  # no table in it at all
            self.no("这份 PPT 里没有表格可以照着更新", made("pptx", (COSTS, "图表：柱形图")), f"改图：第 1 张图，{line}")

    def test_a_title_that_goes_on(self):
        data = made("docx", (MONTHS, "图表：柱形图，数据：销售额、成本，标题：各月情况"))
        for line, its, name in (("标题：各店，修改为折线", "柱 销售额（万元） 成本（万元）", "各店，修改为折线"), ("标题：各店，改为折线", "柱 销售额（万元） 成本（万元）", "各店，改为折线"), ("标题：各店，修改为折线图", "线 销售额（万元） 成本（万元）", "各店"),
                                *((f"标题：各店，成本{x}为折线", "柱 销售额（万元） 线 成本（万元）", "各店") for x in ("改", "修改", "更改", "变更", "调整", "更换", "切换", "设置"))):
            new = change(data, f"改图：第 1 张图，{line}")[0]
            self.assertEqual((self.drawn(data, f"改图：第 1 张图，{line}")[0], shown(self.now(new))[1]), (f"{its} | 1月 2月 3月", name), line)

    def test_two_scales_need_columns(self):
        for kind in KINDS:
            data = theirs(kind, graph(lines(two()) + AXES))
            for line in ("改图：第 1 张图，右轴：二月", "改图：第 1 张图，二月用右轴", "改图：第 1 张图，二月改成折线，用右轴"):
                self.assertIn("折线：二月，右轴：二月」", self.no("只有一个刻度。要两个刻度，得一种画成柱子，一种画成折线", data, line))
            self.no("没有叫「五月」的一组数" if kind == "never" else "对不上", data, "改图：第 1 张图，五月改成折线")

    def test_rings_and_areas(self):
        for kind in KINDS:
            data = made(kind, (COSTS, "图表：饼图，标题：费用构成"), (MONTHS, "图表：折线图，标题：每月，数据：销售额、成本"))
            for n, line, want in ((1, "换成圆环图", (["doughnutChart"], RING)), (2, "换成面积图", (["areaChart"], AREA)), (2, "换成堆积面积图", (["areaChart"], f"堆积{AREA}")), (2, "换成柱形图＋折线图，折线：成本", (["barChart", "lineChart"], BOTH))):
                new, notes = change(data, f"改图：第 {n} 张图，{line}")
                self.whole(new)
                root = self.now(new, n)
                self.assertEqual((groups(root), shown(root)[0]), want, f"{kind} {line}")
                self.assertEqual({k: v for x in shown(root)[2].values() for k, v in x.items()}.keys(), {k: v for x in shown(self.now(data, n))[2].values() for k, v in x.items()}.keys())
                back, _ = change(new, f"改图：第 {n} 张图，换成{'饼图' if n == 1 else '折线图'}")
                self.assertEqual((shown(self.now(back, n)), groups(self.now(back, n))), (shown(self.now(data, n)), groups(self.now(data, n))), f"{kind} {line}")

    def test_new_numbers(self):
        """The lines go on being lines, the points go on having their names."""
        more = MONTHS.replace("| 98 |", "| 198 |").replace("| 8% |", "| 18% |")
        for kind, first, last in (("docx", 3, 4), ("pptx", 1, 2)):  # (on a slide with a chart its table is not there)
            data = made(kind, (MONTHS, f"图表：{BOTH}，折线：增长率，柱子：销售额"), (SHOPS, f"图表：{DOTS}，加趋势线"), (more, ""), (SHOPS.replace("152", "99").replace("乙", "戊"), ""))
            new, notes = change(data, f"改图：第 1 张图，更新数，表：第 {first} 张")
            root = self.now(new)
            self.assertEqual((groups(root), names(plot(root)[1]), names(plot(root)[2]), shown(root)[2]["增长率"]["2月"], shown(root)[2]["销售额（万元）"]["2月"]), (["barChart", "lineChart"], ["销售额（万元）"], ["增长率"], "18%", "198"), kind)
            self.assertIn("成本（万元）", "".join(notes))  # stands in the table, was not drawn, and is not now
            new, notes = change(data, f"改图：第 2 张图，更新数，表：第 {last} 张")
            root = self.now(new, 2)
            self.assertEqual((office._chart(root).points, office._chart(root).trend, [*shown(root)[2].values()]), (["甲", "戊", "丙"], True, [{"12": "130", "15": "99", "20": "171"}]), kind)
            self.whole(new)

    def test_in_excel_nothing_else_of_the_table_comes_in(self):
        data = made("xlsx", (MONTHS, "图表：柱形图，数据：销售额，标题：甲"), (MONTHS, f"图表：{BOTH}，折线：增长率，柱子：销售额"))
        new, notes = change(data, "改图：第 1 张图，折线：增长率")
        self.assertEqual([names(x) for x in plot(self.now(new))[1:3]], [["销售额（万元）"], ["增长率"]])
        self.assertEqual([x.split("!")[1] for x in refs(self.now(new))], ["$B$1", "$A$2:$A$4", "$B$2:$B$4", "$D$1", "$A$2:$A$4", "$D$2:$D$4"])
        self.no("数和格子里的一样，没有要更新的", data, "改图：第 2 张图，更新数")
        new, notes = change(data, "改图：第 2 张图，折线：成本，柱子：销售额")
        self.assertEqual(([names(x) for x in plot(self.now(new, 2))[1:3]], office._chart(self.now(new, 2)).second), ([["销售额（万元）"], ["成本（万元）"]], False))

    def test_what_stays_as_it_is(self):
        both = bars(ser(0, "一月", PLACES, [1, 2, 3])) + lines(ser(1, "二月", PLACES, [2, 3, 4])) + AXES
        data = theirs("pptx", graph(both, "甲"))
        self.no("换不成", data, "改图：第 1 张图，换成折线图")  # others': their second half may have anything in it
        its, _ = self.one(data, "改图：第 1 张图，标题：乙")
        self.assertEqual((its[0], its[1]), (BOTH, "乙"))
        ours = made("pptx", (MONTHS, f"图表：{BOTH}，折线：增长率，柱子：销售额"), (SHOPS, f"图表：{DOTS}"))
        self.no("只画其中一种就可以，写「数据：", ours, "改图：第 1 张图，换成折线图")
        self.no("换不成", ours, "改图：第 2 张图，换成柱形图")
        self.no("照这张图的数另画一张「图表：散点图，横轴：销售额（万元），纵轴：增长率」", ours, "改图：第 1 张图，换成散点图")
        self.assertEqual(groups(self.now(change(ours, "改图：第 1 张图，数据：增长率，换成折线图")[0])), ["lineChart"])
        self.assertEqual(len(charts(change(ours, "删图：第 1 页的柱形图＋折线图")[0])), 1)

    def test_what_is_told_of_it(self):
        """The question and the list: the same numbers drawn in another way are no other numbers."""
        both, dots = (MONTHS, f"图表：{BOTH}，折线：成本，柱子：销售额，标题：甲"), (self.CITY, f"图表：{DOTS}，横轴：广告费，纵轴：销售额")
        for some, line, ask, says in ((both, "柱子和折线换过来", "改{}柱形图＋折线图「甲」的画法", "的画法改了：销售额（万元）画成折线"), (both, "右轴：成本", "改{}柱形图＋折线图「甲」的画法", "的画法改了：成本（万元）画成折线，刻度在右边"), (both, "换成折线图", "{}柱形图＋折线图「甲」换成折线图", " → 折线图「甲」"),
                                      ((MONTHS, f"图表：{BOTH}，标题：甲"), "柱子和折线换过来", "改{}柱形图＋折线图「甲」的画法", "的画法改了：销售额（万元）、成本（万元）画成折线，刻度在右边"),
                                      (dots, "标签：城市", "改{}散点图「广告费和销售额」里点的名字", "里点的名字改了"), (dots, "标签：无", "去掉{}散点图「广告费和销售额」里点的名字", "里点的名字去掉了")):
            for kind in KINDS if "标签" not in line else KINDS[:2]:
                data = made(kind, some)
                what = changed.told(f"a.{kind}", data, change(data, f"改图：第 1 张图，{line}")[0])
                self.assertEqual(changed.brief(changed.to_be(what)), ask.format("第 1 页的" if kind == "pptx" else ""), (kind, line))
                self.assertIn(says.partition("：")[0] if kind == "pptx" else says, changed.text(what))
        for kind, says in (("docx", "里的数改了：去掉的：2月"), ("pptx", "里的数改了：去掉的：2月"), ("xlsx", "画的格子变了")):
            data = made(kind, both)
            self.assertIn(says, changed.text(changed.told(f"a.{kind}", data, change(data, "改图：第 1 张图，去掉「2月」")[0])))

    def test_it_is_found_by_what_it_is(self):
        data = made("docx", (MONTHS, "图表：柱形图，标题：甲"), (MONTHS, f"图表：{BOTH}，标题：乙"), (COSTS, f"图表：{RING}"), (SHOPS, DOTS and f"图表：{DOTS}"), (MONTHS, f"图表：堆积{AREA}"))
        for said, n in ((BOTH, 2), ("组合图", 2), ("圆环图", 3), ("环形图", 3), ("散点图", 4), ("堆积面积图", 5), ("面积图", 5), ("柱形图", 1)):
            new, _ = change(data, f"改图：{said}，标题：新的")
            self.assertEqual([i for i in range(1, 6) if shown(self.now(new, i))[1].startswith("新的")], [n], said)


if __name__ == "__main__":
    unittest.main()
