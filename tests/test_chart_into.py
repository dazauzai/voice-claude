"""Charts put into Word and PowerPoint files that are there already (office_into.py): where the chart goes, which table it is of, and that nothing else in the file changes."""
from __future__ import annotations

import contextlib
import functools
import re
import time
import unittest
from pathlib import Path
from xml.etree import ElementTree as ET

from tests import test_engine_native as engine
from tests.test_chart_added import book
from tests.test_charts import HEADS, Case, charts, shown
from tests.test_documents import W, p, packed, parts_of, rels, slides
from voiceclaude import changed, documents, office, office_edit, office_into, office_room
from voiceclaude.office_wish import Cannot

WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"
WN = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"
STYLES = (f'<w:styles {W}><w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Arial" w:eastAsia="仿宋"/></w:rPr></w:rPrDefault></w:docDefaults>'
          '<w:style w:type="paragraph" w:default="1" w:styleId="a"><w:name w:val="Normal"/><w:pPr><w:spacing w:line="560" w:lineRule="exact"/><w:ind w:firstLineChars="200"/></w:pPr></w:style>'
          + "".join(f'<w:style w:type="paragraph" w:styleId="{i}"><w:name w:val="{n}"/></w:style>' for i, n in (("t", "Title"), ("1", "heading 1"), ("2", "heading 2"), ("TOC1", "toc 1"))) + "</w:styles>")
PAGE = '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1440" w:right="1800" w:bottom="1440" w:left="1800" w:gutter="0"/><w:cols w:space="425"/></w:sectPr>'
SHOPS = [["门店", "一月", "二月"], ["东店", "120", "135"], ["西店", "95", "88"], ["合计", "215", "223"]]
COSTS = [["项目", "金额（元）"], ["房租", "30,000"], ["人工", "52,000"]]

head = lambda text, n="1": p(text, ppr=f'<w:pStyle w:val="{n}"/>')
bold = lambda text: p(f"<w:r><w:rPr><w:b/></w:rPr><w:t>{text}</w:t></w:r>")
tbl = lambda rows: "<w:tbl><w:tblPr/>" + "".join("<w:tr>" + "".join(f"<w:tc><w:tcPr/>{p(x) if x else '<w:p/>'}</w:tc>" for x in r) + "</w:tr>" for r in rows) + "</w:tbl>"
BODY = (head("一季度报告", "t"), p("三家门店的情况。"), head("一、销售情况"), p("见下表。"), p("表 1 各店销售额"), p("单位：万元"), tbl(SHOPS), p("注：数来自月报。"), p("东店最好。"),
        head("（一）东店", "2"), p("三月做了促销。"), head("二、费用情况"), p("主要是人工。"), tbl(COSTS), head("三、下一步"), p("开一家新店。"), "<w:p/>")


def doc(*body: str, sect: str = PAGE, name: str = "word/document.xml", more: dict[str, str] | None = None, about: str = "") -> bytes:
    """A document as another program may have made it."""
    types = "".join(f'<Override PartName="/{n}" ContentType="{t}"/>' for n, t in ((name, MAIN), ("word/styles.xml", "application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml")))
    return packed({"[Content_Types].xml": '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types"><Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                                          f'<Default Extension="xml" ContentType="application/xml"/>{types}{about}</Types>',
                   "_rels/.rels": rels(rId1=f"officeDocument|{name}"), name: f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n<w:document {W}><w:body>{"".join(body or BODY)}{sect}</w:body></w:document>',
                   f"word/_rels/{name.split('/')[-1]}.rels": rels(rId1="styles|styles.xml"), "word/styles.xml": STYLES} | (more or {}))


def nothing(w):
    raise Cannot("没有这个文件")


def put(data: bytes, line, track: bool = False, copy=nothing) -> tuple[bytes, list[str]]:
    return office_into.charts_into(data, line, copy, track)


def around(data: bytes) -> list[str]:
    """The words of the document, with a mark where the chart is."""
    words = lambda e: "".join(t.text for t in e.iter(WN + "t"))

    def of(e: ET.Element):
        for x in e:
            if x.tag == WN + "p":
                yield "▇" if any(k.tag.endswith("}chart") for k in x.iter()) else words(x)
            elif x.tag == WN + "tbl":
                yield from ("| " + " | ".join(map(words, r.iter(WN + "tc"))) + " |" for r in x.iter(WN + "tr"))
            else:
                yield from of(x)
    its = parts_of(data)
    return [x for x in of(ET.fromstring(its[next(n for n in its if re.fullmatch(r"word/document\d*\.xml", n))])) if x]


class Base(Case):
    made = staticmethod(lambda: doc())

    def beside(self, before: str, after: str, line: str, data: bytes | None = None) -> str:
        """The chart stands between these two lines. Returned: what is told."""
        new, notes = put(data or doc(), line)
        its = around(new)
        i = its.index("▇")
        self.assertEqual((its[i - 1] if i else "", its[i + 1] if i + 1 < len(its) else ""), (before, after), (line, its))
        self.only_put_in(data or doc(), new)
        return notes[0]

    def no(self, why: str, line, data: bytes | None = None) -> None:
        with self.assertRaises((Cannot, office.Unreadable)) as e:
            put(data or self.made(), line)
        self.assertIn(why, str(e.exception))

    def only_put_in(self, before: bytes, after: bytes) -> None:
        """Every part that was there is as it was; those that have to know of the chart have something more in them, and lack nothing."""
        a, b = parts_of(before), parts_of(after)
        self.assertEqual(list(b)[:len(a)], list(a))
        for n in a:
            if a[n] == b[n]:
                continue
            self.assertRegex(n, r"\[Content_Types\]\.xml|word/document\d*\.xml|word/_rels/document\d*\.xml\.rels|ppt/slides/(?:_rels/)?slide\d+\.xml(?:\.rels)?|ppt/(?:_rels/)?presentation\.xml(?:\.rels)?")
            old, new = a[n].decode(), b[n].decode()
            its = r'<w:p xmlns:w=.*?</w:p>|<p:graphicFrame xmlns:p=.*?</p:graphicFrame>|<Override PartName="/\w+/(?:charts|embeddings)/[^>]*>|<Relationship Id="rId\d+" Type="[^"]*/chart"[^>]*>'
            for m in re.findall(r"/ppt/slides/(slide\d+\.xml)", new) if n == "[Content_Types].xml" else ():  # a slide of its own
                its += "" if f"ppt/slides/{m}" in a else f'|<Override PartName="/ppt/slides/{m}"[^>]*>'
            if n == "ppt/_rels/presentation.xml.rels":
                its += "".join(f'|<Relationship Id="rId\\d+" Type="[^"]*/slide" Target="slides/{x[11:]}"/>' for x in b if re.fullmatch(r"ppt/slides/slide\d+\.xml", x) and x not in a)
            elif n == "ppt/presentation.xml":
                its += "".join(f'|<p:sldId id="{i}"[^>]*>' for i in {*re.findall(r'<p:sldId id="(\d+)"', new)} - {*re.findall(r'<p:sldId id="(\d+)"', old)})
            for more in re.findall(its, new, re.S):
                new = new.replace(more, "", 1)
            self.assertEqual(new, old, n)


class IntoWord(Base):
    def test_below_its_table(self):
        said = self.beside("注：数来自月报。", "东店最好。", "图表：柱形图，标题：各店销售额")
        self.assertEqual(said, "加了图表，在「各店销售额」这张表格下面：柱形图「各店销售额（万元）」，横轴是门店：东店、西店；画的是一月、二月。数取自第 1 张表格「各店销售额」。没有画：合计（行）。")
        new, notes = put(doc(), "图表：柱形图，标题：各店销售额")
        self.whole(new)
        self.assertEqual(notes[1:], ["图里的数抄自文件里的表格，以后改了表格，图不会跟着变"])
        root, = charts(new)
        self.assertEqual(shown(root), ("柱形图", "各店销售额（万元）", {"一月": {"东店": "120", "西店": "95"}, "二月": {"东店": "135", "西店": "88"}}))
        self.assertEqual(changed.text(changed.told("报告.docx", doc(), new)), "加了 1 个图表：\n- 图表：加了柱形图「各店销售额（万元）」")

    def test_headings_by_the_name_of_their_style(self):
        """Some programs leave out the level that belongs to it."""
        self.assertEqual([x for x in office.read(doc()).split("\n") if x.startswith("#")], ["# 一季度报告", "# 一、销售情况", "## （一）东店", "# 二、费用情况", "# 三、下一步"])

    def test_where_it_goes(self):
        for place, before, after in (("「一、销售情况」后面", "三月做了促销。", "二、费用情况"), ("「一、销售情况」下面", "东店最好。", "（一）东店"), ("一、销售情况", "东店最好。", "（一）东店"), ("销售情况这一节的末尾", "三月做了促销。", "二、费用情况"),
                                     ("第一节后面", "三月做了促销。", "二、费用情况"), ("在第三部分", "开一家新店。", ""), ("「二、费用情况」前面", "三月做了促销。", "二、费用情况"), ("文末", "开一家新店。", ""), ("文档的最后面", "开一家新店。", ""),
                                     ("开头", "一季度报告", "三家门店的情况。"), ("「主要是人工」后面", "主要是人工。", "| 项目 | 金额（元） |"), ("“见下表”前面", "一、销售情况", "见下表。"), ("表格下面", "注：数来自月报。", "东店最好。"),
                                     ("表格上面", "见下表。", "表 1 各店销售额"), ("「表 1 各店销售额」下面", "注：数来自月报。", "东店最好。"), ("「表 1 各店销售额」前面", "见下表。", "表 1 各店销售额"), ("「房租」后面", "| 人工 | 52,000 |", "三、下一步"),
                                     ("「开一家新店…」后面", "开一家新店。", ""), ("放在「（一）东店」里", "三月做了促销。", "二、费用情况"), ("《三、下一步》下面", "开一家新店。", ""), ("「 二、费用  情况 」的下面", "| 人工 | 52,000 |", "三、下一步")):
            self.beside(before, after, f"图表：柱形图，标题：各店，表：第 1 张，位置：{place}")

    def test_the_place_is_told(self):
        for place, want in (("「一、销售情况」后面", "，在「一、销售情况」这一节的最后："), ("「一、销售情况」下面", "，在「一、销售情况」下面、它的第一个小标题前面："), ("文末", "，在文件的最后："), ("开头", "，在文件的开头："), ("「主要是人工」后面", "，在「主要是人工。」后面："),
                            ("「二、费用情况」前面", "，在「二、费用情况」前面："), ("「东店最好」前面", "，在「东店最好。」前面："), ("表格上面", "，在「各店销售额」这张表格上面：")):
            self.assertIn(want, put(doc(), f"图表：柱形图，表：第 1 张，位置：{place}")[1][0], place)

    def test_where_it_cannot_go(self):
        for place, why in (("第 3 页", "Word 文件里没有页码"), ("「没有这句」后面", "文件里没有「没有这句」。这份文件里有这些标题：「一季度报告」、「一、销售情况」、「（一）东店」、「二、费用情况」、「三、下一步」。"), ("「一」后面", "「一」在文件里有"),
                           ("第八节", "没有第八节")):
            self.no(why, f"图表：柱形图，表：第 1 张，位置：{place}")

    def test_which_table(self):
        two = doc()
        for line, want in (("图表：饼图，标题：费用占比", "金额（元）"), ("图表：柱形图，数据：一月", "一月"), ("图表：柱形图，表：第二张", "金额（元）"), ("图表：柱形图，表：2", "金额（元）"), ("图表：柱形图，表：表 1", "一月"), ("图表：柱形图，表：各店销售额", "一月"),
                           ("图表：柱形图，表：费用情况", "金额（元）"), ("图表：柱形图，表：项目", "金额（元）"), ("图表：柱形图，表：二月", "一月"), ("图表：柱形图，位置：「二、费用情况」后面", "金额（元）"), ("图表：柱形图，位置：「主要是人工」后面", "金额（元）"), ("图表：柱形图，标题：各个项目花了多少", "金额（元）")):
            self.assertIn(want, "".join(shown(charts(put(two, line)[0])[0])[2]) , line)
        self.no("这份 Word 里有 2 张表格，不知道画哪一张：第 1 张「各店销售额」（门店、一月、二月）；第 2 张在「二、费用情况」下面（项目、金额（元））。在「图表：…」后面写清楚，例如「，表：第 1 张」。", "图表：柱形图")
        self.no("没有叫「工资」的表格。这份 Word 里有：第 1 张「各店销售额」", "图表：柱形图，表：工资")
        self.no("这份 Word 里没有带数的表格", "图表：柱形图", doc(p("一句话。"), tbl([["姓名", "电话"], ["甲", "无"]])))

    def test_too_much_is_told(self):
        many = "| 店 | 数 |\n|---|---|\n" + "".join(f"| 第 {i} 家分店 | {i} |\n" for i in range(1, 91))
        for data in (doc(), deck()):
            self.assertIn("有 90 根柱子，挤在一起看不清", put(data, f"{many}图表：柱形图，位置：{'文末' if b'word/document' in data else '第 3 页后面新开一页'}")[1][0])

    def test_a_table_as_people_make_them(self):
        """A title over all of it, two rows of names, empty rows, a unit beside the title."""
        rows = [["各店销售额（单位：万元）", "", "", "", ""], ["门店", "一月", "", "二月", ""], ["", "销售额", "成本", "销售额", "成本"], ["", "", "", "", ""], ["东店", "12", "7", "13", "8"], ["西店", "9", "5", "8", "6"]]
        new, notes = put(doc(tbl(rows)), "图表：柱形图，数据：一月 销售额、二月 销售额")
        self.assertEqual(shown(charts(new)[0]), ("柱形图", "各店销售额（万元）", {"一月 销售额": {"东店": "12", "西店": "9"}, "二月 销售额": {"东店": "13", "西店": "8"}}))

    def test_numbers_that_come_along(self):
        for asked in (f"{HEADS}图表：柱形图，标题：各店人数，位置：文末", f"图表：柱形图，标题：各店人数，位置：文末\n{HEADS}", [f"{HEADS}\n图表：柱形图，标题：各店人数，位置：文末"],
                      {"类型": "柱形图", "标题": "各店人数", "数据": [["店", "人数"], ["甲", 12], ["乙", 9]], "位置": "文末"}, {"type": "bar", "title": "各店人数", "data": [{"店": "甲", "人数": 12}, {"店": "乙", "人数": 9.0}], "position": "文末"},
                      '[{"类型": "柱形图", "标题": "各店人数", "表格": "| 店 | 人数 |\\n|---|---|\\n| 甲 | 12 |\\n| 乙 | 9 |", "位置": "文末"}]'):
            new, notes = put(doc(), asked)
            self.assertEqual((shown(charts(new)[0]), around(new)[-1]), (("柱形图", "各店人数", {"人数": {"甲": "12", "乙": "9"}}), "▇"), asked)
            self.assertEqual(notes, ["加了图表，在文件的最后：柱形图「各店人数」，横轴是店：甲、乙；画的是人数。"])
        self.no("要放在哪里？写「位置：「标题或者那段话里的几个字」后面」，或者「位置：文末」。这份文件里有这些标题", f"{HEADS}图表：柱形图")

    def test_several_at_once(self):
        new, notes = put(doc(), ["图表：柱形图，标题：各店销售额", "图表：饼图，标题：费用占比", f"{HEADS}图表：条形图，标题：人数，位置：文末", "图表：折线图，标题：各店销售额走势"])
        self.whole(new)
        self.only_put_in(doc(), new)
        self.assertEqual([shown(x)[1] for x in charts(new)], ["各店销售额（万元）", "费用占比", "人数", "各店销售额走势（万元）"])
        its = [x for x in office.read(new).split("\n") if x.startswith("图表：")]
        self.assertEqual([re.search("标题：(.+?)(?:（|，|$)", x)[1] for x in its], ["各店销售额", "各店销售额走势", "费用占比", "人数"])  # (two at one place: in the order in which they were asked for)
        ids = re.findall(r'<wp:docPr id="(\d+)"', parts_of(new)["word/document.xml"].decode())
        self.assertEqual(len(set(ids)), 4)

    def test_which_table_comes_along_with_which_line(self):
        a, b, line = "| 店 | 数 |\n|---|---|\n| 甲 | 1 |", "| 店 | 数 |\n|---|---|\n| 乙 | 2 |", "图表：饼图"
        for asked, want in ((f"{a}\n{line}", "甲"), (f"{line}\n{a}", "甲"), (f"{line}\n{line}", "--"), (f"{a}\n{line}\n{line}", "甲甲"), (f"{a}\n{line}\n{b}\n{line}", "甲乙"), (f"{line}\n{a}\n\n{line}\n{b}", "甲乙"),
                            ([a, line], "甲"), ([f"{a}\n{line}", line], "甲-"), ([line, f"{a}\n{line}"], "-甲"), ([a, {"类型": "饼图"}, line], "甲甲"), ([{"类型": "饼图", "数据": a}, line], "甲-")):
            self.assertEqual("".join(rows[1][0] if rows else "-" for _, rows in office_into.asked(asked)), want, asked)

    def test_all_tables_first_or_all_lines_first(self):
        """Which one belongs to which line is not guessed."""
        a, b = "| 店 | 数 |\n|---|---|\n| 甲 | 1 |", "| 店 | 数 |\n|---|---|\n| 乙 | 2 |"
        for some in ([a, b, "图表：饼图，标题：甲", "图表：饼图，标题：乙"], ["图表：饼图，标题：甲", "图表：饼图，标题：乙", a, b], ["图表：饼图，标题：甲", a, "图表：饼图，标题：乙"], [a, a, "图表：饼图"]):
            for asked in (some, "\n\n".join(some)):
                self.no("分不清哪张表格是哪张图的。先写一张表格，紧接着写它的那一行「图表：…」，再写下一张", asked)

    def test_numbers_as_other_programs_write_them(self):
        """Names and values in lists of their own, as for Chart.js or ECharts."""
        want = {"甲": "12", "乙": "9"}
        for asked in ({"labels": ["甲", "乙"], "values": [12, 9]}, {"x": ["甲", "乙"], "y": [12, 9]}, {"headers": ["店", "人数"], "rows": [["甲", 12], ["乙", 9]]}, {"数据": {"甲": 12, "乙": 9}}, {"data": [["甲", 12], ["乙", 9]]},
                      {"data": {"labels": ["甲", "乙"], "datasets": [{"label": "人数", "data": [12, 9]}]}}, {"xAxis": {"type": "category", "data": ["甲", "乙"]}, "yAxis": {"type": "value"}, "series": [{"name": "人数", "type": "bar", "data": [12, 9]}]},
                      {"series": [{"type": "bar", "data": [{"name": "甲", "value": 12}, {"name": "乙", "value": 9}]}]}):
            new, _ = put(doc(), {"类型": "柱形图", "标题": "人数", **asked, "位置": "文末"})
            self.assertEqual(shown(charts(new)[0]), ("柱形图", "人数", {"人数": want}), asked)
        two, _ = put(doc(), {"type": "bar", "title": "对比", "data": {"labels": ["甲", "乙"], "datasets": [{"label": "人数", "data": [12, 9]}, {"label": "面积", "data": [30, 18]}]}, "position": "文末"})
        self.assertEqual(shown(charts(two)[0])[2], {"人数": want, "面积": {"甲": "30", "乙": "18"}})
        pie, _ = put(doc(), {"type": "饼图", "title": "费用占比", "data": [["房租", 30], ["人工", 52]], "position": "文末"})  # no per cents that lack something
        self.assertEqual(shown(charts(pie)[0])[2], {"数值": {"房租": "30", "人工": "52"}})
        for asked, why in (({"rows": [[1, 2, 3], [4, 5, 6]]}, "带来的表格没有列名：第一行「1、2、3」是数"), ({"labels": ["甲", "乙"], "datasets": [{"data": [1, 2]}, {"data": [3, 4]}]}, "有 2 组数，没有写各叫什么"), ({"values": [12, 9]}, "只有数，没有说各是谁的"), ({"labels": ["甲"], "values": [12, 9]}, "有 1 个名字，数却有 2 个，对不上"), ("图表：柱形图，标题：客流，甲店 7，乙店 9，位置：文末", "「甲店 7，乙店 9」是数，写在这一行里画不了。把数写成表格"),
                           ("图表：柱形图，甲店：7，乙店：9，位置：文末", "「甲店：7，乙店：9」是数，写在这一行里画不了")):
            self.no(why, asked if isinstance(asked, str) else {"类型": "柱形图", "标题": "人数", **asked, "位置": "文末"})

    def test_the_table_that_stands_at_that_place(self):
        """With a title that is not what it is called; and 表二 is the one that has this name, not the second."""
        for title in ("一月费用占比", "各店费用"):
            self.assertIn("数取自第 2 张表格", put(doc(), f"图表：柱形图，标题：{title}，位置：「二、费用情况」后面")[1][0])
        data = doc(tbl([["编制", "审核"], ["12", "9"]]), p("表一 各店人数"), tbl([["门店", "人数"], ["东店", "12"], ["西店", "9"]]), p("表二 各店面积"), tbl([["门店", "面积"], ["东店", "300"], ["西店", "180"]]))
        for said, want in (("表二", "面积"), ("表 2", "面积"), ("表2", "面积"), ("表 2 各店面积", "面积"), ("第 3 张「各店面积」", "面积"), ("第 2 张", "人数"), ("2", "人数"), ("表一", "人数")):
            for key in ("表", "表格"):
                self.assertEqual([*shown(charts(put(data, f"图表：柱形图，标题：对比，{key}：{said}")[0])[0])[2]], [want], said)
        self.assertEqual([*shown(charts(put(data, {"type": "柱形图", "table": 2, "title": "对比"})[0])[0])[2]], ["人数"])
        self.no("没有叫「表 7」的表格", "图表：柱形图，表：表 7", data)

    def test_the_words_of_a_place(self):
        """However it is put; what says nothing that is known is asked about, not passed over."""
        before, after = ("| 人工 | 52,000 |", "三、下一步"), ("三月做了促销。", "二、费用情况")
        for place, want in (("「三、下一步」前面。", before), ("「三、下一步」前边", before), ("「三、下一步」之上", before), ("「三、下一步」之前插入", before), ("before 「三、下一步」", before), ("after 「二、费用情况」", before), ("「二、费用情况」和「三、下一步」之间", before),
                            ("「二、费用情况」后面、「三、下一步」前面", before), ("「二、费用情况」后面，「三、下一步」前面", before), ("「一、销售情况」后面。", after), ("“「一、销售情况」后面”", after), ("「一、销售情况」后边", after), ('"文末"', ("开一家新店。", "")),
                            ("「一、销售情况」开头", ("一、销售情况", "见下表。")), ("标题下面", ("一季度报告", "三家门店的情况。")), ("第二部分的第一张表格下面", before), ("二、费用情况里的第 1 张表格前面", ("主要是人工。", "| 项目 | 金额（元） |")), ("最后一张表格下面", before),
                            ("最后一节后面", ("开一家新店。", "")), ("最后一段前面", ("三、下一步", "开一家新店。")), ("第一段后面", ("三家门店的情况。", "一、销售情况")), ("第二节前面", after)):
            self.beside(*want, f"图表：柱形图，标题：各店，表：第 1 张，位置：{place}")
        self.assertIn("在标题「一季度报告」下面", put(doc(), "图表：柱形图，表：第 1 张，位置：标题下面")[1][0])
        for place, why in (("「三、下一步」左下角斜着", "没看懂「「三、下一步」左下角斜着」是哪里"), ("「一、销售情况」和「三、下一步」之间", "不是挨着的"), ("第九段后面", "没有第九段")):
            self.no(why, f"图表：柱形图，表：第 1 张，位置：{place}")
        self.beside("| 人工 | 52,000 |", "三、下一步", "图表：柱形图，放在「二、费用情况」后面，标题：各店，表：第 1 张")
        self.assertEqual(shown(charts(put(doc(), "图表：柱形图，表：第 1 张，位置：文末 标题：「对比」")[0])[0])[1], "对比（万元）")

    def test_sections_in_sections(self):
        data = doc(head("第一章 总则"), head("第一节 目的", "2"), p("甲。"), head("第二节 范围", "2"), p("乙。"), head("第二章 考勤"), p("丙。"), head("（一）小结", "2"), p("丁。"), head("第三章 薪酬"), p("戊。"), head("（一）小结", "2"), p("己。"))
        for place, want in (("第二节后面", ("乙。", "第二章 考勤")), ("第二章后面", ("丁。", "第三章 薪酬")), ("第二章的开头", ("第二章 考勤", "丙。")), ("第一章的第二节后面", ("乙。", "第二章 考勤")), ("「第三章 薪酬」的「（一）小结」后面", ("己。", "")), ("「第二章 考勤」的小结后面", ("丁。", "第三章 薪酬"))):
            self.beside(*want, f"{HEADS}图表：柱形图，位置：{place}", data)
        for place, why in (("第三节后面", "没有第三节"), ("「（一）小结」后面", "「（一）小结」在文件里有 2 处，不知道放在哪一处")):
            self.no(why, f"{HEADS}图表：柱形图，位置：{place}", data)

    def test_years_as_names(self):
        """A second row of names is one of names when it says 2023, 2024 or 1月."""
        for a, b in (("2023", "2024"), ("2023年", "2024年"), ("1月", "2月")):
            new, _ = put(doc(tbl([["门店", "销售额", ""], ["", a, b], ["东店", "120", "135"], ["西店", "95", "88"]])), "图表：柱形图，标题：各店")
            self.assertEqual(shown(charts(new)[0])[2], {f"销售额 {a}": {"东店": "120", "西店": "95"}, f"销售额 {b}": {"东店": "135", "西店": "88"}})

    def test_a_first_row_that_says_what_it_is(self):
        new, _ = put(doc(tbl([["各店销售情况", "单位：万元", ""], ["门店", "一月", "二月"], ["东店", "120", "135"], ["西店", "95", "88"]])), "图表：柱形图，标题：对比")
        self.assertEqual(shown(charts(new)[0]), ("柱形图", "对比（万元）", {"一月": {"东店": "120", "西店": "95"}, "二月": {"东店": "135", "西店": "88"}}))

    def test_names_below_their_tables(self):
        data = doc(head("一、经营情况"), tbl(SHOPS), p("表 1 各店销售额"), tbl(COSTS), p("表 2 各项费用"), p("以上。"))
        for line, want in (("图表：柱形图，标题：各店销售额", ("表 1 各店销售额", "| 项目 | 金额（元） |")), ("图表：柱形图，表：表 1", ("表 1 各店销售额", "| 项目 | 金额（元） |")), ("图表：柱形图，表：表 2", ("表 2 各项费用", "以上。"))):
            self.beside(*want, line, data)
        for notes in (("注：数据为含税口径。", "数据来源：财务部"), ("注1：数据为含税口径。", "注2：东店三月装修。")):
            self.beside(notes[1], "以上。", "图表：柱形图", doc(tbl(SHOPS), *map(p, notes), p("以上。")))

    def test_what_is_not_part_of_a_cell(self):
        """The marks that reading puts there for a model: a comment, a heading, a number of a list."""
        cell = lambda x: f'<w:commentRangeStart w:id="0"/><w:r><w:t>{x}</w:t></w:r><w:commentRangeEnd w:id="0"/><w:r><w:commentReference w:id="0"/></w:r>'
        rows = [["门店", "一月"], ["东店", "120"], ["西店", "95"]]
        table = tbl(rows).replace(p("东店"), p(cell("东店"))).replace(p("西店"), head("西店", "2")).replace(p("一月"), p(cell("一月")))
        said = rels(rId1="styles|styles.xml", rId2="comments|comments.xml")
        more = {"word/_rels/document.xml.rels": said, "word/comments.xml": f'<w:comments {W}><w:comment w:id="0" w:author="甲"><w:p><w:r><w:t>核对过</w:t></w:r></w:p></w:comment></w:comments>'}
        data = doc(table, about='<Override PartName="/word/comments.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.comments+xml"/>', more=more)
        self.assertIn("[批注", office.read(data))
        self.assertEqual(shown(charts(put(data, "图表：柱形图")[0])[0])[2], {"一月": {"东店": "120", "西店": "95"}})

    def test_one_heading_made_by_hand(self):
        """Among others that have a style: the one whose number is missing."""
        data = doc(head("一、概况"), p("平稳。"), bold("二、销售情况"), p("比上月好。"), tbl(SHOPS), head("三、费用情况"), p("费用如下。"))
        self.beside("平稳。", "二、销售情况", "图表：柱形图，位置：「一、概况」后面", data)
        self.beside("| 合计 | 215 | 223 |", "三、费用情况", "图表：柱形图，位置：「二、销售情况」后面", data)

    def test_not_inside_a_field(self):
        """A table of figures, a chart of which would go when Word makes it anew."""
        mark = lambda kind: f'<w:r><w:fldChar w:fldCharType="{kind}"/></w:r>'
        data = doc(p(mark("begin") + '<w:r><w:instrText> TOC \\o "1-3" </w:instrText></w:r>' + mark("separate") + "<w:r><w:t>一、销售 1</w:t></w:r>"), p("二、费用 2"), p("<w:r><w:t>三、人员 3</w:t></w:r>" + mark("end")), head("一、销售"), tbl(SHOPS), p("以上。"))
        for place in ("「二、费用 2」后面", "「一、销售 1」后面"):
            self.beside("三、人员 3", "一、销售", f"图表：柱形图，位置：{place}", data)

    def test_the_break_goes_behind_it(self):
        """A section or a page that ends with the paragraph before the chart: the chart belongs to it still."""
        page = '<w:p><w:r><w:t>注：含税。</w:t></w:r><w:r><w:br w:type="page"/></w:r></w:p>'
        section = p("注：含税。", ppr=PAGE.replace("<w:sectPr>", '<w:sectPr><w:type w:val="nextPage"/>'))
        for end, mark in ((page, 'w:type="page"'), (section, "nextPage")):
            data = doc(p("如下表。"), tbl(SHOPS), end, p("附表。"))
            xml = parts_of(put(data, "图表：柱形图")[0])["word/document.xml"].decode()
            its, = (x for x in re.findall(r"<w:p[ >].*?</w:p>", xml, re.S) if "<c:chart" in x)
            self.assertEqual((xml.count(mark), mark in its), (1, True))
            ET.fromstring(xml)
            marked, notes = put(data, "图表：柱形图", track=True)  # a change of theirs is not to be hidden in one that can be refused
            self.assertIn("前面那一段的末尾就换页，图在下一页", " ".join(notes))
            self.assertLess(parts_of(marked)["word/document.xml"].decode().index(mark), parts_of(marked)["word/document.xml"].decode().index("<c:chart"))

    def test_files_with_a_rule(self):
        rule = lambda x: {"word/_rels/document.xml.rels": rels(rId1="styles|styles.xml", rId2="settings|settings.xml"), "word/settings.xml": f"<w:settings {W}>{x}</w:settings>"}
        self.no("设了修改密码", "图表：柱形图，表：第 1 张", doc(more=rule('<w:writeProtection w:hash="x" w:salt="y"/>')))
        new, _ = put(doc(more=rule('<w:documentProtection w:edit="trackedChanges" w:enforcement="1"/>')), "图表：柱形图，表：第 1 张")
        self.assertRegex(parts_of(new)["word/document.xml"].decode(), r"<w:ins [^>]*>(?:(?!</w:ins>).)*<c:chart")

    def test_one_that_cannot_be_drawn_spoils_none(self):
        self.no("「图表：饼图，数据：利润」：", ["图表：柱形图，标题：各店销售额", "图表：饼图，数据：利润"])
        self.no("没看出要画哪种图", "图表：好看一点")
        self.no("要画什么图？", "")

    def test_how_large(self):
        """No wider than the text, a column of it, a page that lies; no higher than a page."""
        size = lambda data: tuple(round(int(e.get(k)) / 914400, 2) for e in ET.fromstring(parts_of(put(data, "图表：柱形图，表：第 1 张")[0])["word/document.xml"]).iter(WP + "extent") for k in ("cx", "cy"))
        self.assertEqual(size(doc())[0], 5.77)
        cols = lambda x: PAGE.replace('<w:cols w:space="425"/>', x)
        self.assertEqual(size(doc(sect=cols('<w:cols w:num="2" w:space="425"/>')))[0], 2.74)
        self.assertEqual(size(doc(sect=cols('<w:cols w:num="2" w:equalWidth="0"><w:col w:w="2880" w:space="200"/><w:col w:w="5000"/></w:cols>')))[0], 2.0)
        self.assertEqual(size(doc(sect=PAGE.replace('w:w="11906" w:h="16838"', 'w:w="16838" w:h="5000"')))[1], 1.8)
        many = tbl([["店", "数"], *([f"第{i}家店", str(i + 3)] for i in range(40))])
        self.assertEqual(size(doc(many, p("后面。")))[0], 5.77)
        self.assertEqual(size(doc(p("x", ppr=PAGE.replace("11906", "8000")), many, sect=PAGE))[0], 5.77)  # the section that it stands in, not the one before
        self.assertEqual(size(doc(many, p("x", ppr=PAGE.replace("11906", "8000")), sect=PAGE))[0], 3.06)
        self.assertEqual(size(doc(sect=""))[0], 5.76)

    def test_a_paragraph_of_its_own(self):
        """The lines of the text have a fixed height here: without its own spacing nothing but a strip of the chart is seen."""
        root = ET.fromstring(parts_of(put(doc(), "图表：柱形图，表：第 1 张")[0])["word/document.xml"])
        own = next(e for e in root.iter(WN + "p") if e.find(f".//{WP}inline") is not None)
        its = {e.tag[len(WN):]: {k[len(WN):]: v for k, v in e.attrib.items()} for e in own.find(WN + "pPr")}
        self.assertEqual(its, {"spacing": {"before": "120", "after": "120", "line": "240", "lineRule": "auto"}, "ind": {"left": "0", "right": "0", "firstLineChars": "0", "firstLine": "0"}, "jc": {"val": "center"}})

    def test_ids_that_are_taken(self):
        drawn = lambda n: f'<w:p><w:r><w:drawing><wp:inline xmlns:wp="{WP[1:-1]}"><wp:docPr id="{n}" name="图"/></wp:inline></w:drawing></w:r></w:p>'
        for taken, want in ((7, "8"), (2147483640, "1")):
            new, _ = put(doc(drawn(taken), *BODY, more={"word/header1.xml": f'<w:hdr {W}>{drawn(5)}</w:hdr>'}, about='<Override PartName="/word/header1.xml" ContentType="x"/>'), "图表：柱形图，表：第 1 张")
            self.assertEqual(re.findall(r'docPr id="(\d+)" name="&', parts_of(new)["word/document.xml"].decode()), [want])

    def test_held_by_something(self):
        """After the box that it is the last thing of, inside of one that goes on; into none that is locked."""
        box = lambda inner, props="": f"<w:sdt><w:sdtPr>{props}</w:sdtPr><w:sdtContent>{inner}</w:sdtContent></w:sdt>"
        up = lambda data: [e.tag[len(WN):] for e in ET.fromstring(parts_of(data)["word/document.xml"]).iter() if any(k.tag == WN + "p" and k.find(f".//{WP}inline") is not None for k in e)]
        new, _ = put(doc(p("前。"), box(tbl(SHOPS), '<w:lock w:val="sdtLocked"/>'), p("后。")), "图表：柱形图")
        self.assertEqual((up(new), around(new)[-2:]), (["body"], ["▇", "后。"]))
        new, _ = put(doc(p("前。"), box(tbl(SHOPS) + p("里面。")), p("后。")), "图表：柱形图")
        self.assertEqual((up(new), around(new)[-3:]), (["sdtContent"], ["▇", "里面。", "后。"]))
        self.no("锁住的内容控件", "图表：柱形图", doc(box(tbl(SHOPS) + p("里面。"), '<w:lock w:val="sdtContentLocked"/>')))

    def test_the_end_of_it_all(self):
        """Before the last sectPr, also when the document ends with a table or with nothing."""
        self.beside("| 人工 | 52,000 |", "", "图表：柱形图", doc(tbl(COSTS)))
        self.beside("| 人工 | 52,000 |", "", "图表：柱形图，位置：文末", doc(tbl(COSTS), "<w:p/>", '<w:p><w:r><w:br w:type="page"/></w:r></w:p>'))
        self.assertEqual(around(put(doc(sect=PAGE, *["<w:p/>"]), f"{HEADS}图表：柱形图，位置：文末")[0]), ["▇"])
        self.assertEqual(around(put(packed(parts_of(doc()) | {"word/document.xml": f"<w:document {W}><w:body/></w:document>".encode()}), f"{HEADS}图表：柱形图，位置：文末")[0]), ["▇"])

    def test_headings_that_only_look_like_ones(self):
        """Bold or numbered lines, in a document without a single style."""
        data = doc(bold("经营月报"), p("说明。"), p("一、收入"), p("收入多了。"), p("（一）线上"), p("线上最多。"), p("二、支出"), p("支出少了，其中："), tbl(COSTS), p("三、下月"), p("继续。"))
        self.beside("线上最多。", "二、支出", "图表：饼图，位置：「一、收入」后面", data)
        self.beside("| 人工 | 52,000 |", "三、下月", "图表：饼图，位置：第二部分后面", data)
        self.beside("支出少了，其中：", "| 项目 | 金额（元） |", "图表：饼图，位置：「支出少了，其中：」后面，标题：支出", data)

    def test_the_number_of_a_heading(self):
        """第二节 is the one that has this number, not the second one there is."""
        body = (head("前言"), p("甲"), head("一、销售情况"), tbl(SHOPS), head("二、费用情况"), p("主要是人工。"), head("三、下一步"), p("乙"))
        self.beside("主要是人工。", "三、下一步", "图表：柱形图，位置：第二节后面", doc(*body))
        self.beside("| 合计 | 215 | 223 |", "费用情况", "图表：柱形图，位置：第二节后面", doc(*(re.sub("[一二三]、", "", x) for x in body)))

    def test_the_table_of_contents_is_none_of_it(self):
        data = doc(p("一、销售情况\t2", ppr='<w:pStyle w:val="TOC1"/>'), p("二、费用情况\t3", ppr='<w:pStyle w:val="TOC1"/>'), *BODY)
        self.beside("| 人工 | 52,000 |", "三、下一步", "图表：饼图，标题：费用，位置：「二、费用情况」后面", data)

    def test_marked_as_a_change(self):
        new, _ = put(doc(), "图表：柱形图，表：第 1 张", True)
        root = ET.fromstring(parts_of(new)["word/document.xml"])
        own = next(e for e in root.iter(WN + "p") if e.find(f".//{WP}inline") is not None)
        its = [own.find(f"{WN}pPr/{WN}rPr/{WN}ins"), own.find(f"{WN}ins")]
        self.assertEqual([e.get(WN + "author") for e in its], [office_edit.AUTHOR] * 2)
        self.assertEqual(len({e.get(WN + "id") for e in its}), 2)
        self.only_put_in(doc(), new)

    def test_its_colours_and_letters(self):
        plain = parts_of(put(doc(), "图表：柱形图，表：第 1 张")[0])["word/charts/chart1.xml"].decode()
        self.assertIn('<a:latin typeface="Arial"/><a:ea typeface="仿宋"/>', plain)
        self.assertNotIn("schemeClr", plain)
        with_theme = packed(parts_of(doc()) | {"word/_rels/document.xml.rels": rels(rId1="styles|styles.xml", rId2="theme|theme/theme1.xml"), "word/theme/theme1.xml": "<a/>"})
        self.assertIn('<a:schemeClr val="accent1"', parts_of(put(with_theme, "图表：柱形图，表：第 1 张")[0])["word/charts/chart1.xml"].decode())

    def test_other_names_inside(self):
        """The main part may be called otherwise, and there may be charts, workbooks and relations already."""
        data = doc(name="word/document2.xml", more={"word/charts/chart1.xml": "<x/>", "word/embeddings/Microsoft_Excel_Worksheet1.xlsx": "PK"}, about='<Default Extension="xlsx" ContentType="application/x"/>')
        new, _ = put(data, "图表：柱形图，表：第 1 张")
        its = parts_of(new)
        self.assertIn("word/charts/chart2.xml", its)
        self.assertIn('PartName="/word/embeddings/Microsoft_Excel_Worksheet2.xlsx"', its["[Content_Types].xml"].decode())
        self.assertIn('Id="rId2"', its["word/_rels/document2.xml.rels"].decode())

    def test_files_that_stay_as_they_are(self):
        settings = lambda x: {"word/_rels/document.xml.rels": rels(rId1="styles|styles.xml", rId2="settings|settings.xml"), "word/settings.xml": f"<w:settings {W}>{x}</w:settings>"}
        self.no("设了「限制编辑」", "图表：柱形图，表：第 1 张", doc(more=settings('<w:documentProtection w:edit="readOnly" w:enforcement="1"/>')))
        for fine in ('<w:documentProtection w:edit="readOnly" w:enforcement="0"/>', '<w:documentProtection w:edit="trackedChanges" w:enforcement="1"/>', ""):
            put(doc(more=settings(fine)), "图表：柱形图，表：第 1 张")
        self.no("严格 Open XML", "图表：柱形图", packed(parts_of(doc()) | {"word/document.xml": '<w:document xmlns:w="http://purl.oclc.org/ooxml/wordprocessingml/main"><w:body/></w:document>'}))
        self.no("有数字签名", "图表：柱形图", packed(parts_of(doc()) | {"_xmlsignatures/sig1.xml": "<x/>"}))
        self.no("文件坏了", "图表：柱形图", packed(parts_of(doc()) | {"word/document.xml": f"<w:document {W}><w:body><w:p></w:body></w:document>"}))
        self.no("", "图表：柱形图", b"not a document")


MD = ("# 一季度汇报\n三家门店\n\n## 总体情况\n- 三家都有增长\n- 东店最快\n\n## 各店销售额\n| 门店 | 一月 | 二月 |\n|---|---|---|\n| 东店 | 120 | 135 |\n| 西店 | 95 | 88 |\n| 合计 | 215 | 223 |\n\n"
      "## 说明\n" + "- 这一页写满了字，一行接着一行，没有地方再放别的东西，除非另外开一页来放它们\n" * 9 + "\n## 费用\n| 项目 | 金额（元） |\n|---|---|\n| 房租 | 30000 |\n| 人工 | 52000 |\n")
P_ = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
A_ = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


_made = functools.lru_cache(maxsize=None)(lambda md: documents.made(Path("a.pptx"), md))  # (the time is in it)


def deck(md: str = MD, **parts) -> bytes:
    """Slides of our own; parts: slide3=lambda xml: xml.replace(…)"""
    its = parts_of(_made(md))
    for name, change in parts.items():
        part = f"ppt/{'slides/' if re.fullmatch(r'slide[0-9]+', name) else 'slideLayouts/' if name.startswith('slideLayout') else 'slideMasters/' if name.startswith('slideMaster') else ''}{name}.xml"
        old = its[part].decode()
        its[part] = change(old).encode()
        assert its[part].decode() != old, name
    return packed(its)


def boxes(data: bytes, n: int) -> tuple[list[tuple[float, float, float, float]], list[ET.Element]]:
    """Where the charts of a slide stand, in inches, and its shapes."""
    root = ET.fromstring(parts_of(data)[f"ppt/slides/slide{n}.xml"])
    out = []
    for f in root.iter(P_ + "graphicFrame"):
        if any(e.tag.endswith("}chart") for e in f.iter()):
            off, ext = f.find(f"{P_}xfrm/{A_}off"), f.find(f"{P_}xfrm/{A_}ext")
            x, y, w, h = (int(v) / 914400 for v in (off.get("x"), off.get("y"), ext.get("cx"), ext.get("cy")))
            out.append((x, y, x + w, y + h))
    return out, [*root.find(f"{P_}cSld/{P_}spTree")]


def in_order(data: bytes) -> list[str]:
    """The slides, in their order, by what is on them."""
    return [re.sub(r"^## 第 \d+ 页：?", "", x[0]) + ("▇" if any(y.startswith("图表：") for y in x) else "") for x in (part.split("\n") for part in re.split(r"(?=^## 第)", office.read(data), flags=re.M)) if x[0].startswith("## 第")]


class IntoSlides(Base):
    made = staticmethod(lambda: deck())

    def test_beside_its_table(self):
        new, notes = put(deck(), "图表：柱形图，标题：各店一季度")
        self.whole(new)
        self.only_put_in(deck(), new)
        self.assertEqual(notes, ["加了图表，在第 3 页下面：柱形图「各店一季度」，横轴是门店：东店、西店；画的是一月、二月。数取自第 3 页的表格。没有画：合计（行）。", "图里的数抄自文件里的表格，以后改了表格，图不会跟着变"])
        (box,), _ = boxes(new, 3)
        self.assertGreater(box[1], 1.55 + 4 * 0.4)  # below the four rows
        self.assertLess(box[3], 7.0)
        self.assertEqual(shown(charts(new)[0]), ("柱形图", "各店一季度", {"一月": {"东店": "120", "西店": "95"}, "二月": {"东店": "135", "西店": "88"}}))
        self.assertEqual(changed.text(changed.told("a.pptx", deck(), new)), "加了 1 个图表：\n- 图表：在第 3 页加了柱形图「各店一季度」")

    def test_which_slide(self):
        for place, page in (("第 2 页", 2), ("第二页", 2), ("在第2张幻灯片", 2), ("2", 2), ("P2", 2), ("第 2 页右边", 2), ("「总体情况」", 2), ("总体情况那一页", 2), ("“东店最快”那页", 2), ("总体情况", 2), ("讲总体情况的那页", 2), ("第 2 页中间", 2), ("封面", 1), ("最后一页", 5), ("倒数第四页", 2), ("倒数第 1 页", 5), ("第 5 页的下面", 5), ("第 2 页空白的地方", 2),
                            ("第 2 页的空白处", 2)):
            new, notes = put(deck(), f"{HEADS}图表：柱形图，标题：人数，位置：{place}")
            self.assertRegex(notes[0], f"^加了图表，在第 {page} 页", place)
            self.assertEqual(len(boxes(new, page)[0]), 1)
            self.only_put_in(deck(), new)

    def test_the_side(self):
        """As it is asked for, when there is room on that side; else where there is, and that is told."""
        for place, want in (("第 2 页右边", "在第 2 页右边："), ("第 2 页下面", "在第 2 页下面："), ("第 3 页表格下面", "在第 3 页下面："), ("第 3 页表格的右边", "在第 3 页右边："), ("第 3 页的上面", "在第 3 页下面（上面没有空的地方）："), ("第 3 页上面", "在第 3 页下面：")):
            self.assertIn(want, put(deck(), f"{HEADS}图表：饼图，标题：人数，位置：{place}")[1][0], place)
        for place in ("表格下面", "表格后面", "表格旁边", "这张表的下面", "后面", "中间", "表格所在的那页", "第 1 张表格下面", "第一张表旁边"):
            self.assertIn("在第 3 页下面：", put(deck(), f"图表：柱形图，标题：各店销售额，位置：{place}")[1][0], place)
        self.assertIn("在第 5 页下面：", put(deck(), "图表：柱形图，表：第 1 张，位置：第 2 张表格下面")[1][0])
        self.assertIn("在第 2 页右边：", put(deck(), "图表：柱形图，表：第 1 张，位置：第 2 张幻灯片")[1][0])
        self.no("没有第 3 张表格：文件里一共 2 张。", "图表：柱形图，表：第 1 张，位置：第 3 张表格下面")

    def test_nothing_is_covered(self):
        for n, line in ((2, f"{HEADS}图表：柱形图，位置：第 2 页"), (3, "图表：柱形图，表：第 1 张"), (5, "图表：饼图，标题：费用占比")):
            new, _ = put(deck(), line)
            s = office_into._Deck(deck(), nothing).slides[n - 1]
            (b,), _ = boxes(new, n)
            for e in s.page.its:
                if (r := s.page.reach(e)) is not None:
                    self.assertFalse(b[0] < r[2] and b[2] > r[0] and b[1] < r[3] and b[3] > r[1], (n, b, r, office_room.words(e)))

    def test_which_slide_in_other_words(self):
        """With its title behind the number, which may have 前 or 后 in it; between two; in English."""
        data = deck(MD.replace("## 说明", "## 售后情况").replace("## 费用", "## 前三季度费用"))
        for place, page in (("第 5 页：前三季度费用", 5), ("第 5 页（前三季度费用）", 5), ("第 5 页「前三季度费用」", 5), ("当前第 2 页", 2), ("slide 2", 2), ("on slide 2", 2), ("last slide", 5), ("最后一张表格下面", 5), ("第 3 页最后一张表格下面", 3), ("第 3 页第 1 张表格下面", 3), ("第 2 页上", 2), ("第 2 页上面", 2), ("第 2 张幻灯片", 2)):
            self.assertRegex(put(data, f"{HEADS}图表：柱形图，标题：人数，位置：{place}")[1][0], f"^加了图表，在第 {page} 页", place)
        for place, page in (("第 2 页之后、第 3 页之前", 3), ("第 2 和第 3 页之间", 3), ("第 2 页和第 3 页中间", 3), ("「总体情况」和「各店销售额」之间", 3), ("after slide 2", 3), ("before slide 2", 2), ("第 4 页：售后情况，后面", 5), ("第 4 页「售后情况」后面新开一页", 5)):
            self.assertRegex(put(data, f"{HEADS}图表：柱形图，标题：人数，位置：{place}")[1][0], f"^新开了第 {page} 页放图表", place)
        for place, why in (("第 2 页和第 5 页之间", "第 2 页和第 5 页不是挨着的"), ("第 2 页斜对角", "没看懂「第 2 页斜对角」是哪里。写「位置：第 3 页」"), ("第一张图片下面", "没有哪一页写着"), ("第 2 页「没有这句」", "第 2 页上没有「没有这句」")):
            self.no(why, f"{HEADS}图表：柱形图，位置：{place}", data)
        new, _ = put(data, "图表：柱形图，标题：三月费用对比，位置：第 5 页")  # the table there, though it is not called so
        self.assertEqual([*shown(charts(new)[0])[2]], ["金额（元）"])

    def test_both_sides_of_an_empty_slide(self):
        """Halves of it, when that is what is asked for; so there is room for a second one."""
        data = deck("# 汇报\n三家门店\n\n## 各店情况\n\n## 说明\n- 一家\n")
        new, notes = put(data, [f"{HEADS}图表：柱形图，标题：人数，位置：第 2 页左边", f"{HEADS}图表：饼图，标题：占比，位置：第 2 页右边"])
        self.assertEqual([x[:14] for x in notes[:2]], ["加了图表，在第 2 页左边：", "加了图表，在第 2 页右边："])
        (a, b), _ = boxes(new, 2)
        self.assertLess(a[2], b[0])
        for up, down in (("的上面", "下面"), ("顶部", "底部"), ("的上半部分", "下半部分"), ("上方", "靠下的地方")):
            up, down = (boxes(put(data, f"{HEADS}图表：柱形图，位置：第 2 页{x}")[0], 2)[0][0] for x in (up, down))
            self.assertLess(up[3], down[1])
        for place, want in (("标题下面", "下面"), ("文字右边", "右边"), ("靠左", "左边"), ("偏右的位置", "右边"), ("右下角", "右边")):
            self.assertIn(f"在第 2 页{want}：", put(data, f"{HEADS}图表：柱形图，位置：第 2 页{place}")[1][0])
        hold = lambda x: x.replace("</p:spTree>", '<p:sp><p:nvSpPr><p:cNvPr id="9" name="内容"/><p:cNvSpPr/><p:nvPr><p:ph idx="1"/></p:nvPr></p:nvSpPr><p:spPr><a:xfrm><a:off x="640080" y="1417320"/><a:ext cx="10911840" cy="4754880"/></a:xfrm></p:spPr>'
                                   "<p:txBody><a:bodyPr/><a:lstStyle/><a:p/></p:txBody></p:sp></p:spTree>")
        new, notes = put(deck("# 汇报\n三家门店\n\n## 各店情况\n\n## 说明\n- 一家\n", slide2=hold), f"{HEADS}图表：柱形图，位置：第 2 页右边")
        self.assertIn("在第 2 页右边：", notes[0])
        self.assertEqual([round(x, 1) for x in boxes(new, 2)[0][0]], [6.7, 1.6, 12.6, 6.8])

    def test_what_comes_with_every_slide(self):
        """Watermarks are ground; a bar with things in a group takes the room of these things."""
        md, e = "# 汇报\n三家门店\n\n## 各店情况\n\n## 说明\n- 一家\n", lambda v: round(v * 914400)
        sp = lambda x, y, w, h, fill="<a:noFill/>", more="", words="": (f'<p:sp><p:nvSpPr><p:cNvPr id="{70 + int(x)}" name="x"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm{more}><a:off x="{e(x)}" y="{e(y)}"/><a:ext cx="{e(w)}" cy="{e(h)}"/></a:xfrm><a:prstGeom prst="rect"/>{fill}</p:spPr>'
                                                                         f'<p:txBody><a:bodyPr anchor="ctr"/><a:p><a:pPr algn="ctr"/>{f"<a:r><a:rPr sz={chr(34)}6000{chr(34)}/><a:t>{words}</a:t></a:r>" if words else ""}</a:p></p:txBody></p:sp>')
        put_in = lambda xml: lambda x: x.replace("</p:spTree>", xml + "</p:spTree>")
        box = lambda line="第 2 页", **parts: boxes(put(deck(md, **parts), f"{HEADS}图表：柱形图，位置：{line}")[0], 2)[0][0]
        dark, white = ('<a:solidFill><a:srgbClr val="%s"/></a:solidFill>' % c for c in ("1F4E79", "FFFFFF"))
        whole = box(slide2=lambda x: x + " ")
        self.assertEqual(box(slideMaster1=put_in(sp(2.2, 3, 9, 1.4, more=' rot="19800000"', words="内部资料 请勿外传"))), whole)
        straight = put_in(sp(2.2, 3, 9, 1.4, words="对还是错？"))
        b = box(slideLayout4=straight)  # what the layout says itself
        self.assertTrue(b[1] > 4.2 or b[3] < 3.4, b)
        self.assertEqual(box(slideMaster1=straight), whole)  # the master's own holder for the contents lies on it: ground
        pic = lambda x, y, w, h, more="": put_in(f'<p:pic><p:nvPicPr><p:cNvPr id="80" name="图"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:blipFill><a:blip>{more}</a:blip></p:blipFill><p:spPr><a:xfrm><a:off x="{e(x)}" y="{e(y)}"/><a:ext cx="{e(w)}" cy="{e(h)}"/></a:xfrm></p:spPr></p:pic>')
        self.assertLess(box(slideMaster1=pic(5.9, 0, 7.43, 7.5))[2], 5.9)  # a photograph over more than half of it
        self.assertEqual(box(slideMaster1=pic(0, 0, 13.33, 7.5)), whole)  # behind all of it
        self.assertEqual([box(slideMaster1=pic(4, 2.5, 5, 3, more)) for more in ('<a:lum bright="70000" contrast="-70000"/>', '<a:alphaModFix amt="20000"/>')], [whole] * 2)  # washed out
        self.assertEqual(box(slideMaster1=pic(4.2, 1.2, 5, 5.2)), whole)  # an emblem that the words of every slide stand on
        self.assertGreater(box(slideLayout4=pic(3.5, 2, 5, 3))[0], 8.5)  # a picture that is what this layout shows: beside it, when there is room
        self.assertEqual(box(slideLayout4=pic(3.5, 2, 6.3, 4)), whole)  # and else over it, on paper of its own
        paper = lambda **parts: "</c:chart><c:spPr><a:solidFill>" in parts_of(put(deck(md, **parts), f"{HEADS}图表：柱形图，位置：第 2 页")[0])["ppt/charts/chart1.xml"].decode()
        self.assertEqual([paper(slideLayout4=pic(3.5, 2, 6.3, 4)), paper(slideLayout4=pic(3.5, 2, 5, 3)), paper(slideMaster1=pic(4.2, 1.2, 5, 5.2))], [True, False, False])
        group = lambda *some: ('<p:grpSp><p:nvGrpSpPr><p:cNvPr id="60" name="g"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="12192000" cy="6858000"/><a:chOff x="0" y="0"/><a:chExt cx="12192000" cy="6858000"/></a:xfrm></p:grpSpPr>'
                               f'{"".join(some)}</p:grpSp>')
        self.assertGreater(box(slideMaster1=put_in(group(sp(0, 0, 2.4, 7.5, dark), sp(3, 0, 10.3, 0.1, dark))))[0], 2.4)
        drawn = group(sp(5, 2, 1.5, 3, dark), sp(7, 2, 1.5, 3, dark)).replace('cx="12192000" cy="6858000"', f'cx="{e(4)}" cy="{e(4)}"').replace('x="0" y="0"', f'x="{e(4.7)}" y="{e(1.8)}"')
        self.assertEqual(box(slideMaster1=put_in(drawn)), whole)  # an emblem of several shapes
        self.assertNotEqual(box(slideLayout4=put_in(drawn)), whole)
        self.assertEqual(box(slide2=put_in(group(sp(0, 0, 0.5, 0.5, dark), sp(12.8, 7, 0.5, 0.5, dark)))), whole)
        card = box(slide2=put_in(sp(0.6, 1.4, 12.1, 5.5, white)))
        self.assertTrue(0.6 < card[0] and 1.4 < card[1] and card[2] < 12.7 and card[3] < 6.9, card)  # on it, not across its edge
        ink = ('<mc:AlternateContent xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"><mc:Choice xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main" Requires="p14"><p:contentPart r:id="rId9"><p14:xfrm>'
               f'<a:off x="{e(10)}" y="{e(0.5)}"/><a:ext cx="{e(0.9)}" cy="{e(0.3)}"/></p14:xfrm></p:contentPart></mc:Choice></mc:AlternateContent>')
        self.assertEqual(box(slide2=put_in(ink)), whole)

    def test_a_new_slide_is_like_its_neighbours(self):
        """With their feet: not like the cover, nor like a last page that says 谢谢."""
        its = parts_of(deck())
        ends = packed(its | {"ppt/slides/slide5.xml": its["ppt/slides/slide1.xml"], "ppt/slides/_rels/slide5.xml.rels": its["ppt/slides/_rels/slide1.xml.rels"]})
        self.assertNotIn(b'type="slidenum"', its["ppt/slides/slide1.xml"])
        for data, place in ((deck(), "第 1 页后面新开一页"), (ends, "最后新开一页"), (ends, "第 5 页前面新开一页")):
            self.assertIn('type="slidenum"', parts_of(put(data, f"{HEADS}图表：柱形图，位置：{place}")[0])["ppt/slides/slide6.xml"].decode(), place)

    def test_the_number_of_the_slide_with_the_table(self):
        """As it is when the new one is there."""
        self.assertIn("数取自第 4 页的表格。", put(deck(), "图表：柱形图，标题：对比，表：第 1 张，位置：第 1 页后面新开一页")[1][0])
        self.assertIn("数取自第 3 页的表格。", put(deck(), "图表：柱形图，标题：对比，表：第 1 张，位置：第 3 页后面新开一页")[1][0])

    def test_no_room(self):
        self.no("第 4 页「说明」没有空的地方放得下图，原来的内容不动。写「位置：第 4 页后面新开一页」，图就单独放一页。", f"{HEADS}图表：柱形图，位置：第 4 页")
        self.no("第 3 页「各店销售额」没有空的地方", ["图表：柱形图，表：第 1 张", "图表：折线图，表：第 1 张", "图表：饼图，表：第 1 张，数据：一月"])  # the first one took it
        picture = lambda x: x.replace("</p:spTree>", '<p:pic><p:nvPicPr><p:cNvPr id="77" name="图"/><p:cNvPicPr/><p:nvPr/></p:nvPicPr><p:spPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="12192000" cy="6858000"/></a:xfrm></p:spPr></p:pic></p:spTree>')
        self.no("没有空的地方", f"{HEADS}图表：柱形图，位置：第 2 页", deck(slide2=picture))  # the picture is over the words: it is what the slide is about

    def test_where_it_cannot_go(self):
        for line, why in (("图表：柱形图，位置：第 9 页", "没有第 9 页。这份 PPT 有 5 页：第 1 页「一季度汇报」、第 2 页「总体情况」"), ("图表：柱形图，位置：「没有这句」", "没有哪一页写着「没有这句」。这份 PPT 有 5 页"), ("图表：柱形图", "要放在哪一页？写「位置：第 3 页」，或者"),
                          ("图表：柱形图，位置：「东店」", "「东店」在第 2、3 页都有，不知道放在哪一页")):
            self.no(why, HEADS + line)
        self.no("这份 PPT 里有 2 张表格，不知道画哪一张：第 1 张在第 3 页（门店、一月、二月）；第 2 张在第 5 页（项目、金额（元））", "图表：柱形图")

    def test_a_slide_of_its_own(self):
        for place, at in (("第 3 页后面新开一页", 3), ("第 3 页后面", 3), ("第 3 页和第 4 页之间", 3), ("第 4 页前面", 3), ("第三页之后加一页", 3), ("新开一页", 3), ("单独一页", 3), ("最后新开一页", 5), ("在最后加一页", 5), ("PPT 的最后", 5), ("最后", 5), ("倒数第二页后面", 4), ("文末", 5), ("第 5 页后面", 5), ("第 1 页前面新开一页", 0), ("封面后面", 1),
                          ("「总体情况」后面新开一页", 2), ("最后一页后面", 5), ("另起一页", 3)):
            new, notes = put(deck(), f"图表：柱形图，标题：各店销售额，表：第 1 张，位置：{place}")
            want = ["一季度汇报", "总体情况", "各店销售额", "说明", "费用"]
            want.insert(at, "各店销售额▇")
            self.assertEqual(in_order(new), want, place)
            self.assertTrue(notes[0].startswith(f"新开了第 {at + 1} 页放图表{'，后面的页往后顺延' if at < 5 else ''}：柱形图「各店销售额」"), notes[0])
        self.whole(new)
        self.only_put_in(deck(), new)
        self.assertEqual([office._chart(x)[1] for x in charts(new)], [""])  # the slide has the title already
        self.assertIn('type="titleOnly"', parts_of(new)[re.sub(r".*?(slideLayout\d+\.xml).*", r"ppt/slideLayouts/\1", parts_of(new)["ppt/slides/_rels/slide6.xml.rels"].decode(), flags=re.S)].decode())
        self.assertIn('<Override PartName="/ppt/slides/slide6.xml" ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>', parts_of(new)["[Content_Types].xml"].decode())

    def test_several_at_once(self):
        """The numbers of the pages are those that the file had before; what is told has the ones that they have then."""
        new, notes = put(deck(), ["图表：柱形图，标题：甲，表：第 1 张，位置：第 3 页后面", "图表：折线图，标题：乙，表：第 1 张，位置：第 3 页后面", f"{HEADS}图表：柱形图，标题：丙，位置：第 1 页前面新开一页", "图表：饼图，标题：丁，表：第 2 张"])
        self.assertEqual(in_order(new), ["丙▇", "一季度汇报", "总体情况", "各店销售额", "甲▇", "乙▇", "说明", "费用▇"])
        self.assertEqual([re.match(r"\D+(\d+)", x)[1] for x in notes[:4]], ["5", "6", "1", "8"])
        self.whole(new)
        self.only_put_in(deck(), new)
        ids = re.findall(r'<p:sldId id="(\d+)"', parts_of(new)["ppt/presentation.xml"].decode())
        self.assertEqual(len(set(ids)), 8)

    def test_an_empty_holder_is_filled(self):
        """As PowerPoint does when one clicks into it."""
        hold = lambda more="": lambda x: re.sub(r"<p:graphicFrame>.*?</p:graphicFrame>", f'<p:sp><p:nvSpPr><p:cNvPr id="9" name="内容"/><p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr><p:nvPr><p:ph idx="1"/></p:nvPr></p:nvSpPr><p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/><a:p>{more}</a:p></p:txBody></p:sp>', x, flags=re.S)
        layout = lambda data: packed(parts_of(data) | {"ppt/slides/_rels/slide5.xml.rels": parts_of(data)["ppt/slides/_rels/slide5.xml.rels"].replace(b"slideLayout4", b"slideLayout3")})
        new, notes = put(layout(deck(slide5=hold())), f"{HEADS}图表：柱形图，位置：第 5 页")
        (box,), shapes = boxes(new, 5)
        self.assertEqual([round(x, 2) for x in box], [0.7, 1.55, 12.63, 6.75])
        self.assertEqual([(e.find(f".//{P_}cNvPr").get("id"), e.find(f".//{P_}ph").attrib) for e in shapes if e.tag == P_ + "graphicFrame"], [("9", {"idx": "1"})])
        self.assertNotIn("内容", "".join(e.find(f".//{P_}cNvPr").get("name") for e in shapes if e.tag == P_ + "sp"))
        new, _ = put(layout(deck(slide5=hold("<a:r><a:t>有字</a:t></a:r>"))), f"{HEADS}图表：柱形图，位置：第 5 页")
        self.assertIn("有字", office.read(new))
        new, _ = put(layout(deck(slide5=lambda x: hold()(x).replace('<p:ph idx="1"/>', '<p:ph type="pic" idx="1"/>'))), f"{HEADS}图表：柱形图，位置：第 5 页")  # one for a picture stays what it is
        self.assertEqual([e.find(f".//{P_}ph").attrib for e in boxes(new, 5)[1] if e.tag == P_ + "sp" and e.find(f".//{P_}ph") is not None and e.find(f".//{P_}ph").get("type") == "pic"], [{"type": "pic", "idx": "1"}])

    def test_its_title(self):
        """Not twice on one slide."""
        title = lambda line: office._chart(charts(put(deck(), line)[0])[0])[1]
        some = ("图表：柱形图，标题：各店销售额", "图表：柱形图，标题：各店一季度", "图表：柱形图，表：第 1 张，数据：一月", "图表：柱形图，表：第 1 张")
        self.assertEqual([*map(title, some)], ["", "各店一季度", "一月", ""])

    def test_what_is_asked_and_told(self):
        """A chart by its name and its page, not number by number."""
        for line, says, rows, ask in (("图表：柱形图，表：第 1 张", "加了 1 个图表", ["图表：在第 3 页加了柱形图「各店销售额」"], "在第 3 页加柱形图「各店销售额」"),
                                      ("图表：柱形图，标题：对比，表：第 1 张，位置：第 3 页后面", "加了 1 页，加了 1 个图表", ["图表：新开了第 4 页，放了柱形图「对比」"], "新开第 4 页，放柱形图「对比」"),
                                      (["图表：柱形图，表：第 1 张", "图表：饼图，表：第 2 张"], "加了 2 个图表", ["图表：在第 3 页加了柱形图「各店销售额」", "图表：在第 5 页加了饼图「金额（元）」"], "加 2 个图表")):
            what = changed.told("a.pptx", deck(), put(deck(), line)[0])
            self.assertEqual((what["says"], [changed.line(r) for r in what["rows"]], changed.brief(what)), (says, rows, ask))
        once = put(deck(), f"{HEADS}图表：柱形图，标题：人数，位置：第 5 页")[0]
        self.assertEqual(changed.text(changed.told("a.pptx", once, put(once, "图表：饼图，标题：费用，表：第 2 张，位置：第 5 页后面")[0])), "加了 1 页，加了 1 个图表：\n- 图表：新开了第 6 页，放了饼图「费用」")
        old, new = (documents.made(Path("a.pptx"), f"## 各店\n{HEADS}图表：柱形图，标题：人数\n{more}") for more in ("", f"\n## 又一页\n先看图\n\n{HEADS}图表：饼图，标题：占比\n"))
        self.assertEqual(changed.text(changed.told("a.pptx", old, new)), "加了 1 页，加了 1 个图表：\n- 图表：原来有 1 个，现在有 2 个\n- 第 2 页：加的：又一页 先看图 图表：饼图，标题：占比")

    def test_slides_without_words_are_told_apart(self):
        """One that has nothing but charts: what goes into it is added, nothing is told as gone."""
        data = deck("## 各店\n| 门店 | 一月 |\n|---|---|\n| 东店 | 120 |\n| 西店 | 95 |\n\n## 空页\n\n## 说明\n- 一家\n", slide2=lambda x: re.sub(r"<a:t>空页</a:t>", "<a:t></a:t>", x))
        once = put(data, "图表：柱形图，标题：甲，表：第 1 张，位置：第 2 页左边")[0]
        for before, line, want in ((data, "图表：柱形图，标题：甲，表：第 1 张，位置：第 2 页左边", ["图表：在第 2 页加了柱形图「甲」"]), (once, "图表：饼图，标题：乙，表：第 1 张，位置：第 2 页右边", ["图表：在第 2 页加了饼图「乙」"]),
                                   (once, ["图表：饼图，标题：乙，表：第 1 张，位置：第 2 页右边", "图表：条形图，标题：丙，表：第 1 张，位置：第 2 页后面新开一页"], ["图表：在第 2 页加了饼图「乙」", "图表：新开了第 3 页，放了条形图「丙」"])):
            self.assertEqual([changed.line(r) for r in changed.told("a.pptx", before, put(before, line)[0])["rows"]], want)

    def test_the_reader_s_remark_is_no_change(self):
        days = "| 日 | 数 |\n|---|---|\n" + "".join(f"| {i} 号 | {i} |\n" for i in range(1, 131))
        new = put(deck(), f"{days}图表：折线图，标题：每日，位置：第 5 页")[0]
        self.assertIn("（100 行以后的没有列出）", office.read(new))
        self.assertEqual([changed.line(r) for r in changed.told("a.pptx", deck(), new)["rows"]], ["图表：在第 5 页加了折线图「每日」"])

    def test_words_that_only_look_like_a_chart(self):
        for words in ("图表：2025 年各店销售额", "图表：各区域收入占比", "图表：招聘计划，见附件"):
            new = documents.edited(Path("a.pptx"), deck(), {"old_text": "三家都有增长", "new_text": f"三家都有增长\n{words}"})
            self.assertEqual([changed.line(r) for r in changed.told("a.pptx", deck(), new)["rows"]], [f"第 2 页（总体情况）：加的：{words}"])

    def test_other_changes_of_charts_are_told(self):
        md = "## 各店\n{}\n## 说明\n- 甲\n- 乙\n"
        chart = "| 门店 | 一月 | 二月 |\n|---|---|---|\n| 东店 | 120 | {} |\n| 西店 | 95 | 88 |\n图表：柱形图，标题：{}{}\n"
        make = lambda *some: documents.made(Path("a.pptx"), md.format("\n".join(some)))
        told = lambda a, b: changed.text(changed.told("a.pptx", a, b)).split("\n")
        one = make(chart.format(135, "销售额", ""))
        self.assertEqual(told(one, make(chart.format(135, "销售额", "，按行"))), ["改了 1 页，改了 1 个图表：", "- 图表：改了 1 个", "- 第 1 页：图表的行和列对调了"])
        said = told(one, make(chart.format(153, "销售额", "")))
        self.assertEqual((said[0], [x for x in said if "135" in x and "153" in x] != []), ("改了 1 页，改了 1 个图表：", True), said)
        gone = told(one, make("- 东店最好"))
        self.assertTrue(any("图表：原来有 1 个，现在没有了" in x for x in gone), gone)
        again = put(one, f"{HEADS}图表：柱形图，标题：人数，位置：第 2 页")[0]
        self.assertEqual(told(again, put(again, "| 门店 | 一月 | 二月 |\n|---|---|---|\n| 东店 | 120 | 135 |\n| 西店 | 95 | 88 |\n图表：柱形图，标题：销售额，位置：第 1 页后面新开一页")[0]), ["加了 1 页，加了 1 个图表：", "- 图表：新开了第 2 页，放了柱形图「销售额」"])

    def test_a_slide_as_large_as_a_wall(self):
        """The letters are as large in proportion."""
        letters = lambda data: max(int(x) for x in re.findall(r'\bsz="(\d+)"', parts_of(put(data, "图表：柱形图，标题：对比，表：第 1 张，位置：第 3 页后面")[0])["ppt/charts/chart1.xml"].decode()))
        size = re.search(r'<p:sldSz cx="(\d+)" cy="(\d+)"', parts_of(deck())["ppt/presentation.xml"].decode())
        wall = deck(presentation=lambda x: x.replace(size[0], f'<p:sldSz cx="{3 * int(size[1])}" cy="{3 * int(size[2])}"'))
        self.assertAlmostEqual(letters(wall) / letters(deck()), 3, delta=0.5)

    def test_the_layout_of_a_new_slide(self):
        """One for a title and a chart, by its type or by its name; another when it has no room."""
        its = parts_of(deck())
        names = sorted(re.findall(r"ppt/slideLayouts/(slideLayout\d+)\.xml(?:\n|$)", "\n".join(its)), key=lambda x: int(x[11:]))
        root = {n: its[f"ppt/slideLayouts/{n}.xml"].decode() for n in names}
        only = next(n for n in names if 'type="titleOnly"' in root[n])
        said = lambda **parts: re.search(r"slideLayout\d+", parts_of(put(deck(**parts), "图表：柱形图，表：第 1 张，位置：第 3 页后面")[0])["ppt/slides/_rels/slide6.xml.rels"].decode())[0]
        bare = lambda name: lambda x: re.sub(r'<p:cSld name="[^"]*"', f'<p:cSld name="{name}"', re.sub(r'(<p:sldLayout\b[^>]*?) type="\w+"', r"\1", x))
        self.assertEqual(said(), only)
        self.assertEqual(said(**{n: bare("仅标题" if n == only else f"版式 {i}") for i, n in enumerate(names)}), only)  # as other programs write them
        full = "".join(f'<p:sp><p:nvSpPr><p:cNvPr id="{x}" name="x"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm><a:off x="{x}" y="900000"/><a:ext cx="5000000" cy="5000000"/></a:xfrm><a:solidFill/></p:spPr></p:sp>' for x in (900000, 6000000)) + "</p:spTree>"
        self.assertNotIn(said(**{only: lambda x: x.replace("</p:spTree>", full)}), (only, names[0]))
        self.no("也没有空的地方放得下图", "图表：柱形图，表：第 1 张，位置：第 3 页后面", deck(**{n: lambda x: x.replace("</p:spTree>", full) for n in names}))

    def test_a_file_without_a_slide(self):
        self.no("一页也没有", f"{HEADS}图表：柱形图，位置：最后新开一页", deck(presentation=lambda x: re.sub(r"<p:sldIdLst>.*?</p:sldIdLst>", "", x)))

    def test_two_tables_are_read_as_two(self):
        self.assertIn("| 合计 | 215 | 223 |\n\n|  | 一月 | 二月 |", office.read(put(deck(), "图表：柱形图，表：第 1 张")[0]))

    def test_its_number(self):
        """Free on its slide, also when a movement speaks of it."""
        moved = lambda x: x.replace("</p:cSld>", '</p:cSld><p:timing><p:spTgt spid="90"/></p:timing>')
        _, shapes = boxes(put(deck(slide2=moved), f"{HEADS}图表：柱形图，位置：第 2 页")[0], 2)
        ids = [e.find(f".//{P_}cNvPr").get("id") for e in shapes if e.find(f".//{P_}cNvPr") is not None]
        self.assertEqual((len(set(ids)), ids[-1]), (len(ids), "91"))

    def test_on_dark_ground(self):
        """The chart brings its own paper along when that of the slide is not what its letters are made for."""
        ground = lambda fill: lambda x: x.replace("<p:cSld>", f"<p:cSld><p:bg><p:bgPr>{fill}<a:effectLst/></p:bgPr></p:bg>")
        paper = lambda data, n=2: "</c:chart><c:spPr><a:solidFill>" in parts_of(put(data, f"{HEADS}图表：柱形图，位置：第 {n} 页")[0])["ppt/charts/chart1.xml"].decode()
        self.assertEqual([paper(deck()), paper(deck(), 1), paper(deck(slide2=ground('<a:solidFill><a:srgbClr val="1E3A5F"/></a:solidFill>'))), paper(deck(slide2=ground('<a:solidFill><a:srgbClr val="FDFDF8"/></a:solidFill>'))),
                          paper(deck(slide2=ground('<a:blipFill/>')))], [False, True, True, False, True])

    def test_sections_and_other_lists(self):
        """A new slide belongs to the section that the one before it is in."""
        more = ('<p:extLst><p:ext uri="{521415D9-36F7-43E2-AB2F-B90AF26B5E84}"><p14:sectionLst xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main"><p14:section name="甲" id="{1}"><p14:sldIdLst>'
                '<p14:sldId id="256"/><p14:sldId id="257"/><p14:sldId id="258"/></p14:sldIdLst></p14:section><p14:section name="乙" id="{2}"><p14:sldIdLst><p14:sldId id="259"/><p14:sldId id="260"/></p14:sldIdLst></p14:section></p14:sectionLst></p:ext></p:extLst>')
        data = deck(presentation=lambda x: x.replace("</p:presentation>", more + "</p:presentation>"))
        xml = parts_of(put(data, "图表：柱形图，表：第 1 张，位置：第 3 页后面")[0])["ppt/presentation.xml"].decode()
        self.assertIn('<p14:sldId id="258"/><p14:sldId id="261"/></p14:sldIdLst>', xml)
        for place, first in (("第 1 页后面新开一页", "256 261 257"), ("第 1 页前面新开一页", "261 256 257")):
            xml = parts_of(put(data, f"图表：柱形图，表：第 1 张，位置：{place}")[0])["ppt/presentation.xml"].decode()
            self.assertEqual([re.findall(rf'<{k}:sldId id="(\d+)"', xml)[:3] for k in ("p", "p14")], [first.split()] * 2, place)
        xml = parts_of(put(data, "图表：柱形图，表：第 1 张，位置：第 3 页后面")[0])["ppt/presentation.xml"].decode()
        self.assertRegex(xml, r'<p:sldId id="258" r:id="rId13"/><p:sldId id="261" r:id="rId\d+"/><p:sldId id="259"')

    def test_the_feet_go_with_it(self):
        """The number, as the slides beside the new one have it."""
        new, _ = put(deck(), "图表：柱形图，表：第 1 张，位置：第 3 页后面")
        _, shapes = boxes(new, 6)
        self.assertEqual([office_room.kind(office_room.holder(e)) for e in office_room.shapes(ET.fromstring(parts_of(new)["ppt/slides/slide6.xml"]).find(f"{P_}cSld/{P_}spTree"))], ["title", "sldNum", ""])
        number = lambda data: re.findall(r'type="slidenum">.*?<a:t>([^<]*)', parts_of(data)["ppt/slides/slide6.xml"].decode())
        self.assertEqual(number(new), ["4"])  # that of its own page
        self.assertEqual(number(put(deck(), ["图表：柱形图，表：第 1 张，位置：最后新开一页", f"{HEADS}图表：柱形图，位置：第 2 页后面新开一页"])[0]), ["7"])
        self.assertEqual(number(put(deck(presentation=lambda x: x.replace("<p:presentation ", '<p:presentation firstSlideNum="0" ')), "图表：柱形图，表：第 1 张，位置：第 3 页后面")[0]), ["3"])

    def test_files_that_stay_as_they_are(self):
        self.no("设了修改密码", "图表：柱形图", deck(presentation=lambda x: x.replace("</p:presentation>", '<p:modifyVerifier algorithmName="SHA-512"/></p:presentation>')))
        self.no("没有空的地方", f"{HEADS}图表：柱形图，位置：第 1 页", slides())  # it does not say where its words stand

    def test_numbers_beside_a_unit(self):
        md = "## 各店\n单位：万元\n\n| 店 | 销售额 |\n|---|---|\n| 甲 | 12 |\n| 乙 | 9 |\n"
        self.assertIn("万元", put(deck(md), "图表：柱形图，标题：对比")[1][0])


class LongLines(Base):
    def test_no_line_takes_long(self):
        files = [doc(), deck()]
        at = time.perf_counter()
        for bit in (" ", "\u3000", "的", "第", "和第", "位置：", "位置：「", "「", "新开一页", "| a |\n"):
            for form in ("图表：柱形图，位置：{}后面", "图表：柱形图，标题：{}，位置：文末", "图表：柱形图，位置：第 3 页{}x"):
                for data in files:
                    with contextlib.suppress(Cannot, office.Unreadable):
                        put(data, form.format(bit * (6000 // len(bit))))
        self.assertLess(time.perf_counter() - at, 8)  # 1.5 s here; a pattern that tries every way takes 0.5 s for one line, and four times that for one twice as long


class Room(unittest.TestCase):
    """How far things reach."""

    def page(self, *shapes: str, wide: float = 10, high: float = 7.5) -> office_room.Page:
        ns = f'xmlns:p="{P_[1:-1]}" xmlns:a="{A_[1:-1]}"'
        return office_room.Page(ET.fromstring(f"<p:sld {ns}><p:cSld><p:spTree>{''.join(shapes)}</p:spTree></p:cSld></p:sld>"), None, None, wide, high)

    def shape(self, x: float, y: float, w: float, h: float, words: str = "", fill: str = "", size: int = 1800, body: str = "", rot: int = 0) -> str:
        e = lambda v: round(v * 914400)
        ps = "".join(f'<a:p><a:r><a:rPr sz="{size}"/><a:t>{t}</a:t></a:r></a:p>' for t in words.split("\n"))
        return (f'<p:sp><p:nvSpPr><p:cNvPr id="3" name="x"/><p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr><a:xfrm{f" rot={chr(34)}{rot}{chr(34)}" if rot else ""}><a:off x="{e(x)}" y="{e(y)}"/><a:ext cx="{e(w)}" cy="{e(h)}"/></a:xfrm>{fill}</p:spPr>'
                f"<p:txBody><a:bodyPr {body}/>{ps}</p:txBody></p:sp>")

    def test_what_the_layout_brings_along(self):
        """Its own things, those of the master, and neither when the slide or the layout hides them."""
        ns = f'xmlns:p="{P_[1:-1]}" xmlns:a="{A_[1:-1]}"'
        page = lambda own="", its="": office_room.Page(*(ET.fromstring(f"<p:{k} {ns}{more}><p:cSld><p:spTree>{shape}</p:spTree></p:cSld></p:{k}>") for k, more, shape in (
            ("sld", own, ""), ("sldLayout", its, self.shape(1, 6, 2, 1, "甲", fill="<a:solidFill/>")), ("sldMaster", "", self.shape(5, 6, 2, 1, "乙", fill="<a:solidFill/>")))), 10, 7.5)
        there = lambda p: [round(b[0]) for _, b in p.decor()]
        self.assertEqual([there(page()), there(page(its=' showMasterSp="0"')), there(page(own=' showMasterSp="0"'))], [[1, 5], [1], []])

    def test_words_reach_as_far_as_they_do(self):
        def reach(*a, **k) -> tuple[float, ...]:
            page = self.page(self.shape(*a, **k))
            return tuple(round(v, 1) for v in page.reach(page.its[0]) or ())
        self.assertEqual(reach(1, 1, 8, 5, "四个字的"), (1.1, 1.1, 2.2, 1.4))
        self.assertEqual(reach(1, 1, 8, 5, "四个字的", body='anchor="b"'), (1.1, 5.6, 2.2, 6.0))
        self.assertEqual(reach(1, 1, 8, 5, "四个字的", fill="<a:solidFill/>"), (1.0, 1.0, 9.0, 6.0))
        self.assertEqual(reach(1, 1, 8, 5, "四个字的", fill="<a:noFill/><a:ln><a:solidFill/></a:ln>"), (1.0, 1.0, 9.0, 6.0))
        self.assertEqual(reach(1, 1, 8, 5, "四个字的", fill="<a:noFill/><a:ln><a:noFill/></a:ln>"), (1.1, 1.1, 2.2, 1.4))
        self.assertEqual(reach(1, 1, 2, 5, "一共十六个字要写成好几行才写得下"), (1.1, 1.1, 2.9, 2.0))
        self.assertEqual(reach(1, 1, 2, 5, "一共十六个字要写成好几行才写得下", body='wrap="none"')[2], 5.3)
        self.assertEqual(reach(1, 1, 8, 5, ""), ())
        self.assertEqual(reach(1, 1, 8, 5, "竖着写", body='vert="eaVert"'), (1.0, 1.0, 9.0, 6.0))
        self.assertEqual(reach(3, 3, 4, 1, "x", fill="<a:solidFill/>", rot=5400000), (4.5, 1.5, 5.5, 5.5))
        self.assertEqual(reach(1, 1, 2, 0.5, "一共十六个字要写成好几行才写得下", fill="<a:solidFill/>"), (1.0, 1.0, 3.0, 2.0))  # out of its box
        self.assertEqual(reach(1, 1, 8, 5, "四个字的", body='anchorCtr="1"'), (4.5, 1.1, 5.5, 1.4))
        self.assertEqual(reach(1, 1, 8, 5, "甲\t乙\t丙")[2], 3.4)  # a tab goes on to the next inch

    def test_what_is_larger_than_its_words(self):
        """Space below each paragraph, a formula, letters bent into a shape, an edge that the style draws."""
        plain = self.shape(1, 1, 8, 5, "四个字的\n四个字的")

        def reach(xml: str) -> tuple[float, ...]:
            page = self.page(xml)
            return tuple(round(v, 1) for v in page.reach(page.its[0]) or ())
        self.assertEqual(reach(plain), (1.1, 1.1, 2.2, 1.8))
        self.assertEqual(reach(plain.replace("<a:p>", '<a:p><a:pPr><a:spcAft><a:spcPts val="3600"/></a:spcAft></a:pPr>')), (1.1, 1.1, 2.2, 2.8))
        self.assertEqual(reach(plain.replace("<a:p>", '<a:p><a:pPr><a:spcAft><a:spcPct val="100000"/></a:spcAft></a:pPr>')), (1.1, 1.1, 2.2, 2.4))
        self.assertEqual(reach(plain.replace("<a:bodyPr />", "<a:bodyPr><a:spAutoFit/></a:bodyPr>")), (1.1, 1.0, 2.2, 6.0))
        self.assertEqual(reach(plain.replace("<a:bodyPr />", '<a:bodyPr><a:prstTxWarp prst="textPlain"/></a:bodyPr>')), (1.0, 1.0, 9.0, 6.0))
        self.assertEqual(reach(plain.replace("</a:p>", '<m:oMath xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"/></a:p>', 1)), (1.0, 1.0, 9.0, 6.0))
        style = lambda line, fill: f'</p:spPr><p:style><a:lnRef idx="{line}"/><a:fillRef idx="{fill}"/></p:style>'
        empty = self.shape(1, 1, 8, 5)
        self.assertEqual([reach(empty.replace("</p:spPr>", style(*x))) for x in ((1, 0), (0, 1), (0, 0))], [(1.0, 1.0, 9.0, 6.0)] * 2 + [()])
        self.assertEqual(reach(empty.replace("</p:spPr>", "<a:noFill/><a:ln><a:noFill/></a:ln>" + style(1, 1))), ())

    def test_members_of_a_group(self):
        """Each where it is seen: a group has a scale of its own."""
        e = lambda v: round(v * 914400)
        group = lambda some, more="", inner=(0, 0, 5, 5): (f'<p:grpSp><p:nvGrpSpPr><p:cNvPr id="9" name="g"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr><a:xfrm{more}><a:off x="{e(1)}" y="{e(1)}"/><a:ext cx="{e(5)}" cy="{e(5)}"/>'
                                                           f'<a:chOff x="{e(inner[0])}" y="{e(inner[1])}"/><a:chExt cx="{e(inner[2])}" cy="{e(inner[3])}"/></a:xfrm></p:grpSpPr>{some}</p:grpSp>')

        def there(xml):
            page = self.page(xml)
            return [tuple(round(v, 1) for v in b) for _, b in page.spread(page.its[0])]
        two = self.shape(0, 0, 1, 1, fill="<a:solidFill/>") + self.shape(4, 4, 1, 1, "甲", fill="<a:solidFill/>")
        self.assertEqual(there(group(two)), [(1, 1, 2, 2), (5, 5, 6, 6)])
        self.assertEqual(there(group(two, inner=(0, 0, 10, 10))), [(1, 1, 1.5, 1.5), (3, 3, 3.5, 3.5)])
        self.assertEqual(there(group(group(two), inner=(1, 1, 10, 10))), [(1, 1, 1.5, 1.5), (3, 3, 3.5, 3.5)])
        self.assertEqual(there(group(two, more=' rot="5400000"')), [(1, 1, 6, 6)])
        self.assertEqual(there(group(two.replace('name="x"', 'name="x" hidden="1"', 1))), [(5, 5, 6, 6)])

    def test_the_best_place(self):
        """The largest one, or the largest on the side that was asked for."""
        round_ = lambda b: b and tuple(round(v, 1) for v in b)
        left = self.page(self.shape(0.5, 1, 4, 6, "x", fill="<a:solidFill/>"))
        b = left.place(1.8)
        self.assertGreater(b[0], 4.5)
        self.assertEqual(left.where(b), "右边")
        middle = self.page(self.shape(4, 0, 2, 7.5, "x", fill="<a:solidFill/>"))
        self.assertEqual([middle.where(middle.place(1.8, side)) for side in "左右"], ["左边", "右边"])
        self.assertIsNone(self.page(self.shape(1, 1, 8, 5.5, "x", fill="<a:solidFill/>")).place(1.8))
        self.assertEqual(round_(self.page().place(1.8)), (0.4, 0.3, 9.6, 7.2))

    def test_many_shapes_take_no_time(self):
        some = [self.shape(0.3 + i % 20 * 0.48, 0.3 + i // 20 * 0.4, 0.2, 0.2, "x", fill="<a:solidFill/>") for i in range(200)]
        at = time.perf_counter()
        self.page(*some).place(1.8)
        self.assertLess(time.perf_counter() - at, 3)


class ToolTests(engine.Case):
    """Through the tool that a model uses."""

    def test_asked_about_told_and_put_back(self):
        f, raw = self.tmp / "报告.docx", doc()
        f.write_bytes(raw)
        c = engine.tools(engine.call("edit_file", path="报告.docx", charts="图表：柱形图，标题：各店销售额"))
        self.answer = False
        self.turn("加个柱状图", c, engine.says("没有加"))
        self.assertEqual((f.read_bytes(), self.asked[-1][1]), (raw, "要修改 报告.docx：加柱形图「各店销售额（万元）」，可以吗？"))
        self.answer = True
        self.turn("加个柱状图", c, engine.says("加好了"))
        out = self.result()["output"]
        self.assertIn("加了图表，在「各店销售额」这张表格下面：柱形图「各店销售额（万元）」", out)
        self.assertIn("图里的数抄自文件里的表格，以后改了表格，图不会跟着变", out)
        self.assertIn("图表：柱形图，标题：各店销售额（万元）", documents.text(f))
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual(f.read_bytes(), raw)

    def test_a_refusal_leaves_the_file_alone(self):
        f, raw = self.tmp / "报告.docx", doc()
        f.write_bytes(raw)
        (self.tmp / "说明.md").write_text("一句话。", "utf-8")
        (self.tmp / "销售.xlsx").write_bytes(book([["店", "销售额"], ["甲", 3], ["乙", 5]]))
        for args, why in (({"charts": "图表：柱形图"}, "没有改 报告.docx：「图表：柱形图」：这份 Word 里有 2 张表格"), ({"charts": "图表：柱形图，表：第 1 张", "old_text": "没有这句", "new_text": "有"}, "没有"),
                          ({"charts": "图表：柱形图", "path": "说明.md"}, "只有 Word、PPT 和 Excel 文件放得了图表"), ({"charts": "图表：柱形图", "path": "销售.xlsx"}, "给 Excel 加图表用 edit_sheet"),
                          ({"old_text": "东店最好。", "new_text": "东店最好。\n图表：柱形图，标题：各店销售额"}, "写在 charts 里")):
            self.turn("加", engine.tools(engine.call("edit_file", **{"path": "报告.docx", **args})), engine.says("不行"))
            self.assertFalse(self.result()["ok"], args)
            self.assertIn(why, self.result()["output"])
        self.assertEqual((f.read_bytes(), self.asked), (raw, []))

    def test_nothing_is_not_an_empty_text(self):
        """A null for the new words does not take the old ones away."""
        f, raw = self.tmp / "报告.docx", doc()
        f.write_bytes(raw)
        for args in ({"old_text": "东店最好。", "new_text": None}, {"old_string": "东店最好。", "new_string": None}):
            self.turn("改", engine.tools(engine.call("edit_file", path="报告.docx", **args)), engine.says("不行"))
            self.assertEqual((self.result()["ok"], f.read_bytes(), self.asked), (False, raw, []))
            self.assertIn("少了 new_text", self.result()["output"])
        self.turn("改", engine.tools(engine.call("edit_file", path="报告.docx", old_text=None, new_text=None, charts="图表：柱形图，表：第 1 张")), engine.says("好了"))
        self.assertTrue(self.result()["ok"], self.result()["output"])

    def test_files_that_are_none(self):
        old = bytes.fromhex("D0CF11E0A1B11AE1") + b"\0" * 504
        for name, raw, why in (("旧.doc", old + "WordDocument".encode("utf-16-le") + b"\0" * 2000, "旧.doc 是旧格式，读不了。请用户用 Word 或 WPS 打开，另存为 .docx"), ("锁.pptx", old + "EncryptedPackage".encode("utf-16-le") + b"\0" * 2000, "锁.pptx 有密码，打不开"), ("断了.docx", doc()[:900], "没有下载完整")):
            (self.tmp / name).write_bytes(raw)
            self.turn("加", engine.tools(engine.call("edit_file", path=name, charts="图表：柱形图")), engine.says("不行"))
            self.assertEqual((self.result()["ok"], (self.tmp / name).read_bytes()), (False, raw))
            self.assertIn(why, self.result()["output"])

    def test_half_a_change_is_none(self):
        """The words may be left out when there is a chart, and only then."""
        f, raw = self.tmp / "报告.docx", doc()
        f.write_bytes(raw)
        for args, why in (({"old_text": "东店最好。"}, "少了 new_text"), ({}, "少了 old_text、new_text"), ({"old_text": "东店最好。", "charts": "图表：柱形图，表：第 1 张"}, "少了 new_text")):
            self.turn("改", engine.tools(engine.call("edit_file", path="报告.docx", **args)), engine.says("不行"))
            self.assertEqual((self.result()["ok"], f.read_bytes()), (False, raw), args)
            self.assertIn(why, self.result()["output"])
        self.turn("改", engine.tools(engine.call("edit_file", file_path="报告.docx", chart="图表：柱形图，表：第 1 张", old_text="", new_text="")), engine.says("好了"))
        self.assertTrue(self.result()["ok"], self.result()["output"])

    def test_words_and_a_chart_in_one_question(self):
        f = self.tmp / "报告.docx"
        f.write_bytes(doc())
        self.turn("改", engine.tools(engine.call("edit_file", path="报告.docx", old_text="| 东店 | 120 | 135 |", new_text="| 东店 | 150 | 135 |", charts=["图表：柱形图，标题：各店销售额"])), engine.says("好了"))
        self.assertTrue(self.result()["ok"], self.result()["output"])
        self.assertEqual(len(self.asked), 1)
        self.assertEqual(shown(charts(f.read_bytes())[0])[2]["一月"]["东店"], "150")

    def test_numbers_from_an_excel_file(self):
        f = self.tmp / "报告.docx"
        f.write_bytes(doc())
        (self.tmp / "费用.xlsx").write_bytes(book({"五月": [["店", "费用"], ["甲", 3], ["乙", 5]], "六月": [["店", "费用"], ["甲", 13], ["乙", 15]]}))
        self.turn("加", engine.tools(engine.call("edit_file", path="报告.docx", charts="图表：柱形图，文件：费用.xlsx，表：六月，位置：「二、费用情况」后面")), engine.says("好了"))
        out = self.result()["output"]
        self.assertIn("在「二、费用情况」这一节的最后：柱形图「", out)
        self.assertIn("图里的数是从 Excel 抄过来的，那份 Excel 以后改了，图不会跟着变", out)
        self.assertEqual(shown(charts(f.read_bytes())[0])[2], {"费用": {"甲": "13", "乙": "15"}})


if __name__ == "__main__":
    unittest.main()
