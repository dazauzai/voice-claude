"""Charts in Word files (office_make.word with office_charts.py): the line under a table makes one there, the table stays; what is read of such a file makes it again (office.py). Minutes and
conversations saved as Word have none: a line 图表：… in them is only spoken of."""
from __future__ import annotations

import re
import unittest
from pathlib import Path
from unittest import mock
from xml.etree import ElementTree as ET

from tests.test_charts import C, HEADS, SALES, SHOPS, Case, charts, refs, shown, table
from tests.test_documents import packed, parts_of
from voiceclaude import changed, documents, office, office_make, office_wish, past

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
WP = "{http://schemas.openxmlformats.org/drawingml/2006/wordprocessingDrawing}"


def word(text: str) -> tuple[bytes, list[str]]:
    told: list[str] = []
    return office_make.word(text, None, told), told


def order(data: bytes) -> str:
    """What stands in the document, one after the other: T a table, C a chart, H a heading, - words."""
    body = ET.fromstring(parts_of(data)["word/document.xml"])[0]
    out = ""
    for e in body:
        style = next((x.get(W + "val") for x in e.iter(W + "pStyle")), "")
        out += "T" if e.tag == W + "tbl" else "C" if e.find(f".//{WP}inline") is not None else "H" if style.startswith(("Heading", "Title")) else "-" if any(x.text for x in e.iter(W + "t")) else ""
    return out


class InWord(Case):
    def make(self, text: str) -> tuple[bytes, list[str]]:
        data, told = word(text)
        self.whole(data)
        return data, told

    def test_it_stands_below_its_table(self):
        data, told = self.make(f"# 上半年\n\n## 各店\n\n各店都涨了。\n\n{SHOPS}\n图表：柱形图，标题：各店销售额\n\n下面说原因。\n")
        self.assertEqual(order(data), "HH-TC-")
        self.assertEqual(told, ["图 1（「各店」下面）：柱形图「各店销售额」，横轴是店：人民路、解放路、开发区；画的是一季度（万元）、二季度（万元）"])
        root, = charts(data)
        self.assertEqual(shown(root), ("柱形图", "各店销售额", {"一季度（万元）": {"人民路": "120.5", "解放路": "98", "开发区": "64"}, "二季度（万元）": {"人民路": "132", "解放路": "101.2", "开发区": "77"}}))
        self.assertEqual(refs(root)[:3], ["'Sheet1'!$B$1", "'Sheet1'!$A$2:$A$4", "'Sheet1'!$B$2:$B$4"])  # of its own workbook: 编辑数据 opens that
        self.assertIn("| 2 | 人民路 | 120.5 | 132 |", office.read(parts_of(data)["word/embeddings/Microsoft_Excel_Worksheet1.xlsx"]))
        with mock.patch("time.localtime", return_value=(2031, 1, 1, 0, 0, 0, 0, 1, 0)):
            self.assertTrue(documents.same(data, word(f"# 上半年\n\n## 各店\n\n各店都涨了。\n\n{SHOPS}\n图表：柱形图，标题：各店销售额\n\n下面说原因。\n")[0]))

    def test_it_fits_on_the_page(self):
        many = table("店 销售额", *(f"第{i}家店 {i * 7 % 50 + 3}" for i in range(1, 60)))
        for line, md in (("柱形图", SHOPS), ("饼图", HEADS), ("条形图", many), ("折线图", many)):
            data, _ = self.make(f"{md}\n图表：{line}\n")
            size = ET.fromstring(parts_of(data)["word/document.xml"]).find(f".//{WP}extent")
            self.assertLessEqual(int(size.get("cx")), 5274310)  # 14.65 cm, the width of the text
            self.assertTrue(2_500_000 < int(size.get("cy")) <= 8_000_000, line)

    def test_ids_are_there_once(self):
        """Word calls a file damaged, now and then, in which two drawings have the same."""
        with mock.patch.object(office_make._Doc, "image", autospec=True, side_effect=office_make._Doc.image) as image:
            data = office_make.word(f"![图](a.png)\n\n{SALES}\n图表：柱形图\n\n![图](a.png)\n\n图表：饼图，数据：成本\n", lambda src: (b"x", "png", 100, 50), [])
        self.assertEqual(image.call_count, 2)
        ids = [e.get("id") for e in ET.fromstring(parts_of(data)["word/document.xml"]).iter(WP + "docPr")]
        self.assertEqual(sorted(ids), ["1", "2", "3", "4"])

    def test_without_the_table(self):
        for more in ("不带表格", "只要图", "不要表格", "去掉表格"):
            data, _ = self.make(f"## 各店\n\n单位：万元\n\n{SALES}\n图表：柱形图，标题：各店，数据：销售额，{more}\n\n说明。\n")
            self.assertEqual(order(data), "HC-", more)
            self.assertEqual(shown(*charts(data))[1], "各店（万元）")  # what stood over the table goes with its numbers
        self.assertEqual(order(self.make(f"{SALES}\n图表：柱形图，不带表格\n图表：饼图，数据：成本，带表格\n")[0]), "TCC")
        self.assertEqual(order(self.make(f"单位：万元\n\n{SALES}\n图表：柱形图\n")[0]), "-TC")
        self.assertEqual(order(self.make(f"说一句。\n单位：万元\n\n图表：柱形图，不带表格\n\n{SALES}")[0]), "-C")  # what else is said there stays

    def test_to_which_table_it_belongs(self):
        two = f"{SALES}\n\n%s{HEADS}\n%s"
        for md, want, first in ((two % ("图表：柱形图\n\n", "图表：条形图\n"), "TCTC", "销售额"), (two % ("", "图表：条形图\n"), "TTC", "人数"), (f"图表：柱形图\n\n{SALES}\n## 二\n{HEADS}\n图表：饼图\n", "CTHTC", "销售额"),
                                (f"## 一\n{SALES}\n## 二\n图表：柱形图\n\n{HEADS}\n## 三\n\n{SHOPS}", "HTHCTHT", "人数")):
            data, _ = self.make(md)
            self.assertEqual((order(data), [*shown(charts(data)[0])[2]][0]), (want, first), md)

    def test_the_names_in_it_decide_where_the_place_does_not(self):
        months = "| 月份 | 客流 |\n| --- | --- |\n| 1月 | 500 |\n| 2月 | 700 |\n"
        for text, want, places in ((f"图表：柱形图，标题：各店销售额\n\n{SALES}\n图表：饼图，标题：各店销售额占几成\n\n{months}", ["甲、乙", "甲、乙"], "CTCT"), (f"{SALES}\n说一句。\n\n图表：柱形图，标题：各店销售额\n\n{months}", ["甲、乙"], "T-CT"),
                                   (f"{SALES}\n说一句。\n\n图表：折线图，标题：每月客流\n\n{months}", ["1月、2月"], "T-CT"), (f"{SALES}\n图表：柱形图，标题：客流（个）\n\n{months}\n图表：折线图\n", ["甲、乙", "1月、2月"], "TCTC"),
                                   (f"{SALES}\n图表：柱形图，数据：客流\n\n{months}\n图表：折线图\n", ["1月、2月", "1月、2月"], "TCTC")):
            data, _ = self.make(text)
            self.assertEqual((["、".join(next(iter(shown(x)[2].values()))) for x in charts(data)], order(data)), (want, places), text)

    def test_a_heading_that_asks_right_below_its_table(self):
        for text, want in ((f"## 各店\n\n{SALES}\n## 图表：柱形图，标题：各店收支\n", "HTC"), (f"## 图表：柱形图，标题：各店收支\n\n{SALES}\n图表：条形图\n", "HTC"), (f"## 图表：柱形图，标题：各店收支\n\n{SALES}\n图表：饼图，标题：各店成本\n", "HTCC")):
            data, told = self.make(text)
            self.assertEqual((order(data), len(charts(data))), (want, want.count("C")), text)
            self.assertEqual(office_wish.missed(text, documents.words(data)), [], text)

    def test_what_stayed_words_is_told(self):
        for line in ("- 图表：柱形图，标题：各店收支", "1. 图表：柱形图，标题：各店收支"):
            text = f"## 各店\n\n{SALES}\n## 图\n\n{line}\n"
            data, told = self.make(text)
            self.assertEqual((charts(data), told), ([], []))
            self.assertEqual(office_wish.missed(text, documents.words(data)), [f"「{line}」当成文字写进去了。要画成图，单独写一行，放在它的表格下面，前面不加 # 和 -；数在 Excel 里的，写「文件：费用.xlsx，表：六月」"])
        for text in (f"{SALES}\n图表：柱形图\n", "```\n图表：柱形图\n```\n", "图表：见第 5 页的折线图\n"):
            self.assertEqual(office_wish.missed(text, documents.words(self.make(text)[0])), [], text)

    def test_a_section_without_a_table(self):
        """The one further up is of something else: a chart of that with this title would say what is not so."""
        with self.assertRaisesRegex(ValueError, "^「二、客流」下面的「图表：折线图，标题：客流」：这一节里没有表格，没有数可以画。把这一行放在它的表格下面"):
            word(f"## 一、费用\n{SALES}\n## 二、客流\n\n图表：折线图，标题：客流\n")
        with self.assertRaisesRegex(ValueError, "^「图表：柱形图」：这份文件里没有表格"):
            word("说一句。\n\n图表：柱形图\n")

    def test_a_heading_that_asks(self):
        data, told = self.make(f"# 报告\n\n### 图表：柱形图，标题：各店销售额\n\n见下表。\n\n{SALES}\n再说一句。\n")
        self.assertEqual(order(data), "HH-TC-")
        self.assertIn("# 各店销售额\n", office.read(data))
        self.assertEqual(told, ["图 1（「各店销售额」下面）：柱形图「各店销售额」，横轴是店：甲、乙；画的是销售额、成本"])
        self.assertEqual(order(self.make(f"### 图表：柱形图，标题：各店\n{SALES}\n图表：柱形图，标题：各店\n")[0]), "HTC")  # said twice, drawn once
        self.assertEqual(order(self.make("### 图表：柱形图\n\n说一句。\n")[0]), "H-")
        for after in ("", f"### 二\n{SALES}"):  # what looks like its table is code
            with self.assertRaisesRegex(ValueError, "^「柱形图」下面的「### 图表：柱形图」：这一节里没有表格"):
                word(f"### 图表：柱形图\n\n```\n{SALES}```\n{after}")

    def test_what_it_is_called_when_nobody_says_so(self):
        for above, title in (("## 二、各店的收支\n", "各店的收支"), ("表 1 各店的收支\n\n", "各店的收支"), ("**表1-2：各店的收支**\n\n", "各店的收支"), ("## 各店的收支\n\n单位：万元\n\n", "各店的收支（万元）"), ("## 收支\n单位：万元\n\n图表：饼图，数据：成本\n\n", "收支（万元）"),
                             ("表 3　各店的收支（单位：元）\n", "各店的收支（单位：元）"), ("见表 2 的说明\n\n", ""), ("## 收支\n\n甲店开得早，乙店今年才开。\n\n", ""), ("## 数据\n", "")):
            self.assertEqual(shown(charts(self.make(f"{above}{SALES}\n图表：柱形图\n")[0])[-1])[1], title, above)
        self.assertEqual(shown(*charts(self.make(f"## 各店的人\n{HEADS}\n图表：柱形图\n")[0]))[1], "人数")

    def test_no_title_at_all(self):
        for md, kind in ((SALES, "柱形图"), (HEADS, "折线图"), (HEADS, "饼图")):
            data, _ = self.make(f"## 各店\n{md}\n图表：{kind}，标题：无\n")
            root, = charts(data)
            self.assertEqual((shown(root)[1], root.find(f".//{C}autoTitleDeleted").get("val"), root.find(f".//{C}legend") is not None), ("", "1", kind != "饼图"))  # what is counted stands below
            text = office.read(data)
            self.assertIn(f"\n\n图表：{kind}" + "，标题：无" * (md is HEADS) + "\n", text)

    def test_lines_that_stay_words(self):
        for text, want in ((f"{SALES}\n说明。\n\n- 图表：柱形图放在第 3 页\n", "T--"), ("- 图表：各店销售额柱形图\n- 表格：明细\n", "--"), (f"{SALES}\n图表：见第 5 页的折线图\n", "T-"),
                           (f"```\n图表：柱形图\n```\n{SALES}", "-T"), (f"{SALES}\n图 1：各店销售额\n", "T-")):
            data, told = self.make(text)
            self.assertEqual((order(data), told), (want, []), text)

    def test_as_models_write_it(self):
        for text, want in ((f"{SALES}- 图表：柱形图，标题：各店\n", "TC"), (f"{SALES}**图表：柱形图，标题：各店**\n说一句。\n", "TC-"), (f"说一句。\n图表：柱形图，标题：各店\n{SALES}", "-CT"),
                           (f"{SALES}图表：柱形图\n标题：各店\n数据：成本\n\n说一句。\n", "TC-"), (f"{SALES}> 图表：柱形图，标题：各店\n", "TC"),
                           (f"1. 各店：\n\n   {SALES.strip().replace(chr(10), chr(10) + '   ')}\n\n   图表：柱形图，标题：各店\n2. 再说一句\n", "-TC-")):
            self.assertEqual(order(self.make(text)[0]), want, text)
        self.assertEqual(shown(*charts(self.make(f"{SALES}图表：柱形图\n标题：各店\n数据：成本\n")[0]))[1:], ("各店", {"成本": {"甲": "70", "乙": "60"}}))

    def test_a_table_in_a_point_of_a_list(self):
        self.assertEqual(order(word("1. 各店：\n   | 店 | 额 |\n   |---|---|\n   | 甲 | 3 |\n2. 完\n")[0]), "-T-")

    def test_what_cannot_be_drawn(self):
        for md, line, why in ((SALES, "图表：雷达图", "雷达图还画不了。能画的有柱形图、"), (SALES, "图表：柱形图，数据：利润", "表里没有叫「利润」的列或行"),
                              (table("店 销售额", "甲 =1+2", "乙 =3+4"), "图表：柱形图", "这张图里的数是公式，Word 和 PPT 不会算。把算好的数写进去。")):
            self.cannot(why, f"## 各店\n{md}", line, lambda t: word(t))
            self.cannot(f"「各店」下面的「{line}」：", f"## 各店\n{md}", line, lambda t: word(t))

    def test_several_of_one_table(self):
        _, told = self.make(f"{SALES}\n\n{HEADS}\n图表：柱形图\n图表：饼图\n")
        self.assertIn("几张图画的是同一张表格，上面有表格没画", told[-1])
        _, told = self.make(f"## 一\n{SALES}\n## 二\n{HEADS}\n图表：柱形图\n图表：饼图\n")
        self.assertEqual(len(told), 2)

    def test_only_where_it_was_asked_for(self):
        """What was spoken of in a meeting or a conversation is no order to draw."""
        text = f"{SALES}\n图表：雷达图，标题：各店\n"
        self.assertEqual(order(office_make.word(text)), "T-")
        self.assertEqual(order(past.made(Path("对话.docx"), text)), "T-")


class Read(Case):
    def again(self, md: str) -> tuple[str, bytes, bytes]:
        data = word(md)[0]
        text = office.read(data)
        return text, data, word(text)[0]

    def test_written_once_more_it_has_the_same_charts(self):
        """The model reads it, changes a word and writes the whole again."""
        for md, line in ((SHOPS, "图表：柱形图，标题：各店销售额"), (SHOPS, "图表：饼图，数据：二季度，不带表格"), (table("产品 1月 2月 3月", "茶 3 4 7", "水 5 1 6"), "图表：折线图"), (table("店 占比", "甲 60%", "乙 40%"), "图表：饼图"),
                         (table("店 1月 2月", "甲 3 4", "乙 5 1"), "图表：折线图，按列"), (table("名称 甲 乙", "人数 3 4"), "图表：条形图"), (table("店 数", "甲 3", "乙 -", "丙 4"), "图表：堆积柱形图，标题：数"),
                         (table("店 销售额 客流", "甲 ¥1,200.50 300", "乙 ¥980 210", "合计 ¥2,180.50 510"), "图表：柱形图，数据：销售额，标题：各店"), (table("店 销售额", "甲 120万元", "乙 98万元"), "图表：柱形图"),
                         (table("店 数", "甲 3", "乙 4", "合计 7"), "图表：柱形图，全画")):
            text, data, more = self.again(f"## 各店\n\n{md}\n{line}\n\n说一句。\n")
            self.assertEqual(shown(*charts(more)), shown(*charts(data)), text)
            self.assertEqual(order(more), order(data), text)
            self.assertEqual(len(re.findall("^\\| ---", text, re.M)), 1, text)  # its numbers stand there once

    def test_the_line_goes_with_the_table_above(self):
        self.assertEqual(self.again(f"## 各店\n\n{SHOPS}\n图表：柱形图，标题：各店销售额\n\n说一句。\n")[0],
                         "## 各店\n\n| 店 | 一季度（万元） | 二季度（万元） |\n| --- | --- | --- |\n| 人民路 | 120.5 | 132 |\n| 解放路 | 98 | 101.2 |\n| 开发区 | 64 | 77 |\n\n图表：柱形图，标题：各店销售额\n\n说一句。\n")

    def test_numbers_of_its_own(self):
        """No table above says what it shows: the numbers stand there, and the line leaves their table out."""
        want = "| 店 | 销售额 |\n| --- | --- |\n| 甲 | 120 |\n| 乙 | 98 |\n图表：柱形图，标题：销售额，不带表格"
        self.assertIn(want, office.read(word(f"{SALES}\n图表：柱形图，数据：销售额，不带表格\n")[0]).replace("|  | 销售额 |", "| 店 | 销售额 |"))
        data = word(f"{SALES}\n图表：柱形图，数据：销售额\n")[0]
        parts = parts_of(data)
        later = packed({**parts, "word/document.xml": parts["word/document.xml"].replace(b">120<", b">150<")})  # somebody has changed the table, and not the chart
        self.assertIn("| 甲 | 150 | 70 |", office.read(later))
        self.assertIn("| 甲 | 120 |\n| 乙 | 98 |\n图表：柱形图，标题：销售额，不带表格", office.read(later))

    def test_in_a_cell_and_beside_words(self):
        data = word(f"{SALES}\n图表：柱形图，标题：各店\n")[0]
        parts = parts_of(data)
        doc = parts["word/document.xml"].decode()
        run = re.search(r"<w:r><w:drawing>.*?</w:drawing></w:r>", doc)[0]
        alone = re.search(r"<w:p>(?:(?!</w:p>).)*<w:drawing>.*?</w:p>", doc)[0]
        cell = doc.replace(alone, "").replace(">甲</w:t></w:r>", f">甲</w:t></w:r>{run}", 1)
        self.assertIn("| 甲[柱形图「各店」] | 120 | 70 |", office.read(packed({**parts, "word/document.xml": cell.encode()})))
        beside = doc.replace(run, f"<w:r><w:t>看这张：</w:t></w:r>{run}")
        self.assertIn("看这张：\n\n图表：柱形图，标题：各店\n", office.read(packed({**parts, "word/document.xml": beside.encode()})))

    def test_in_a_text_box(self):
        """People put charts in them to move them about."""
        parts = parts_of(word(f"{SALES}\n图表：柱形图，标题：各店\n")[0])
        doc = parts["word/document.xml"].decode()
        alone = re.search(r"<w:p>(?:(?!</w:p>).)*<w:drawing>.*?</w:p>", doc)[0]
        box = f"<w:p><w:r><w:pict><v:shape xmlns:v='urn:schemas-microsoft-com:vml'><v:textbox><w:txbxContent>{alone}<w:p><w:r><w:t>图 1</w:t></w:r></w:p></w:txbxContent></v:textbox></v:shape></w:pict></w:r></w:p>"
        self.assertTrue(office.read(packed({**parts, "word/document.xml": doc.replace(alone, box).encode()})).endswith("\n\n[[柱形图「各店」] 图 1]\n"))

    def test_a_damaged_chart_is_in_nobodys_way(self):
        parts = parts_of(word(f"{SALES}\n图表：柱形图\n\n说一句。\n")[0])
        text = office.read(packed({**parts, "word/charts/chart1.xml": b"<c:chartSpace"}))
        self.assertIn("[1 个图表，读不出来]\n\n说一句。", text)

    def test_words_changed_around_it(self):
        data = word(f"{SALES}\n图表：柱形图\n\n说一句。\n")[0]
        after = documents.edited(Path("a.docx"), data, {"old_text": "说一句。", "new_text": "说两句。"})
        notes = documents.left_behind(data, after)
        self.assertEqual((shown(*charts(after)), notes), (shown(*charts(data)), []))
        self.assertIn("图表：柱形图\n\n说两句。", office.read(after))

    def test_a_table_changed_above_it(self):
        """The chart has numbers of its own: that it stays behind has to be said."""
        data = word(f"## 各店\n{SALES}\n图表：柱形图，标题：各店\n\n## 人\n{HEADS}\n图表：饼图，标题：人数\n")[0]
        after = documents.edited(Path("a.docx"), data, {"old_text": "| 甲 | 120 | 70 |", "new_text": "| 甲 | 150 | 70 |"})
        notes = documents.left_behind(data, after)
        self.assertIn("| 甲 | 150 | 70 |", office.read(after))
        self.assertEqual(notes, ["「各店」这张图画的还是原来的数：图不跟着表格变。要一起改，在 charts 里写「改图：「各店」，更新数」。"])
        after = documents.edited(Path("a.docx"), data, {"old_text": "| 甲 | 12 |", "new_text": "| 甲店 | 12 |"})
        notes = documents.left_behind(data, after)
        self.assertIn("「人数」这张图", notes[0])

    def test_a_table_changed_below_its_chart(self):
        for name in ("a.docx", "a.pptx"):
            data = documents.made(Path(name), f"## 各店\n\n图表：柱形图，标题：各店，带表格\n\n{SALES}\n", [])
            after = documents.edited(Path(name), data, {"old_text": "| 甲 | 120 | 70 |", "new_text": "| 甲 | 150 | 70 |"})
            way = "「各店」" if name == "a.docx" else "第 1 张图"  # (on a slide the title of the page is that of its chart)
            self.assertRegex("".join(documents.left_behind(data, after)), f"这张图画的还是原来的数：.*写「改图：{way}，更新数」", name)
            now, notes = documents.with_charts(Path(name), after, {"charts": f"改图：{way}，更新数"})  # and that does it
            self.assertRegex("".join(notes), "更新了数（数取自(文件里|第 1 页)的表格）", name)
            self.assertEqual(documents.left_behind(after, now), [], name)

    def test_no_new_chart_in_a_file_that_is_there(self):
        """The line would only be words in it."""
        for name in ("a.docx", "a.pptx"):
            data = documents.made(Path(name), f"## 各店\n\n- 甲店最高\n\n{SALES}\n图表：柱形图，标题：各店\n", [])
            with self.assertRaisesRegex(ValueError, "写在 charts 里：“图表：饼图，标题：成本”"):
                documents.edited(Path(name), data, {"old_text": "甲店最高", "new_text": "甲店最高\n图表：饼图，标题：成本"})
            self.assertIn("甲店最低", office.read(documents.edited(Path(name), data, {"old_text": "甲店最高", "new_text": "甲店最低"})))

    def test_words_of_a_chart(self):
        data = word(f"{SALES}\n图表：柱形图，标题：各店\n")[0]
        with self.assertRaisesRegex(ValueError, "它读得出来，但是在图表"):
            documents.edited(Path("a.docx"), data, {"old_text": "图表：柱形图，标题：各店", "new_text": "图表：饼图"})

    def test_what_became_of_it_is_told(self):
        a, b, c, d = (word(x)[0] for x in (f"{SALES}\n说一句。\n", f"{SALES}\n图表：柱形图，标题：各店\n\n说一句。\n", f"{SALES}\n图表：折线图，标题：各店\n\n说一句。\n",
                                          f"{SALES.replace('120', '150')}\n图表：柱形图，标题：各店\n\n说一句。\n"))
        says = lambda x, y: changed.text(changed.told("a.docx", x, y))
        self.assertEqual(says(a, b), "加了 1 个图表：\n- 图表：加了柱形图「各店」")
        self.assertEqual(says(b, c), "改了 1 个图表：\n- 图表：柱形图「各店」 → 折线图「各店」")
        self.assertIn("柱形图「各店」里的数改了", says(b, d))
        self.assertIn("少了 1 个图表", says(b, a))


if __name__ == "__main__":
    unittest.main()
