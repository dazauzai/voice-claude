"""Charts that are in an Excel, Word or PowerPoint file already (office_order.py, office_change.py, office_redraw.py): the line that asks for a change, which chart it means, another kind, another title, other
numbers, gone; charts that other programs have made; and that nothing else in the file changes."""
from __future__ import annotations

import functools
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

from tests import test_engine_native as engine
from tests.test_chart_into import nothing
from tests.test_charts import Case, charts, refs, shown
from tests.test_documents import p, packed, parts_of
from voiceclaude import changed, documents, office, office_add, office_change, office_edit, office_redraw
from voiceclaude.office_order import about, apart, order
from voiceclaude.office_wish import Cannot

SALES = "| 门店 | 一月 | 二月 | 三月 |\n|---|---|---|---|\n| 一店 | 120 | 135 | 150 |\n| 二店 | 98 | 102 | 97 |\n| 三店 | 76 | 88 | 91 |\n"
PARTS = "| 项目 | 占比 |\n|---|---|\n| 房租 | 45% |\n| 人工 | 35% |\n| 水电 | 20% |\n"
FLOW = "| 月份 | 客流 |\n|---|---|\n| 1月 | 3200 |\n| 2月 | 2800 |\n| 3月 | 3500 |\n"
MORE = SALES.replace("120", "220")
BAR, PIE, LINE = (f"图表：{x}\n" for x in ("柱形图，标题：各店销售额", "饼图，标题：费用构成", "折线图，标题：每月客流"))
A = 'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"'
R = 'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
CHART = "http://schemas.openxmlformats.org/drawingml/2006/chart"


@functools.cache
def made(kind: str) -> bytes:
    """A file of our own with three charts: columns, a pie, a line; and another table at its end."""
    if kind == "xlsx":
        return documents.made(Path("a.xlsx"), f"## 销售\n\n{SALES}\n{BAR}\n## 费用\n\n{PARTS}\n{PIE}\n## 客流\n\n{FLOW}\n{LINE}")
    return documents.made(Path(f"a.{kind}"), f"# 总结\n\n## 各店销售额\n\n{SALES}\n{BAR}\n## 费用\n\n{PARTS}\n{PIE}\n## 客流\n\n{FLOW}\n{LINE}\n## 明细\n\n{MORE}\n", [])


def graph(plot: str, title: str = "", *, more: str = "", before: str = "", book: str = '<c:externalData r:id="rId1"><c:autoUpdate val="0"/></c:externalData>', letters: str = "楷体") -> str:
    """A chart as another program writes it."""
    said = f'<c:title><c:tx><c:rich><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="2000" b="1"/></a:pPr><a:r><a:rPr lang="zh-CN" sz="2000"/><a:t>{title}</a:t></a:r><a:r><a:rPr lang="zh-CN"/><a:t>（表）</a:t></a:r></a:p></c:rich></c:tx><c:overlay val="0"/></c:title>' if title else ""
    return (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<c:chartSpace xmlns:c="{CHART}" {A} {R}><c:date1904 val="0"/><c:roundedCorners val="1"/>{before}<c:chart>{said}<c:autoTitleDeleted val="{int(not title)}"/><c:plotArea><c:layout/>{plot}</c:plotArea>'
            f'<c:legend><c:legendPos val="b"/><c:overlay val="0"/></c:legend><c:plotVisOnly val="1"/><c:dispBlanksAs val="gap"/></c:chart><c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="1100"><a:latin typeface="{letters}"/><a:ea typeface="{letters}"/></a:defRPr></a:pPr><a:endParaRPr lang="zh-CN"/></a:p></c:txPr>{book}{more}</c:chartSpace>')


def ser(i: int, name: str, places: list[str], numbers: list, at: tuple[str, str, str] = ("Sheet1!$B$1", "Sheet1!$A$2:$A$4", "Sheet1!$B$2:$B$4"), paint: str = '<c:spPr><a:solidFill><a:srgbClr val="C00000"/></a:solidFill></c:spPr>', more: str = "") -> str:
    points = lambda some: f'<c:ptCount val="{len(some)}"/>' + "".join(f'<c:pt idx="{k}"><c:v>{x}</c:v></c:pt>' for k, x in enumerate(some))
    return (f'<c:ser><c:idx val="{i}"/><c:order val="{i}"/><c:tx><c:strRef><c:f>{at[0]}</c:f><c:strCache>{points([name])}</c:strCache></c:strRef></c:tx>{paint}{more}'
            f'<c:cat><c:strRef><c:f>{at[1]}</c:f><c:strCache>{points(places)}</c:strCache></c:strRef></c:cat><c:val><c:numRef><c:f>{at[2]}</c:f><c:numCache><c:formatCode>General</c:formatCode>{points(numbers)}</c:numCache></c:numRef></c:val></c:ser>')


_AXIS = '<c:axId val="{}"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="{}"/>{}<c:majorTickMark val="out"/><c:minorTickMark val="none"/><c:tickLblPos val="nextTo"/><c:crossAx val="{}"/><c:crosses val="autoZero"/>'
AXES = ("<c:catAx>" + _AXIS.format(11, "b", "", 12) + '<c:auto val="1"/><c:lblAlgn val="ctr"/><c:lblOffset val="100"/><c:noMultiLvlLbl val="0"/></c:catAx>'
        "<c:valAx>" + _AXIS.format(12, "l", '<c:majorGridlines/><c:numFmt formatCode="General" sourceLinked="1"/>', 11) + '<c:crossBetween val="between"/></c:valAx>')
IDS = '<c:axId val="11"/><c:axId val="12"/>'
bars = lambda sers, group="clustered", way="col": f'<c:barChart><c:barDir val="{way}"/><c:grouping val="{group}"/><c:varyColors val="0"/>{sers}<c:gapWidth val="80"/><c:overlap val="{0 if group == "clustered" else 100}"/>{IDS}</c:barChart>'
lines = lambda sers: f'<c:lineChart><c:grouping val="standard"/><c:varyColors val="0"/>{sers}<c:marker val="1"/>{IDS}</c:lineChart>'
PLACES = ["一店", "二店", "三店"]
MONTHS = {"一月": [120, 98, 76], "二月": [135, 102, 88]}
COLOURS = ("C00000", "00B050")
paint = lambda c: f'<c:spPr><a:solidFill><a:srgbClr val="{c}"/></a:solidFill></c:spPr>'


def two(sheet: str = "Sheet1") -> str:
    """Two series, in colours of their own."""
    return "".join(ser(i, n, PLACES, x, (f"{sheet}!${'BC'[i]}$1", f"{sheet}!$A$2:$A$4", f"{sheet}!${'BC'[i]}$2:${'BC'[i]}$4"), paint(COLOURS[i])) for i, (n, x) in enumerate(MONTHS.items()))


def with_(data: bytes, some: dict[str, str | bytes | None]) -> bytes:
    """The file with these parts in the place of others; None: gone."""
    its = parts_of(data)
    return packed({n: x for n, x in {**its, **some}.items() if x is not None})


def part(data: bytes, n: int = 1) -> str:
    """The name of the nth chart's part."""
    return next(x for x in parts_of(data) if x.endswith(f"/charts/chart{n}.xml"))


def theirs(kind: str, xml: str, n: int = 1) -> bytes:
    """Our file, with a chart in it that another program has made."""
    data = made(kind)
    return with_(data, {part(data, n): xml if kind != "xlsx" else re.sub("<c:externalData.*?</c:externalData>", "", xml)})


def change(data: bytes, *some, track: bool = False, copy=nothing) -> tuple[bytes, list[str]]:
    """some: lines, or (line, rows)"""
    return office_change.changed(data, [x if isinstance(x, tuple) else (x, None) for x in some], copy, track)


def differing(before: bytes, after: bytes) -> tuple[set[str], set[str], set[str]]:
    """Which parts are not as they were, which are gone, which are new."""
    a, b = parts_of(before), parts_of(after)
    return {n for n in a if n in b and a[n] != b[n]}, {*a} - {*b}, {*b} - {*a}


class Base(Case):
    def no(self, why: str, data: bytes, *some, **more) -> str:
        with self.assertRaises((Cannot, office.Unreadable)) as e:
            change(data, *some, **more)
        self.assertIn(why, str(e.exception))
        return str(e.exception)

    def one(self, data: bytes, line, n: int = 1, words: str = "") -> tuple[tuple, list[str]]:
        """One chart is changed, and nothing else: what it shows now, and what is told. words: the part in which what is told to those who cannot see it changes as well."""
        new, notes = change(data, line)
        self.whole(new)
        its = differing(data, new)
        self.assertEqual((its[0] - {x for x in its[0] if "/embeddings/" in x}, its[1], its[2]), ({part(data, n), *([words] if words else [])}, set(), set()), line)
        if words:  # only that
            away = lambda some: re.sub(r'descr="[^"]*"', "", some[words].decode())
            self.assertEqual(away(parts_of(data)), away(parts_of(new)))
        return shown(ET.fromstring(parts_of(new)[part(new, n)])), notes


class TheLine(unittest.TestCase):
    """What the line asks for."""
    def read(self, line: str) -> dict:
        o = order(line)
        out = {k: getattr(o, k) for k in ("which", "kind", "perhaps", "fresh", "gone") if getattr(o, k)} | ({"title": o.title} if o.title is not None else {})
        return out | {k: getattr(o.wish, k) for k in ("file", "sheet", "area", "only", "by", "all", "lost") if getattr(o.wish, k)}

    def test_many_ways_to_write_it(self):
        P3 = {"which": "第 3 页的图"}
        for line, want in (
                ("改图：第 3 页的图，换成折线图", P3 | {"kind": "折线图"}), ("改图：第 3 页的图，换成折线图，标题：各店销售额", P3 | {"kind": "折线图", "title": "各店销售额"}), ("改图：第 3 页的图 换成折线图", P3 | {"kind": "折线图"}),
                ("改图：「各店销售额」，标题改成「一季度，各店销售额」", {"which": "「各店销售额」", "title": "一季度，各店销售额"}), ("改图：第 2 张图，更新数，表：第 1 张", {"which": "第 2 张图", "fresh": True, "sheet": "第 1 张"}),
                ("改图：第 2 张图，文件：费用.xlsx，表：六月", {"which": "第 2 张图", "fresh": True, "file": "费用.xlsx", "sheet": "六月"}), ("改图：「各店」，区域：A1:C8", {"which": "「各店」", "fresh": True, "area": "A1:C8"}),
                ("改图：第 3 页的图，折线图", P3 | {"perhaps": "折线图"}), ("改图：第 3 页，柱形图，换成折线图", {"which": "第 3 页", "kind": "折线图", "perhaps": "柱形图"}), ("改图：第 3 页，类型：饼图，数据：销售额", {"which": "第 3 页", "kind": "饼图", "only": ["销售额"]}),
                ("改图：标题：X", {"title": "X"}), ("改图：换成饼图", {"kind": "饼图"}), ("改图：第 3 页的图，标题：无", P3 | {"title": ""}), ("改图：第 3 页的图，去掉标题", P3 | {"title": ""}), ("改图：表「一月」里的图，换成堆积柱形图", {"which": "表「一月」里的图", "kind": "堆积柱形图"}),
                ("改图：第 3 页的图，改成堆积的", P3 | {"kind": "堆积"}), ("改图：第 3 页的图，标题：一季度，各店，换成折线图", P3 | {"kind": "折线图", "title": "一季度，各店"}), ("改图表 1：换成折线图", {"which": "第 1 张图", "kind": "折线图"}),
                ("图表：折线图，改：第 3 页的图", P3 | {"kind": "折线图"}), ("图表：折线图，标题：X，替换：第 3 页的图，表：第 2 张", P3 | {"kind": "折线图", "title": "X", "sheet": "第 2 张"}), ("删图：第 5 页的图", {"which": "第 5 页的图", "gone": True}),
                ("删除图表：「各店」", {"which": "「各店」", "gone": True}), ("把第 3 页的图换成折线图", P3 | {"kind": "折线图"}), ("第 3 页的图换成折线图，标题改成「X」", P3 | {"kind": "折线图", "title": "X"}), ("将「各店销售额」改成饼图", {"which": "「各店销售额」", "kind": "饼图"}),
                ("第 2 张图的标题改成「各店」", {"which": "第 2 张", "title": "各店"}), ("删掉第 5 页的图", {"which": "第 5 页的图", "gone": True}), ("把第 5 页的图删掉。", {"which": "第 5 页的图", "gone": True}), ("更新第 3 页的图的数据", P3 | {"fresh": True}),
                ("第 3 页的图，数据更新，文件：费用.xlsx，表：六月", P3 | {"fresh": True, "file": "费用.xlsx", "sheet": "六月"}), ("把销售额那张图换成条形图，按行", {"which": "销售额那张图", "kind": "条形图", "by": "行"}),
                ("改图：位置：第 3 页，类型：折线图", {"which": "第 3 页", "kind": "折线图"}), ("update chart: 第 3 页，type: line", {"which": "第 3 页", "kind": "折线图"}), ("改图：第 3 页的图，字号：14，换成折线图", P3 | {"kind": "折线图", "lost": ["字号：14"]}),
                ("改图：第 3 页的图，换成横向的条形图", P3 | {"kind": "条形图"}), ("改图：第 3 页的图，换成柱状图", P3 | {"kind": "柱形图"}), ("改图：第 3 页的图，只画销售额", P3 | {"only": ["销售额"]}), ("改图：第 3 页的图，全画", P3 | {"all": True}),
                ("改图：第 3 页的图，换成折线图，删掉标题", P3 | {"kind": "折线图", "title": ""})):
            self.assertTrue(about(line), line)
            self.assertEqual(self.read(line), want, line)

    def test_lines_that_say_too_little_or_something_else(self):
        for line, why in (("改图：第 3 页的图", "没看出要改成什么。写成「改图：第 3 页的图，换成折线图」"), ("改图：第 3 页的图，颜色：红色", "「颜色：红色」改不了：能改的有种类（"), ("改图：第 3 页的图，换成散点图", "散点图还画不了"),
                          ("改图：第 3 页的图，换成折线图，换成饼图", "一行里又要换成折线图，又要换成饼图"), ("删图：第 3 页的图，换成折线图", ""), ("改图：第 3 页的图，换成表格", "没看出要改成什么"), ("改图：第 3 页的图，删掉，标题：X", "又要删，又要改")):
            if why:
                with self.assertRaises(Cannot) as e:
                    order(line)
                self.assertIn(why, str(e.exception), line)
            else:
                self.assertTrue(order(line).gone)  # which chart that is, it cannot be told: refused when it is looked for

    def test_lines_about_a_new_chart_or_none(self):
        for line in ("图表：柱形图，标题：各店销售额", "柱形图，标题：换成新的", "图表：折线图，数据：改数、删数", "图 1：各店的图换成了新的", "各店销售额柱形图", "图表：柱形图，标题：把旧的换成新的", "把第三段改成黑体", "换成折线图", "| 甲 | 改图 |"):
            self.assertFalse(about(line), line)

    def test_several_in_one_line(self):
        for line, want in (("改图：第 2 张图，换成折线图；删图：第 3 张图", ["改图：第 2 张图，换成折线图", "删图：第 3 张图"]), ("把第 3 页的图换成折线图，把第 5 页的图删掉", ["把第 3 页的图换成折线图", "把第 5 页的图删掉"]),
                           ("改图：第 2 张图，换成折线图，标题：甲，乙", ["改图：第 2 张图，换成折线图，标题：甲，乙"]), ("图表：柱形图，标题：甲", ["图表：柱形图，标题：甲"])):
            self.assertEqual(apart(line), want)

    def test_as_an_object(self):
        for d, want in (({"改图": "第 3 页的图", "类型": "折线图"}, "改图：第 3 页的图，类型：折线图"), ({"action": "update", "chart": "第 3 页的图", "type": "line", "title": "甲"}, None), ({"action": "delete", "page": 5}, "删图：第 5 页"), ({"删除": True, "页": 3}, "删图：第 3 页"),
                        ({"target": "「各店」", "title": "甲"}, None), ({"删图": "第 5 页的图"}, "删图：第 5 页的图")):
            line, = office_add.lines_of(d)
            self.assertTrue(about(line), line)
            self.assertIn(want or line, line)
            o = order(line)
            self.assertEqual((o.gone, o.title), ("删" in line, d.get("title")), line)
        self.assertEqual(len(office_add.lines_of([{"改图": "第 1 张图", "类型": "饼图"}, "删图：第 2 张图；删图：第 3 张图", {"类型": "柱形图", "标题": "新的"}])), 4)
        self.assertFalse(about(office_add.lines_of({"类型": "柱形图", "标题": "新的"})[0]))

    def test_long_lines_do_not_take_long(self):
        t = time.perf_counter()
        for x in ("把" + "图" * 390 + "换成", "改图：" + "的标题" * 3000, "改图：" + "第 3 页的图换成" * 2000, "改图：" + "「" * 5000, "删" * 5000 + "图", "改图：" + "更新" * 3000, "改图：" + "（画的是" * 2000, "改图：" + "；把第" * 2000):
            about(x), apart(x)
            for do in (order, lambda x: change(made("docx"), x)):
                try:
                    do(x)
                except (Cannot, office.Unreadable):
                    pass
        self.assertLess(time.perf_counter() - t, 8)


class WhichOne(Base):
    def which(self, data: bytes, said: str) -> int:
        """The number of the chart that is meant."""
        before, after = (parts_of(x) for x in (data, change(data, f"改图：{said}，标题：换了")[0]))
        n, = [n for n in before if re.search(r"/charts/chart\d+\.xml", n) and before[n] != after[n]]
        return int(re.search(r"(\d+)\.xml", n)[1])

    def test_on_slides(self):
        for said, n in (("第 3 页的图", 2), ("第 3 页", 2), ("第三页的那张图", 2), ("第 2 张图", 2), ("最后一张图", 3), ("图 3", 3), ("「费用构成」", 2), ("费用构成", 2), ("饼图", 2), ("第 4 页的折线图", 3), ("第 4 页「客流」", 3), ("倒数第 2 页的图", 3), ("画着客流的图", 3),
                        ("客流那一页的图", 3), ("各店销售额", 1), ("柱状图", 1), ("占比", 2), ("PPT 第 3 页上的饼图", 2), ("第 3 页的第 1 张图", 2)):
            self.assertEqual(self.which(made("pptx"), said), n, said)

    def test_in_a_document(self):
        for said, n in (("第 2 张图", 2), ("「费用」下面的图", 2), ("费用那一节的图", 2), ("「费用构成」", 2), ("最后一张图", 3), ("折线图", 3), ("各店销售额下面的柱形图", 1), ("客流部分的图", 3), ("报告里的饼图", 2)):
            self.assertEqual(self.which(made("docx"), said), n, said)
        self.no("Word 里认不出第几页，写图的标题，或者写「第 2 张图」。文件里有 3 张图：第 1 张图在「各店销售额」下面的柱形图「各店销售额」；第 2 张图在「费用」下面的饼图「费用构成」", made("docx"), "改图：第 3 页的图，换成折线图")

    def test_on_sheets(self):
        for said, n in (("表「费用」里的图", 2), ("费用", 2), ("第 3 张图", 3), ("D2 处的饼图", 2), ("表「客流」里 D2 处的图", 3), ("F2 处", 1), ("「销售」表的图", 1), ("一月", 1)):
            self.assertEqual(self.which(made("xlsx"), said), n, said)
        self.no("没有叫「没有」的工作表。文件里有：销售、费用、客流", made("xlsx"), "改图：表「没有」里的图，换成条形图")

    def test_as_the_program_itself_calls_it(self):
        """What it lists is written back to it."""
        for kind in ("docx", "pptx", "xlsx"):
            said = self.no("不知道改哪一张", made(kind), "改图：标题：甲")
            its = re.findall(r"(第 \d 张图在(.+?))(?:；|。写清楚)", said)
            self.assertEqual(len(its), 3, said)
            for n, (whole, only) in enumerate(its, 1):
                self.assertEqual((self.which(made(kind), whole), self.which(made(kind), only), self.which(made(kind), f"「{only}」")), (n, n, n), whole)

    def test_not_clear_or_not_there(self):
        for kind, said, why in (("pptx", "", "文件里有 3 张图，不知道改哪一张：第 1 张图在第 2 页「各店销售额」的柱形图（画的是 一月、二月、三月）；第 2 张图在"), ("pptx", "第 5 页的图", "第 5 页没有图。文件里有 3 张图"), ("pptx", "第 9 页的图", "没有「第 9 页」：这份 PPT 有 5 页"),
                                ("pptx", "工资", "没有对得上「工资」的图"), ("pptx", "第 3 页的柱形图", "那里没有柱形图"), ("docx", "第 4 张图", "没有第 4 张图"), ("xlsx", "雷达图", "没有雷达图"), ("pptx", "堆积的图", "没有堆积的图")):
            for more in ("换成条形图", "标题：甲", "更新数"):
                self.no(why, made(kind), f"改图：{said}，{more}" if said else f"改图：{more}")
            self.no(why.replace("不知道改", "不知道删"), made(kind), f"删图：{said or '图'}")
        self.assertIn("写清楚是哪一张，例如「删图：第 1 张图」。", self.no("", made("docx"), "删图：图"))
        self.no("这份 PPT 里没有图。要加一张，写「图表：柱形图，标题：…」", documents.made(Path("a.pptx"), "# 甲\n\n## 乙\n\n- 丙\n"), "删图：第 2 页的图")

    def test_a_kind_that_is_what_it_is_now_or_what_it_shall_be(self):
        self.assertEqual(self.one(made("pptx"), "改图：第 2 页的图，折线图", words="ppt/slides/slide2.xml")[0][0], "折线图")
        self.assertEqual(self.one(made("pptx"), "改图：第 2 页，柱形图，换成折线图", words="ppt/slides/slide2.xml")[0][0], "折线图")
        self.no("没有饼图", made("pptx"), "改图：第 2 页，饼图，换成折线图")

    def side_by_side(self) -> bytes:
        """Four charts on one slide, the third and the fourth of a line and of columns."""
        its = parts_of(made("pptx"))
        slide, links = its["ppt/slides/slide2.xml"].decode(), its["ppt/slides/_rels/slide2.xml.rels"].decode()
        frame, link = re.search(r"<p:graphicFrame\b.*?</p:graphicFrame>", slide, re.S)[0], re.search(r'<Relationship\b[^>]*charts/chart1\.xml"[^>]*/>', links)[0]
        rid = re.search(r'r:id="([^"]+)"', frame)[1]
        at = lambda k, x, y: re.sub(r'<a:off x="\d+" y="\d+"/><a:ext cx="\d+" cy="\d+"/>', f'<a:off x="{x}" y="{y}"/><a:ext cx="4000000" cy="2000000"/>', frame.replace(f'r:id="{rid}"', f'r:id="rId7{k}"').replace('<p:cNvPr id="3"', f'<p:cNvPr id="3{k}"'))
        return with_(made("pptx"), {"ppt/slides/slide2.xml": slide.replace(frame, at(1, 500000, 1500000) + at(2, 6500000, 1500100) + at(3, 510000, 4000000) + at(4, 6500000, 4000000)),
                                    "ppt/slides/_rels/slide2.xml.rels": links.replace(link, "".join(link.replace(f'"{rid}"', f'"rId7{k}"').replace("chart1.xml", f"chart{n}.xml") for k, n in ((1, 1), (2, 2), (3, 3), (4, 1)))),
                                    "ppt/slides/slide3.xml": re.sub(r"<p:graphicFrame\b.*?</p:graphicFrame>", "", its["ppt/slides/slide3.xml"].decode(), flags=re.S), "ppt/slides/slide4.xml": re.sub(r"<p:graphicFrame\b.*?</p:graphicFrame>", "", its["ppt/slides/slide4.xml"].decode(), flags=re.S)})

    def test_by_where_it_stands_on_the_slide(self):
        data = self.side_by_side()
        for said, want in (("第 2 页右上角的图", 2), ("第 2 页左下角的图", 3), ("第 2 页左下的折线图", 3), ("第 2 页的饼图", 2), ("第 2 页上的饼图", 2)):
            self.assertEqual(self.which(data, said), want, said)
        self.no("对得上 2 张图，不知道改哪一张", data, "改图：第 2 页左边的图，标题：甲")
        self.no("「第 2 页上的图」对得上 4 张图，不知道删哪一张", data, "删图：第 2 页上的图")
        self.no("的是同一份图，改一张两张都变，没有动", data, "改图：第 2 页左上角的图，标题：甲")


class Kinds(Base):
    ALL = ("柱形图", "堆积柱形图", "条形图", "堆积条形图", "折线图")

    def test_each_kind_in_each_kind_of_file(self):
        """The numbers, the names and the title stay."""
        for kind, words in (("docx", "word/document.xml"), ("pptx", "ppt/slides/slide2.xml"), ("xlsx", "xl/drawings/drawing1.xml")):
            old = shown(charts(made(kind))[0])
            for to in self.ALL[1:]:
                (now, title, numbers), notes = self.one(made(kind), f"改图：第 1 张图，换成{to}", words=words)
                self.assertEqual((now, title, numbers), (to, *old[1:]), (kind, to))
                self.assertEqual(len(notes), 1)
                self.assertRegex(notes[0], f"^改了.*的柱形图.*：换成了{to}。$")
        for kind, words in (("docx", "word/document.xml"), ("pptx", "ppt/slides/slide3.xml"), ("xlsx", "xl/drawings/drawing2.xml")):  # from a pie, and back to one
            data, old = made(kind), shown(charts(made(kind))[1])
            for to in ("条形图", "柱形图", "折线图"):
                self.assertEqual(self.one(data, f"改图：饼图，换成{to}", 2, words)[0], (to, *old[1:]))
            self.assertEqual(shown(charts(change(change(data, "改图：第 2 张图，换成条形图")[0], "改图：第 2 张图，换成饼图")[0])[1]), old)

    def test_the_same_as_if_it_had_been_drawn_so(self):
        """One of ours that nobody has touched is drawn anew, just as a new file would have it."""
        for kind in ("docx", "xlsx"):
            other = documents.made(Path(f"a.{kind}"), f"## 各店\n\n{SALES}\n图表：条形图，标题：各店销售额\n", [])
            mine = change(documents.made(Path(f"a.{kind}"), f"## 各店\n\n{SALES}\n图表：柱形图，标题：各店销售额\n", []), "改图：换成条形图")[0]
            self.assertEqual(parts_of(mine)[part(mine)], parts_of(other)[part(other)])

    def test_one_of_another_program_keeps_its_colours_and_letters(self):
        for kind, sheet in (("docx", "Sheet1"), ("pptx", "Sheet1"), ("xlsx", "销售")):
            data = theirs(kind, graph(bars(two(sheet)) + AXES, "上半年"))
            for to in self.ALL[1:]:
                now, notes = self.one(data, f"改图：第 1 张图，换成{to}")
                self.assertEqual((now[0], now[1], now[2]), (to, "上半年（表）", {k: dict(zip(PLACES, map(str, v))) for k, v in MONTHS.items()}), (kind, to))
                new = change(data, f"改图：第 1 张图，换成{to}")[0]
                xml = parts_of(new)[part(new)].decode()
                for c, s in zip(COLOURS, re.findall(r"<c:ser>.*?</c:ser>", xml, re.S)):
                    self.assertIn(c, s)
                self.assertEqual((xml.count('typeface="楷体"'), xml.count('<c:roundedCorners val="1"/>'), xml.count('<c:legendPos val="b"/>')), (2, 1, 1), to)
                self.assertEqual("<c:overlap val=" in xml, to != "折线图")
                self.assertEqual("a:ln" in re.search(r"<c:ser>.*?</c:ser>", xml, re.S)[0], to == "折线图")  # the colour of a line is that of its pen

    def test_piled_up(self):
        for data, line, want in ((made("pptx"), "改图：第 2 页的图，改成堆积的", "堆积柱形图"), (theirs("xlsx", graph(bars(two("销售"), way="bar") + AXES)), "改图：第 1 张图，堆积", "堆积条形图")):
            self.assertEqual(shown(charts(change(data, line)[0])[0])[0], want)
        self.no("没有堆积的画法", made("pptx"), "改图：第 4 页的图，改成堆积的")

    def test_a_pie_shows_one_series(self):
        for data in (made("docx"), theirs("docx", graph(bars(two()) + AXES))):
            self.no("饼图只能画一组数，这张图有", data, "改图：第 1 张图，换成饼图")
            now = shown(charts(change(data, "改图：第 1 张图，换成饼图，数据：二月")[0])[0])
            self.assertEqual((now[0], now[2]), ("饼图", {"二月": {"一店": "135", "二店": "102", "三店": "88"}}))
        less = ser(0, "盈亏", PLACES, [3, -2, 5])
        self.no("负数", theirs("docx", graph(bars(less) + AXES)), "改图：第 1 张图，换成饼图")

    def test_series_without_numbers_behind_a_pie(self):
        """A pie shows its first series only; another kind would bring the empty ones to light."""
        pie = lambda sers: f'<c:pieChart><c:varyColors val="1"/>{sers}<c:firstSliceAng val="0"/></c:pieChart>'
        data = theirs("pptx", graph(pie(ser(0, "一月", PLACES, [120, 98, 76]) + ser(1, "空", PLACES, ["", "", ""], ("Sheet1!$C$1", "Sheet1!$A$2:$A$4", "Sheet1!$C$2:$C$4")))))
        self.assertEqual(shown(charts(change(data, "改图：第 1 张图，换成柱形图")[0])[0]), ("柱形图", "", {"一月": {"一店": "120", "二店": "98", "三店": "76"}}))

    def test_what_begins_as_ours_do_is_not_ours_for_that(self):
        """LibreOffice writes the same first line: its colours have to stay."""
        for kind in ("docx", "pptx", "xlsx"):
            for n, xml in parts_of(made(kind)).items():
                self.assertTrue("/charts/chart" not in n or office_redraw.Drawn(xml.decode()).ours, n)
        head = parts_of(made("docx"))[part(made("docx"))].decode()
        its = graph(bars(two()) + AXES)
        self.assertEqual(its[:its.index("<c:roundedCorners")], head[:head.index("<c:lang")])
        for lang in ("", '<c:lang val="zh-CN"/>'):
            self.assertFalse(office_redraw.Drawn(its.replace('<c:roundedCorners val="1"/>', lang + '<c:roundedCorners val="0"/>')).ours)

    def test_kinds_that_cannot_become_another(self):
        for plot, why in ((f'<c:radarChart><c:radarStyle val="marker"/><c:varyColors val="0"/>{two()}{IDS}</c:radarChart>{AXES}', "这张是雷达图，换不成别的种类"),
                          (bars(two()) + lines(ser(2, "三月", PLACES, [1, 2, 3], ("Sheet1!$D$1", "Sheet1!$A$2:$A$4", "Sheet1!$D$2:$D$4"))) + AXES, "这张是柱形图＋折线图，换不成别的种类：两种图合在一起，换成一种就分不清了")):
            data = theirs("docx", graph(plot, "原来的"))
            self.assertIn("照它的数另画一张「图表：…」，再把它删掉，写「删图：…」", self.no(why, data, "改图：第 1 张图，换成条形图"))
            self.assertEqual(self.one(data, "改图：第 1 张图，标题：甲")[0][1], "甲")  # but it can have another title, and go
            self.assertEqual(len(charts(change(data, "删图：第 1 张图")[0])), 2)

    def test_nothing_to_change(self):
        for kind, line, why in (("pptx", "改图：第 2 页的图，换成柱形图", "本来就是柱形图，没有要改的"), ("docx", "改图：第 1 张图，标题：各店销售额", "标题本来就是「各店销售额」"), ("pptx", "改图：第 2 页的图，标题：无", "本来就没有标题"),
                                ("docx", "改图：第 1 张图，更新数，表：第 1 张", "数是一样的，没有要改的"), ("xlsx", "改图：第 1 张图，更新数", "画的就是表「销售」的 A1:D4，数和格子里的一样，没有要更新的")):
            self.no(why, made(kind), line)


class Titles(Base):
    def test_in_each_kind_of_file(self):
        for kind, words in (("docx", "word/document.xml"), ("pptx", "ppt/slides/slide3.xml"), ("xlsx", "xl/drawings/drawing2.xml")):
            old = shown(charts(made(kind))[1])
            now, notes = self.one(made(kind), "改图：费用构成，标题改成「钱花在哪 <上半年> & 其他」", 2, words)
            self.assertEqual(now, (old[0], "钱花在哪 <上半年> & 其他", old[2]))
            self.assertIn("标题改成「钱花在哪 <上半年> & 其他」", notes[0])
            now, notes = self.one(made(kind), "改图：费用构成，标题：无", 2, words)
            self.assertEqual((now[1], "去掉了标题" in notes[0]), ("", True))
            again = change(change(made(kind), "改图：第 2 张图，标题：无")[0], "改图：第 2 张图，标题：费用构成")[0]
            self.assertEqual(shown(charts(again)[1]), old)

    def test_the_letters_of_the_old_one(self):
        """The first words of it are changed, those that stood beside them go."""
        data = theirs("docx", graph(bars(two()) + AXES, "上半年"))
        new, _ = change(data, "改图：第 1 张图，标题：下半年")
        title = re.search(r"<c:title>.*?</c:title>", parts_of(new)[part(new)].decode(), re.S)[0]
        self.assertEqual((re.findall(r"<a:t>(.*?)</a:t>", title), title.count('sz="2000"')), (["下半年"], 2))

    def test_a_title_that_was_a_cell(self):
        said = '<c:title><c:tx><c:strRef><c:f>Sheet1!$B$1</c:f><c:strCache><c:ptCount val="1"/><c:pt idx="0"><c:v>一月</c:v></c:pt></c:strCache></c:strRef></c:tx><c:overlay val="0"/></c:title><c:autoTitleDeleted val="0"/>'
        data = theirs("docx", graph(bars(two()) + AXES).replace('<c:autoTitleDeleted val="1"/>', said))
        now, notes = self.one(data, "改图：第 1 张图，标题：上半年")
        self.assertEqual((now[1], "标题原来跟着一个格子变，现在写死了" in notes[0]), ("上半年", True))

    def test_the_title_of_the_slide_is_another(self):
        now, notes = self.one(made("pptx"), "改图：第 2 页的图，标题：上半年", words="ppt/slides/slide2.xml")
        self.assertEqual(now[1], "上半年")
        self.assertIn("这一页自己的标题「各店销售额」没有动：要改那一个，用 old_text 和 new_text", notes[0])

    def test_what_is_told_to_those_who_cannot_see_it(self):
        """Ours says the numbers: it is written anew. What a person wrote there stays."""
        new = change(made("docx"), "改图：第 2 张图，换成条形图，标题：甲")[0]
        self.assertIn('descr="条形图：甲。房租 45%，人工 35%，水电 20%"', parts_of(new)["word/document.xml"].decode())
        own = with_(made("docx"), {"word/document.xml": re.sub(r'descr="饼图[^"]*"', 'descr="我写的说明"', parts_of(made("docx"))["word/document.xml"].decode())})
        self.one(own, "改图：第 2 张图，换成条形图，标题：甲", 2)


ROWS = [["门店", "二月", "一月"], ["三店", "88", "77"], ["一店", "135", "121"], ["四店", "60", "50"]]


class Numbers(Base):
    def book(self, data: bytes, n: int = 1) -> list[list[str]]:
        """What the chart's own workbook holds."""
        links = parts_of(data)[re.sub(r"charts/(chart\d+\.xml)$", r"charts/_rels/\1.rels", part(data, n))].decode()
        return [[c.text for c in r.cells] if hasattr(r, "cells") else [str(x) for x in r] for r in office.xlsx_rows(parts_of(data)[re.sub("/.*", "", part(data, n)) + "/" + re.search(r'Target="(?:\.\./|/\w+/)?(embeddings/[^"]+)"', links)[1]])]

    def test_from_a_table_of_the_file(self):
        for kind, line, why, words in (("docx", "改图：第 1 张图，更新数，表：第 4 张", "数取自第 4 张表格", "word/document.xml"), ("docx", "改图：第 1 张图，更新数，表：明细", "数取自第 4 张表格", "word/document.xml"),
                                       ("pptx", "改图：第 1 张图，更新数", "数取自第 5 页的表格", "ppt/slides/slide2.xml"), ("pptx", "改图：第 1 张图，更新数，表：第 1 张", "数取自第 5 页的表格", "ppt/slides/slide2.xml")):
            now, notes = self.one(made(kind), line, words=words)
            self.assertEqual((now[0], now[2]["一月"], now[2]["三月"]), ("柱形图", {"一店": "220", "二店": "98", "三店": "76"}, {"一店": "150", "二店": "97", "三店": "91"}), line)
            self.assertIn(f"更新了数（{why}）", notes[0])
            self.assertIn("以后改了表格，图不会跟着变", notes[-1])

    def test_from_the_table_that_comes_along(self):
        """In its order, with the places that are new; what it does not hold is gone, and that is told."""
        for kind, words in (("docx", "word/document.xml"), ("pptx", "ppt/slides/slide2.xml")):
            now, notes = self.one(made(kind), ("改图：第 1 张图，更新数", ROWS), words=words)
            self.assertEqual(list(now[2].items()), [("二月", {"三店": "88", "一店": "135", "四店": "60"}), ("一月", {"三店": "77", "一店": "121", "四店": "50"})])
            self.assertIn("更新了数（数取自这次给的表格）。新的数里没有「三月」，图里去掉了", notes[0])

    def test_from_a_file(self):
        """What is told says which file, which sheet, which cells."""
        with tempfile.TemporaryDirectory() as folder:
            its = "## 五月\n\n| 项目 | 占比 |\n|---|---|\n| 房租 | 50% |\n| 人工 | 50% |\n\n## 六月\n\n| 项目 | 占比 |\n|---|---|\n| 房租 | 40% |\n| 人工 | 60% |\n"
            (Path(folder) / "费用.xlsx").write_bytes(documents.made(Path("费用.xlsx"), its))
            for kind in ("docx", "pptx"):
                new, notes = documents.with_charts(Path(folder) / f"a.{kind}", made(kind), {"charts": "改图：费用构成，更新数，文件：费用.xlsx，表：六月"})
                self.whole(new)
                self.assertEqual(shown(charts(new)[1])[2], {"占比": {"房租": "40%", "人工": "60%"}})
                self.assertRegex(notes[0], "更新了数（数取自「?费用.xlsx」?.*六月.*A1:B3")
                self.assertIn("那份 Excel 以后改了，图不会跟着变", notes[-1])
                with self.assertRaisesRegex(ValueError, "没有.*七月"):
                    documents.with_charts(Path(folder) / f"a.{kind}", made(kind), {"charts": "改图：费用构成，更新数，文件：费用.xlsx，表：七月"})

    def test_one_of_another_program_is_changed_in_its_place(self):
        """Its colours and letters stay, a new series has one that no other has; the workbook that belongs to it is made anew."""
        for kind in ("docx", "pptx"):
            data = theirs(kind, graph(bars(two()) + AXES, "上半年"))
            new, notes = change(data, ("改图：第 1 张图，更新数，数据：一月、二月、三月", [["门店", "一月", "二月", "三月"], ["一店", "1", "2", "3"], ["五店", "4", "5", "6"]]))
            self.whole(new)
            self.assertEqual(shown(charts(new)[0]), ("柱形图", "上半年（表）", {"一月": {"一店": "1", "五店": "4"}, "二月": {"一店": "2", "五店": "5"}, "三月": {"一店": "3", "五店": "6"}}))
            xml = parts_of(new)[part(new)].decode()
            paints = [re.search(r"<c:spPr>.*?</c:spPr>", s, re.S)[0] for s in re.findall(r"<c:ser>.*?</c:ser>", xml, re.S)]
            self.assertEqual(([c in x for c, x in zip(COLOURS, paints)], len({*paints}), xml.count('typeface="楷体"')), ([True, True], 3, 2))
            self.assertIn("多画了「三月」", notes[0])

    def test_columns_that_the_chart_did_not_have_are_told_only(self):
        data = theirs("docx", graph(bars(two()) + AXES))
        now, notes = self.one(data, "改图：第 1 张图，更新数，表：第 4 张")
        self.assertEqual({k: v["一店"] for k, v in now[2].items()}, {"一月": "220", "二月": "135"})
        self.assertIn("新的表里还有「三月」，图里原来没有，没有画", notes[0])

    def test_without_a_place_to_take_them_from(self):
        self.no("文件里没有哪张表格对得上它画的占比。写清楚从哪里取：「表：第 1 张」，或者「文件：费用.xlsx，表：六月」", made("pptx"), "改图：第 2 张图，更新数")
        self.no("没有叫「第 9 张」的表格。这份 Word 里有：第 1 张「各店销售额」（门店、一月、二月、三月）", made("docx"), "改图：第 1 张图，更新数，表：第 9 张")
        two_of_them = with_(made("pptx"), {"ppt/slides/slide1.xml": parts_of(made("pptx"))["ppt/slides/slide1.xml"].decode().replace("</p:spTree>", re.search(r"<p:graphicFrame\b.*?</p:graphicFrame>", parts_of(made("pptx"))["ppt/slides/slide5.xml"].decode(), re.S)[0].replace("220", "330") + "</p:spTree>")})
        self.assertIn("第 1 张在第 1 页", self.no("有好几张表格都像是它的。写清楚从哪里取", two_of_them, "改图：第 1 张图，更新数"))

    def test_the_numbers_of_a_file_outside(self):
        links = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"><Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/oleObject" Target="file:///D:\\报表\\费用.xlsx" TargetMode="External"/></Relationships>'
        data = with_(theirs("docx", graph(bars(two()) + AXES, "连")), {"word/charts/_rels/chart1.xml.rels": links, "word/embeddings/Microsoft_Excel_Worksheet1.xlsx": None})
        self.no("这张图的数连着外面的 Excel 文件「费用.xlsx」，不在这份 Word 里", data, "改图：第 1 张图，更新数，表：第 1 张")
        self.assertEqual(shown(charts(change(data, "改图：第 1 张图，换成折线图")[0])[0])[0], "折线图")

    def test_a_chart_without_a_workbook_or_with_an_old_one_gets_its_own(self):
        rel = "word/charts/_rels/chart1.xml.rels"
        bare = with_(theirs("docx", graph(bars(two()) + AXES, "无", book="")), {rel: None, "word/embeddings/Microsoft_Excel_Worksheet1.xlsx": None})
        old = with_(theirs("docx", graph(bars(two()) + AXES, "旧")), {rel: parts_of(made("docx"))[rel].decode().replace("Worksheet1.xlsx", "Worksheet1.xls"), "word/embeddings/Microsoft_Excel_Worksheet1.xlsx": None, "word/embeddings/Microsoft_Excel_Worksheet1.xls": b"\xd0\xcf\x11\xe0",
                                                                         "[Content_Types].xml": parts_of(made("docx"))["[Content_Types].xml"].decode().replace("<Default ", '<Default Extension="xls" ContentType="application/vnd.ms-excel"/><Default ', 1)})
        for data in (bare, old):
            new = change(data, "改图：第 1 张图，更新数，表：第 1 张")[0]
            self.whole(new)
            links = parts_of(new)[rel].decode()
            self.assertEqual(len(re.findall(r'Target="[^"]*embeddings/[^"]+\.xlsx"', links)), 1)
            self.assertIn(re.search(r'Id="([^"]+)"[^>]*embeddings/[^"]+\.xlsx|embeddings/[^"]+\.xlsx"[^>]*Id="([^"]+)"', links)[1], parts_of(new)[part(new)].decode()[-300:])


class InExcel(Base):
    """There the chart draws cells."""
    def filled(self, cells: dict, *lines, data: bytes | None = None) -> tuple[bytes, list[str]]:
        before = made("xlsx") if data is None else data
        return office_change.changed(office_edit.edit_cells(before, cells)[0], [(x, None) for x in lines], None, False, before, "a.xlsx", True)

    def test_other_cells(self):
        for line, at, notes in (("区域：A1:C4", ("'销售'!$B$1", "'销售'!$A$2:$A$4", "'销售'!$B$2:$B$4"), "改画表「销售」的 A1:C4。新的数里没有「三月」，图里去掉了"), ("区域：客流!A1:B4", ("'客流'!$B$1", "'客流'!$A$2:$A$4", "'客流'!$B$2:$B$4"), "改画表「客流」的 A1:B4"),
                                ("表：客流", ("'客流'!$B$1", "'客流'!$A$2:$A$4", "'客流'!$B$2:$B$4"), "改画表「客流」的 A1:B4"), ("数据：三月", ("'销售'!$D$1", "'销售'!$A$2:$A$4", "'销售'!$D$2:$D$4"), "只画三月")):
            new, said = change(made("xlsx"), f"改图：第 1 张图，{line}")
            self.whole(new)
            self.assertEqual(tuple(refs(charts(new)[0])[:3]), at, line)
            self.assertIn(notes, said[0])
            self.assertEqual(differing(made("xlsx"), new), ({"xl/charts/chart1.xml", "xl/drawings/drawing1.xml"}, set(), set()))
        self.no("里没有内容。有数的有：表「销售」A1:D4", made("xlsx"), "改图：第 1 张图，区域：Z1:AA9")
        self.no("不能从「费用.xlsx」取数。先用 cells 把数写到这份文件里", made("xlsx"), "改图：第 1 张图，更新数，文件：费用.xlsx")
        self.no("先用 cells", made("xlsx"), ("改图：第 1 张图", ROWS))

    def test_rows_filled_in_with_the_same_call_are_taken_in(self):
        new, notes = self.filled({"A5": "四店", "B5": "50", "C5": "51", "D5": "52"}, "改图：第 1 张图，更新数")
        self.assertEqual({k: v["四店"] for k, v in shown(charts(new)[0])[2].items()}, {"一月": "50", "二月": "51", "三月": "52"})
        self.assertIn("更新了数（表「销售」的 A1:D5）。把新加的第 5 行也画进来了", notes[0])
        new, notes = self.filled({"费用!A5": "税", "费用!B5": "10%"}, "改图：费用构成，更新数，换成条形图，标题：四样")
        self.assertEqual(shown(charts(new)[1]), ("条形图", "四样", {"占比": {"房租": "45%", "人工": "35%", "水电": "20%", "税": "10%"}}))
        new, notes = self.filled({"A5": "四店", "B5": "50", "C5": "51", "D5": "52"}, "改图：第 1 张图，换成折线图")  # nobody asked for the numbers
        self.assertEqual({len(v) for v in shown(charts(new)[0])[2].values()}, {3})

    def test_a_new_column_is_named_not_taken(self):
        cells = {"E1": "四月", "E2": "1", "E3": "2", "E4": "3"}
        new, notes = self.filled(cells, "改图：第 1 张图，更新数")
        self.assertEqual((list(shown(charts(new)[0])[2]), "新加的 E 列没有画：要画进来，写「区域：A1:E4」" in notes[0]), (["一月", "二月", "三月"], True))
        for line in ("区域：A1:E4", "全画"):
            new, notes = self.filled(cells, f"改图：第 1 张图，{line}")
            self.assertEqual((list(shown(charts(new)[0])[2]), "多画了「四月」" in notes[0]), (["一月", "二月", "三月", "四月"], True))

    def test_a_chart_whose_series_are_rows_takes_in_columns(self):
        data = documents.made(Path("b.xlsx"), f"## 销售\n\n{SALES}\n图表：折线图，标题：走势\n")
        self.assertEqual(list(shown(charts(data)[0])[2]), ["一店", "二店", "三店"])
        new, notes = self.filled({"E1": "四月", "E2": "1", "E3": "2", "E4": "3"}, "改图：第 1 张图，更新数", data=data)
        self.assertEqual(shown(charts(new)[0])[2]["三店"], {"一月": "76", "二月": "88", "三月": "91", "四月": "3"})
        new, notes = self.filled({"A5": "四店", "B5": "50", "C5": "51", "D5": "52"}, "改图：第 1 张图，更新数", data=data)
        self.assertEqual((len(shown(charts(new)[0])[2]), "写「区域：A1:D5」" in notes[0]), (3, True))

    def test_the_numbers_it_keeps_are_those_of_the_cells(self):
        """Changed with the same call: other programs than Excel show what the chart has kept."""
        for line in ("改图：第 1 张图，更新数", "改图：第 1 张图，换成条形图", "改图：第 1 张图，标题：甲"):
            new, _ = self.filled({"B2": "999"}, line)
            self.assertEqual(shown(charts(new)[0])[2]["一月"]["一店"], "999", line)
        new, notes = self.filled({"B2": "=1+1"}, "改图：第 1 张图，更新数")
        self.assertIn("公式", notes[0])

    def test_a_sheet_that_is_protected(self):
        sheet = "xl/worksheets/sheet1.xml"
        data = with_(made("xlsx"), {sheet: parts_of(made("xlsx"))[sheet].decode().replace("</sheetData>", '</sheetData><sheetProtection sheet="1" objects="1"/>')})
        for line in ("改图：第 1 张图，换成条形图", "改图：第 1 张图，标题：甲", "删图：第 1 张图"):
            self.no("「销售」这张表设了保护，图改不了", data, line)
        self.one(data, "改图：第 2 张图，换成条形图", 2, "xl/drawings/drawing2.xml")

    def test_a_pivot_chart(self):
        data = theirs("xlsx", graph(bars(two("销售")) + AXES, before='<c:pivotSource><c:name>[a.xlsx]销售!数据透视表1</c:name><c:fmtId val="0"/></c:pivotSource>'))
        self.no("透视", data, "改图：第 1 张图，区域：A1:C4")


class Gone(Base):
    def test_nothing_of_it_is_left(self):
        """The chart, its workbook and what points to them; the rest stays byte for byte, but where it stood."""
        for kind, n, where, away in (("docx", 2, "word/document.xml", {"word/charts/chart2.xml", "word/charts/_rels/chart2.xml.rels", "word/embeddings/Microsoft_Excel_Worksheet2.xlsx"}),
                                     ("pptx", 2, "ppt/slides/slide3.xml", {"ppt/charts/chart2.xml", "ppt/charts/_rels/chart2.xml.rels", "ppt/embeddings/Microsoft_Excel_Worksheet2.xlsx"})):
            data = made(kind)
            new, notes = change(data, f"删图：第 {n} 张图")
            self.whole(new)
            links = re.sub(r"([^/]+)$", r"_rels/\1.rels", where)
            self.assertEqual(differing(data, new), ({where, links, "[Content_Types].xml"}, away, set()))
            self.assertEqual([shown(x) for x in charts(new)], [shown(x) for i, x in enumerate(charts(data), 1) if i != n])
            self.assertRegex(notes[0], "^删掉了.*饼图「费用构成」")
            before, after = (parts_of(x)[where].decode() for x in (data, new))
            k = next(i for i, (a, b) in enumerate(zip(before, after)) if a != b)
            m = len(before) - len(after)
            self.assertEqual((before[:k] + before[k + m:], "<c:chart" in before[k:k + m], before[k:k + m].count("<c:chart")), (after, True, 1))
        data = made("xlsx")
        new = change(data, "删图：第 2 张图")[0]
        self.whole(new)
        self.assertEqual(differing(data, new), ({"xl/drawings/drawing2.xml", "xl/drawings/_rels/drawing2.xml.rels", "[Content_Types].xml"}, {"xl/charts/chart2.xml"}, set()))
        self.assertNotIn("Anchor", parts_of(new)["xl/drawings/drawing2.xml"].decode())

    def test_all_of_them(self):
        for kind in ("docx", "pptx", "xlsx"):
            new, notes = change(made(kind), "删图：第 3 张图", "删图：第 1 张图", "删图：第 2 张图")
            self.whole(new)
            self.assertEqual((charts(new), [n for n in parts_of(new) if "embeddings" in n or "/charts/" in n], len(notes)), ([], [], 3))
            self.assertNotIn("drawingml.chart+xml", parts_of(new)["[Content_Types].xml"].decode())

    def test_a_change_and_a_deletion_count_on_the_file_as_it_came(self):
        new, notes = change(made("docx"), "删图：第 1 张图", "改图：第 2 张图，换成条形图", "改图：第 3 张图，标题：甲")
        self.assertEqual([shown(x)[:2] for x in charts(new)], [("条形图", "费用构成"), ("折线图", "甲")])
        for some in (("改图：第 1 张图，换成条形图", "删图：第 1 张图"), ("删图：第 1 张图", "改图：第 1 张图，换成条形图")):
            self.no("又删又改" if some[0][0] == "删" else "又", made("docx"), *some)

    def test_all_of_it_or_nothing(self):
        self.no("没有第 9 张图", made("docx"), "删图：第 1 张图", "删图：第 9 张图")

    def test_a_chart_shown_twice(self):
        its = parts_of(made("pptx"))["ppt/slides/slide2.xml"].decode()
        frame = re.search(r"<p:graphicFrame\b.*?</p:graphicFrame>", its, re.S)[0]
        data = with_(made("pptx"), {"ppt/slides/slide2.xml": its.replace(frame, frame + frame.replace('<p:cNvPr id="3"', '<p:cNvPr id="91"'))})
        self.no("是同一份图，改一张两张都变，没有动", data, "改图：第 1 张图，换成折线图")
        self.assertEqual(differing(data, change(data, "删图：第 1 张图")[0]), ({"ppt/slides/slide2.xml"}, set(), set()))  # the other one still shows it
        self.assertIn("ppt/charts/chart1.xml", differing(data, change(data, "删图：第 1 张图", "删图：第 2 张图")[0])[1])


class InWord(Base):
    WORD = "word/document.xml"

    def setUp(self):
        self.xml = parts_of(made("docx"))[self.WORD].decode()
        self.para = re.search(r"<w:p\b(?:(?!<w:p\b).)*?<c:chart\b.*?</w:p>", self.xml, re.S)[0]
        self.run = re.search(r"<w:r\b(?:(?!<w:r\b).)*?<c:chart\b.*?</w:r>", self.para, re.S)[0]

    def file(self, x: str) -> bytes:
        return with_(made("docx"), {self.WORD: self.xml.replace(self.para, x)})

    def after(self, x: str, *lines, **more) -> tuple[str, list[str]]:
        """What stands there afterwards, a chart as ▇."""
        new, notes = change(self.file(x), *lines, **more)
        self.whole(new)
        before, after = self.xml.split(self.para)
        its = parts_of(new)[self.WORD].decode()
        self.assertTrue(its.startswith(before) and its.endswith(after))
        return re.sub(r"<w:drawing>.*?</w:drawing>", "▇", its[len(before):len(its) - len(after)], flags=re.S), notes

    def test_its_paragraph_goes_with_it(self):
        self.assertEqual(self.after(self.para, "删图：第 1 张图")[0], "")

    def test_words_beside_it_stay(self):
        words = "<w:r><w:t>见图：</w:t></w:r>"
        self.assertEqual(self.after(self.para.replace(self.run, words + self.run), "删图：第 1 张图")[0], self.para.replace(self.run, words))
        inside = self.run.replace("<w:drawing>", "<w:t>见图：</w:t><w:drawing>", 1)
        its, _ = self.after(self.para.replace(self.run, inside), "删图：第 1 张图")
        self.assertEqual((its.count("见图："), "▇" in its), (1, False))
        self.no("这张图和字在同一段里连着，删它留不下修订痕迹", self.file(self.para.replace(self.run, inside)), "删图：第 1 张图", track=True)

    def test_a_cell_keeps_a_paragraph(self):
        cell = f'<w:tbl><w:tblPr/><w:tr><w:tc><w:tcPr/>{self.para}</w:tc><w:tc><w:tcPr/><w:p><w:r><w:t>说明</w:t></w:r></w:p></w:tc></w:tr></w:tbl>'
        its, _ = self.after(cell, "删图：第 1 张图")
        self.assertRegex(its, r"<w:tc><w:tcPr/><w:p\b[^▇]*(?:/>|</w:p>)</w:tc><w:tc>")

    def test_the_caption_stays_and_is_told(self):
        caption = p("图 2-1 各店上半年销售额")
        for x in (self.para + caption, caption + self.para):
            its, notes = self.after(x, "删图：图 2-1")
            self.assertEqual(its, caption)
            self.assertIn("那一行「图 2-1 各店上半年销售额」还在：要一起删，用 old_text 写它，new_text 留空", notes[0])
        self.no("没有「图 3」", self.file(self.para + caption), "删图：图 3")

    def test_with_tracked_changes(self):
        its, notes = self.after(self.para, "删图：第 1 张图", track=True)
        self.assertRegex(its, r'<w:del w:id="\d+" w:author="[^"]+" w:date="[^"]+"><w:r\b[^▇]*▇</w:r></w:del>')
        self.assertEqual((its.count("▇"), "记成了修订，接受以后才真的没有" in notes[0]), (1, True))
        new = change(made("docx"), "删图：第 1 张图", track=True)[0]
        self.assertEqual(differing(made("docx"), new), ({self.WORD}, set(), set()))
        self.assertIn("Word 不给图里的改动留修订痕迹", change(made("docx"), "改图：第 1 张图，换成折线图", track=True)[1][0])
        inserted = self.para.replace(self.run, f'<w:ins w:id="9" w:author="甲" w:date="2026-01-01T00:00:00Z">{self.run}</w:ins>')
        self.assertIn('<w:ins w:id="9" w:author="甲" w:date="2026-01-01T00:00:00Z"><w:del ', self.after(inserted, "删图：第 1 张图", track=True)[0])

    def test_in_a_text_box(self):
        """There it stands twice, for new and for old programs."""
        box = (f'<w:p><w:r><mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice Requires="wps"><wps:txbx xmlns:wps="http://schemas.microsoft.com/office/word/2010/wordprocessingShape"><w:txbxContent>{self.para}<w:p/></w:txbxContent></wps:txbx></mc:Choice>'
               f'<mc:Fallback><w:pict><w:txbxContent>{self.para}<w:p/></w:txbxContent></w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>')
        its, _ = self.after(box, "删图：第 1 张图")
        self.assertEqual((its.count("▇"), its.count("<w:p/>")), (0, 2))
        self.assertEqual(shown(charts(change(self.file(box), "改图：第 1 张图，换成折线图")[0])[0])[0], "折线图")

    def test_two_in_one_paragraph(self):
        rid = lambda x: re.search(r'<c:chart\b[^>]*?r:id="([^"]*)"', x)[1]
        other = self.run.replace(f'r:id="{rid(self.run)}"', f'r:id="{rid(self.xml.split(self.para)[1])}"')
        both = self.para.replace(self.run, self.run + other)
        self.assertEqual(self.after(both, "删图：第 2 张图")[0].count("▇"), 1)
        self.assertEqual(self.after(both, "删图：第 1 张图", "删图：第 2 张图")[0].count("▇"), 0)


class OnSlides(Base):
    AT, LINKS = "ppt/slides/slide2.xml", "ppt/slides/_rels/slide2.xml.rels"

    def setUp(self):
        its = parts_of(made("pptx"))
        self.xml, self.links = its[self.AT].decode(), its[self.LINKS].decode()
        self.frame = re.search(r"<p:graphicFrame\b.*?</p:graphicFrame>", self.xml, re.S)[0]
        self.id = re.search(r'<p:cNvPr id="(\d+)"', self.frame)[1]

    def file(self, x: str, more: str = "", links: str = "") -> bytes:
        return with_(made("pptx"), {self.AT: self.xml.replace(self.frame, x).replace("</p:cSld>", "</p:cSld>" + more), self.LINKS: links or self.links})

    def after(self, data: bytes, *lines) -> str:
        new = change(data, *lines)[0]
        self.whole(new)
        return parts_of(new)[self.AT].decode()

    group = staticmethod(lambda inner: f'<p:grpSp><p:nvGrpSpPr><p:cNvPr id="90" name="组合"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>{inner}</p:grpSp>')
    SHAPE = '<p:sp><p:nvSpPr><p:cNvPr id="92" name="字"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr/></p:sp>'

    def test_in_a_group(self):
        """A group without anything in it is none."""
        self.assertEqual(self.after(self.file(self.group(self.frame)), "删图：第 1 张图"), self.xml.replace(self.frame, ""))
        self.assertEqual(self.after(self.file(self.group(self.frame + self.SHAPE)), "删图：第 1 张图"), self.xml.replace(self.frame, self.group(self.SHAPE)))
        link = re.search(r'<Relationship\b[^>]*charts/chart1\.xml"[^>]*/>', self.links)[0]
        rid = re.search(r'r:id="([^"]+)"', self.frame)[1]
        both = self.file(self.group(self.frame + self.frame.replace(f'id="{self.id}"', 'id="91"', 1).replace(f'r:id="{rid}"', 'r:id="rId77"')), links=self.links.replace("</Relationships>", link.replace(f'"{rid}"', '"rId77"').replace("chart1.xml", "chart2.xml") + "</Relationships>"))
        self.assertEqual(self.after(both, "删图：第 1 张图", "删图：第 2 张图"), self.xml.replace(self.frame, ""))

    @staticmethod
    def moving(*ids: str) -> str:
        return ('<p:timing><p:tnLst><p:par><p:cTn id="1"><p:childTnLst>' + "".join(f'<p:set><p:cBhvr><p:cTn id="{9 + i}"/><p:tgtEl><p:spTgt spid="{x}"/></p:tgtEl></p:cBhvr></p:set>' for i, x in enumerate(ids))
                + f'</p:childTnLst></p:cTn></p:par></p:tnLst><p:bldLst><p:bldGraphic spid="{ids[0]}" grpId="0"><p:bldAsOne/></p:bldGraphic></p:bldLst></p:timing>')

    def test_what_moves(self):
        """A step of a presentation that points to something that is not there any more: PowerPoint calls the file damaged."""
        self.assertNotIn("<p:timing", self.after(self.file(self.frame, self.moving(self.id)), "删图：第 1 张图"))
        self.assertIn(self.moving("2"), self.after(self.file(self.frame, self.moving("2")), "删图：第 1 张图"))
        both = self.file(self.frame, self.moving(self.id, "2"))
        self.no("带动画，和这一页别的动画连在一起，删了会乱", both, "删图：第 1 张图")
        self.assertIn(self.moving(self.id, "2"), self.after(both, "改图：第 1 张图，换成折线图"))

    def test_the_new_kinds_can_only_go(self):
        """瀑布图 and the like are written in another language, with a picture for older programs."""
        frame = self.frame.replace("http://schemas.openxmlformats.org/drawingml/2006/chart", "http://schemas.microsoft.com/office/drawing/2014/chartex")
        ex = ('<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice xmlns:cx1="http://schemas.microsoft.com/office/drawing/2015/9/8/chartex" Requires="cx1">' + frame
              + '</mc:Choice><mc:Fallback><p:pic><p:nvPicPr><p:cNvPr id="93" name="图"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill/><p:spPr/></p:pic></mc:Fallback></mc:AlternateContent>')
        its = parts_of(made("pptx"))
        data = with_(self.file(ex, links=re.sub(r'<Relationship\b[^>]*charts/chart1\.xml"[^>]*/>', lambda m: re.sub(r'Type="[^"]*"', 'Type="http://schemas.microsoft.com/office/2014/relationships/chartEx"', m[0]).replace("chart1.xml", "chartEx1.xml"), self.links)), {
            "ppt/charts/chart1.xml": None, "ppt/charts/_rels/chart1.xml.rels": None, "ppt/embeddings/Microsoft_Excel_Worksheet1.xlsx": None,
            "[Content_Types].xml": its["[Content_Types].xml"].decode().replace("/ppt/charts/chart1.xml", "/ppt/charts/chartEx1.xml").replace('chartEx1.xml" ContentType="application/vnd.openxmlformats-officedocument.drawingml.chart+xml"', 'chartEx1.xml" ContentType="application/vnd.ms-office.chartex+xml"'),
            "ppt/charts/chartEx1.xml": '<cx:chartSpace xmlns:cx="http://schemas.microsoft.com/office/drawing/2014/chartex"><cx:chart><cx:plotArea><cx:plotAreaRegion><cx:series layoutId="waterfall"/></cx:plotAreaRegion></cx:plotArea></cx:chart></cx:chartSpace>'})
        for line in ("换成柱形图", "标题：甲", "更新数"):
            self.no("瀑布图是 Office 2016 以后的新种类", data, f"改图：第 2 页的图，{line}")
        new = change(data, "删图：第 2 页的瀑布图")[0]
        self.assertEqual((parts_of(new)[self.AT].decode(), differing(data, new)[1]), (self.xml.replace(self.frame, ""), {"ppt/charts/chartEx1.xml"}))


class Told(Base):
    """改了哪几处, and the question before."""
    def said(self, kind: str, *some) -> tuple[str, str]:
        data = made(kind)
        new = change(data, *some)[0]
        what = changed.told(f"a.{kind}", data, new)
        return changed.brief(changed.to_be(what)), changed.text(what)

    def test_the_question(self):
        for kind, some, ask in (("docx", ["改图：第 1 张图，换成折线图"], "柱形图「各店销售额」换成折线图"), ("xlsx", ["改图：第 1 张图，换成折线图"], "柱形图「各店销售额」换成折线图"), ("pptx", ["改图：第 1 张图，换成折线图"], "第 2 页的柱形图换成折线图"),
                                ("docx", ["改图：第 2 张图，标题：钱花在哪"], "饼图「费用构成」的标题改成「钱花在哪」"), ("docx", ["改图：第 2 张图，标题：无"], "去掉饼图「费用构成」的标题"), ("xlsx", ["改图：第 1 张图，换成条形图，标题：甲"], "柱形图「各店销售额」换成条形图「甲」"),
                                ("pptx", ["改图：第 1 张图，换成条形图，标题：甲"], "第 2 页的柱形图换成条形图，标题：甲"), ("docx", ["删图：第 3 张图"], "删掉折线图「每月客流」"), ("pptx", ["删图：第 3 张图"], "删掉第 4 页的折线图「每月客流」"),
                                ("docx", ["改图：第 1 张图，数据：一月"], "改柱形图「各店销售额」里的数"), ("xlsx", ["改图：第 1 张图，数据：一月"], "改柱形图「各店销售额」画的格子"),
                                ("docx", ["改图：第 1 张图，换成折线图", "删图：第 3 张图"], "柱形图「各店销售额」换成折线图；删掉折线图「每月客流」")):
            self.assertEqual(self.said(kind, *some)[0], ask)

    def test_the_list(self):
        for kind, some, want in (("docx", ["改图：第 1 张图，换成折线图，标题：走势"], "改了 1 个图表：\n- 图表：柱形图「各店销售额」 → 折线图「走势」"), ("xlsx", ["删图：第 3 张图"], "少了 1 个图表：\n- 图表：删掉了折线图「每月客流」"),
                                 ("pptx", ["删图：第 2 张图"], "少了 1 个图表：\n- 第 3 页：删掉了饼图「费用构成」"), ("docx", ["删图：第 1 张图", "改图：第 2 张图，标题：甲"], "改了 1 个图表，少了 1 个图表：\n- 图表：饼图「费用构成」 → 饼图「甲」\n- 图表：删掉了柱形图「各店销售额」")):
            self.assertEqual(self.said(kind, *some)[1], want)

    def test_a_tracked_deletion_is_one(self):
        new = change(made("docx"), "删图：第 1 张图", track=True)[0]
        self.assertIn("删掉了柱形图「各店销售额」", changed.text(changed.told("a.docx", made("docx"), new)))


class AlongWithOthers(Base):
    """One call that changes words or cells, changes charts and puts new ones in."""
    def test_words_charts_and_new_ones(self):
        new, notes = documents.with_charts(Path("a.docx"), made("docx"), {"charts": "改图：第 1 张图，换成条形图\n图表：饼图，标题：一月各店，表：第 1 张，数据：一月\n删图：第 3 张图"})
        self.whole(new)
        self.assertEqual({shown(x)[:2] for x in charts(new)}, {("条形图", "各店销售额"), ("饼图", "费用构成"), ("饼图", "一月各店")})

    def test_a_table_changed_with_the_same_call_gives_the_new_numbers(self):
        """The words first, then the charts: in Word a chart holds a copy."""
        args = {"old_text": "| 一店 | 120 | 135 | 150 |", "new_text": "| 一店 | 121 | 135 | 150 |"}
        new, notes = documents.with_charts(Path("a.docx"), made("docx"), {**args, "charts": "改图：第 1 张图，更新数，表：第 1 张"})
        self.assertEqual(shown(charts(new)[0])[2]["一月"]["一店"], "121")
        self.assertFalse([x for x in notes if "画的还是原来的数" in x])
        new, notes = documents.with_charts(Path("a.docx"), made("docx"), {**args, "charts": "改图：第 1 张图，换成条形图"})
        self.assertIn("画的还是原来的数：图不跟着表格变。要一起改，在 charts 里写「改图：", "".join(notes))

    def test_one_that_is_right_already_is_no_reason_to_refuse_the_rest(self):
        new, notes = documents.with_charts(Path("a.docx"), made("docx"), {"charts": ["改图：第 1 张图，换成柱形图", "改图：第 2 张图，换成条形图"]})
        self.assertEqual(([shown(x)[0] for x in charts(new)], "本来就是柱形图" in notes[0]), (["柱形图", "条形图", "折线图"], True))
        with self.assertRaisesRegex(ValueError, "本来就是柱形图.*\n.*标题本来就是「费用构成」"):  # nothing would change
            documents.with_charts(Path("a.docx"), made("docx"), {"charts": ["改图：第 1 张图，换成柱形图", "改图：第 2 张图，标题：费用构成"]})
        new, notes = documents.with_cells(Path("a.xlsx"), made("xlsx"), {"B2": "121"}, "改图：第 1 张图，换成柱形图")
        self.assertEqual(("121" in office.read(new), "本来就是柱形图" in "".join(notes)), (True, True))

    def test_cells_filled_next_to_a_chart_are_told_with_the_way_to_take_them_in(self):
        new, notes = documents.with_cells(Path("a.xlsx"), made("xlsx"), {"A5": "四店", "B5": "50", "C5": "51", "D5": "52"})
        self.assertIn("区域：A1:D5", "".join(notes))
        again, _ = documents.with_cells(Path("a.xlsx"), new, None, "改图：第 1 张图，" + re.search(r"区域：[A-Z\d:]+", "".join(notes))[0])
        self.assertEqual(shown(charts(again)[0])[2]["一月"]["四店"], "50")


class ByTheTools(engine.Case):
    """Through the tools that a model uses: asked about first, a no leaves the file as it is, and it can be put back."""
    LINES = {"docx": ("改图：第 1 张图，换成折线图，标题：走势", "柱形图「各店销售额」换成折线图「走势」", "图表：折线图，标题：走势"), "pptx": ("把第 2 页的图换成条形图", "第 2 页的柱形图换成条形图", "图表：条形图"), "xlsx": ("删图：费用构成", "删掉饼图「费用构成」", "")}

    def test_asked_about_told_and_put_back(self):
        for kind, (line, ask, there) in self.LINES.items():
            f, raw = self.tmp / f"月报.{kind}", made(kind)
            f.write_bytes(raw)
            c = engine.tools(engine.call(*(("edit_sheet",) if kind == "xlsx" else ("edit_file",)), path=f.name, charts=line))
            self.answer = False
            self.turn("改图", c, engine.says("没有改"))
            self.assertEqual((f.read_bytes(), self.asked[-1][1]), (raw, f"要修改 {f.name}：{ask}，可以吗？"))
            self.answer = True
            self.turn("改图", c, engine.says("改好了"))
            self.assertTrue(self.result()["ok"], self.result()["output"])
            self.assertNotEqual(f.read_bytes(), raw)
            self.assertIn(there, documents.text(f))
            self.assertEqual("饼图" in documents.text(f), kind != "xlsx")
            self.assertTrue(self.store.rollback_turn()["ok"])
            self.assertEqual(f.read_bytes(), raw)

    def test_a_refusal_asks_nothing_and_leaves_the_file_alone(self):
        for kind in ("docx", "pptx", "xlsx"):
            f, raw = self.tmp / f"月报.{kind}", made(kind)
            f.write_bytes(raw)
            for line, why in (("改图：换成折线图", "不知道改哪一张"), ("改图：第 9 张图，换成折线图", "没有第 9 张图"), ("改图：第 1 张图，换成散点图", "散点图还画不了"), ("改图：第 1 张图，换成饼图", "饼图只能画一组数"), ("删图：第 1 张图\n删图：雷达图", "没有雷达图")):
                self.turn("改图", engine.tools(engine.call("edit_sheet" if kind == "xlsx" else "edit_file", path=f.name, charts=line)), engine.says("不行"))
                self.assertEqual((self.result()["ok"], f.read_bytes(), self.asked), (False, raw, []), line)
                self.assertIn(why, self.result()["output"])

    def test_a_new_file_has_no_chart_to_change(self):
        self.turn("写", engine.tools(engine.call("write_file", path="新.docx", content=f"## 各店\n\n{SALES}\n改图：第 1 张图，换成折线图\n")), engine.says("好了"))
        self.assertNotIn("图表：折线图", documents.text(self.tmp / "新.docx") if (self.tmp / "新.docx").exists() else "")

    def test_what_the_tools_say(self):
        """The same line for all three, in the skill and in the guide."""
        from voiceclaude import mcp_server, native_tools
        root = Path(office.__file__).parent.parent
        own = {t["function"]["name"]: str(t["function"]) for t in native_tools.schemas()}
        for text in (own["edit_file"], own["edit_sheet"], mcp_server.edit_document.__doc__ or "", mcp_server.edit_sheet.__doc__ or "", (root / "skills/skills/office-files/SKILL.md").read_text("utf-8")):
            for words in ("改图：", "换成折线图", "更新数", "删图：", "区域：" if "cells" in text else "，表：第 "):
                self.assertIn(words, text)
        self.assertIn("改图表", (root / "docs/guide.md").read_text("utf-8"))
