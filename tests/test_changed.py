"""改了哪几格、哪几个字 (changed.py): two versions of a made-up table, letter or slides, and what is said of them. The tables are written here by
hand, the way the libraries that scripts use write them: a row put in by openpyxl does not take the formulas along, pandas loses charts."""
from __future__ import annotations

import io
import os
import random
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock
from xml.sax.saxutils import escape

from voiceclaude import changed, documents, native_files, native_tools, session_store

from . import test_documents as docs, test_engine_native as engine

R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
RELS = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{}</Relationships>'
FEES = [["项目", "金额", "说明"], ["房租", 1200, "每月"], ["水费", 80, "每月"], ["电费", 120, "每月"], ["网费", 99, "每月"], ["保洁", 300, "两周一次"], ["合计", "=SUM(B2:B6)", None]]
NAMES = "张三 李四 王五 赵六 钱七 孙八 周九 吴十 郑一 冯二 陈明 褚月".split()
SALES = [["姓名", "部门", "销售额"]] + [[n, ["北京分公司", "上海分公司", "广州分公司"][i % 3], 500 + 37 * i] for i, n in enumerate(NAMES)]


def packed(parts: dict[str, str | bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, text in parts.items():
            z.writestr(name, text)
    return out.getvalue()


def main(part: str) -> str:
    return RELS.format(f'<Relationship Id="rId1" Type="{R}/officeDocument" Target="{part}"/>')


def name_of(column: int) -> str:
    return (chr(64 + (column - 1) // 26) if column > 26 else "") + chr(65 + (column - 1) % 26)


def book(sheets: dict[str, list[list]] | list[list], more: dict[str, str | bytes] | None = None) -> bytes:
    """A workbook with these rows. A text that begins with = is a formula."""
    sheets = sheets if isinstance(sheets, dict) else {"费用": sheets}

    def cell(r: int, c: int, v) -> str:
        at = f"{name_of(c)}{r}"
        if v is None:
            return ""
        if isinstance(v, str):
            return f'<c r="{at}"><f>{escape(v[1:])}</f></c>' if v.startswith("=") else f'<c r="{at}" t="inlineStr"><is><t xml:space="preserve">{escape(v)}</t></is></c>'
        return f'<c r="{at}"><v>{v!r}</v></c>'
    parts = {"[Content_Types].xml": "<Types/>", "_rels/.rels": main("xl/workbook.xml"),
             "xl/workbook.xml": f'<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" xmlns:r="{R}"><sheets>'
                                + "".join(f'<sheet name="{n}" sheetId="{i}" r:id="rId{i}"/>' for i, n in enumerate(sheets, 1)) + "</sheets></workbook>",
             "xl/_rels/workbook.xml.rels": RELS.format("".join(f'<Relationship Id="rId{i}" Type="{R}/worksheet" Target="worksheets/sheet{i}.xml"/>' for i in range(1, len(sheets) + 1)))}
    for i, rows in enumerate(sheets.values(), 1):
        parts[f"xl/worksheets/sheet{i}.xml"] = ('<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
                                                + "".join(f'<row r="{r}">{"".join(cell(r, c, v) for c, v in enumerate(row, 1))}</row>' for r, row in enumerate(rows, 1)) + "</sheetData></worksheet>")
    return packed({**parts, **(more or {})})


def letter(*what, more: dict[str, str | bytes] | None = None) -> bytes:
    """A Word file: texts are paragraphs ("# …" a heading), lists of lists are tables."""
    def p(t: str) -> str:
        head = '<w:pPr><w:outlineLvl w:val="0"/></w:pPr>' if t.startswith("# ") else ""
        return f'<w:p>{head}<w:r><w:t xml:space="preserve">{escape(t.removeprefix("# "))}</w:t></w:r></w:p>'
    body = "".join(p(x) if isinstance(x, str) else "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{p(c)}</w:tc>" for c in row) + "</w:tr>" for row in x) + "</w:tbl>" for x in what)
    return packed({"[Content_Types].xml": "<Types/>", "_rels/.rels": main("word/document.xml"), **(more or {}),
                   "word/document.xml": f'<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>{body}</w:body></w:document>'})


def with_(rows: list[list], **cells) -> list[list]:
    """The same rows with other cells: B2=1500."""
    rows = [list(r) for r in rows]
    for at, v in cells.items():
        c, r = ord(at[0]) - 65, int(at[1:]) - 1
        while len(rows) <= r:
            rows.append([])
        rows[r] += [None] * (c + 1 - len(rows[r]))
        rows[r][c] = v
    return rows


def swap(raw: bytes, part: str, *pairs: tuple[str, str]) -> bytes:
    """The same file with other words in one of its parts."""
    parts = docs.parts_of(raw)
    for was, now in pairs:
        assert was.encode() in parts[part], (part, was)
        parts[part] = parts[part].replace(was.encode(), now.encode())
    return packed(parts)


def text(a: bytes | None, b: bytes | None, name: str = "费用.xlsx", most: int = 20) -> str:
    return changed.text(changed.told(name, a, b), most)


class CellTests(unittest.TestCase):
    maxDiff = None

    def test_one_cell(self):
        what = changed.told("费用.xlsx", book(FEES), book(with_(FEES, B2=1500)))
        self.assertEqual(what["rows"], [{"at": "B2", "of": "房租，金额", "was": "1200", "now": "1500"}])
        self.assertEqual((what["says"], what["more"]), ("动了 1 格", 0))
        self.assertEqual(changed.text(what), "动了 1 格：\n- B2（房租，金额）：1200 → 1500")
        self.assertEqual(changed.brief(what), "B2 从 1200 改成 1500")
        self.assertEqual(changed.spoken(what), "动了 1 格。B2，房租，金额，从 1200 改成 1500。")

    def test_filled_and_emptied(self):
        self.assertEqual(text(book(FEES), book(with_(FEES, C4=None, C7="含税"))), "动了 2 格：\n- C4（电费，说明）：每月 → 空\n- C7（合计，说明）：空 → 含税")
        what = changed.told("费用.xlsx", book(FEES), book(with_(FEES, C4=None, C7="含税")))
        self.assertEqual(changed.spoken(what), "动了 2 格。C4，电费，说明，清空了，原来是 每月；C7，合计，说明，填上了 含税。")
        self.assertEqual(changed.brief(what), "动 2 格")

    def test_what_cannot_be_seen(self):
        a, b = [["姓名", "数量"], [" 张三", "12"], ["李四", 7]], [["姓名", "数量"], ["张三", 12], ["李四", 7]]
        self.assertEqual(text(book(a), book(b)), "动了 2 格：\n- A2（姓名）：␣张三 → 张三\n- B2（张三，数量）：12（文字） → 12（数字）")

    def test_nothing_is_another_one(self):
        self.assertEqual(changed.told("费用.xlsx", book(FEES), book(FEES)), {})  # the same bytes
        self.assertEqual(text(book(FEES), book(FEES, {"xl/styles.xml": "<x/>"})), "格子里的内容没变。")
        self.assertEqual(text(book(with_(FEES, B2=1.1)), book(with_(FEES, B2=1.1000000000000001), {"xl/styles.xml": "<x/>"})), "格子里的内容没变。")
        self.assertEqual(text(letter("甲", "乙"), swap(letter("甲", "乙"), "word/document.xml", ("<w:r>", "<w:r><w:rPr><w:b/></w:rPr>")), "a.docx"), "文字没变。")
        self.assertEqual(text(docs.slides(), swap(docs.slides(), "ppt/slides/slide1.xml", ('b="1"', 'b="0"')), "a.pptx"), "文字没变。")

    def test_formulas(self):
        self.assertEqual(text(book(FEES), book(with_(FEES, B7="=SUM(B2:B6)*1.1"))), "动了 1 格：\n- B7（合计，金额）：=SUM(B2:B6) → =SUM(B2:B6)*1.1")
        what = changed.told("费用.xlsx", book(FEES), book(with_(FEES, B7=1799)))
        self.assertEqual(changed.text(what), "动了 1 格：\n- B7（合计，金额）：=SUM(B2:B6) → 1799（不再是公式）")
        self.assertEqual(what["check"], {"lost": "1 格公式没了（B7）"})
        self.assertEqual(changed.spoken(what), "动了 1 格。B7，合计，金额，从 公式 改成 1799（不再是公式）。")

    def test_the_same_in_many_places(self):
        b = [[v if v != "北京分公司" else "北京总部" for v in r] for r in SALES]
        self.assertEqual(text(book(SALES), book(b)), "动了 4 格：\n" + "\n".join(f"- B{r}（{n}，部门）：北京分公司 → 北京总部" for r, n in ((2, "张三"), (5, "赵六"), (8, "周九"), (11, "冯二"))))
        many = [["姓名", "部门"]] + [[f"第{i}位", "北京分公司" if i % 2 else "上海分公司"] for i in range(1, 41)]
        self.assertEqual(text(book(many), book([[v if v != "北京分公司" else "北京总部" for v in r] for r in many])), "动了 20 格：\n- B2、B4、B6 等 20 格：北京分公司 → 北京总部")

    def test_a_whole_column(self):
        rows = [["姓名", "销售额"]] + [[f"第{i}位", 100 * i] for i in range(1, 31)]
        self.assertEqual(text(book(rows), book([rows[0]] + [[n, v * 2] for n, v in rows[1:]])), "动了 30 格：\n- B2:B31（销售额）：30 格：100 → 200、200 → 400、300 → 600 …")

    def test_an_area(self):
        rows = [["品种", *(f"{m}月" for m in range(1, 13))]] + [[f"第{r}种", *(r * 10 + c for c in range(12))] for r in range(1, 11)]
        self.assertEqual(text(book(rows), book([rows[0]] + [[r[0], *(v + 1 for v in r[1:])] for r in rows[1:]])), "动了 120 格：\n- B2:M11（1月 … 12月）：120 格：10 → 11、11 → 12、12 → 13 …")

    def test_places_all_over(self):
        rows = [[f"列{c}" for c in range(1, 9)]] + [[r * 100 + c for c in range(8)] for r in range(1, 80)]
        b = [list(r) for r in rows]
        for i in range(1, 79, 2):
            b[i][i * 3 % 8] = f"改{i}"
        what = changed.told("费用.xlsx", book(rows), book(b))
        self.assertEqual(what["says"], "动了 39 格")
        self.assertLessEqual(len(what["rows"]), changed.MOST)
        told = sum(int(r["at"].split(" 等 ")[1].split(" ")[0]) if " 等 " in r["at"] else 1 for r in what["rows"])
        self.assertEqual(told + what["more"], 39)
        few = changed.cut(what, 5)
        self.assertEqual((len(few["rows"]), few["more"]), (5, what["more"] + len(what["rows"]) - 5))
        self.assertTrue(changed.text(what, 5).endswith(f"\n…还有 {few['more']} 处没有列出"))
        self.assertIn("，等等。", changed.spoken(what))


class NameTests(unittest.TestCase):
    """What a cell is called by. Where it is not sure which word says that, there is none."""
    people = [["张三", "销售部", 100], ["李四", "财务部", 200], ["王五", "市场部", 300], ["赵六", "人事部", 400]]
    named = [
        ("a heading", [["姓名", "部门", "金额"], *people], {"C3": "李四，金额", "B4": "王五，部门", "A2": "姓名", "C1": "表头"}),
        ("no heading", people, {"C2": "李四", "B3": "王五"}),
        ("no heading, words only", [r[:2] for r in people], {"B2": "李四"}),
        ("words only", [["姓名", "部门"], *(r[:2] for r in people)], {"B3": "李四，部门"}),
        ("words that nobody knows, with numbers below", [["水果", "重"], ["苹果", 3], ["梨", 5]], {"B3": "梨，重"}),
        ("words that nobody knows", [["水果", "谁带"], ["苹果", "小王"], ["梨", "小李"]], {"B3": "梨"}),
        ("a title and who made it", [["费用报销明细表"], ["部门：财务部", None, None, "日期：2025年1月"], ["序号", "姓名", "项目", "金额"], [1, "张三", "差旅", 100], [2, "李四", "餐费", 200]],
         {"D5": "李四，金额", "D2": "", "A1": ""}),
        ("a heading of two lines", [["姓名", "一季度", None, "二季度", None], [None, "1月", "2月", "3月", "4月"], ["张三", 1, 2, 3, 4], ["李四", 5, 6, 7, 8]], {"C4": "李四，2月", "E3": "张三，4月"}),
        ("a second line below it", [["序号", "姓名", "工资", None, "备注"], [None, None, "基本", "岗位"], [1, "张三", 1, 2, "x"], [2, "李四", 5, 6, "y"]], {"D4": "李四，岗位", "C3": "张三，工资", "E4": "李四，备注"}),
        ("cells put together", [["部门", "姓名", "金额"], ["销售部", "张三", 1], [None, "李四", 2], ["财务部", "王五", 3], [None, "赵六", 4]], {"C3": "李四，金额", "C4": "王五，金额", "B5": "姓名"}),
        ("one below the other", [["姓名", "金额", "备注"], ["张三", 100, "x"], ["李四", 200, "y"], [], ["项目", "数量", "单价"], ["桌子", 5, 10], ["椅子", 8, 20]], {"B3": "李四，金额", "B7": "椅子，数量", "C6": "桌子，单价"}),
        ("without a gap", [["姓名", "金额", "备注"], ["张三", 100, "x"], ["李四", 200, "y"], ["项目", "数量", "单价"], ["桌子", 5, 10], ["椅子", 8, 20]], {"B3": "李四，金额", "B6": "椅子，数量", "C5": "桌子，单价"}),
        ("with one word between", [["一、收入"], ["项目", "金额"], ["卖货", 100], ["二、支出"], ["项目", "花了"], ["进货", 60]], {"B3": "卖货，金额", "B6": "进货，金额"}),
        ("side by side", [["姓名", "金额", None, "项目", "数量"], ["张三", 100, None, "桌子", 5], ["李四", 200, None, "椅子", 8]], {"B2": "张三，金额", "E3": "椅子，数量"}),
        ("a gap before the total", [["项目", "金额"], ["房租", 1200], ["水费", 80], [], ["合计", 1280]], {"B5": "合计，金额"}),
        ("a gap between columns", [["姓名", None, "金额"], ["张三", None, 100], ["李四", None, 200]], {"C3": "李四，金额"}),
        ("a form", [["姓名", "张三", "性别", "男"], ["部门", "财务部", "电话", "13800000000"], ["入职日期", "2020年1月", "职务", "会计"]], {"B1": "姓名", "D2": "电话", "B3": "入职日期", "D3": "职务"}),
        ("a narrow form", [["姓  名：", "张三"], ["家庭住址：", "北京"], ["年龄", 25]], {"B2": "家庭住址", "B3": "年龄"}),
        ("a line of a form", [["报价单"], ["联系人", "王经理", "部门", "销售二部"]], {"B2": "联系人", "D2": "部门"}),
        ("a line of a form, and the table right below it", [["联系人", "王经理"], ["名称", "数量"], ["桌子", 2], ["椅子", 4]], {"B1": "联系人", "B4": "椅子，数量"}),
        ("known and not known", [["品名", "谁带"], ["苹果", "小王"], ["梨", "小李"]], {"B3": "梨，谁带"}),
        ("a form above a table", [["报价单"], ["联系人", "王经理", "电话", "13800000000"], [], ["名称", "数量", "单价"], ["桌子", 2, 100], ["椅子", 4, 50]], {"B2": "联系人", "D2": "电话", "B6": "椅子，数量"}),
        ("years", [["项目", "2023", "2024"], ["收入", 100, 200], ["成本", 50, 60], ["利润", 50, 140]], {"C3": "成本，2024"}),
        ("years that are numbers", [["城市", "负责人", 2022, 2023, 2024], ["北京", None, 1, 2, 3], ["上海", "88", None, 5, 6]], {"D3": "上海，2023"}),
        ("only numbers", [[1, 2, 3], [4, 5, 6], [7, 8, 9]], {"B2": ""}),
        ("one column", [["城市"], ["北京"], ["上海"], ["天津"]], {"A3": "城市"}),
        ("in English", [["Name", "Unit price (USD)", "Qty"], ["Pen", 1.5, 10], ["Book", 12, 3]], {"B3": "Book，Unit price (USD)"}),
        ("days in front", [["日期", "早", "晚"], ["2025-01-01", 5, 6], ["2025-01-02", 7, 8]], {"C3": "2025-01-02，晚"}),
        ("months in front", [["月份", "北京", "上海"], ["1月", 5, 6], ["2月", 7, 8]], {"C3": "2月，上海"}),
        ("a timetable", [["节次", "周一", "周二", "周三"], ["第1节", "语文", "数学", "英语"], ["第2节", "数学", "语文", "物理"]], {"C3": "第2节，周二"}),
        ("a timetable on its side", [[None, "第1节", "第2节"], ["周一", "语文", "数学"], ["周二", "数学", "语文"]], {"C3": "周二，第2节"}),
        ("subjects are no heading", [["张三", "语文"], ["李四", "数学"], ["王五", "英语"]], {"B2": "李四"}),
        ("nor is a row of them", [["科目", "状态"], ["语文", "完成"], ["数学", "未完成"], ["英语", "完成"]], {"B3": "数学，状态"}),
        ("a total above", [["2025年销售"], ["合计", None, 300], ["门店", "店长", "销售额"], ["一店", "张三", 100], ["二店", "李四", 200]], {"C2": "合计", "C5": "二店，销售额"}),
        ("words that could stand above one", [["张三", "电话"], ["李四", "邮箱"], ["王五", "手机"]], {"B2": "李四"}),
        ("a column without a word above it", [["部门", "姓名", None], [None, "张三", 100], ["财务", "李四", 200]], {"C3": "李四"}),
        ("who made it, as wide as the table", [["部门：财务部", "制表：张三", "日期：2025年1月"], ["姓名", "部门", "金额"], ["李四", "A", 100], ["王五", "B", 200], ["赵六", "C", 300]], {"C4": "王五，金额"}),
        ("only years above", [[2023, 2024], [100, 200], [50, 60]], {"B2": "2024"}),
        ("a word in a form that nobody knows", [["姓名", "张三"], ["部门", "财务部"], ["爱吃", "面"], ["电话", "13800000000"]], {"B3": "爱吃"}),
        ("a heading as long as a sentence", [["姓名", "这一列写的是每个人在这个月里实际拿到手的钱，单位是元，不含补贴和报销"], ["李四", 100], ["王五", 200]], {"B3": "王五"}),
        ("a form of two lines", [["姓名", "张三", "性别", "男"], ["部门", "财务部", "电话", "13800000000"]], {"B1": "姓名", "D2": "电话"}),
        ("a number of the staff in front", [["工号", "姓名", "金额"], ["A001", "张三", 100], ["A002", "李四", 200]], {"C3": "李四，金额"}),
    ]

    def test_shapes(self):
        for what, rows, want in self.named:
            for at, name in want.items():
                was = rows[int(at[1:]) - 1][ord(at[0]) - 65]
                with self.subTest(what=what, at=at):
                    row, = changed.told("a.xlsx", book(rows), book(with_(rows, **{at: 77 if isinstance(was, int | float) else f"{was[:-1]}9" if was[-1].isdigit() else "别的"})))["rows"]
                    self.assertEqual((row["at"], row.get("of", "")), (at, name))

    def test_several_together(self):
        """From one to another: what they have in common."""
        rows = [["姓名", "1月", "2月"], *([n, i, i * 2] for i, n in enumerate(NAMES, 1)), [], ["项目", "数量"], *([f"第{i}种", i * 7] for i in range(1, 13))]
        now = [[x + 1 if isinstance(x, int) else x for x in r] for r in rows]
        self.assertEqual([x["at"] + x["of"] for x in changed.told("a.xlsx", book(rows), book(now))["rows"]], ["B2:C131月 … 2月", "B16:B27数量"])


class RowTests(unittest.TestCase):
    maxDiff = None

    def test_a_word_beside_the_table(self):
        """It is no new column; two of them are."""
        note = with_(FEES, E3="要核对")
        self.assertEqual((text(book(FEES), book(note)), text(book(note), book(FEES))), ("动了 1 格：\n- E3（水费）：空 → 要核对", "动了 1 格：\n- E3：要核对 → 空"))
        self.assertEqual(text(book(FEES), book(with_(FEES, D1="经手", D2="小王"))), "加了 1 列：\n- D 列：加的，2 格：经手、小王")

    def test_the_same_here_and_there(self):
        """Words in one line; what became another one each time on its own."""
        rows = [["名", "状态", "说明"], *([f"第{i}个", "未付", f"旧{i}"] for i in range(1, 41))]
        now = with_(rows, **{f"B{r}": "已付" for r in range(2, 17, 2)}, **{f"C{r}": f"新的{'一二三四五六七八九十甲乙'[n]}" for n, r in enumerate(range(3, 27, 2))})
        said = text(book(rows), book(now)).split("\n")
        self.assertEqual((said[:3], len(said)), (["动了 20 格：", "- B2、B4、B6 等 8 格：未付 → 已付", "- C3（第2个，说明）：旧2 → 新的一"], 14))

    def test_many_rows_together(self):
        more = [*FEES[:3], *([f"新{i}", i, None] for i in range(12)), *FEES[3:6], ["合计", "=SUM(B2:B18)", None]]
        self.assertEqual(text(book(FEES), book(more)), "加了 12 行：\n- 第 4–15 行：加的 12 行，第一行：新0、0")
        self.assertEqual(text(book(more), book(FEES)), "删了 12 行：\n- 原来的第 4–15 行：删掉了 12 行，第一行：新0、0")
    paid = [r + (["提成"] if i == 0 else [f"=C{i + 1}*0.05"]) for i, r in enumerate(SALES)]

    def put_in(self, at: int, along: bool) -> list[list]:
        """A new row, and the formulas below it went along or did not."""
        rows = [list(r) for r in self.paid]
        rows.insert(at - 1, ["新来的", "北京分公司", 700, f"=C{at}*0.05"])
        return [r[:3] + [f"=C{i}*0.05"] if along and i > 1 else r for i, r in enumerate(rows, 1)]

    def test_a_row_put_in(self):
        self.assertEqual(text(book(self.paid), book(self.put_in(5, True))), "加了 1 行：\n- 第 5 行：加的：新来的、北京分公司、700、=C5*0.05")
        what = changed.told("费用.xlsx", book(self.paid), book(self.put_in(5, False)))  # openpyxl's insert_rows
        self.assertEqual(changed.text(what), "加了 1 行：\n- 第 5 行：加的：新来的、北京分公司、700、=C5*0.05\n- D6:D14（9 格）：公式没有跟着挪，算的不是原来那几格了：=C5*0.05")
        self.assertEqual(what["check"], {"stale": "9 格公式没有跟着挪，算的不是原来那几格了（D6、D7、D8 等）"})
        self.assertEqual(changed.spoken(what), "加了 1 行。第 5 行，加的：新来的、北京分公司、700、公式；D6 到 D14（9 格），公式没有跟着挪，算的不是原来那几格了。")

    def test_rows_above_a_sum(self):
        """The sum takes the new row along, or misses it."""
        def more(formula: str) -> bytes:
            return book([*FEES[:6], ["停车", 500, "每月"], ["合计", formula, None]])
        self.assertEqual(text(book(FEES), more("=SUM(B2:B7)")), "加了 1 行：\n- 第 7 行：加的：停车、500、每月")
        what = changed.told("费用.xlsx", book(FEES), more("=SUM(B2:B6)"))
        self.assertEqual(changed.text(what), "加了 1 行：\n- 第 7 行：加的：停车、500、每月\n- B8：公式没有算到新加的行：=SUM(B2:B6)")
        self.assertEqual(what["check"], {"short": "1 格公式没有算到新加的行（B8）"})

    def test_sums_that_miss_something_wherever_they_stand(self):
        p6 = [["名", "数"], *([f"人{i}", i * 10] for i in range(1, 7))]
        some, mean, new = ["合计", "=SUM(B2:B7)"], ["平均", "=AVERAGE(B2:B7)"], ["新增", 500]

        def short(a, b) -> dict:
            return changed.told("a.xlsx", book(a), book(b)).get("check", {})
        self.assertEqual(short([*p6, some, mean], [*p6, new, some, mean]), {"short": "2 格公式没有算到新加的行（B9、B10）"})
        self.assertEqual(short([*p6, some, mean], [*p6, new, ["合计", "=SUM(B2:B8)"], mean]), {"short": "1 格公式没有算到新加的行（B10）"})
        self.assertEqual(short([*p6, some, mean], [p6[0], new, *p6[1:], ["合计", "=SUM(B3:B8)"], ["平均", "=AVERAGE(B3:B8)"]]), {"short": "2 格公式没有算到新加的行（B9、B10）"})
        above = ["合计", "=SUM(B3:B8)"]
        self.assertEqual(short([p6[0], above, *p6[1:]], [p6[0], above, *p6[1:], new]), {"short": "1 格公式没有算到新加的行（B2）"})
        self.assertEqual(short([p6[0], above, *p6[1:]], [p6[0], ["合计", "=SUM(B3:B9)"], *p6[1:], new]), {})
        self.assertEqual(short({"明细": p6, "汇总": [["合计", "=SUM(明细!B2:B7)"]]}, {"明细": [*p6, new], "汇总": [["合计", "=SUM(明细!B2:B7)"]]}), {"short": "1 格公式没有算到新加的行（汇总 B1）"})

    def test_sums_that_miss_nothing(self):
        """A remark below the total, what goes on from day to day, what was left out before as well."""
        p6 = [["名", "数"], *([f"人{i}", i * 10] for i in range(1, 7)), ["合计", "=SUM(B2:B7)"]]
        three = [["天", "数", "近三天"], *([f"第{i}天", i, f"=SUM(B{i - 1}:B{i + 1})" if i > 2 else None] for i in range(1, 9))]
        all_ = [["天", "数", "累计"], *([f"第{i}天", i, f"=SUM(B$2:B{i + 1})"] for i in range(1, 6))]
        half = [["名", "数"], *([f"人{i}", i * 10] for i in range(1, 7)), ["前三个", "=SUM(B2:B4)"]]
        for a, more in ((p6, ["制表人", "张三"]), (p6, ["日期", "2025-01-01"]), (three, ["第9天", 9, "=SUM(B8:B10)"]), (all_, ["第6天", 6, "=SUM(B$2:B7)"])):
            with self.subTest(more=more):
                self.assertNotIn("check", changed.told("a.xlsx", book(a), book([*a, more])))
        self.assertNotIn("check", changed.told("a.xlsx", book(half), book([*half[:7], ["人7", 70], half[7]])))

    def test_rows_taken_out(self):
        self.assertEqual(text(book(FEES), book([*FEES[:2], *FEES[4:6], ["合计", "=SUM(B2:B4)", None]])), "删了 2 行：\n- 原来的第 3 行：删掉了：水费、80、每月\n- 原来的第 4 行：删掉了：电费、120、每月")

    def test_rows_at_the_end(self):
        self.assertEqual(text(book(SALES), book([*SALES, ["甲一", "上海分公司", 500], ["乙二", "上海分公司", 510]])),
                         "加了 2 行：\n- 第 14 行：加的：甲一、上海分公司、500\n- 第 15 行：加的：乙二、上海分公司、510")

    def test_a_row_put_in_and_a_cell_changed(self):
        rows = with_(self.put_in(5, True), C3=9999)
        self.assertEqual(text(book(self.paid), book(rows)), "动了 1 格，加了 1 行：\n- 第 5 行：加的：新来的、北京分公司、700、=C5*0.05\n- C3（李四，销售额）：537 → 9999")

    def test_sorted(self):
        down = [SALES[0], *sorted(SALES[1:], key=lambda r: -r[2])]
        self.assertEqual(text(book(SALES), book(down)), "行换了顺序：\n- 第 2–13 行：换了顺序")
        self.assertEqual(text(book(SALES), book(with_(down, C5=77777))), "动了 1 格，行换了顺序：\n- 第 2–13 行：换了顺序\n- C5（郑一，销售额）：796 → 77777")

    def test_sorted_with_formulas(self):
        """Each row's formula is that of its row, and the sum below still counts all of them."""
        a = [*self.paid, ["合计", None, "=SUM(C2:C13)", None]]
        down = sorted(SALES[1:], key=lambda r: -r[2])
        b = [a[0], *([*r, f"=C{i}*0.05"] for i, r in enumerate(down, 2)), a[-1]]
        self.assertEqual(text(book(a), book(b)), "行换了顺序：\n- 第 2–13 行：换了顺序")

    def test_two_that_changed_places(self):
        rows = [list(r) for r in SALES]
        rows[3], rows[8] = rows[8], rows[3]
        what = text(book(SALES), book(rows))
        self.assertEqual(what, "2 行换了位置：\n- 第 4 行：从第 9 行挪过来的\n- 第 9 行：从第 4 行挪过来的")

    def test_moved_and_changed(self):
        """It is still the row of the same name, unless what stands at its place is more like it: then only the names were changed."""
        rows = [list(r) for r in SALES]
        rows[3], rows[4] = rows[4], rows[3]
        self.assertEqual(text(book(SALES), book(with_(rows, C5=4321))), "动了 1 格，1 行换了位置：\n- 第 5 行：从第 4 行挪过来的\n- C5（王五，销售额）：574 → 4321")
        pairs = [["名", "数"], ["甲", 5], ["乙", 6], ["丙", 7], ["丁", 8]]
        self.assertEqual(text(book(pairs), book([pairs[0], ["丁", 8], *pairs[2:4], ["甲", 50]])), "动了 1 格，2 行换了位置：\n- 第 2 行：从第 5 行挪过来的\n- 第 5 行：从第 2 行挪过来的\n- B5（甲，数）：5 → 50")
        rows = with_(SALES, A4=SALES[4][0], A5=SALES[3][0])
        self.assertEqual(text(book(SALES), book(rows)), "动了 2 格：\n- A4（姓名）：王五 → 赵六\n- A5（姓名）：赵六 → 王五")

    def test_rows_that_are_alike(self):
        """Many are the same: what was done to one of them is not told of all that come after it."""
        many = [["部门", "级别"], *([d, k] for k in (1, 2, 3) for d in "甲甲乙甲丙乙" for _ in range(20))]
        rows = [list(r) for r in many]
        rows[10][1] = 9
        del rows[200:203]
        self.assertEqual(text(book(many), book(rows)), "动了 1 格，删了 3 行：\n- 原来的第 201 行：删掉了：甲、2\n- 原来的第 202 行：删掉了：丙、2\n- 原来的第 203 行：删掉了：丙、2\n- B11（甲，级别）：1 → 9")
        self.assertEqual(text(book(many), book([many[0], *sorted(many[1:], key=lambda r: (r[0], -r[1]))])), "行换了顺序：\n- 第 2–361 行：换了顺序")
        came = [["来了"], *([x] for x in "是否否是是否是否是是")]
        self.assertEqual(text(book(came), book(with_(came, A4="是", A9="是"))), "动了 2 格：\n- A4：否 → 是\n- A9：否 → 是")

    def test_one_word_in_all_of_a_list(self):
        rows = [[f"北京分公司第 {i} 组，联系人 {i * 37 % 100} 号"] for i in range(30)]
        self.assertEqual(text(book(rows), book([[r[0].replace("分公司", "总部")] for r in rows])), "动了 30 格：\n- A1:A30（30 格）：…分公司… → …总部…")
        self.assertEqual(text(book(rows), book([[f"别的话 {i}"] for i in range(25)])), "1 张表几乎全换了：\n- 整张表：30 行 1 列 → 25 行 1 列")

    def test_a_column_put_into_a_large_table(self):
        rows = [["编号", *(f"列{c}" for c in range(60))], *([f"N{i}", *((i * 7919 + c * 104729) % 99991 for c in range(60))] for i in range(1500))]
        lines = ["\n".join(",".join(map(str, r)) for r in some).encode() for some in (rows, [[*r[:9], "新" if not i else i % 7, *r[9:]] for i, r in enumerate(rows)])]
        self.assertEqual(text(*lines, name="a.csv"), "加了 1 列：\n- J 列：加的，1501 格：新、1、2 …")

    def test_formulas_that_name_another_sheet(self):
        """The sheet with the figures gets a row more. A script does not take the other sheet's formulas along; Excel does."""
        def both(rows, *f, name="明细"):
            return book({name: rows, "汇总": [["项目", "数"], *([f"第{i}", x] for i, x in enumerate(f))]})
        put = [*FEES[:3], ["燃气", 60, "每月"], *FEES[3:6], ["合计", "=SUM(B2:B7)"]]
        old = both(FEES, "=明细!B7", "=SUM(明细!B2:B6)", "=明细!B2", "=SUM(明细!B:B)", "='[别的.xlsx]明细'!B7")
        what = changed.told("费用.xlsx", old, both(put, "=明细!B7", "=SUM(明细!B2:B6)", "=明细!B2", "=SUM(明细!B:B)", "='[别的.xlsx]明细'!B7"))
        self.assertEqual(changed.text(what), "加了 1 行：\n- 明细 第 4 行：加的：燃气、60、每月\n- 汇总 B2、汇总 B3：公式没有跟着挪，算的不是原来那几格了：=明细!B7")
        self.assertEqual(what["check"], {"stale": "2 格公式没有跟着挪，算的不是原来那几格了（汇总 B2、汇总 B3）"})
        self.assertEqual(text(old, both(put, "=明细!B8", "=SUM(明细!B2:B7)", "=明细!B2", "=SUM(明细!B:B)", "='[别的.xlsx]明细'!B7")), "加了 1 行：\n- 明细 第 4 行：加的：燃气、60、每月")
        old = both(FEES, "=明细!B2")
        self.assertEqual(text(old, both(FEES, "=费用!B2", name="费用")), "1 张表改了名：\n- 表「费用」：原来叫「明细」")
        self.assertIn("- 汇总 B2：公式没有跟着挪", text(old, both(FEES, "=明细!B2", name="费用")))
        self.assertIn("- B2：公式没有跟着挪", text(old, book({"汇总": [["项目", "数"], ["第0", "=明细!B2"]]})))  # there is no such sheet any more

    def test_formulas_and_columns(self):
        whole = [["姓名", "部门", "金额", None, "=SUM(C:C)"], ["张三", "一部", 5], ["李四", "二部", 6], ["王五", "一部", 7]]
        self.assertEqual(text(book(whole), book([[r[0], "x", *r[1:]] for r in whole])), "加了 1 列：\n- B 列：加的，4 格：x、x、x …\n- F1：公式没有跟着挪，算的不是原来那几格了：=SUM(C:C)")
        self.assertEqual(text(book(whole), book([[r[0], "x", *r[1:4], *(["=SUM(D:D)"] if len(r) > 4 else [])] for r in whole])), "加了 1 列：\n- B 列：加的，4 格：x、x、x …")
        months = [["姓名", "一月", "二月", "合计"], *([n, i, i + 1, f"=SUM(B{i}:C{i})"] for i, n in enumerate(NAMES[:4], 2))]
        more = [[*r[:3], x, r[3]] for r, x in zip(months, ["三月", 7, 8, 9, 10])]
        what = changed.told("费用.xlsx", book(months), book(more))
        self.assertEqual(changed.text(what), "加了 1 列：\n- D 列：加的，5 格：三月、7、8 …\n- E2:E5（4 格）：公式没有算到新加的列：=SUM(B2:C2)")
        self.assertEqual(what["check"], {"short": "4 格公式没有算到新加的列（E2、E3、E4 等）"})
        self.assertEqual(text(book(months), book([more[0], *([*r[:4], f"=SUM(B{i}:D{i})"] for i, r in enumerate(more[1:], 2))])), "加了 1 列：\n- D 列：加的，5 格：三月、7、8 …")

    def test_a_formula_that_went_along_with_one_half_only(self):
        """The rate stands below the table, the script put a row in and wrote the formulas anew: with the rate where it was."""
        rows = [["单价", "数量", "金额"], *([10 + i, i, f"=A{i}*B{i}*$E$7"] for i in range(2, 6)), ["共", None, "=SUM(C2:C5)"], [None, None, None, "汇率", 7.1]]
        now = [*rows[:3], [99, 1, "=A4*B4*$E$8"], *([*r[:2], f"=A{i}*B{i}*$E$7"] for i, r in enumerate(rows[3:5], 5)), ["共", None, "=SUM(C2:C6)"], rows[6]]
        self.assertEqual(text(book(rows), book(now)), "加了 1 行：\n- 第 4 行：加的：99、1、=A4*B4*$E$8\n- C2、C3、C5 等 4 格：公式没有跟着挪，算的不是原来那几格了：=A2*B2*$E$7")
        good = [[x.replace("$E$7", "$E$8") if isinstance(x, str) else x for x in r] for r in now]
        self.assertEqual(text(book(rows), book(good)), "加了 1 行：\n- 第 4 行：加的：99、1、=A4*B4*$E$8")

    def test_a_row_with_one_cell_and_a_sum(self):
        """A heading put in between the rows is no row of the table, and no reason to call the sum another one."""
        put = [*FEES[:3], ["能源"], *FEES[3:6]]
        self.assertEqual(text(book(FEES), book([*put, ["合计", "=SUM(B2:B7)"]])), "动了 1 格：\n- A4（项目）：空 → 能源")
        self.assertEqual(text(book(FEES), book([*put, ["合计", "=SUM(B2:B6)"]])), "动了 1 格：\n- B8：公式没有跟着挪，算的不是原来那几格了：=SUM(B2:B6)\n- A4（项目）：空 → 能源")

    def test_running_totals(self):
        """Every row names all above it. Sorted, they are as right as they were; those that a script left behind are not."""
        rows = [["名", "数", "累计"], *([f"第{i}笔", i % 97, f"=SUM(B$2:B{i + 2})"] for i in range(1500))]
        put = [*rows[:500], ["新", 5, "=SUM(B$2:B501)"], *rows[500:]]
        self.assertEqual(text(book(rows), book(put)), "加了 1 行：\n- 第 501 行：加的：新、5、=SUM(B$2:B501)\n- C502:C1502（1001 格）：公式没有跟着挪，算的不是原来那几格了：=SUM(B$2:B501)")
        order = list(range(1500))
        random.Random(3).shuffle(order)
        for some, says in ((put[1:], "加了 1 行：\n- 第 501 行：加的：新、5、=SUM(B$2:B501)"), ([rows[i + 1] for i in order], "行换了顺序：\n- 第 2–1501 行：换了顺序")):
            self.assertEqual(text(book(rows), book([rows[0], *([*r[:2], f"=SUM(B$2:B{i})"] for i, r in enumerate(some, 2))])), says)

    def test_other_prices_and_a_row_less(self):
        """No row is as it was, and none has a name: they are known by what did not change."""
        rnd = random.Random(5)
        rows = [["日期", "部门", "数量", "单价"], *([f"2026-0{rnd.randint(1, 9)}-1{rnd.randint(0, 9)}", rnd.choice(["北京", "上海"]), rnd.randint(1, 9), rnd.choice([12, 18, 27, 41])] for _ in range(120))]
        dear = [rows[0], *([*r[:3], r[3] * 2] for r in rows[1:])]
        self.assertEqual(text(book(rows), book([*dear[:50], *dear[51:]])).split("\n")[:2], ["动了 119 格，删了 1 行：", f"- 原来的第 51 行：删掉了：{'、'.join(map(str, rows[50]))}"])
        self.assertEqual(text(book(rows), book([dear[0], *sorted(dear[1:])])).split("\n")[:2], ["动了 120 格，行换了顺序：", "- 第 2–121 行：换了顺序"])

    def test_equal_ones_in_order(self):
        """Against the slow way that surely finds the longest row."""
        rnd = random.Random(7)
        for _ in range(400):
            a, b = ([rnd.randint(1, 4) for _ in range(rnd.randint(0, 11))] for _ in "ab")
            longest = [[0] * (len(b) + 1) for _ in range(len(a) + 1)]
            for i, x in enumerate(a):
                for j, y in enumerate(b):
                    longest[i + 1][j + 1] = longest[i][j] + 1 if x == y else max(longest[i][j + 1], longest[i + 1][j])
            got = changed._in_order(a, b)
            self.assertEqual((len(got), [a[i] for i, _ in got], got), (longest[-1][-1], [b[j] for _, j in got], sorted(got)))
            self.assertTrue(all(p[0] < q[0] and p[1] < q[1] for p, q in zip(got, got[1:])))
        self.assertEqual(changed._in_order(list(range(500)), list(range(500, 1000)), 400), [])

    def test_everything_belongs_somewhere(self):
        """Whatever was done: each row is told of once, or is as it was."""
        rnd = random.Random(11)
        for _ in range(300):
            old = [rnd.choice(["签字", "日期", f"第{rnd.randint(1, 9)}条"]) for _ in range(rnd.randint(0, 14))]
            new = [x if rnd.random() > 0.2 else f"新{rnd.randint(1, 5)}" for x in old if rnd.random() > 0.15]
            rnd.shuffle(new) if rnd.random() < 0.4 else None
            m = changed._matched(old, new, lambda i, j: 0.6 if old[i][0] == new[j][0] else 0)
            self.assertEqual((sorted([*m.pairs, *m.gone]), sorted([*m.pairs.values(), *m.came])), (list(range(len(old))), list(range(len(new)))))
            self.assertLessEqual(set(m.moved), set(m.pairs))

    def test_columns(self):
        rated = [r[:2] + (["级别"] if i == 0 else ["A"]) + r[2:] for i, r in enumerate(SALES)]
        self.assertEqual(text(book(SALES), book(rated)), "加了 1 列：\n- C 列：加的，13 格：级别、A、A …")
        self.assertEqual(text(book(SALES), book([r[::2] for r in SALES])), "删了 1 列：\n- 原来的 B 列：删掉了，13 格：部门、北京分公司、上海分公司 …")

    def test_sheets(self):
        a = {"费用": FEES, "人员": [["姓名", "部门"], ["张三", "销售部"], ["李四", "财务部"]], "旧": [["不用了", 1], ["x", 2]], "备用": [["密码本", "在抽屉里"], ["钥匙", "在门卫"]]}
        b = {"费用": with_(FEES, B3=85), "人员": with_(a["人员"], B2="市场部"), "备忘": a["备用"], "汇总": [["总额", 1799]]}
        self.assertEqual(text(book(a), book(b)), "动了 2 格，加了 1 张表，删了 1 张表，1 张表改了名：\n- 费用 B3（水费，金额）：80 → 85\n- 人员 B2（张三，部门）：销售部 → 市场部\n"
                                                 "- 表「备忘」：原来叫「备用」\n- 表「汇总」：加的（2 格）\n- 表「旧」：删掉了（4 格）")


class OtherTests(unittest.TestCase):
    maxDiff = None

    def test_lists(self):
        a, b = "姓名,城市\n张三,北京\n李四,上海\n", "姓名,城市\n张三,天津\n李四,上海\n王五,广州\n"
        want = "动了 1 格，加了 1 行：\n- 第 4 行：加的：王五、广州\n- B2（张三，城市）：北京 → 天津"
        self.assertEqual(text(a.encode("gbk"), b.encode("utf-8-sig"), "名单.csv"), want)
        self.assertEqual(text(a.replace(",", "\t").encode(), b.replace(",", "\t").encode(), "名单.TSV"), want)
        self.assertEqual(text(a.encode(), a.encode("gbk"), "名单.csv"), "内容没变。")

    def test_what_stands_between_the_cells_of_a_list(self):
        """Not guessed from the first line: that can be a title."""
        a = "2025年费用\n姓名;金额;备注\n人1;100;差旅\n人2;200;差旅\n人3;300;差旅，含税\n"
        for mark in ";\t,":
            some = a.replace(";", mark)
            self.assertEqual(text(some.encode(), some.replace("300", "999").encode(), "a.csv"), "动了 1 格：\n- B5（人3，金额）：300 → 999")
        a = "备注;说明\na,1;x\nb,2;y\n"
        self.assertEqual(text(a.encode(), a.replace("b,2", "b,3").encode(), "a.csv"), "动了 1 格：\n- A3（备注）：b,2 → b,3")
        a = f"名,话\n甲,{'字' * 200_000}\n乙,x\n"
        self.assertEqual(text(a.encode(), a.replace("x", "y").encode(), "a.csv"), "动了 1 格：\n- B3（乙，话）：x → y")

    def test_no_key_in_pieces(self):
        """Not even its end: it is hidden before a text is made shorter. That it is another one can be seen."""
        one, two = "sk-ant-api03-" + "Ab1" * 30, "sk-ant-api03-" + "Zy9" * 30
        rows, line = [["名", "密钥"], ["甲", one], ["乙", "x"]], f"调用时用的密钥是 {one}，请不要外传，每月换一次。"
        for name, a, b, want in (
                ("a.xlsx", book(rows), book(with_(rows, B2=two)), "动了 1 格：\n- B2（甲，密钥）：sk-ant-… → sk-ant-…（换了一个）"),
                ("a.xlsx", book(with_(rows, B2=None)), book(rows), "动了 1 格：\n- B2（甲，密钥）：空 → sk-ant-…"),
                ("a.xlsx", book(with_(rows, B2=f'=WEB("{one}",1)')), book(with_(rows, B2=f'=WEB("{two}",1)')), '动了 1 格：\n- B2（甲，密钥）：=WEB("sk-ant-…",1) → =WEB("sk-ant-…",1)（换了一个）'),
                ("a.xlsx", book(rows), book([rows[0], rows[2]]), "删了 1 行：\n- 原来的第 2 行：删掉了：甲、sk-ant-…"),
                ("a.csv", f"名,密钥\n甲,{one}\n乙,无\n".encode(), f"名,密钥\n甲,{two}\n乙,有\n".encode(), "动了 2 格：\n- B2（甲，密钥）：sk-ant-… → sk-ant-…（换了一个）\n- B3（乙，密钥）：无 → 有"),
                ("a.docx", letter(line), letter(line.replace("每月", "每周")), "改了 1 段：\n- 第 1 段：每月换一次 → 每周换一次"),
                ("a.docx", letter(line), letter(line.replace(one, two)), "改了 1 段：\n- 第 1 段：调用时用的密钥是 sk-ant-… → 调用时用的密钥是 sk-ant-…（换了一个）")):
            with self.subTest(want=want):
                self.assertEqual(text(a, b, name), want)

    def test_notes_at_cells(self):
        def notes(*some) -> dict:
            return {"xl/worksheets/_rels/sheet1.xml.rels": RELS.format(f'<Relationship Id="c" Type="{R}/comments" Target="../comments1.xml"/>'),
                    "xl/comments1.xml": "<comments><commentList>" + "".join(f'<comment ref="{at}"><text><r><t>{w}</t></r></text></comment>' for at, w in some) + "</commentList></comments>"}
        old = notes(("B2", "请核对"), ("B3", "旧的"), ("B4", "不变"))
        new = notes(("B2", "已核对"), ("B4", "不变"), ("C6", "[线程批注]\n\n你的 Excel 版本可读取此线程批注……\n\n注释:\n    要问一下"))
        self.assertEqual(text(book(FEES, old), book(FEES, new)), "批注 3 处：\n- B2 的批注（房租，金额）：请核对 → 已核对\n- B3 的批注（水费，金额）：旧的 → 空\n- C6 的批注（保洁，说明）：空 → 要问一下")
        put = [*FEES[:2], ["燃气", 60, "每月"], *FEES[2:6], ["合计", "=SUM(B2:B7)", None]]
        self.assertEqual(text(book(FEES, notes(("B4", "不变"))), book(put, notes(("B5", "不变")))), "加了 1 行：\n- 第 3 行：加的：燃气、60、每月")

    def test_sheets_hidden_and_in_another_order(self):
        some = {"一月": FEES, "二月": with_(FEES, B2=1300), "汇总": [["项目", "数"], ["一月", "=一月!B7"]]}
        hidden = swap(book(some), "xl/workbook.xml", ('name="二月"', 'name="二月" state="hidden"'))
        self.assertEqual(text(book(some), hidden), "隐藏了 1 张表：\n- 表「二月」：隐藏了")
        self.assertEqual(text(hidden, book(some)), "1 张表不再隐藏：\n- 表「二月」：不再隐藏")
        self.assertEqual(text(book(some), book({k: some[k] for k in ("汇总", "一月", "二月")})), "表换了顺序：\n- 现在的顺序：汇总、一月、二月")

    def test_words(self):
        a = ["# 房屋租赁合同", "甲方：某某商贸有限公司", "乙方：李四", "# 二、付款", "乙方应于每月五日前付款，月租金为人民币 3000 元，逾期按日加收违约金。"]
        b = [*a[:1], "甲方：晴川商贸有限公司", *a[2:4], a[4].replace("3000", "3500").replace("五日", "十日")]
        self.assertEqual(text(letter(*a), letter(*b), "合同.docx"), "改了 2 段，共 3 处：\n- 第 2 段（房屋租赁合同）：某某商贸有限公司 → 晴川商贸有限公司\n"
                                                                 "- 第 5 段（二、付款）：乙方应于每月五日前付款 → 乙方应于每月十日前付款\n- 第 5 段（二、付款）：月租金为人民币 3000 元 → 月租金为人民币 3500 元")

    def test_paragraphs(self):
        a = ["# 通知", "各位同事：", "本周五下午三点开会。", "请准时参加。", "行政部"]
        self.assertEqual(text(letter(*a), letter(*a[:3], "地点在三楼会议室。", a[4]), "通知.docx"), "改了 1 段：\n- 第 4 段（通知）：请准时参加 → 地点在三楼会议室")
        self.assertEqual(text(letter(*a), letter(*a[:3], "地点在三楼会议室。", *a[3:]), "通知.docx"), "加了 1 段：\n- 第 4 段（通知）：加的：地点在三楼会议室。")
        self.assertEqual(text(letter(*a), letter(*a[:3], a[4]), "通知.docx"), "删了 1 段：\n- 原来的第 4 段（通知）：删掉了：请准时参加。")

    def test_a_table_in_a_letter(self):
        a, b = [["品名", "数量", "单价"], ["桌子", "2", "300"], ["椅子", "8", "90"]], [["品名", "数量", "单价"], ["桌子", "3", "300"], ["椅子", "8", "90"]]
        self.assertEqual(text(letter("采购单", a, "完"), letter("采购单", b, "完"), "采购.docx"), "表格里动了 1 格：\n- 表格第 2 行第 2 列（桌子，数量）：2 → 3")

    def test_tables_that_went_elsewhere_in_a_letter(self):
        one, two = [["姓名", "金额"], ["张三", "100"], ["李四", "200"]], [["项目", "数量", "单价"], ["桌子", "5", "10"]]
        for a, b, want in (
                (("开头", one, "中间", two, "结尾"), ("开头", two, "中间", one, "结尾"), "2 个表格换了位置：\n- 第 1 个表格：换了位置，现在在第 1 段后面\n- 第 2 个表格：换了位置，现在在第 2 段后面"),
                (("开头", one, "中间", "结尾"), ("开头", "中间", one, "结尾"), "1 个表格换了位置：\n- 表格：换了位置，现在在第 2 段后面"),
                (("开头", one, "中间", "结尾"), (one, "开头", "中间", "结尾"), "1 个表格换了位置：\n- 表格：换了位置，现在在最前面"),
                (("开头", one, "中间", "结尾"), ("开头", "中间", two, "结尾"), "加了 1 个表格，删了 1 个表格：\n- 第 1 个表格：加的（2 行）\n- 原来的第 1 个表格：删掉了（3 行）"),
                (("开头", one, two), ("开头", two), "删了 1 个表格：\n- 原来的第 1 个表格：删掉了（3 行）"),
                (("开头", one, "结尾"), ("开头", "加的一段话", one, "结尾"), "加了 1 段：\n- 第 2 段：加的：加的一段话"),
                (("开头", "多余的话", one, "结尾"), ("开头", [*one[:2], ["李四", "250"]], "结尾"), "删了 1 段，表格里动了 1 格：\n- 原来的第 2 段：删掉了：多余的话\n- 表格第 3 行第 2 列（李四，金额）：200 → 250")):
            with self.subTest(want=want):
                self.assertEqual(text(letter(*a), letter(*b), "a.docx"), want)

    def test_slides_hidden_and_what_stands_below_all(self):
        s, off = docs.slides(), ("<p:sld ", '<p:sld show="0" ')

        def foot(t: str) -> bytes:
            box = f'<p:sp><p:nvSpPr><p:nvPr><p:ph type="ftr"/></p:nvPr></p:nvSpPr><p:txBody><a:p><a:r><a:t>{t}</a:t></a:r></a:p></p:txBody></p:sp></p:spTree>'
            return swap(swap(s, "ppt/slides/slide1.xml", ("</p:spTree>", box)), "ppt/slides/slide2.xml", ("</p:spTree>", box))
        self.assertEqual(text(foot("2024 机密"), foot("2025 公开"), "a.pptx"), "每页下面的字改了：\n- 每页下面的字：2024 机密 → 2025 公开")
        self.assertEqual(text(s, swap(s, "ppt/slides/slide2.xml", off), "a.pptx"), "隐藏了 1 页：\n- 第 2 页：隐藏了")
        self.assertEqual(text(swap(s, "ppt/slides/slide2.xml", off), s, "a.pptx"), "1 页不再隐藏：\n- 第 2 页：不再隐藏")

    def test_slides(self):
        a = documents.made(Path("总结.pptx"), "# 年度总结\n行政部\n\n## 做了什么\n- 搬了家\n- 招了三个人\n\n## 明年\n- 换系统\n")
        b = documents.made(Path("总结.pptx"), "# 年度总结\n行政部\n\n## 做了什么\n- 搬了家\n- 招了五个人\n\n## 花了多少\n- 十二万\n\n## 明年\n- 换系统\n")
        what = changed.told("总结.pptx", a, b)
        self.assertEqual(what["says"], "改了 1 页，加了 1 页")
        self.assertIn("招了三个人 → 招了五个人", changed.text(what))
        self.assertIn("第 3 页", changed.text(what))

    def test_what_a_program_loses(self):
        """Charts, pictures, macros: pandas writes a new book, and they are not in it."""
        extra = {"xl/charts/chart1.xml": "<c/>", "xl/media/image1.png": b"png", "xl/vbaProject.bin": b"vba", "xl/pivotTables/pivotTable1.xml": "<p/>"}
        what = changed.told("费用.xlsm", book(FEES, extra), book(with_(FEES, B3=95)))
        self.assertTrue(what["says"].startswith("动了 1 格，"), what["says"])
        self.assertEqual(what["check"], {"gone": "少了 1 个图表，少了 1 张图片，少了 1 个透视表，宏没了"})
        self.assertIn("- 图表：原来有 1 个，现在没有了", changed.text(what))
        what = changed.told("费用.xlsx", book(FEES, {"xl/media/image1.png": b"png"}), book(FEES, {"xl/media/image1.png": b"other"}))
        self.assertEqual((what["says"], what.get("check")), ("换了 1 张图片", None))

    def test_a_chart_is_what_it_shows(self):
        """Each program writes the same one down in its own way."""
        def chart(cells: str, words: str, value: int, more: str = "") -> dict:
            return {"xl/charts/chart1.xml": f'<c:chartSpace xmlns:c="c" xmlns:a="a">{more}<c:title><a:t>{words}</a:t></c:title><c:barChart><c:f>{cells}</c:f><c:numCache><c:v>{value}</c:v></c:numCache></c:barChart></c:chartSpace>'}
        old = book(FEES, chart("费用!B2:B6", "支出", 1200))
        self.assertEqual(text(old, book(with_(FEES, B2=1500), chart("'费用'!B2:B6", "支出", 1500, "<c:x/>"))), "动了 1 格：\n- B2（房租，金额）：1200 → 1500")
        for now in (chart("费用!B2:B5", "支出", 1200), chart("费用!B2:B6", "全部支出", 1200)):
            self.assertEqual(text(old, book(FEES, now)), "改了 1 个图表：\n- 图表：改了 1 个")

    def test_charts_that_we_make(self):
        shops = "| 店 | 上半年 | 下半年 |\n|---|---|---|\n| 甲 | 3 | 4 |\n| 乙 | 5 | 6 |\n"
        sheet, deck = lambda t, k: documents.made(Path("a.xlsx"), f"{t}\n图表：{k}\n"), lambda t, k: documents.made(Path("a.pptx"), f"## 各店\n{t}\n图表：{k}\n")
        for kind in ("条形图", "堆积柱形图", "折线图"):
            self.assertEqual(changed.told("a.xlsx", sheet(shops, "柱形图"), sheet(shops, kind))["says"], "改了 1 个图表", kind)
        what = changed.told("a.pptx", deck(shops, "柱形图"), deck(shops.replace("5", "8"), "柱形图"))
        self.assertEqual((what["says"], [(r["at"], r["says"]) for r in what["rows"]]), ("改了 1 页，改了 1 个图表", [("第 1 页", "柱形图里的数改了：乙 上半年 5 → 8")]))
        what = changed.told("a.pptx", deck(shops, "柱形图"), deck(shops, "柱形图，数据：下半年"))
        self.assertFalse([r for r in what["rows"] if "---" in str(r)])
        for to, want in (("折线图，标题：各店", "柱形图「各店」 → 折线图「各店」"), ("柱形图，标题：两个半年", "柱形图「各店」 → 柱形图「两个半年」"), ("柱形图，标题：各店，数据：下半年", "柱形图「各店」画的格子变了")):
            self.assertEqual(text(sheet(shops, "柱形图，标题：各店"), sheet(shops, to)), f"改了 1 个图表：\n- 图表：{want}")
        self.assertEqual(text(sheet(shops, "柱形图"), sheet(shops, "条形图\n图表：饼图")), "改了 1 个图表，加了 1 个图表：\n- 图表：柱形图 → 条形图\n- 图表：在表「Sheet1」里加了饼图「上半年」")
        with zipfile.ZipFile(io.BytesIO(sheet(shops, "柱形图，标题：各店"))) as z:
            parts = {n: z.read(n) for n in z.namelist()}
        for broken in (b"<x", parts["xl/charts/chart1.xml"].replace(b'idx="1"', b'idx="x"')):
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as z:
                for n, x in {**parts, "xl/charts/chart1.xml": broken}.items():
                    z.writestr(n, x)
            self.assertIn("图表：改了 1 个", text(sheet(shops, "柱形图"), out.getvalue()))
        key = "sk-0123456789abcdef0123456789"
        self.assertNotIn(key, text(sheet(shops, "柱形图"), sheet(shops, f"柱形图，标题：{key}")))

    def test_a_chart_turned_round(self):
        """Lines go along the months and columns stand by the shops: the numbers are the same, and only the kind is told."""
        shops = "| 店 | 1月 | 2月 | 3月 |\n|---|---|---|---|\n| 甲 | 3 | 4 | 6 |\n| 乙 | 5 | 6 | 7 |\n"
        deck = lambda t, k: documents.made(Path("a.pptx"), f"## 各店\n{t}\n图表：{k}\n")
        said = lambda a, b: [x for x in text(a, b, "a.pptx").splitlines()[1:] if "图表：" not in x]
        old = deck(shops, "柱形图，按列")
        self.assertEqual(said(old, deck(shops, "折线图")), ["- 第 1 页（各店）：柱形图 → 折线图"])
        self.assertEqual(said(old, deck(shops.replace("| 7 |", "| 8 |"), "折线图")), ["- 第 1 页（各店）：柱形图 → 折线图", "- 第 1 页（各店）：折线图里的数改了：乙 3月 7 → 8"])
        self.assertEqual(said(old, deck(shops + "| 丙 | 1 | 2 | 3 |\n", "折线图")), ["- 第 1 页（各店）：柱形图 → 折线图", "- 第 1 页（各店）：折线图里的数改了：加的：丙"])
        a, b = (documents.made(Path("a.pptx"), f"## 各店\n{shops}\n图表：{k}\n图表：饼图\n") for k in ("柱形图，按列", "折线图"))
        self.assertEqual(said(a, b), ["- 第 1 页（各店）：柱形图 → 折线图"])

    def test_text_boxes_in_a_table(self):
        def boxes(*words: str) -> dict:
            return {"xl/drawings/drawing1.xml": '<x:wsDr xmlns:x="x" xmlns:a="a">' + "".join(f"<x:sp><x:txBody><a:p><a:r><a:t>{w}</a:t></a:r></a:p></x:txBody></x:sp>" for w in words) + "</x:wsDr>"}
        what = changed.told("费用.xlsx", book(FEES, boxes("初稿", "不外传")), book(with_(FEES, B2=1500)))
        self.assertEqual((what["says"], what["check"]), ("动了 1 格，少了 2 个文本框或形状", {"gone": "少了 2 个文本框或形状"}))
        self.assertEqual(text(book(FEES, boxes("初稿")), book(FEES, boxes("终稿"))), "改了 1 个文本框或形状：\n- 文本框或形状：改了 1 个")

    def test_a_long_text_without_paragraphs(self):
        rnd = random.Random(3)
        some = "".join(rnd.choice(["甲方", "乙方", "应当", "按照", "约定", "支付", "货款", "验收", "，", "。"]) for _ in range(40_000))
        at = [some.index("，应当按照", n) + 1 for n in (1000, 60_000)]
        new = some[:at[0]] + "必须" + some[at[0] + 2:at[1]] + "必须" + some[at[1] + 2:]
        what = changed.told("长文.docx", letter(some), letter(new))
        self.assertEqual((what["says"], [r["was"].count("应当") - r["now"].count("应当") for r in what["rows"]], [r["now"].count("必须") for r in what["rows"]]), ("改了 1 段，共 2 处", [1, 1], [1, 1]))

    def test_nothing_can_be_said(self):
        good = book(FEES)
        for name, a, b in (("费用.xlsx", None, good), ("费用.xlsx", good, None), ("费用.xlsx", b"PK broken", good), ("费用.xlsx", good, b""), ("a.txt", b"a", b"b"), ("老.xls", b"a", b"b")):
            with self.subTest(name=name, a=a and a[:9], b=b and b[:9]):
                self.assertEqual(changed.told(name, a, b), {})
        with mock.patch.object(changed, "LARGEST", 100):
            self.assertEqual(changed.told("费用.xlsx", good, book(SALES)), {})
        with mock.patch.object(changed, "CELLS", 10):
            self.assertEqual(changed.told("费用.xlsx", good, book(SALES)), {})
        self.assertEqual((changed.text({}), changed.cut({}, 3), changed.to_be({}), changed.brief({})), ("", {}, {}, ""))

    def test_made_of_the_other(self):
        """compared: how much of the new one is in the old one."""
        self.assertGreater(changed.compared("销售.xlsx", book(SALES), book([r[:2] + [r[2] * 2 if i else r[2]] for i, r in enumerate(SALES)]))[1], 0.5)
        self.assertLess(changed.compared("销售.xlsx", book(SALES), book([["城市", "人口"], ["北京", 2189], ["上海", 2487]]))[1], 0.5)
        self.assertGreater(changed.compared("甲.docx", letter("# 合同", "甲方：____", "乙方负责维护。"), letter("# 合同", "甲方：晴川", "乙方负责维护。"))[1], 0.5)

    def test_every_word_can_be_cleaned(self):
        what = changed.told("费用.xlsx", book(FEES), book(with_(FEES, C2="口令 abc")))
        got = changed.cut(what, 9, lambda t: t.replace("abc", "[…]"))
        self.assertEqual(got["rows"], [{"at": "C2", "of": "房租，说明", "was": "每月", "now": "口令 […]"}])
        self.assertIn("abc", what["rows"][0]["now"])  # a copy


CHANGE = """import sys, zipfile
from pathlib import Path
def change(path, was, now):
    with zipfile.ZipFile(path) as z: parts = {n: z.read(n) for n in z.namelist()}
    with zipfile.ZipFile(path, "w") as z:
        for n, b in parts.items(): z.writestr(n, b.replace(was.encode(), now.encode()))
"""


class ToolTests(engine.Case):
    """The question asks with it, the tools answer with it, and what a script did to a file that its command does not name is told as well."""
    maxDiff = None

    def made(self, name: str, data: bytes) -> Path:
        p = self.tmp / name
        p.parent.mkdir(exist_ok=True)
        p.write_bytes(data)
        return p

    def run_script(self, text: str, args: str = "") -> dict:
        """It really runs: one that starts Excel would start the Excel of whoever runs the tests."""
        self.assertNotRegex(text, r"(?i)dispatch\w*\(|createobject|comobject|getobject\(")
        self.made("fix.py", (CHANGE + text).encode())
        self.turn("跑一下", engine.tools(engine.call("run_shell", command=f'& "{sys.executable}" fix.py {args}'.strip())), engine.says("好了"))
        return self.result()

    def test_a_cell(self):
        f = self.made("费用.xlsx", book(FEES))
        was = f.read_bytes()
        self.turn("改", engine.tools(engine.call("edit_sheet", path="费用.xlsx", cells={"B2": "1500"})), engine.says("好了"))
        (_, question, detail, _), = self.asked
        self.assertEqual(question, "要修改 费用.xlsx：B2 从 1200 改成 1500，可以吗？")
        self.assertTrue(detail.startswith(f"{f}\n动 1 格：\n- B2（房租，金额）：1200 → 1500\n--- "), detail)
        self.assertEqual(self.result()["output"], f"改好了 {f}。\n有公式的格子，数字要等在 Excel 或 WPS 里打开时才重新算。\n动了 1 格：\n- B2（房租，金额）：1200 → 1500")
        told = {"says": "动了 1 格", "rows": [{"at": "B2", "of": "房租，金额", "was": "1200", "now": "1500"}], "more": 0}
        self.assertEqual({k: self.of("diff")[0]["told"][k] for k in told}, told)
        self.assertEqual({k: self.store.list_diffs()[0]["told"][k] for k in told}, told)
        self.assertIn("| 2 | 房租 | 1500 | 每月 |", self.of("diff")[0]["diff"])  # its whole rows are there as before
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual(f.read_bytes(), was)

    def test_several_cells_and_a_letter(self):
        self.made("费用.xlsx", book(FEES))
        f = self.made("合同.docx", letter("# 二、付款", "月租金为人民币 3000 元，每月五日前付清。"))
        self.turn("改", engine.tools(engine.call("edit_sheet", "c1", path="费用.xlsx", cells={"B2": "1500", "B7": "2000"}), engine.call("edit_file", "c2", path="合同.docx", old_text="3000", new_text="3500")), engine.says("好了"))
        self.assertEqual([a[1] for a in self.asked], ["要修改 费用.xlsx：动 2 格，可以吗？", "要修改 合同.docx：第 2 段 从 月租金为人民币 3000 元 改成 月租金为人民币 3500 元，可以吗？"])
        self.assertIn("- B7（合计，金额）：=SUM(B2:B6) → 2000（不再是公式）", self.result(-2)["output"])
        self.assertEqual(self.result()["output"], f"改好了 {f}。\n改了 1 段：\n- 第 2 段（二、付款）：月租金为人民币 3000 元 → 月租金为人民币 3500 元")

    def test_other_files_are_asked_about_as_before(self):
        self.made("a.txt", b"old\n")
        self.turn("改", engine.tools(engine.call("edit_file", path="a.txt", old_text="old", new_text="new")), engine.says("好了"))
        self.assertEqual(self.asked[0][1], "要修改 a.txt，可以吗？")
        self.assertNotIn("told", self.of("diff")[0])
        self.assertIn("+new", self.result()["output"])

    def test_a_script(self):
        f = self.made("费用.xlsx", book(FEES))
        was = f.read_bytes()
        r = self.run_script("change('费用.xlsx', '<v>1200</v>', '<v>1500</v>')\nprint('done')")
        self.assertEqual((r["ok"], r["output"]), (True, "done\n\n改动（程序对比出来的）：\n费用.xlsx：动了 1 格：\n- B2（房租，金额）：1200 → 1500"))
        self.assertEqual([(Path(d["path"]).name, d["action"], d["told"]["says"]) for d in self.of("diff")], [("费用.xlsx", "edit", "动了 1 格")])
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual(f.read_bytes(), was)

    def test_a_script_that_says_nothing_and_fails(self):
        self.made("费用.xlsx", book(FEES))
        r = self.run_script("change('费用.xlsx', '<v>1200</v>', '<v>1500</v>')\nsys.exit(3)")
        self.assertEqual((r["ok"], r["output"]), (False, "退出码 3\n改动（程序对比出来的）：\n费用.xlsx：动了 1 格：\n- B2（房租，金额）：1200 → 1500"))

    def test_a_script_that_goes_through_a_folder(self):
        for name, rows in (("一月", FEES), ("二月", with_(FEES, B2=1300)), ("三月", with_(FEES, B4=130))):
            self.made(f"账本/{name}.xlsx", book(rows))
        r = self.run_script("for f in sorted(Path(sys.argv[1]).glob('*.xlsx')): change(f, '<v>120</v>', '<v>125</v>')", "账本")
        one = "动了 1 格：\n- B4（电费，金额）：120 → 125"
        self.assertEqual({Path(d["path"]).name: changed.text(d["told"]) for d in self.of("diff")}, {"一月.xlsx": one, "二月.xlsx": one, "三月.xlsx": "格子里的内容没变。"})  # (it was saved again all the same)
        self.assertIn(f"二月.xlsx：{one}", r["output"])

    def meanwhile(self, *does):
        """While the command runs, somebody else does that first."""
        real = native_files.run_command
        return mock.patch.object(native_files, "run_command", lambda *a: ([f() for f in does], real(*a))[1])

    def test_what_another_conversation_wrote_in_the_meantime(self):
        """It is not the script's, and taking the script's work back leaves it as it is. The same when it put something back."""
        was, now, names = book(FEES), book(with_(FEES, B3=88)), "姓名,数\n甲,1\n".encode()
        fees, mine, other = self.made("费用.xlsx", was), self.made("名单.csv", names), session_store.SessionStore("another")
        turn = other.begin_turn("水费改成 88")["id"]

        def changes():
            other.record_file_diff(turn, str(fees), was, now)
            fees.write_bytes(now)
        for does, left in ((changes, now), (other.rollback_turn, was)):
            seen = len(self.of("diff"))
            with self.subTest(left=len(left)), self.meanwhile(does):
                r = self.run_script("p = Path('名单.csv')\np.write_bytes(p.read_bytes().replace(b'1', b'2'))\nprint(len(Path('费用.xlsx').read_bytes()) > 9)")
                self.assertEqual(r["output"], "True\n\n改动（程序对比出来的）：\n名单.csv：动了 1 格：\n- B2（甲，数）：1 → 2\n命令跑的时候，费用.xlsx 被别的程序或别的对话改过，不是这条命令改的。")
                self.assertEqual([Path(d["path"]).name for d in self.of("diff")[seen:] if "told" in d], ["名单.csv"])
                self.assertTrue(self.store.rollback_turn()["ok"])
                self.assertEqual((fees.read_bytes(), mine.read_bytes()), (left, names))
        self.assertFalse(session_store.by_another(fees, was, "another", 0))  # its own
        self.assertFalse(session_store.by_another(fees, was, "x", time.time() + 5))  # before that

    def test_what_you_save_in_excel_in_the_meantime(self):
        """It has the file open before and after: a script cannot have written into it. Unless it works through Excel."""
        now = book(with_(FEES, B3=88))
        for text, n in (("Path('结果.txt').write_text('1')\nprint('费用.xlsx')", 0), ("by = 'win32com'\nprint('费用.xlsx')", 1)):
            fees = self.made("费用.xlsx", book(FEES))
            with self.subTest(text=text), self.meanwhile(lambda: fees.write_bytes(now)), mock.patch.object(native_files, "open_in_office", lambda p: p.name == "费用.xlsx"):
                before = len(self.of("diff"))
                r = self.run_script(text)
                self.assertEqual((len([d for d in self.of("diff")[before:] if "told" in d]), "不是这条命令改的" in r["output"]), (n, not n))

    def test_the_output_stays_as_it_was(self):
        """A table that a program prints begins with blanks."""
        self.made("费用.xlsx", book(FEES))
        r = self.run_script("change('费用.xlsx', '<v>1200</v>', '<v>1500</v>')\nprint('\\n     金额\\n房租  1500\\n')")
        self.assertEqual(r["output"].split("\n")[:4], ["     金额", "房租  1500", "", "改动（程序对比出来的）："])

    def test_many_files_and_no_time(self):
        """All are kept, and can be put back; which cells it were is not worked out for those that are left when the time is up, or when you have said stop."""
        was = {self.made(f"账本/{i}.xlsx", book(with_(FEES, B3=80 + i))): None for i in range(4)}
        was = {f: f.read_bytes() for f in was}
        ticks = iter([0.0, 1.0, 5.0, 9.0, 9.1])
        with mock.patch.object(native_tools, "time", SimpleNamespace(monotonic=lambda: next(ticks), time=time.time, strftime=time.strftime)):
            r = self.run_script("for f in sorted(Path('账本').glob('*.xlsx')): change(f, '<v>120</v>', '<v>125</v>')")
        told = [bool(d.get("told")) for d in self.of("diff")]
        self.assertEqual((told, [d["diff"] for d in self.of("diff")[2:]]), ([True, True, False, False], ["（改的文件多，没有逐个对比）"] * 2))
        self.assertEqual(r["output"].count("动了 1 格"), 2)
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual({f: f.read_bytes() for f in was}, was)


class HeldTests(unittest.TestCase):
    """What a command may change without naming it is looked at before it runs."""

    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.d = Path(t.name)
        for f in ("费用.xlsx", "合同.docx", "无关.txt", "账本/一月.xlsx", "账本/二月.xlsx", "别处/名单.csv", "别处/里层/深.docx", "~$费用.xlsx"):
            (self.d / f).parent.mkdir(parents=True, exist_ok=True)
            (self.d / f).write_bytes(b"x" * 10)

    def held(self, script: str, command: str = "python fix.py", name: str = "fix.py", room: int = 1 << 20) -> list[str]:
        (self.d / name).write_text(script, "utf-8")
        return [p for p in (os.path.relpath(p, self.d).replace("\\", "/") for p, _ in native_files.held_now(command, str(self.d), room)) if p != name]

    def test_what_a_script_names(self):
        self.assertEqual(self.held("wb = openpyxl.load_workbook('费用.xlsx')\nwb.save('费用.xlsx')"), ["费用.xlsx"])
        self.assertEqual(self.held(f"D = r'{self.d}\\账本'\np = os.path.join(D, '一月.xlsx')\nwb.save(p)"), ["账本/一月.xlsx"])
        self.assertEqual(self.held("", "cd 账本; python -c \"openpyxl.load_workbook('二月.xlsx').save('二月.xlsx')\""), ["账本/二月.xlsx"])
        (self.d / "工具").mkdir()
        (self.d / "工具/__init__.py").write_text("def fix(): wb.save('账本/一月.xlsx')", "utf-8")
        self.assertEqual(self.held("from 工具 import fix\nfix()"), ["账本/一月.xlsx"])  # a module of its own
        (self.d / "工具/__main__.py").write_text("wb.save('账本/二月.xlsx')", "utf-8")
        self.assertEqual((self.held("", "python -m 工具"), self.held("wb.save('合同.docx')", "py -m fix")), (["账本/二月.xlsx"], ["合同.docx"]))

    def test_what_a_script_goes_through(self):
        """The folder first, then the one that it runs in: it may be meant too."""
        here = ["合同.docx", "费用.xlsx"]

        def order(*x: str) -> list[str]:
            got = self.held(*x)
            return [*sorted(got[:-2]), *sorted(got[-2:])]
        self.assertEqual(order("for f in Path('账本').glob('*.xlsx'): f.write_bytes(b'')"), ["账本/一月.xlsx", "账本/二月.xlsx", *here])
        self.assertEqual(order("for r, d, n in os.walk('别处'): df.to_excel(n)")[:2], ["别处/名单.csv", "别处/里层/深.docx"])
        self.assertEqual(order("for f in Path(sys.argv[1]).iterdir(): open(f, 'a')", "python fix.py 别处"), ["别处/名单.csv", *here])  # not what lies below it
        self.assertEqual(order("Get-ChildItem 账本 -Filter *.xlsx | % { $_ }", "powershell -File fix.ps1", "fix.ps1"), ["账本/一月.xlsx", "账本/二月.xlsx", *here])

    def test_what_changes_nothing(self):
        for script, command in (("print(1)", "python fix.py"), ("", "dir *.xlsx"), ("", "Get-ChildItem 账本")):
            with self.subTest(command=command):
                self.assertEqual(self.held(script, command), [])

    def test_what_only_reads(self):
        """You may save the table in the meantime: that is not the script's."""
        for script in ("print(len(open('费用.xlsx', 'rb').read()))", "for f in Path('账本').glob('*.xlsx'):\n    if f.stat().st_size > 3: print(pd.read_excel(f).sum())", "const n = fs.readdirSync('账本')\nconsole.log(n)"):
            for command in ("python fix.py", "python fix.py 2>&1", "python fix.py 2>$null"):
                with self.subTest(script=script, command=command):
                    self.assertEqual(self.held(script, command), [])
        self.assertEqual(self.held("print(open('费用.xlsx', 'rb').read())", "python fix.py > 合同.docx")[-1], "费用.xlsx")
        for does in ("fileinput.input(p, inplace=True)", "f = p.open('r+b')", "fs.appendFileSync(p, x)", "fs.rmSync(p)", "shutil.rmtree(d)", "a.tofile(p)", "os.truncate(p, 0)", "fs.cpSync(q, p)"):
            with self.subTest(does=does):
                self.assertEqual(self.held(f"p = '费用.xlsx'\n{does}"), ["费用.xlsx"])
        (self.d / "甲.py").write_text("import 乙\nprint(open('费用.xlsx', 'rb').read())", "utf-8")
        (self.d / "乙.py").write_text("import 甲", "utf-8")
        self.assertEqual(self.held("import 甲"), [])  # one goes to the other and back
        long = "wb.save('费用.xlsx')\n" + "#" * 300_000
        self.assertEqual(self.held(long), [])  # too long to be read: nothing in it is known
        self.assertEqual(self.held(long, "python fix.py; python 甲.py"), ["甲.py", "费用.xlsx"])  # so it is not sure that nothing is written

    def test_open_in_office(self):
        f = self.d / "合同.docx"
        self.assertFalse(native_files.open_in_office(self.d / "费用.xlsx"))  # its small file was left behind; it is not locked
        with mock.patch("builtins.open", side_effect=PermissionError):
            self.assertTrue(native_files.open_in_office(self.d / "费用.xlsx"))
            self.assertFalse(native_files.open_in_office(f))
            for name in ("~$同.docx", ".~合同.docx", ".~lock.合同.docx#"):
                (self.d / name).touch()
                self.assertTrue(native_files.open_in_office(f), name)
                (self.d / name).unlink()
        for script, want in (("import win32com.client", True), ("import openpyxl", False)):
            (self.d / "x.py").write_text(script, "utf-8")
            self.assertEqual(native_files.drives_office("python x.py", str(self.d)), want)

    def test_what_the_command_names_comes_first(self):
        """There is not room for all."""
        self.assertEqual(self.held("for f in Path('账本').glob('*.xlsx'): f.write_bytes(b'')", "python fix.py 费用.xlsx", room=250)[0], "费用.xlsx")
        self.assertEqual(self.held(x := "save('合同.docx')", "python fix.py 费用.xlsx", room=len(x.encode()) + 15), ["费用.xlsx"])

    def test_not_too_many(self):
        for i in range(90):
            (self.d / "账本" / f"{i}.csv").write_bytes(b"x")
        self.assertEqual(len(native_files.documents_of("python -c \"for f in Path('账本').glob('*.csv'): f.unlink()\"", str(self.d))), 60)

    def test_not_on_another_computer(self):
        self.assertEqual(native_files.documents_of("python -c \"open(r'\\\\server\\share\\a.csv', 'w')\"", str(self.d)), [])


if __name__ == "__main__":
    unittest.main()
