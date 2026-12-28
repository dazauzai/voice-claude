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
        out = {k: getattr(o, k) for k in ("which", "kind", "perhaps", "fresh", "gone", "less", "bare") if getattr(o, k)} | ({"title": o.title} if o.title is not None else {})
        return out | {k: getattr(o.wish, k) for k in ("file", "sheet", "area", "only", "by", "all", "axis", "each", "unit", "lost") if getattr(o.wish, k)}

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
                ("改图：第 3 页的图，换成折线图，删掉标题", P3 | {"kind": "折线图", "title": ""}), ("改图：「换成新系统以后」，数据：会员、线上", {"which": "「换成新系统以后」", "only": ["会员", "线上"]}),
                ("把“删掉旧店后的标题：对比”换成“折线图”", {"which": "“删掉旧店后的标题：对比”", "kind": "折线图"}), ("改图：「更新数据，换成饼图」，标题改成「删图：甲；改图：乙」", {"which": "「更新数据，换成饼图」", "title": "删图：甲；改图：乙"}),
                ("改图：第 3 页的图，类型：「条形图」，文件：「费用，六月.xlsx」", P3 | {"kind": "条形图", "fresh": True, "file": "费用，六月.xlsx"}), ("删除「把旧店换成新店」这张图", {"which": "「把旧店换成新店」这张图", "gone": True})):
            self.assertTrue(about(line), line)
            self.assertEqual(self.read(line), want, line)

    def test_more_ways_to_write_it(self):
        P2, P3, LINE = {"which": "第 2 页的图"}, {"which": "第 3 页的图"}, {"kind": "折线图"}
        for want, some in (
                (P2 | {"less": ["三月"]}, ("改图：第 2 页的图，去掉「三月」", "改图：第 2 页的图，去掉三月")), (P2 | {"less": ["三月", "四月"]}, ("改图：第 2 页的图，去掉三月和四月", "改图：第 2 页的图，去掉「三月」、「四月」")),
                (P2 | LINE, ("**改图：第 2 页的图，换成折线图**", "把第 2 页的图转换为折线图", "把第 2 页的图设置成折线图", "把第 2 页的图调整为折线图", "修改第 2 页的图，换成折线图", "修改：第 2 页的图，换成折线图", "换成折线图，第 2 页的图", "改图：第 2 页的图，换成：折线图")),
                (P2 | LINE | {"title": "甲"}, ("把第 2 页的图换成折线图，并把标题改成甲", "图表：折线图，标题：甲，替换掉第 2 页的图", "图表：折线图，改：第 2 页的图，标题：甲")),
                (LINE | {"which": "「各店销售额」的图"}, ("把标题是「各店销售额」的图换成折线图", "把标题是各店销售额的图换成折线图", "改图：标题为「各店销售额」的图，换成折线图")),
                (LINE | {"which": "第 3 页「费用构成」的图"}, ("改图：第 3 页标题是「费用构成」的图，换成折线图",)),
                (P2 | {"title": "上半年（单位：万元）"}, ("改图：第 2 页的图，标题：上半年（单位：万元）", "改图：第 2 页的图，标题：「上半年（单位：万元）」")),
                (P3 | {"title": "三个月的图"}, ("改图：第 3 页的图，标题：三个月的图",)), (P3 | {"title": "一季度，各店"}, ("标题：一季度，各店，第 3 页的图", "改图：第 3 页的图，标题：一季度，各店")), (P3 | {"title": "甲"}, ("标题：甲，第 3 页的图", "改图：第 3 页的图，标题为「甲」")),
                (P2 | {"fresh": True, "sheet": "第 4 张"}, ("改图：第 2 页的图，数据换成第 4 张表格", "改图：第 2 页的图，更新数据：第 4 张表", "改图：第 2 页的图，更新数，表：第 4 张", "改图：第 2 页的图，数据：第 4 张表")),
                (P2 | {"fresh": True}, ("改图：第 2 页的图，更新数：是", "更新：第 2 页的图", "改图：第 2 页的图，换成新的数据", "改图：第 2 页的图，数据改成最新的", "改图：第 2 页的图，刷新数据")),
                (P2 | LINE | {"lost": ["带标记"]}, ("改图：第 2 页的图，换成折线图（带标记）",)), (P2 | LINE | {"lost": ["去掉图例"]}, ("改图：第 2 页的图，去掉图例，换成折线图",)), (P2 | {"title": "甲", "lost": ["位置：H2"]}, ("改图：第 2 页的图，标题：甲，位置：H2",)),
                (P2 | LINE | {"each": "一月、二月"}, ("改图：第 2 页的图，换成折线图，系列：一月、二月",)), (P2 | LINE | {"axis": "B列"}, ("改图：第 2 页的图，换成折线图，横轴：B列",)),
                (P2 | {"title": "甲", "unit": "万元"}, ("改图：第 2 页的图，标题：甲，单位：万元",)), (P2 | {"title": "甲", "bare": True}, ("改图：第 2 页的图，标题：甲，不要单位",)),
                ({"which": "第 2 张图，柱形图", "gone": True}, ("删图：第 2 张图，柱形图",)), ({"which": "第 2 页的图", "gone": True}, ("把第 2 页的图去掉", "改图：第 2 页的图，去掉", "删掉第 2 页的图"))):
            for line in some:
                self.assertTrue(about(line), line)
                self.assertEqual(self.read(line), want, line)

    def test_lines_that_say_too_little_or_something_else(self):
        for line, why in (("改图：第 2 页的图，标题：甲，标题：乙", "一行里写了两个标题。一行只改一张图，分开写"), ("改图：第 2 页的图，换成3D柱形图", "立体的图画不了，换成平面的可以"), ("第 3 页的图换成折线图，第 5 页的图也换成折线图", "一行只改一张图，「第 5 页的图也换成折线图」那张另起一行写"),
                          ("改图：第 2 页的图，去掉「三月」，数据：一月", "去掉「三月」和别的取数写在了一起"), ("改图：第 2 页的图，去掉图例", "「去掉图例」改不了：能改的有种类")):
            with self.assertRaisesRegex(Cannot, re.escape(why), msg=line):
                order(line)
        for line, why in (("改图：第 3 页的图", "没看出要改成什么。写成「改图：第 3 页的图，换成折线图」"), ("改图：第 3 页的图，颜色：红色", "「颜色：红色」改不了：能改的有种类（"), ("改图：第 3 页的图，换成雷达图", "雷达图还画不了"), ("改图：第 3 页的图，换成折线图，折线：增长率", "写「换成柱形图＋折线图，折线：增长率」；整张都换成折线、只画它，写「换成折线图，数据：增长率」"),
                          ("改图：第 3 页的图，换成折线图，换成饼图", "一行里又要换成折线图，又要换成饼图"), ("删图：第 3 页的图，换成折线图", ""), ("改图：第 3 页的图，换成表格", "没看出要改成什么"), ("改图：第 3 页的图，删掉，标题：X", "又要删，又要改")):
            if why:
                with self.assertRaises(Cannot) as e:
                    order(line)
                self.assertIn(why, str(e.exception), line)
            else:
                self.assertTrue(order(line).gone)  # which chart that is, it cannot be told: refused when it is looked for

    def test_lines_about_a_new_chart_or_none(self):
        for line in ("新增图表：折线图，标题：每月走势", "新增一张折线图，标题：甲", "请再加一张柱形图，标题：换掉旧的", "图表：柱形图，标题：各店销售额", "柱形图，标题：换成新的", "图表：折线图，数据：改数、删数", "图 1：各店的图换成了新的", "各店销售额柱形图", "图表：柱形图，标题：把旧的换成新的", "把第三段改成黑体", "换成折线图", "| 甲 | 改图 |"):
            self.assertFalse(about(line), line)

    def test_several_in_one_line(self):
        for line, want in (("改图：第 2 张图，换成折线图；删图：第 3 张图", ["改图：第 2 张图，换成折线图", "删图：第 3 张图"]), ("把第 3 页的图换成折线图，把第 5 页的图删掉", ["把第 3 页的图换成折线图", "把第 5 页的图删掉"]),
                           ("改图：第 2 张图，换成折线图，标题：甲，乙", ["改图：第 2 张图，换成折线图，标题：甲，乙"]), ("改图：第 2 张图，标题：「甲；删图：乙」；删图：「丙，把第 1 页」", ["改图：第 2 张图，标题：「甲；删图：乙」", "删图：「丙，把第 1 页」"]), ("图表：柱形图，标题：甲", ["图表：柱形图，标题：甲"])):
            self.assertEqual(apart(line), want)
        for first, then in (("改图：第 2 页的图，标题：乙", "第 3 页的图，标题：甲"), ("图表：折线图，标题：甲", "改图：第 2 页的图，标题：乙"), ("修改：第 2 页的图，换成折线图", "修改：第 3 页的图，标题：甲"), ("删图：第 3 页的图", "第 5 页的图"), ("删图：第 3 页的图", "第 5 页的图换成折线图")):
            its = apart(f"{first}；{then}")
            self.assertEqual((len(its), its[0], its[1].removeprefix("改图：").removeprefix("删图：")), (2, first, then.removeprefix("改图：")))
            self.assertEqual(order(its[1]).gone, then == "第 5 页的图")

    def test_as_an_object(self):
        for d, want in (({"op": "delete", "chart": 2}, {"which": "第 2 张图", "gone": True}), ({"action": "delete", "sheet": "费用", "chart": "第 1 张图"}, {"which": "表「费用」，第 1 张图", "gone": True}), ({"action": "delete", "title": "费用构成"}, {"which": "「费用构成」", "gone": True}),
                        ({"action": "replace", "page": 2, "type": "line"}, {"which": "第 2 页", "kind": "折线图"}), ({"改图": 2, "标题": "甲"}, {"which": "第 2 张图", "title": "甲"}), ({"action": "update", "sheet": "费用", "chart": 1, "type": "折线图"}, {"which": "表「费用」，第 1 张图", "kind": "折线图"}),
                        ({"action": "update", "chart": "第 1 张图", "file": "费用.xlsx", "sheet": "六月"}, {"which": "第 1 张图", "fresh": True, "file": "费用.xlsx", "sheet": "六月"}),
                        *(({"改图": "第 1 张图", **x}, {"which": "第 1 张图", "fresh": True, "sheet": "第 4 张"}) for x in ({"更新": True, "表": "第 4 张"}, {"更新数": "是", "表": "第 4 张"}, {"更新数": "第 4 张"}))):
            line, = office_add.lines_of(d)
            self.assertTrue(about(line), line)
            self.assertEqual(self.read(line), want, line)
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
        for x in ("把" + "图" * 390 + "换成", "改图：" + "的标题" * 3000, "改图：" + "第 3 页的图换成" * 2000, "改图：" + "「" * 5000, "删" * 5000 + "图", "改图：" + "更新" * 3000, "改图：" + "（画的是" * 2000, "改图：" + "；把第" * 2000, "改图：" + "下" * 27 + "甲", "改图：" + "图表" * 27 + "甲"):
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

    FOUR = functools.cached_property(lambda self: documents.made(Path("a.pptx"), f"# 总结\n\n## 费用\n\n{PARTS}\n{PIE}\n## 各店\n\n{SALES}\n{BAR}\n## 客流\n\n{FLOW}\n{LINE}\n## 成本\n\n{SALES}\n图表：柱形图，标题：各店成本\n", []))

    def test_numbers_are_those_of_the_list(self):
        """第 N 张图 is what the list of them says; the words before it say among which, those behind it say the same once more."""
        for said, n in (("第 2 张图，柱形图", 2), ("第 2 张图「各店销售额」", 2), ("第 2 张图（柱形图）", 2), ("第 2 张柱形图", 4), ("第 3 页的第 1 张图", 2), ("倒数第 1 张柱形图", 4), ("倒数第 2 张图", 3), ("最后一张图", 4), ("第 4 张图在第 5 页", 4), ("P3的图", 2), ("第3页的图（柱形图）", 2), ("第 4 页的趋势图", 3),
                        ("第 5 页「成本」的图", 4)):
            self.assertEqual(self.which(self.FOUR, said), n, said)
        self.no("那里没有折线图", self.FOUR, "改图：第 2 张图，折线图，换成条形图")
        self.no("第 2 张图是第 3 页「各店」的柱形图「各店销售额」，和「第 2 张图（折线图）」对不上", self.FOUR, "删图：第 2 张图（折线图）")
        self.no("第 2 张图是第 3 页「各店」的柱形图「各店销售额」，和「第 2 张图「各店成本」」对不上", self.FOUR, "删图：第 2 张图「各店成本」")
        self.no("有两种读法：第 2 张图在第 3 页「各店」的柱形图「各店销售额」；第 4 张图在", self.FOUR, "删图：柱形图，第 2 张图")

    def test_a_name_is_no_order(self):
        """Neither a page nor a kind nor a side: what stands in quotes, and what a chart, its heading or its sheet is called. And what is called exactly so goes before what only holds the word."""
        board = documents.made(Path("a.xlsx"), f"## 总览\n\n{PARTS}\n图表：饼图，标题：费用\n\n## 费用\n\n{SALES}\n图表：柱形图，标题：费用构成\n")
        for said, n in (("图表「费用」", 1), ("表「费用」里的图", 2), ("「费用构成」", 2), ("费用构成", 2), ("表「总览」", 1)):
            self.assertEqual(self.which(board, said), n, said)
        deck = documents.made(Path("a.pptx"), f"# 总结\n\n## 甲\n\n{SALES}\n图表：柱形图，标题：第 3 页后面的饼图\n\n## 乙\n\n{PARTS}\n图表：饼图，标题：左边的第 1 张图\n", [])
        for said, n in (("「第 3 页后面的饼图」", 1), ("第 3 页后面的饼图", 1), ("「左边的第 1 张图」", 2), ("第 3 页的图", 2), ("第 1 张图", 1)):
            self.assertEqual(self.which(deck, said), n, said)
        text = documents.made(Path("a.docx"), f"# 报告\n\n## 费用构成\n\n{PARTS}\n图表：饼图，标题：上半年\n\n## 费用走势\n\n{FLOW}\n图表：折线图，标题：费用\n", [])
        for said, n in (("费用构成那一节的图", 1), ("「费用构成」下面的图", 1), ("图表「费用」", 2), ("「费用走势」下面的图", 2)):
            self.assertEqual(self.which(text, said), n, said)

    def test_another_one_beside_it_is_not_guessed(self):
        for said in ("饼图后面那张图", "第 3 页后面那页的图", "第 2 张图下面的图", "「费用构成」旁边的图", "饼图的下一张图", "第 2 张图右边那张"):
            for line in (f"删图：{said}", f"改图：{said}，标题：甲"):
                self.no("说的是旁边的另一张，认不准是哪一张，写「第 2 张图」这样的。文件里有 3 张图", made("pptx"), line)

    def test_two_at_once(self):
        for said in ("第3页和第4页的图", "第 2、3 页的图", "第 2 张和第 3 张图", "第 1、2 张图"):
            self.no("是好几张图。一行只写一张，分开写", made("pptx"), f"删图：{said}")

    def test_one_series_is_no_chart(self):
        for kind, said in (("pptx", "把第 2 页图里的「三月」删掉"), ("docx", "删图：「三月」"), ("xlsx", "删掉图里的「三月」")):
            self.no("里的一组数，不是一张图。只去掉它，写「改图：第 1 张图，数据：一月、二月」；整张图都不要，写「删图：第 1 张图」", made(kind), said)
        for kind, words in (("pptx", "ppt/slides/slide2.xml"), ("docx", "word/document.xml"), ("xlsx", "xl/drawings/drawing1.xml")):
            for line in ("去掉「三月」", "去掉三月", "系列：一月、二月", "数据：一月、二月"):
                now, notes = self.one(made(kind), f"改图：第 1 张图，{line}", words=words)
                self.assertEqual((now[0], [*now[2]], "只画一月、二月" in notes[0]), ("柱形图", ["一月", "二月"], True), (kind, line))
            for line, want in (("去掉「一店」", ["二店", "三店"]), ("去掉「二店」", ["一店", "三店"]), ("数据：三店、一店", ["一店", "三店"]), ("去掉一店和三店", ["二店"])):  # a place along the axis: its numbers go, the others are what they were
                now, notes = self.one(made(kind), f"改图：第 1 张图，{line}", words=words)
                self.assertEqual((now[0], {k: [*v] for k, v in now[2].items()}, now[2]["一月"].get("三店", "76"), len(notes)), ("柱形图", dict.fromkeys(("一月", "二月", "三月"), want), "76", 1), (kind, line))
            self.no("里没有叫「四店」的一组数：它画的是一月、二月、三月。能改的有种类", made(kind), "改图：第 1 张图，去掉「四店」")
            self.no("都去掉，", made(kind), "改图：第 1 张图，去掉「一月」、「二月」、「三月」")
            self.no("都去掉，", made(kind), "改图：第 1 张图，去掉「一店」、「二店」、「三店」")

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
            new, notes = change(data, "改图：第 1 张图，换成饼图，数据：二月")
            self.assertIn("换成了饼图，只画二月", notes[0])
            now = shown(charts(new)[0])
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


class Looks(Base):
    """What was set for the old kind, or for the old numbers, and does not fit the new ones."""
    NAMES = [["门店", "一月", "二月"]]
    T3 = [["门店", "一月"], ["一店", "50"], ["二店", "30"], ["三店", "25"]]

    def now(self, plot: str, line, title: str = "各店", **more) -> tuple[str, str]:
        """The chart afterwards, and what is told."""
        new, notes = change(theirs("pptx", graph(plot, title, **more)), line)
        self.whole(new)
        return parts_of(new)[part(new)].decode(), "".join(notes)

    @staticmethod
    def scaled(more: str = "", after: str = "") -> str:
        """An axis of values with ends, or steps, of its own."""
        return re.sub(r'(<c:valAx>.*?)<c:orientation val="minMax"/>', lambda m: m[1] + more.replace("@", '<c:orientation val="minMax"/>') if "@" in more else m[0] + more, AXES).replace('<c:crossBetween val="between"/>', '<c:crossBetween val="between"/>' + after)
    axis = staticmethod(lambda x: re.findall(r"<c:(logBase|max|min|majorUnit) val=\"([^\"]*)\"/>", re.search(r"<c:valAx>.*?</c:valAx>", x, re.S)[0]))

    def test_the_ends_of_the_axis(self):
        """They stay where the numbers still fit between them."""
        BIG = [*self.NAMES, ["一店", "1200000", "800000"], ["二店", "985000", "770000"], ["三店", "1430000", "910000"]]
        SMALL = [*self.NAMES, ["一店", "1.2", "0.8"], ["二店", "0.9", "0.7"], ["三店", "1.4", "0.9"]]
        both = "改图：第 1 张图，更新数"
        for plot, line, left, said in (
                (bars(two()) + self.scaled('<c:max val="150"/>'), "改图：第 1 张图，换成堆积柱形图", [], "纵轴原来最高只到 150，叠起来的数在外面，改成自动"), (bars(two()) + self.scaled('<c:max val="300"/>'), "改图：第 1 张图，换成堆积柱形图", [("max", "300")], ""),
                (bars(two(), "percentStacked") + self.scaled('<c:max val="1"/>', '<c:majorUnit val="0.2"/>'), "改图：第 1 张图，换成柱形图", [], "纵轴原来按百分比定好了刻度，改成自动"),
                (bars(two()) + self.scaled("", '<c:majorUnit val="20"/>'), (both, BIG), [], "纵轴原来每 20 一格，和新的数不配，改成自动"), (bars(two()) + self.scaled('<c:max val="150"/>'), (both, SMALL), [], "改成自动"),
                (bars(two()) + self.scaled('<c:max val="150"/>', '<c:majorUnit val="50"/>'), (both, [*self.NAMES, ["一店", "121", "134"], ["二店", "97", "100"]]), [("max", "150"), ("majorUnit", "50")], ""),
                (lines(two()) + self.scaled('<c:logBase val="10"/>@<c:min val="10"/>'), "改图：第 1 张图，换成柱形图", [("logBase", "10"), ("min", "10")], "")):
            xml, told = self.now(plot, line)
            self.assertEqual((self.axis(xml), said in told, "改成自动" in told), (left, True, bool(said)), (line, told))

    def test_colours_of_what_is_added(self):
        """One that no other has; a series that shades from one colour to another keeps it, and is not copied."""
        shades = lambda a, b: f'<c:spPr><a:gradFill><a:gsLst><a:gs pos="0"><a:srgbClr val="{a}"/></a:gs><a:gs pos="100000"><a:srgbClr val="{b}"/></a:gs></a:gsLst><a:lin ang="5400000"/></a:gradFill></c:spPr>'
        three = [["店", "一月", "二月", "三月"], ["一店", "1", "2", "3"], ["二店", "2", "3", "4"], ["三店", "3", "4", "5"]]
        ones = lambda xml: [re.findall(r'(?:srgb|scheme)Clr[^>]*val="(\w+)"', (re.search(r"<c:spPr>.*?</c:spPr>", s, re.S) or [""])[0]) for s in re.findall(r"<c:ser>.*?</c:ser>", xml, re.S)]
        for paints in ((shades("9DC3E6", "1F4E79"), shades("F4B183", "C55A11")), ("", paint("C00000")), (paint("C00000"), paint("00B050"))):
            plot = bars("".join(ser(i, n, PLACES, [1, 2, 3], paint=x) for i, (n, x) in enumerate(zip(("一月", "二月"), paints)))) + AXES
            was, its = ones(plot), ones(self.now(plot, ("改图：第 1 张图，更新数，全画", three))[0])
            self.assertEqual((its[:2], len(its), its[2] in its[:2], len(its[2])), (was, 3, False, 1), paints)

    def test_the_pieces_of_a_pie(self):
        """The piece that was pulled out stays the one that is; a new piece is not, and gets a colour of its own only where all had one."""
        piece = lambda i, c, more="": f'<c:dPt><c:idx val="{i}"/><c:bubble3D val="0"/>{more}{paint(c)}</c:dPt>'
        pie = lambda more: f'<c:pieChart><c:varyColors val="1"/>{ser(0, "一月", PLACES, [45, 35, 20], paint="", more=more)}<c:firstSliceAng val="0"/></c:pieChart>'
        pieces = lambda xml: [(m[0], "explosion" in m[1], re.findall(r'Clr[^>]*val="(\w+)"', m[1])) for m in re.findall(r'<c:dPt><c:idx val="(\d+)"/>(.*?)</c:dPt>', xml, re.S)]
        out = piece(0, "C00000", '<c:explosion val="20"/>')
        self.assertEqual(pieces(self.now(pie(out), ("改图：第 1 张图，更新数", self.T3))[0]), [("0", True, ["C00000"])])
        self.assertEqual(pieces(self.now(pie(out), ("改图：第 1 张图，更新数", [self.T3[0], ["二店", "30"], ["一店", "50"], ["四店", "5"]]))[0]), [("1", True, ["C00000"])])
        its = pieces(self.now(pie(out + piece(1, "00B050") + piece(2, "0070C0")), ("改图：第 1 张图，更新数", [*self.T3, ["四店", "12"]]))[0])
        self.assertEqual((its[:3], its[3][:2], its[3][2] in [x[2] for x in its[:3]]), ([("0", True, ["C00000"]), ("1", False, ["00B050"]), ("2", False, ["0070C0"])], ("3", False), False))

    def test_places_of_the_same_name(self):
        """1月, 2月, 1月, 2月: the first of them is the first, the red one stays the red one."""
        months, red = ["1月", "2月", "1月", "2月"], lambda i, c: f'<c:dPt><c:idx val="{i}"/><c:invertIfNegative val="0"/><c:bubble3D val="0"/>{paint(c)}</c:dPt>'
        plot = bars(ser(0, "金额", months, [10, 20, 30, 40], more='<c:invertIfNegative val="0"/>' + red(0, "FF0000") + red(2, "FFC000"))) + AXES
        for rows, want in (([["1月", "11"], ["2月", "22"], ["1月", "33"], ["2月", "44"]], [("0", "FF0000"), ("2", "FFC000")]), ([["2月", "22"], ["1月", "33"]], [("1", "FF0000")])):
            xml, _ = self.now(plot, ("改图：第 1 张图，更新数", [["月", "金额"], *rows]))
            self.assertEqual(re.findall(r'<c:dPt><c:idx val="(\d+)"/>.*?Clr val="(\w+)"', xml, re.S), want)

    WHITE = '<c:txPr><a:bodyPr/><a:lstStyle/><a:p><a:pPr><a:defRPr sz="1200"><a:solidFill><a:schemeClr val="bg1"/></a:solidFill></a:defRPr></a:pPr><a:endParaRPr lang="zh-CN"/></a:p></c:txPr>'
    SHOWS = "".join(f'<c:{x} val="{int(x == "showVal")}"/>' for x in ("showLegendKey", "showVal", "showCatName", "showSerName", "showPercent", "showBubbleSize"))

    def test_white_numbers_that_leave_their_columns(self):
        labels = f'<c:invertIfNegative val="0"/><c:dLbls><c:spPr><a:noFill/></c:spPr>{self.WHITE}{self.SHOWS}</c:dLbls>'
        plot = bars("".join(ser(i, n, PLACES, x, paint=paint(COLOURS[i]), more=labels) for i, (n, x) in enumerate(MONTHS.items())), "stacked") + AXES
        for to, white in (("折线图", 0), ("柱形图", 0), ("堆积条形图", 2)):
            xml, _ = self.now(plot, f"改图：第 1 张图，换成{to}")
            self.assertEqual((sum("bg1" in x for x in re.findall(r"<c:dLbls>.*?</c:dLbls>", xml, re.S)), xml.count("<c:dLbls>")), (white, 2), to)

    def test_two_kinds_in_one_of_which_one_is_left(self):
        """金额 as columns and 增速 as a line, with an axis of its own: with 金额 alone neither the line nor its axis is left, and then it can become any kind."""
        other = AXES.replace('val="11"', 'val="21"').replace('val="12"', 'val="22"').replace('<c:axPos val="l"/>', '<c:axPos val="r"/>')
        its = theirs("pptx", graph(bars(ser(0, "金额", PLACES, [120, 98, 76])) + lines(ser(1, "增速", PLACES, [.1, .2, .3])).replace(IDS, '<c:axId val="21"/><c:axId val="22"/>') + AXES + other, "各店"))
        new, _ = change(its, "改图：第 1 张图，数据：金额")
        self.whole(new)
        xml = parts_of(new)[part(new)].decode()
        self.assertEqual((shown(charts(new)[0])[0], "lineChart" in xml, re.findall(r'<c:(\w+Ax)><c:axId val="(\d+)"', xml)), ("柱形图", False, [("catAx", "11"), ("valAx", "12")]))
        for data, line in ((new, "换成条形图"), (its, "换成条形图，数据：金额"), (its, "换成条形图，去掉「增速」")):
            now = change(data, f"改图：第 1 张图，{line}")[0]
            self.whole(now)
            self.assertEqual(shown(charts(now)[0]), ("条形图", "各店（表）", {"金额": {"一店": "120", "二店": "98", "三店": "76"}}), line)

    def test_what_is_written_in_the_chart_for_each_number(self):
        """Error bars with values of their own belong to the old numbers."""
        its = '<c:numRef><c:f>Sheet1!$E$2:$E$4</c:f><c:numCache><c:ptCount val="1"/><c:pt idx="0"><c:v>15</c:v></c:pt></c:numCache></c:numRef>'
        plot = lambda how, some: bars(ser(0, "一月", PLACES, [120, 98, 76], more=f'<c:errBars><c:errBarType val="both"/><c:errValType val="{how}"/><c:noEndCap val="0"/>{some}</c:errBars>')) + AXES
        xml, told = self.now(plot("cust", f"<c:plus>{its}</c:plus><c:minus>{its}</c:minus>"), ("改图：第 1 张图，更新数", self.T3))
        self.assertEqual(("errBars" in xml, "误差线是照原来的数写的，去掉了" in told), (False, True))
        xml, told = self.now(plot("percentage", '<c:val val="5"/>'), ("改图：第 1 张图，更新数", self.T3))
        self.assertEqual(("errBars" in xml, "误差线" in told), (True, False))

    def test_an_axis_of_dates_that_gets_names(self):
        dates = AXES.replace("catAx", "dateAx").replace('<c:auto val="1"/><c:lblAlgn val="ctr"/>', '<c:auto val="0"/>').replace('<c:noMultiLvlLbl val="0"/>', "").replace('<c:axPos val="b"/>', '<c:axPos val="b"/><c:numFmt formatCode="yyyy/m/d" sourceLinked="0"/>')
        days = re.sub(r"<c:cat>.*?</c:cat>", '<c:cat><c:numRef><c:f>Sheet1!$A$2:$A$3</c:f><c:numCache><c:formatCode>yyyy/m/d</c:formatCode><c:ptCount val="2"/><c:pt idx="0"><c:v>45292</c:v></c:pt><c:pt idx="1"><c:v>45323</c:v></c:pt></c:numCache></c:numRef></c:cat>', two())
        xml, _ = self.now(lines(days) + dates, ("改图：第 1 张图，更新数", [*self.NAMES, ["一季度", "3", "4"], ["二季度", "4", "5"]]))
        self.assertEqual(("<c:dateAx>" in xml, re.findall(r"<c:v>(.季度)", xml)[:2]), (False, ["一季度", "二季度"]))

    def test_placed_by_hand(self):
        """The room for the axes is not that for a pie, and the other way round."""
        its = graph(bars(two()) + AXES, "各店").replace("<c:layout/>", '<c:layout><c:manualLayout><c:xMode val="edge"/><c:yMode val="edge"/><c:x val="0.1"/><c:y val="0.2"/><c:w val="0.8"/><c:h val="0.6"/></c:manualLayout></c:layout>')
        for to, left in (("饼图，数据：一月", False), ("条形图", False), ("折线图", True), ("堆积柱形图", True)):
            new, _ = change(theirs("docx", its), f"改图：第 1 张图，换成{to}")
            self.whole(new)
            self.assertEqual("manualLayout" in parts_of(new)[part(new)].decode(), left, to)

    def test_axes_and_a_table_that_a_pie_does_not_have(self):
        deep = '<c:serAx><c:axId val="13"/><c:scaling><c:orientation val="minMax"/></c:scaling><c:delete val="0"/><c:axPos val="b"/><c:crossAx val="11"/></c:serAx>'
        solid = f'<c:line3DChart><c:grouping val="standard"/><c:varyColors val="0"/>{ser(0, "一月", PLACES, [120, 98, 76])}{IDS}<c:axId val="13"/></c:line3DChart>'
        table = '<c:dTable><c:showHorzBorder val="1"/><c:showVertBorder val="1"/><c:showOutline val="1"/><c:showKeys val="1"/></c:dTable>'
        for plot, line in ((solid + AXES + deep, "换成饼图"), (bars(two()) + AXES + table, "换成饼图，数据：一月")):
            xml, _ = self.now(plot, f"改图：第 1 张图，{line}")
            self.assertFalse(re.search("<c:(serAx|catAx|valAx|dTable)>", xml), line)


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


class Units(Base):
    """各店销售额（万元）: what the numbers are in stands behind the title, and is not to be lost with it, nor to be wrong with new numbers."""
    def test_it_stays_behind_another_title(self):
        for kind in ("docx", "pptx", "xlsx"):
            raw = documents.made(Path(f"a.{kind}"), f"## 销售\n\n{SALES}\n图表：柱形图，标题：各店销售额，单位：万元\n", [])
            words = {"docx": "word/document.xml", "pptx": "ppt/slides/slide1.xml", "xlsx": "xl/drawings/drawing1.xml"}[kind]
            for line, title, note in (("标题：上半年", "上半年（万元）", "单位「万元」留在标题后面，不要就写「不要单位」"), ("标题：上半年，不要单位", "上半年", ""), ("标题：各店销售额", "各店销售额", ""), ("标题：上半年，单位：元", "上半年（元）", ""),
                                      ("单位：千元", "各店销售额（千元）", ""), ("去掉单位", "各店销售额", ""), ("标题：上半年（亿元）", "上半年（亿元）", ""), ("标题：上半年万元", "上半年万元", ""), ("标题：无", "", ""),
                                      ("换成饼图，数据：一月，标题：一月占比", "一月占比", ""), ("换成折线图，标题：走势", "走势（万元）", "留在标题后面"), ("换成折线图", "各店销售额（万元）", "")):
                now, notes = self.one(raw, "改图：第 1 张图，" + line, words=words)
                self.assertEqual((now[1], note in notes[0], "留在" in notes[0]), (title, True, bool(note)), (kind, line))
            self.no("标题本来就是「各店销售额（万元）」", raw, "改图：第 1 张图，标题：各店销售额（万元）")
        now, _ = self.one(theirs("docx", graph(bars(two()), "各店情况（月")), "改图：第 1 张图，标题：上半年")  # 月 is not what they are in
        self.assertEqual(now[1], "上半年")
        below = theirs("pptx", graph(bars(two()) + AXES, "各店销售额").replace("<a:t>（表）</a:t></a:r></a:p>", "<a:t></a:t></a:r></a:p><a:p><a:r><a:t>单位：万元</a:t></a:r></a:p>"))  # in a line of its own
        for line, title in (("标题：上半年", "上半年（万元）"), ("标题：上半年，不要单位", "上半年"), ("标题：上半年（元）", "上半年（元）"), ("换成折线图", "各店销售额 单位：万元")):
            self.assertEqual(self.one(below, f"改图：第 1 张图，{line}")[0][1], title, line)
        self.no("标题「各店销售额 单位：万元」里写的是万元，新的数是元，对不上", below, ("改图：第 1 张图，更新数", [["门店", "一月（元）"], ["一店", "1210000"], ["二店", "980000"]]))

    def test_new_numbers_in_another_unit(self):
        for kind, words in (("docx", "word/document.xml"), ("pptx", "ppt/slides/slide1.xml")):
            raw = documents.made(Path(f"a.{kind}"), f"## 销售\n\n{SALES}\n图表：柱形图，标题：各店销售额，单位：万元，数据：一月\n", [])
            yuan = [["门店", "一月（元）"], ["一店", "1210000"], ["二店", "980000"]]
            self.no("标题「各店销售额（万元）」里写的是万元，新的数是元，对不上。一起写上「标题：各店销售额（元）」", raw, ("改图：第 1 张图，更新数", yuan))
            for line, title in (("标题：各店销售额（元）", "各店销售额（元）"), ("标题：上半年", "上半年（元）"), ("单位：元", "各店销售额（元）"), ("不要单位", "各店销售额")):
                self.assertEqual(self.one(raw, ("改图：第 1 张图，更新数，" + line, yuan), words=words)[0][1], title, line)
            self.assertEqual(self.one(raw, ("改图：第 1 张图，更新数", [["门店", "一月（万元）"], ["一店", "121"], ["二店", "98"]]), words=words)[0][1], "各店销售额（万元）")


class Numbers(Base):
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
            for line, said in (("改图：第 1 张图，更新数，数据：一月", "更新了数（数取自这次给的表格）。图里去掉了「二月」、「三月」"), ("改图：第 1 张图，换成饼图，数据：二月", "换成了饼图。图里去掉了「一月」、「三月」")):
                self.assertIn(said, self.one(made(kind), (line, ROWS), words=words)[1][0])
            self.no("饼图只能画一组数，这张图有 2 组：二月、一月。写「数据：二月」选一组", made(kind), ("改图：第 1 张图，更新数，换成饼图", ROWS))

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


    def test_a_workbook_that_holds_more_stays(self):
        """The chart of another program: its workbook has sheets and columns that the chart does not show. They stay, the new numbers are on a sheet of their own."""
        rows = lambda x: [["门店", "一月", "二月"], ["一店", x, "5"], ["二店", "98", "6"]]
        for kind, folder in (("docx", "word"), ("pptx", "ppt")):
            book = f"{folder}/embeddings/Microsoft_Excel_Worksheet1.xlsx"
            data = with_(theirs(kind, graph(bars(two("销售")) + AXES, "各店")), {book: made("xlsx")})
            new, notes = change(data, ("改图：第 1 张图，更新数", rows("221")))
            self.whole(new)
            self.assertIn("图里带的那份 Excel 还有别的内容，都留着；新的数在它的工作表「图表数据」里", notes[0])
            again, _ = change(new, ("改图：第 1 张图，更新数", rows("300")))  # once more: on the same sheet
            self.whole(again)
            for x, n in ((new, "221"), (again, "300")):
                its = parts_of(x)[book]
                self.whole(its)
                self.assertEqual(re.findall("^## 表「(.*)」", office.read(its), re.M), ["销售", "费用", "客流", "图表数据"])
                self.assertIn(f"| 一店 | {n} | 5 |", office.read(its))
                self.assertEqual([y for name, y in parts_of(its).items() if name.startswith("xl/worksheets/sheet")][:3], [y for name, y in parts_of(made("xlsx")).items() if name.startswith("xl/worksheets/sheet")])
                self.assertEqual(refs(charts(x)[0])[:3], ["'图表数据'!$B$1", "'图表数据'!$A$2:$A$3", "'图表数据'!$B$2:$B$3"])
            self.assertEqual({*differing(data, new)[0]}, {part(data), book})
            its, notes = change(made(kind), ("改图：第 1 张图，更新数", rows("221")))  # one of ours holds nothing else
            self.assertEqual((re.findall("^## 表「(.*)」", office.read(parts_of(its)[book]), re.M), "都留着" in notes[0]), (["Sheet1"], False))

    def test_a_workbook_that_was_lost(self):
        """The chart points to it, but it is not in the file any more."""
        book = "word/embeddings/Microsoft_Excel_Worksheet1.xlsx"
        new, _ = change(with_(theirs("docx", graph(bars(two()) + AXES)), {book: None}), "改图：第 1 张图，更新数，表：第 1 张")
        self.whole(new)
        its = [n for n in parts_of(new) if "/embeddings/" in n and "chart" not in n]
        self.assertEqual((len(its), shown(charts(new)[0])[2]["一月"]["一店"]), (3, "120"))

    def test_a_table_above_several_lines(self):
        """It belongs to the one that asks for numbers."""
        rows = "| 门店 | 一月 |\n|---|---|\n| 一店 | 220 |\n| 二店 | 98 |\n"
        for lines_ in ("改图：第 1 张图，更新数\n改图：第 3 张图，标题：走势", "改图：第 3 张图，标题：走势\n改图：第 1 张图，更新数", "改图：第 3 张图，标题：走势\n\n改图：第 1 张图，更新数，换成条形图\n删图：第 2 张图"):
            for kind in ("docx", "pptx"):
                new, _ = documents.with_charts(Path(f"a.{kind}"), made(kind), {"charts": f"{rows}{lines_}"})
                its = [shown(x) for x in charts(new)]
                self.assertEqual((its[0][2], its[-1][1:]), ({"一月": {"一店": "220", "二店": "98"}}, ("走势", {"客流": {"1月": "3200", "2月": "2800", "3月": "3500"}})), lines_)
        with self.assertRaisesRegex(ValueError, "上面那张表格是给哪张图的，说不清：在「改图：第 3 张图，标题：甲」还是「改图：第 1 张图，标题：乙」里写上「更新数」"):
            documents.with_charts(Path("a.docx"), made("docx"), {"charts": f"{rows}改图：第 3 张图，标题：甲\n改图：第 1 张图，标题：乙"})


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

    def test_what_is_told_of_cells_beside_a_chart(self):
        """What is filled in next to it is not drawn: the advice is one that can be followed, and there is none for sums, nor for what is drawn already."""
        def told(raw: bytes, cells: dict, charts: str | None = None) -> str:
            return "".join(documents.with_cells(Path("a.xlsx"), raw, cells, charts)[1])
        SUM_ROW = {"A5": "合计", "B5": "=SUM(B2:B4)", "C5": "=SUM(C2:C4)", "D5": "=SUM(D2:D4)"}
        for cells in (SUM_ROW, {"E1": "合计", "E2": "=SUM(B2:D2)", "E3": "=SUM(B3:D3)", "E4": "=SUM(B4:D4)"}, {"E1": "平均", "E2": "1", "E3": "2", "E4": "3"}):
            self.assertNotIn("不在图表", told(made("xlsx"), cells), cells)
        four = {"A5": "四店", "B5": "50", "C5": "51", "D5": "52"}
        self.assertIn("新加的第 5 行不在图表「各店销售额」里：图画的还是原来的格子。要画进来，在 charts 里写「改图：「各店销售额」，区域：A1:D5」", told(made("xlsx"), four))
        self.assertNotIn("不在图表", told(made("xlsx"), four, "改图：第 1 张图，更新数"))
        twice = documents.made(Path("b.xlsx"), f"## 销售\n\n{SALES}\n{BAR}\n图表：折线图，标题：各店销售额，按列\n")  # two of the same name: by their numbers
        said = told(twice, four)
        self.assertEqual([x in said for x in ("「改图：第 1 张图，区域：A1:D5」", "「改图：第 2 张图，区域：A1:D5」", "改图：「各店销售额」")], [True, True, False])
        self.assertEqual({len(shown(charts(documents.with_cells(Path("b.xlsx"), twice, four, f"改图：第 {n} 张图，区域：A1:D5")[0])[n - 1])[2]["一月"]) for n in (1, 2)}, {4})

    def test_a_chart_of_several_sheets(self):
        spots = (("销售", "一月", [120, 98, 76]), ("费用", "占比", [45, 35, 20]))
        plot = bars("".join(ser(i, n, PLACES, x, (f"{s}!$B$1", "销售!$A$2:$A$4", f"{s}!$B$2:$B$4")) for i, (s, n, x) in enumerate(spots))) + AXES
        data = theirs("xlsx", graph(plot, "两张表"))
        self.assertIn("要画进来，在 charts 里写「改图：「费用构成」，区域：A1:B5」；「两张表（表）」请用户在 Excel 里右键点图，用「选择数据」加上。", "".join(documents.with_cells(Path("a.xlsx"), data, {"费用!A5": "税", "费用!B5": "10%"})[1]))
        self.assertIn("要画进来，请用户在 Excel 里右键点图，用「选择数据」加上。", "".join(documents.with_cells(Path("a.xlsx"), change(data, "删图：费用构成")[0], {"费用!A5": "税", "费用!B5": "10%"})[1]))
        new, notes = documents.with_cells(Path("a.xlsx"), data, {"费用!B3": "36%"}, "改图：第 1 张图，更新数")
        self.assertIn("更新了数（表「销售」、表「费用」里的格子）", "".join(notes))
        self.assertEqual(shown(charts(new)[0])[2]["占比"]["二店"], "0.36")

    def test_cells_that_are_not_known_here(self):
        for at, why in (("[1]销售!$B$2:$B$4", "这张图画的是另一份文件里的格子，这里更新不了"), ("销售!$B:$B", "这张图用名称，或者用整列、整行指格子，这里算不出是哪些；Excel 打开时它自己会更新"), ("a.xlsx!销量", "这张图用名称，")):
            said = self.no(why, theirs("xlsx", graph(bars(ser(0, "一月", PLACES, [1, 2, 3], ("销售!$B$1", "销售!$A$2:$A$4", at))) + AXES)), "改图：第 1 张图，更新数")
            self.assertIn("要它画这份文件里固定的一块，写「区域：A1:C8」", said)

    def test_other_ways_to_name_what_it_draws(self):
        for line, want in (("系列：一月、二月", ["一月", "二月"]), ("横轴：B列", ["二月", "三月"]), ("按行", ["一店", "二店", "三店"])):
            new, notes = change(made("xlsx"), f"改图：第 1 张图，换成折线图，{line}")
            self.whole(new)
            self.assertEqual((shown(charts(new)[0])[0], [*shown(charts(new)[0])[2]]), ("折线图", want), line)
        _, notes = change(made("xlsx"), "改图：第 1 张图，标题：新，位置：H2")
        self.assertIn("「位置：H2」没有用上：能改的有种类", notes[0])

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

    def body(self, *some: str) -> bytes:
        """A document of nothing but these; 1, 2, 3 for its charts."""
        paras = re.findall(r"<w:p\b(?:(?!<w:p\b).)*?<c:chart\b.*?</w:p>", self.xml, re.S)
        a, b = self.xml.index("<w:body>") + 8, self.xml.index("<w:sectPr")
        return with_(made("docx"), {self.WORD: self.xml[:a] + re.sub(r"@(\d)", lambda m: paras[int(m[1]) - 1], "".join(some)) + self.xml[b:]})

    PICTURE = '<w:p><w:r><w:drawing><wp:inline xmlns:wp="http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing"/></w:drawing></w:r></w:p>'

    def test_each_caption_belongs_to_one_picture(self):
        """Over it or under it, as most of them stand there; also with a line on where the numbers come from between them, and in the cells of a table."""
        names, source, cell = ("甲", "乙", "丙"), p("数据来源：财务部"), lambda x: f"<w:tc><w:tcPr/>{x}</w:tc>"
        said = lambda i, word="图": p(f"{word} {i} {names[i - 1]}")
        over, under = "".join(f"{said(i)}@{i}" for i in (1, 2, 3)), "".join(f"@{i}{said(i)}" for i in (1, 2, 3))
        table = lambda rows: f'<w:tbl><w:tblPr/>{"".join(f"<w:tr>{cells}</w:tr>" for cells in rows)}</w:tbl>{p("")}'
        for some in (over, under, "".join(f"@{i}{source}{said(i)}" for i in (1, 2, 3)), "".join(f"@{i}{p('')}{said(i)}" for i in (1, 2, 3)), table([cell(f"@{i}{said(i)}") for i in (1, 2, 3)]), table([cell("@1") + cell("@2") + cell("@3"), "".join(cell(said(i)) for i in (1, 2, 3))])):
            data = self.body(p("报告"), some)
            for i, name in enumerate(names, 1):
                for x in (f"图 {i}", f"图{i}", f"图 {i} {name}", f"「图 {i} {name}」", f"「{name}」", f"图 {i} 那张图"):
                    self.assertEqual(self.which(data, x), i, (x, some[:60]))
        for word in ("图表", "Figure", "Fig."):
            self.assertEqual(self.which(self.body("".join(f"@{i}{said(i, word)}" for i in (1, 2, 3))), "图表 2"), 2, word)
        self.assertEqual(self.which(self.body("@1", p("图 2-1 甲"), "@2", p("图 2-2 乙")), "图 2-2"), 2)

    which = WhichOne.which

    def test_a_number_of_a_picture_that_is_no_chart(self):
        """图 1 is the photo; the first chart is 图 2."""
        data = self.body(self.PICTURE, p("图 1 门面照片"), "@1", p("图 2 甲"), "@2", p("图 3 乙"))
        self.assertEqual([self.which(data, x) for x in ("图 2", "图 3", "第 1 张图", "第 2 张图")], [1, 2, 1, 2])
        self.no("「图 1」不是图表，或者认不出它说的是哪一张。文件里有 2 张图", data, "删图：图 1")
        self.no("没有「图 4」", data, "删图：图 4")

    def test_its_caption_goes_with_the_same_call(self):
        """图 2 is the one that was called so when the line was written."""
        data = self.body("@1", p("图 1 甲"), "@2", p("图 2 乙"), "@3", p("图 3 丙"))
        new, notes = documents.with_charts(Path("a.docx"), data, {"old_text": "图 2 乙", "new_text": "", "charts": "删图：图 2"})
        self.assertEqual((differing(data, new)[1] & {f"word/charts/chart{i}.xml" for i in (1, 2, 3)}, "图 2" in office.read(new), "还在" in "".join(notes)), ({"word/charts/chart2.xml"}, False, False))

    def test_among_other_shapes(self):
        """In a group, or on a canvas, it cannot go alone; but it can be changed."""
        point = re.search(r"<c:chart\b[^>]*/>", self.para)[0]
        for name in ("wgp", "wpc"):
            data = self.file(self.para.replace(point, f'<x:{name} xmlns:x="http://schemas.microsoft.com/office/word/2010/wordprocessing{"Group" if name == "wgp" else "Canvas"}"><x:graphicFrame>{point}</x:graphicFrame><x:wsp/></x:{name}>'))
            self.no("和别的图、文字框组合在一起，单独删不了，没有动。请用户在 Word 里先取消组合", data, "删图：第 1 张图")
            self.assertEqual(self.one(data, "改图：第 1 张图，换成条形图", words=self.WORD)[0][0], "条形图")

    def test_in_a_part_that_is_locked(self):
        for how in ("contentLocked", "sdtContentLocked"):
            data = self.file(f'<w:sdt><w:sdtPr><w:lock w:val="{how}"/></w:sdtPr><w:sdtContent>{self.para}</w:sdtContent></w:sdt>')
            for line in ("删图：第 1 张图", "改图：第 1 张图，换成条形图"):
                self.no("在锁定的内容控件里，改不了。请用户在 Word 的「开发工具」里先取消锁定", data, line)
        self.assertEqual(self.after(f'<w:sdt><w:sdtPr><w:lock w:val="sdtLocked"/></w:sdtPr><w:sdtContent>{self.para}</w:sdtContent></w:sdt>', "改图：第 1 张图，换成条形图")[0].count("▇"), 1)

    def test_what_is_marked_as_deleted_does_not_count(self):
        data = change(made("docx"), "删图：第 1 张图", track=True)[0]
        self.assertEqual([self.which(data, x) for x in ("第 1 张图", "第 2 张图", "折线图")], [2, 3, 3])
        self.no("没有柱形图。文件里有 2 张图", data, "删图：柱形图")
        self.assertIn("柱形图", changed.text(changed.told("a.docx", made("docx"), data)))

    def test_relations_and_types_with_an_end_tag(self):
        """<Relationship …></Relationship>, as some programs write them."""
        links, types = "word/_rels/document.xml.rels", "[Content_Types].xml"
        its, both = parts_of(made("docx")), lambda x, name: re.sub(rf"<{name}\b([^>]*?)\s*/>", rf"<{name}\1></{name}>", x.decode())
        new = change(with_(made("docx"), {links: both(its[links], "Relationship"), types: both(its[types], "Override")}), "删图：第 1 张图")[0]
        self.whole(new)
        self.assertEqual([("chart1.xml" in x, "chart2.xml" in x) for x in (parts_of(new)[links].decode(), parts_of(new)[types].decode())], [(False, True)] * 2)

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
        whole = self.file(self.group(self.frame), self.moving("90"))  # the group goes with its only chart, and so does its step
        self.assertNotIn("<p:timing", self.after(whole, "删图：第 1 张图"))
        self.assertIn("<p:timing", self.after(self.file(self.group(self.frame + self.SHAPE), self.moving("90")), "删图：第 1 张图"))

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
                                ("pptx", ["改图：第 1 张图，换成条形图，标题：甲"], "第 2 页的柱形图换成条形图「甲」"), ("docx", ["删图：第 3 张图"], "删掉折线图「每月客流」"), ("pptx", ["删图：第 3 张图"], "删掉第 4 页的折线图「每月客流」"),
                                ("docx", ["改图：第 1 张图，数据：一月"], "改柱形图「各店销售额」里的数"), ("xlsx", ["改图：第 1 张图，数据：一月"], "改柱形图「各店销售额」画的格子"),
                                ("pptx", ["改图：第 1 张图，更新数，表：第 1 张"], "改第 2 页的柱形图里的数"), ("pptx", ["改图：第 2 张图，换成条形图，标题：甲", ("改图：第 1 张图，更新数", ROWS)], "改第 2 页的柱形图里的数；第 3 页的饼图「费用构成」换成条形图「甲」"),
                                ("docx", [("改图：第 1 张图，更新数，换成折线图", ROWS)], "柱形图「各店销售额」换成折线图；改折线图「各店销售额」里的数"),
                                ("docx", ["改图：第 1 张图，换成折线图", "删图：第 3 张图"], "柱形图「各店销售额」换成折线图；删掉折线图「每月客流」")):
            self.assertEqual(self.said(kind, *some)[0], ask)
        new, _ = documents.with_cells(Path("a.xlsx"), made("xlsx"), {"B2": "121", "C2": "136"}, "改图：第 1 张图，更新数，换成折线图\n删图：第 3 张图")  # cells too: how many, and which charts
        self.assertEqual(changed.brief(changed.told("a.xlsx", made("xlsx"), new)), "动 2 格；柱形图「各店销售额」换成折线图；删掉折线图「每月客流」")

    def test_the_list(self):
        for kind, some, want in (("docx", ["改图：第 1 张图，换成折线图，标题：走势"], "改了 1 个图表：\n- 图表：柱形图「各店销售额」 → 折线图「走势」"), ("xlsx", ["删图：第 3 张图"], "少了 1 个图表：\n- 图表：删掉了折线图「每月客流」"),
                                 ("pptx", [("改图：第 1 张图，更新数", ROWS)], "改了 1 页，改了 1 个图表：\n- 第 2 页（各店销售额）：柱形图里的数改了：一店 一月 120 → 121、三店 一月 76 → 77；加的：四店；去掉的：二店、三月"),
                                 ("docx", ["改图：第 1 张图，更新数，表：第 4 张"], "改了 1 个图表：\n- 图表：柱形图「各店销售额」里的数改了：一店 一月 120 → 220"),
                                 ("pptx", ["删图：第 2 张图"], "少了 1 个图表：\n- 第 3 页：删掉了饼图「费用构成」"), ("docx", ["删图：第 1 张图", "改图：第 2 张图，标题：甲"], "改了 1 个图表，少了 1 个图表：\n- 图表：饼图「费用构成」 → 饼图「甲」\n- 图表：删掉了柱形图「各店销售额」")):
            self.assertEqual(self.said(kind, *some)[1], want)

    def test_one_that_only_moves(self):
        """Taken out and put in again somewhere else, just as it was."""
        for name, raw, some, want in (("a.xlsx", made("xlsx"), f"删图：第 1 张图\n图表：柱形图，标题：各店销售额，表：销售，位置：A20", "柱形图「各店销售额」换了地方：原来在表「销售」里 F2 处，现在在表「销售」里 A20 处"),
                                      ("a.docx", made("docx"), "删图：第 1 张图\n图表：柱形图，标题：各店销售额，表：第 1 张，位置：文末", "柱形图「各店销售额」换了地方：原来在「各店销售额」下面，现在在「明细」下面")):
            new, _ = documents.with_charts(Path(name), raw, {"charts": some}) if name.endswith("docx") else documents.with_cells(Path(name), raw, None, some)
            self.assertIn(want, changed.brief(changed.to_be(changed.told(name, raw, new))))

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

    def test_the_way_to_a_chart_without_a_title(self):
        """What is advised when a table changes and its chart does not: the chart has a name, or a number."""
        for text, way in (("图表：柱形图", "第 1 张图"), ("图表：柱形图，标题：各店", "「各店」")):
            raw = documents.made(Path("a.docx"), f"{SALES}\n{text}\n", [])
            after = documents.edited(Path("a.docx"), raw, {"old_text": "| 一店 | 120 | 135 | 150 |", "new_text": "| 一店 | 121 | 135 | 150 |"})
            said = "".join(documents.left_behind(raw, after))
            self.assertIn(f"写「改图：{way}，更新数」", said)
            new, _ = documents.with_charts(Path("a.docx"), after, {"charts": re.search("改图：.*?更新数", said)[0]})
            self.assertEqual((shown(charts(new)[0])[2]["一月"]["一店"], documents.left_behind(after, new)), ("121", []))

    def test_a_line_in_the_wrong_place(self):
        """In the new words of a document, or in a new one, it would be a line of text."""
        for line in ("改图：第 1 张图，换成折线图", "- 改图：第 1 张图，更新数", "删图：「各店销售额」"):
            with self.assertRaisesRegex(ValueError, "改图不写在 new_text 里，「.*」在那里只会变成一行字。写在 charts 里：", msg=line):
                documents.with_charts(Path("a.docx"), made("docx"), {"old_text": "明细", "new_text": f"明细\n{line}"})
            with self.assertRaisesRegex(ValueError, "说的是文件里已有的图，新做的文件里还没有图。改已有的那份文件，把这一行写在 charts 里", msg=line):
                documents.made(Path("a.docx"), f"# 甲\n\n{SALES}\n{line}\n", [])
        for line in ("改图：小王，周三前", "删图：小王"):  # of a list of things to do
            self.assertIn(line, office.read(documents.made(Path("a.docx"), f"# 甲\n\n{line}\n", [])))
            self.assertIn(line, office.read(documents.edited(Path("a.docx"), made("docx"), {"old_text": "明细", "new_text": f"明细\n{line}"})))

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
        # openpyxl keeps nothing in the chart but the places of the cells; and it may leave a column out
        bare = re.sub(r"<c:(str|num)Cache>.*?</c:\1Cache>", "", graph(bars(two("销售"))))
        for xml, area in ((bare, "区域：A1:C5」"), (bare.replace("$C$", "$D$"), "区域：A1:D5，数据：一月、三月」")):
            raw = theirs("xlsx", xml)
            new, notes = documents.with_cells(Path("a.xlsx"), raw, {"A5": "四店", "B5": "50", "C5": "51", "D5": "52"})
            self.assertIn(area, "".join(notes))
            again, _ = documents.with_cells(Path("a.xlsx"), new, None, re.search(r"「(改图：.*?)」。", "".join(notes))[1])
            now = shown(charts(again)[0])[2]
            self.assertEqual(({*now}, now["一月"]["四店"]), ({"一月", "三月" if "三月" in area else "二月"}, "50"))
        # a line of words above the head of the table is not taken in
        raw = documents.with_cells(Path("a.xlsx"), made("xlsx"), {"客流!A6": "说明", "客流!A7": "月份", "客流!B7": "人数", "客流!A8": "1月", "客流!B8": "5", "客流!A9": "2月", "客流!B9": "6"}, "改图：每月客流，区域：客流!A7:B9")[0]
        self.assertIn("区域：A7:B10」", "".join(documents.with_cells(Path("a.xlsx"), raw, {"客流!A10": "3月", "客流!B10": "7"})[1]))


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
            for line, why in (("改图：换成折线图", "不知道改哪一张"), ("改图：第 9 张图，换成折线图", "没有第 9 张图"), ("改图：第 1 张图，换成雷达图", "雷达图还画不了"), ("改图：第 1 张图，换成散点图", "换不成散点图"), ("改图：第 1 张图，换成饼图", "饼图只能画一组数"), ("删图：第 1 张图\n删图：雷达图", "没有雷达图")):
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
