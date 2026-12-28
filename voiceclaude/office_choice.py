"""What of a table a chart shows: the words along its axis, the rows or columns that are its series, and what stays out because the picture would lie with it: a sum beside its parts, an
average among what it is made of, numbers that count something else. What the line of the chart asks for by name (office_wish.py) goes before all this; what stays out is told."""
from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from itertools import permutations
from typing import Any, NamedTuple

from .office import column_name
from .office_make import holds
from .office_wish import ONWARD, ROUND, Cannot, Unknown, Wish, _same, alike, bare_name, is_unit, unit_of, wish

MOST = 12  # series in one chart, or pieces of a pie; more are colours that nobody can tell apart
NEAR = 0.006  # a sum of rounded numbers is off by so much
FAR = 400  # rows further up are not looked at for the parts of a sum


@dataclass
class Choice:
    names: int | None  # the column with the words along the axis (or, across, the names of the series)
    across: bool  # every row is a series
    series: list[int]  # columns, or rows when across; rows are counted without the header
    places: list[int]  # rows, or columns when across
    notes: list[str]
    one_of: bool = False  # a pie that shows one series of several
    share: str = ""  # these are shares: "percent" when the cells have the sign, "%" when only the name says so
    lines: list[int] = field(default_factory=list)  # 柱形图＋折线图: those of the series that are lines; they stand behind the others
    two: bool = False  # and have an axis of their own
    line_share: str = ""
    along: int | None = None  # 散点图: the column whose numbers go along the axis; names: that with the names of the points, if there is one


# ---------- names ----------

_SUM = re.compile(r"(?:合计(?:[金数]额|人[数次]|数量?)?|共计|小计|总计|总和|加总|(?:grand)?total|sub-?total|sum)(?:[:：]|[（(].*)?", re.I)  # a sum, whatever is in it
_SUMS = re.compile(r"(?:合计|共计|小计|总计(?!划)).{0,8}|.*(?:合计|总计|小计)")  # 销售合计: a sum when it does add up
_ALL = re.compile(r"(?:全(?:[国省市区县镇乡村校院系班厂司局所处店场网球线组队年月周天季体员部]|公司|集团|行业|平台|渠道|品类|系列)|总(?![店部公行院校仓台厂经裁务工监编站局所会队社馆代决统理承])|累计|汇总|整体).{0,8}|一?共|计|.*(?:总[数额量]|总人数|累计|合计).{0,4}|.*有效(?:填写|答卷|问卷|样本|回答).{0,4}|样本[量数]")  # 全年, 员工总数: so may these be
_REST = re.compile(r"利润|毛利|净利|结余|盈余|盈亏|余额|差额|剩余|结存|结转")  # what is left of the whole: 收入 = 成本 + 利润 adds up, and is no sum of a table
_MEANS = re.compile(r".*(?:平均|均[值价分]|人均|average|mean|avg)[^比]*", re.I)  # and a row of them, when its numbers lie among the others
_MEAN = re.compile(r"[日月周季年度]{0,2}(?:平均[值数分]?|均值)|[日月周季年]均|average|avg\.?|mean", re.I)
_TOP = re.compile(r"最[高大][值分]?|最[低小][值分]?|中位数|标准差|方差|极差|max|min", re.I)  # below the marks of a class
_HOW_MANY = re.compile(r".{0,4}(?:及格|优秀|优良|良好|合格|达标|[参应实缺]考|[应实]到|参加|[高低]分).{0,2}(?:人数|率|数)|总?人数")  # rows below the marks of a class as well
_NAMES = re.compile(r".*(?:序号|编号|(?<![\d一二三四五六七八九十大中小特加均a-z])号|号码|代码|编码|条形?码|[项行栏]次|排名|名次|邮编|身份证|联系电话)|电话|.*(?:班级|年级|楼层|组别)|id|no\.?|#", re.I)  # numbers that count nothing
_WORDY = re.compile(r".*(?:评价|评级|等级|级别|状态|结果|结论|备注|说明|名称?|类别|类型|分类|部门|地区|城市|负责人|日期|时间|合格|达标)|是否.*")  # what a formula looks up under such a name is no number
_WHEN = re.compile(r".*年份|年度?|月份?|日期|.*时间|季度|星期")  # and those of a later column that say when
NOTHING = re.compile(r"[-—–－−/\\]+|无|暂无|没有|空|缺|待定|未知|<?n/?a>?|nan|nat|null|none|#n/a", re.I)  # words for a cell that is empty
REMARK = re.compile(r"(?:注|备注|说明|(?:数据|资料)?来源|制表人?|填表人?|单位)\s*[:：].*|(?:[（(][一二三四五六七八九十]{1,3}[)）]|[一二三四五六七八九十]{1,3}[、.．]).*|其中[:：]?")  # a line of a table that is none of its rows
_TIME = re.compile(r"(?:\d{2,4}\s*年)?\s*(?:\d{1,2}|[一二三四五六七八九十]{1,3})\s*(?:月份?|日|号|季度?|周|点|时)|(?:19|20)\d\d\s*(?:年度?)?|(?:\d{2,4}\s*年?\s*)?(?:Q[1-4]|第?[一二三四1-4]季度?|[上下]半年)"
                   r"|(?:19|20)\d\d[-/.]\d{1,2}(?:[-/.]\d{1,2})?|(?:周|星期|礼拜)[一二三四五六日天]|第\s*[\d一二三四五六七八九十]+\s*[周天月年期]|\d{1,2}[:：]\d{2}|(?:19|20)\d\d(?:0[1-9]|1[0-2])(?:[0-2]\d|3[01])?"
                   r"|(?:jan|feb|mar|apr|may|jun|jul|aug|sept?|oct|nov|dec)[a-z]*\.?", re.I)
_SPANS = [re.compile(x, re.I) for x in (r"\d{1,2}[:：]\d\d|.*[点时]", r"(?:周|星期|礼拜).|.*[日号天]|\d{4}[-/.]\d+[-/.]\d+|\d{8}", r".*周", r".*月份?|\d{4}[-/.]\d+|\d{6}|[a-z]{3,9}\.?", r".*(?:季度?|Q\d)", r".*半年", r".*年度?|\d{4}")]
_LIKE = re.compile(r"[约¥￥$€+＋↑↓(（]?\s*[-−–]?\s*\d[\d,.]*(?: \d{3})*\s*\D{0,4}")  # 1200元, 约 30 人, ↑12: meant as a number
_SHARE = re.compile(r".*(?:占比|比例|比重|百分比|份额|同比|环比|增幅|涨幅|[%％]|(?<![功频汇心速效倍])率).*")
_KINDS = (("price", re.compile(r".*(?:单价|均价|进价|售价|零售价|批发价|成本价|市场价|原价|现价)")),  # what a number counts, by its name, when that says so
          ("money", re.compile(r".*(?:(?<!名)额|收入|营收|成本|费用?|支出|利润|毛利|工资|薪资|奖金|预算|产值|总价|现金|[货回贷借存付收欠退]款|开支|流水|gmv|投资|租金|房租)", re.I)),
          ("count", re.compile(r".*(?:(?<!交易)(?<!成交)(?<!业务)(?<![容质重含流力能增减存总体])量|(?:订单|库存|[客车人]流)量?|人次|会员|用户|粉丝|访客|顾客|学员|员工|职工|人员|(?<![指分系参基倍点])数)")),
          ("years", re.compile(r".*(?:年龄|工龄|司龄|账龄|教龄)")), ("score", re.compile(r".*(?:[得失总均评积学满]分|分数|成绩)")))
CLOCK = re.compile(r"\d{1,4}[:：]\d\d(?:[:：]\d\d)?")  # 3:15: when, or how long, and no number
_TIMES = re.compile(r"\$?([A-Z]{1,3})\$?(\d+)\s*\*\s*\$?([A-Z]{1,3})\$?\2(?!\d)", re.I)  # =B2*C2
_RATIO = re.compile(r"=\s*(?:(?:ROUND|IFERROR)\()?\s*\$?[A-Z]+\$?\d+\s*/\s*\$?[A-Z]+\$?\d+\s*(?:,[^()]*\))?", re.I)  # =C2/B2, whatever its name is
_AIM = re.compile(r".*(?:目标|计划|预算|指标|定额|标准|平均|均值|去年|上年|同期|累计|合计|总计|总[量额数]|基准|警戒|及格).*")  # what the others are held against: 柱形图＋折线图 makes a line of it
SHARES = ("percent", "%", "ratio")


def is_time(name: str) -> bool:
    return bool(_TIME.fullmatch(bare_name(name)))


def are_times(names: list[str]) -> bool:
    """Do these go on in time: 一月, 二月; 1月销量, 2月销量?"""
    after = {x[m.end():] if (m := _TIME.match(x)) else None for x in names}
    return sum(map(is_time, names)) * 2 > len(names) or len(names) > 1 and len(after) == 1 and None not in after


def _span(name: str) -> int:
    """How long that is: 0 an hour, 1 a day … 6 a year; -1: it is no time."""
    m = _TIME.match(name)
    return next((i for i, x in enumerate(_SPANS) if x.fullmatch(m[0].strip())), -1) if m else -1


class _Measure(NamedTuple):
    """What a row or column of numbers counts, as far as its name says so."""
    what: str  # percent: its cells have the sign; %: they have not, the name says it; money, price, count, or the unit itself
    unit: str

    def beside(self, other: "_Measure") -> bool:
        """May both stand on one scale? What says nothing goes with everything but per cent."""
        if {"percent", "%", "ratio"} & {self.what, other.what}:
            return self.what == other.what
        same = self.what == other.what or self.unit == other.unit and self.unit in (self.what, other.what)  # 销量（吨） and 重量（吨）
        return (same or not self.what or not other.what) and (not self.unit or not other.unit or self.unit == other.unit)


def _measure(name: str, kinds: list[str], texts: list[str]) -> _Measure:
    """kinds, texts: of its cells that hold something."""
    n, unit, own = Counter(kinds), unit_of(name), bare_name(name)
    if n["percent"] * 2 > len(kinds):
        return _Measure("percent", "")
    if unit == "%" or not unit and _SHARE.fullmatch(own):
        sure = n["formula"] == len(kinds) > 0 and not any(re.search(r"\*\s*100\b", x) for x in texts)  # =B2/C2 comes out as 0.6
        return _Measure("percent" if sure else "%", "")
    if n["formula"] == len(kinds) > 0 and all(map(_RATIO.fullmatch, texts)):
        return _Measure("ratio", unit)
    what = next((k for k, x in _KINDS if x.fullmatch(own)), "")
    return _Measure(what or ("money" if re.search(r"元$|英镑$", unit) else "count" if re.search(r"[人次家个件台套辆单笔户份张位名]$", unit) else unit), unit)


def comparable(names: list[str], shares: list[bool]) -> bool:
    """May series called so stand on one scale? shares: those whose cells have the sign for per cent."""
    its = [_measure(name, ["percent" if share else "number"], [""]) for name, share in zip(names, shares)]
    return all(a.beside(b) for i, a in enumerate(its) for b in its[i + 1:])


_MONEY = re.compile(r"[十百千万亿]*(?:.{0,2}元|人民币|美金|英镑|港币|rmb|cny|usd|eur|gbp|jpy|hkd|[¥￥$€£])", re.I)
_NO_MONEY = re.compile(r"(?:.*(?:(?<!交易)(?<!成交)(?<!业务)(?<!变动)(?<![增减存总体])量|曝光|点击|浏览|播放|点赞|收藏|转发|评论|[场车班频批]次|排名|名次|体积|湿度|汇率|满意度)|.+(?<!预算)(?<!决算)(?<!执行)(?<!计划)(?<!实际)(?<!完成)(?<!目标)(?<!累计)(?<!合计)(?<!总计)(?<!调整)(?<!同期)(?<![本上去今当][年月季期周日])(?<![年月季期][初末])(?<![实应][收付])"
                       r"(?<!发生)(?<!金额)(?<![余差基总])数)")
_ITS_UNITS = [(re.compile(rf".*(?:{a})"), re.compile(rf"(?:{b})", re.I)) for a, b in (  # what is counted in units of its own, whatever stands over the table
    ("人数|人次|人员|员工|职工|会员|用户|客户|顾客|学生|学员|访客|粉丝|客流量?", "人次|人|名|位|户|家|个|头|"), ("天数|工期|时长|工时|耗时|用时|时间", "天|日|周|个?月|年|小时|分钟|秒|工时|人天|h|min|m?s"), ("次数", "人次|次|回|"),
    ("温度|气温", "度|℃|°c"), ("面积", "平方米|平米|平方公里|公顷|亩|㎡|k?m[²2]|"), ("重量|[净毛]重", "吨|公斤|千克|克|斤|[kmμu]?g|t|"), ("长度|高度|宽度|距离|里程", "米|公里|千米|[kcmn]?m|"),
    ("年龄|工龄|司龄|账龄|教龄", "岁|年|个?月|天"), ("[得失总均评积学满]分|分数|成绩", "分"))]


def may_be_in(name: str, share: bool, unit: str) -> bool:
    """Can these numbers be in the unit that stands over their table? 客流 is not in 元, 人数 not in 吨, and a rate in none. Not every 数 is a count: 预算数、本年数."""
    own, what = bare_name(name), _measure(name, ["percent" if share else "number"], [""]).what
    if unit in ("%", "％") or what in ("percent", "%"):
        return unit in ("%", "％") and what in ("", "percent", "%")
    base = re.split(r"\s*[/／每]", unit)[0]
    if its := next((u for n, u in _ITS_UNITS if n.fullmatch(own)), None):
        return bool(its.fullmatch(_scale(base)[1]))
    if _MONEY.fullmatch(base):
        return not _NO_MONEY.fullmatch(own)
    return what not in ("money", "price") or not _scale(unit)[1]


def _scale(unit: str) -> tuple[str, str]:
    """万元 -> (万, 元)"""
    m = re.match(r"[十百千万亿]*", unit)
    return m[0], unit[m.end():]


def listed(names: list[str], most: int = 6) -> str:
    return "、".join(names[:most]) + (f" 等 {len(names)} 个" if len(names) > most else "")


def _found(name: str, names: list[str]) -> list[int]:
    """Where this name stands: as it is, else the only one that holds it (but not 一月 in 十一月)."""
    own = _same(name)
    if some := [i for i, x in enumerate(names) if _same(x) == own]:
        return some[:1]
    if len(some := [i for i, x in enumerate(names) if own and _same(bare_name(x)) == own]) == 1:  # 销售额, of 销售额（万元） and 销售额增长率
        return some
    whole = re.compile((r"(?<![\d十])" if re.match(r"[\d一二三四五六七八九十]", own) else "") + re.escape(own))
    some = [i for i, x in enumerate(names) if own and whole.search(_same(x))]
    return some if len(some) == 1 else []


def said_in(title: str, names: list[str]) -> list[int]:
    """Which of these names stand in the title. 完成率 is not 完成 as well; 各月销售额 speaks of 一月 销售额 and 二月 销售额."""
    left, out = _same(title), []
    own = [_same(bare_name(x)) for x in names]
    last = [_same(bare_name(x).split(" ")[-1]) if " " in x.strip() else "" for x in names]
    for some in (own, last):
        for x in sorted({*some}, key=len, reverse=True):
            if x and x in left:
                left = left.replace(x, "\0")
                out += [i for i, y in enumerate(some) if y == x and i not in out]
    return sorted(out)


def number_of(text: str) -> float | None:
    """1,200 and 12% and 30 元 as numbers; None for words and days."""
    what, value, _ = holds(text)
    if what == "words" and (m := re.fullmatch(r"([-+]?[\d,]*\d(?:\.\d+)?)\s?(\D{1,6})", text.strip())) and is_unit(m[2]):
        what, value, _ = holds(m[1])
    return float(value) if what in ("number", "percent") else None


def speaks_of(line: str, rows: list[list[str]]) -> int:
    """How much of what the line 图表：… names stands in this table: 数据：甲店, a title with the name of a column in it (各店销售额), at least its 各店."""
    try:
        w = wish(line)
    except Cannot:
        return 0
    if not w or not rows:
        return 0
    head = rows[0]
    said = [x for x in (*w.only, *w.bars, *w.lines, w.axis, *(re.split("[、,，;；]", w.up) if w.kind == "散点图" else ())) if isinstance(x, str) and x]
    if said:
        return 3 * all(_found(x, head) or _found(x, [n for r in rows[1:] for n in r[:2]]) or _found(bare_name(x), head) for x in said)
    return 2 * any(len(_same(x)) > 1 and alike(bare_name(x), w.title) for x in head[1:]) + any(c in head[0] for c in re.findall(r"[各每按分]个?(\w)", w.title))


# ---------- the table ----------

def is_nothing(cell: Any) -> bool:
    """A cell of a file (office_tables.Cell) with something in it that is no number and means none: -, #DIV/0!, or a formula that comes out as nothing."""
    return cell is not None and (cell.what == "wrong" or cell.what == "words" and (not cell.text or bool(NOTHING.fullmatch(cell.text))))


class _Table:
    """The cells, each understood once. Rows are counted without the header. there: the table of a file (office_tables.Table), which knows itself what its cells are; copied: the chart does not
    stand in that file, it only takes the numbers from it."""

    def __init__(self, rows: list[list[str]], there: Any = None, copied: bool = False):
        self.copied = copied
        clean = lambda r: [" ".join(x.split()) for x in r]
        self.head, self.body, self.there = clean(rows[0]), [clean(r) for r in rows[1:]], there
        held = [[("", "", 0) if NOTHING.fullmatch(x) else holds(x) for x in r] for r in self.body] if there is None else [
            [("", "", 0) if x is None or is_nothing(x) else (x.what, x.value, 0) for x in r] for r in there.cells[1:]]
        self.kind = [[k for k, _, _ in r] for r in held]
        self.value = [[float(v) if k in ("number", "percent") and v is not None else None for k, v, _ in r] for r in held]
        self.written = self.body if there is None else [[x.formula or x.text if x else "" for x in r] for r in there.cells[1:]]
        self.total = {r: x for r in range(len(self.body)) if (x := self._total(r))}  # rows with 合计 in one of their first cells, and which word that is

    def why(self, r: int, c: int) -> str:
        """Why this cell is no number, and what to do about it."""
        if self.there is None:
            return _why(self.body[r][c])
        t, holds_number = self.there, lambda i, k: self.kind[i][k] in ("number", "percent", "formula")
        its = [k for k in range(len(self.head)) if self.kind[r][k] == "words" and any(holds_number(i, k) for i in range(len(self.body)))]
        if any(holds_number(r, k) for k in range(len(self.head))) or t.cells[r + 1][c].counts(True):
            return _why_there(t.cells[r + 1][c], t.where(r + 1, c), self.copied)
        if len(its) < 2:  # nothing else in this row: no number yet, or the heading of a part
            return _why_there(t.cells[r + 1][c], t.where(r + 1, c), self.copied) + ("；这一行是小标题或说明的，用「区域：…」避开它" if self.copied else "；这一行是小标题或说明的，别清空，用「区域：…」避开它")
        return f"第 {t.at[r + 1] + 1} 行写着{''.join(f'「{self.body[r][k][:12]}」' for k in its[:4])}，不是数，像是另一块的表头{'' if self.copied else '，别清空它'}。写「区域：…」只画它上面或者下面的那一块"

    def _total(self, r: int) -> str:
        for x, k in zip(self.body[r], self.kind[r]):
            if k == "words" and (_SUM.fullmatch(tight := re.sub(r"\s", "", x)) or _SUMS.fullmatch(tight)):
                return x
            if k in ("number", "percent", "formula"):
                break
        return ""

    def names(self, axis: str) -> int | None:
        """The column with the names of the rows; None: a row of numbers under their names, and nothing else."""
        head, body, kind = self.head, self.body, self.kind
        if axis and (at := _found(axis, head)):
            return at[0]
        rows = [r for r in range(len(body)) if r not in self.total and any(body[r])]
        words = lambda c: all(kind[r][c] in ("words", "day") for r in rows)
        apart = lambda c: len({body[r][c] for r in rows}) == len(rows)
        ids = next((c for c, x in enumerate(head) if not _NAMES.fullmatch(x) or re.search("[级层别]$", x)), 0) if rows else 0  # 序号, 学号, and then 姓名
        first = (ids if words(ids) else ids - 1) if ids > 1 else int(len(head) > 1 and bool(rows) and words(1) and bool(ids or len(rows) > 1 and apart(1) and all(kind[r][0] == "number" for r in rows)
                                                                       and not re.search(r"[年月日季周级班岁龄时点度期轮次第]", head[0])))
        if not first and len(body) == 1 and kind[0][0] in ("number", "percent") and (all(map(is_time, head)) or not (is_time(body[0][0]) or is_time(head[0]) or re.search(r"[年月日季周]", head[0]))):
            return None
        if not apart(first) or not all(body[r][first] for r in rows):  # 华东 上海, 华东 杭州; or 华东 once, and nothing below it
            return next((c for c in range(first + 1, len(head)) if apart(c) and all(kind[r][c] == "words" or kind[r][c] and _WHEN.fullmatch(head[c]) for r in rows)), first)
        return first


def _adds(own: list[float | None], others: list[list[float | None]]) -> bool:
    """Is this row or column the sum of those right before it, two or more? Not everywhere: a price or an average in the same row is none."""
    its = [(k, v) for k, v in enumerate(own) if v is not None]
    sums = [0.0] * len(its)
    for n, line in enumerate(others, 1):
        sums = [x + (line[k] or 0) for x, (k, _) in zip(sums, its)]
        if n > 1 and 2 * sum(abs(v - x) <= NEAR * abs(v) for x, (_, v) in zip(sums, its)) >= len(its) > 0:
            return True
    return False


def _sums(names: list[str], lines: list[list[float | None]], texts: list[list[str]], columns: bool) -> dict[int, None]:
    """Which of these rows, or columns, are the sums or averages of others: by their name; by a name that may mean it (全年, 总数) when they do add up; by =SUM(…).
    texts: what is written there. Columns are looked at more closely: 小计 may be the price times the number."""
    names, n = [re.sub(r"\s", "", x) for x in names], len(names)
    known = [any(v is not None for v in x) for x in lines]
    named = [i for i, x in enumerate(names) if _SUMS.fullmatch(x) and not _SUM.fullmatch(x)]
    left = any(_REST.search(x) for x in names)  # then the whole is what came in, and no sum
    out: dict[int, None] = {}
    before = lambda i, fit=lambda j: True: [lines[j] for j in range(i - 1, max(-1, i - FAR), -1) if j not in out and fit(j)]
    add = r"=\s*(?:SUM\(|SUBTOTAL\(\s*1?0?9\s*,)\s*"
    flat = re.compile(add + (r"\$?[A-Z]+\$?(\d+)\s*:\s*\$?[A-Z]+\$?\1\s*\)" if columns else r"\$?([A-Z]+)\$?\d+\s*:\s*\$?\1\$?\d+\s*\)"), re.I)
    added = [i for i, its in enumerate(texts) if (own := [x for x in its if x[:1] == "="]) and (not known[i] or 2 * len(own) > sum(map(bool, its))) and any(map(flat.fullmatch, own))]
    out |= dict.fromkeys(added if 2 * len(added) < n or n == 2 else ())
    spans = [_span(x) for x in names] if sum(map(is_time, names)) > 2 or are_times(names) else []
    least = 9  # the shortest time so far
    for i, x in enumerate(names):
        longer, least = bool(spans) and spans[i] > least, min(least, spans[i]) if spans and spans[i] >= 0 else least
        if i in out:
            continue
        if _SUM.fullmatch(x) or i in named and not known[i]:
            if not columns or n > 2 or n == 2 and lines[0] == lines[1]:
                out[i] = None
        elif i in named and (not columns and "小计" in x or _adds(lines[i], before(i)) or len(named) == 1 and i == n - 1 > 1):
            out[i] = None
        elif longer:  # 一季度 after its months: their sum, or their average, or not worked out yet
            its = before(i, lambda j: 0 <= spans[j] < spans[i])
            if _adds(lines[i], its) or len(its) > 1 and all(v is None or min(some) <= v <= max(some) for k, v in enumerate(lines[i]) if (some := [y[k] for y in its if y[k] is not None])):
                out[i] = None
        elif not columns and i and _TOP.fullmatch(x) and (its := before(i)) and all(v is None or not (some := [y[k] for y in its if y[k] is not None]) or (
                v == max(some) if re.match("最[高大]|max", x, re.I) else v == min(some) if re.match("最[低小]|min", x, re.I) else True) for k, v in enumerate(lines[i])):
            out[i] = None
        elif not columns and not x and i == n - 1 > 1 and _adds(lines[i], before(i)):  # the sums, and nobody has written so
            out[i] = None
        elif not columns and i > 1 and _MEANS.fullmatch(x) and not _MEAN.fullmatch(x) and len(its := before(i)) > 1 and any(v is not None for v in lines[i]) and all(
                v is None or len(some := [y[k] for y in its if y[k] is not None]) > 1 and min(some) <= v <= max(some) for k, v in enumerate(lines[i])):  # 班级平均
            out[i] = None
        elif not columns and i > 1 and _HOW_MANY.fullmatch(x) and 2 * sum(map(bool, map(_HOW_MANY.fullmatch, names))) < n and all(j in out or _HOW_MANY.fullmatch(names[j]) for j in range(i + 1, n) if not _MEANS.fullmatch(names[j]) and not _TOP.fullmatch(names[j])):
            out[i] = None
        elif _MEAN.fullmatch(x):
            its = [y for j, y in enumerate(lines) if j != i and j not in out and not _SUMS.fullmatch(names[j])] if columns else []
            if not columns or not known[i] or len(its) > 1 and all(v is None or len(some := [y[k] for y in its if y[k] is not None]) > 1 and min(some) <= v <= max(some) for k, v in enumerate(lines[i])):
                out[i] = None
    parts = [[x[k] for i, x in enumerate(lines) if i not in out and x[k] is not None] for k in range(len(lines[0]) if lines else 0)]
    total, many = [sum(x) for x in parts], [len(x) for x in parts]
    for i, x in enumerate(names):  # the sum of all the others, wherever it stands
        own = [(k, v) for k, v in enumerate(lines[i]) if v] if i not in out and (_ALL.fullmatch(x) or i in named) else []
        if own and (not left and len(own) <= 2 * sum(many[k] > 2 and abs(2 * v - total[k]) <= NEAR * abs(v) for k, v in own) or _ALL.fullmatch(x) and _adds(lines[i], before(i))):
            out[i] = None
            for k, v in own:
                total[k], many[k] = total[k] - v, many[k] - 1
    return out


def _amount(names: list[str], lines: list[list[float | None]]) -> tuple[int, int, int] | None:
    """Of columns 单价, 数量, 小计: which one is the price times the number, and the two."""
    for a in (i for i, x in enumerate(names) if "价" in x):
        for b, c in permutations((i for i in range(len(names)) if i != a), 2):
            n = 0
            for x, y, z in zip(lines[a], lines[b], lines[c]):
                if None in (x, y, z):
                    continue
                if abs(x * y - z) > NEAR * abs(z):
                    break
                n += 1
            else:
                if n > 1:
                    return c, a, b
    return None


# ---------- what is drawn ----------

def _why(word: str) -> str:
    """Why this cell is no number, and what to write instead."""
    bare = word.replace(",", "")
    if re.fullmatch(r"[-+]?\d{11,}(?:\.\d+)?", bare):
        return f"写着「{word[:20]}」，超过 10 位的当成了编号：写成 {int(float(bare)):,}，或者换成万元、亿元"
    if re.fullmatch(r"[-+]?\d+\.\d{9,}%?", bare):
        return f"写着「{word[:20]}」，小数太长：少写几位"
    if m := re.fullmatch(r"[(（]\s*(\d[\d,]*(?:\.\d+)?%?)\s*[)）]", word):
        return f"写着「{word[:20]}」，不算数。负数写成 -{m[1]}"
    if CLOCK.fullmatch(word):
        return f"写着「{word}」，是时间，不是数。画时长就换算成小时或者分钟，只写数"
    if holds(word)[0] == "day":
        return f"写着「{word[:20]}」，是日期，不是数"
    return f"写着「{word[:20]}」，不算数。" + ("单位写在表头里，格子里只写数" if re.search(r"\d", word) else "没有数的格子写「-」")


def _why_there(cell: Any, at: str, copied: bool = False) -> str:
    """The same for a cell of a file: Excel draws words as 0."""
    if CLOCK.fullmatch(cell.text):
        return f"{at} 写着「{cell.text}」，是时间，不是数。画时长就换算成小时或者分钟：" + (OWN if copied else f"先用 cells 在旁边补一列，例如 ={at}*24，再画那一列")
    if copied:
        return f"{at} 写着「{cell.text[:20]}」，" + ("是日期，不是数" if cell.what == "day" else f"不算数。要画它，就{OWN}，没有数的格子写「-」")
    word, zero = f"{at} 写着「{cell.text[:20]}」", "Excel 会把它画成 0"
    if cell.what == "day":
        return f"{word}，是日期，不是数"
    if holds(cell.text)[0] in ("number", "percent"):
        return f"{word}，存成了文字，{zero}。" + ("请用户在 Excel 里选中这些格子，点旁边的感叹号，选「转换为数字」" if cell.code == "@" else f"先用 cells 照写一遍，例如 {json.dumps({at: cell.text}, ensure_ascii=False)}，就成了数")
    return f"{word}，不算数，{zero}。" + ("先用 cells 改成只写数，单位写进表头" if re.search(r"\d", cell.text) else f'没有数就用 cells 清空它：{json.dumps({at: ""}, ensure_ascii=False)}')


OWN = "把要画的数写成一张表格，这一行放在它下面，去掉「文件：…」"  # when the cells of the file do not do as they are, and nothing can be written there


class _Choosing:
    """One table and one wish, and step by step what is drawn of it."""

    def __init__(self, rows: list[list[str]], w: Wish, there: Any = None):
        self.t, self.w, self.notes, self.gone = _Table(rows, there, bool(w.file)), w, [], []
        t = self.t
        if not t.body:
            raise Cannot("这张表只有表头，没有数，画不成图。")
        self.axes()
        if w.kind == "散点图" and w.marked and not w.marks:
            hits = [sum(r[c] in w.marked for r in t.body) for c in range(len(t.head))]
            w.marks = t.head[hits.index(max(hits))] if any(hits) else ""
        self.names, self.by = t.names(w.marks if w.kind == "散点图" else w.axis), w.by
        self.label = [(r[self.names] if self.names is not None else "") or t.total.get(i, "") for i, r in enumerate(t.body)]
        plain = any(k == "number" for r in t.kind for k in r)  # shares are added up only where there is nothing else
        self.number = [[v if k == "number" or not plain else None for v, k in zip(vs, ks)] for vs, ks in zip(t.value, t.kind)]
        self.sum_rows = _sums([t.total.get(i, x) for i, x in enumerate(self.label)], self.number, t.written, False)
        self.counted = [r for r in range(len(t.body)) if r not in self.sum_rows]
        if not self.counted:  # 华东小计, 华南小计, 总计: without the sum of the others
            whole = [r for r, own in enumerate(self.number) if len(t.body) > 2 and any(own) and all(v is None or abs(2 * v - sum(x[k] or 0 for x in self.number)) <= NEAR * abs(v) for k, v in enumerate(own))]
            self.sum_rows, self.counted = dict.fromkeys(whole), [r for r in range(len(t.body)) if r not in whole]
        self.count = [Counter(t.kind[r][c] for r in self.counted if t.kind[r][c]) for c in range(len(t.head))]
        numbers = lambda c: self.count[c]["number"] + self.count[c]["percent"] + self.count[c]["formula"]
        meant = lambda c: sum(t.kind[r][c] == "words" and bool(_LIKE.fullmatch(t.body[r][c])) and not _TIME.fullmatch(t.body[r][c]) for r in self.counted)
        others = [c for c in range(len(t.head)) if c != self.names]
        looked = lambda c: t.there is not None and self.count[c]["formula"] == self.count[c].total() and bool(_WORDY.fullmatch(bare_name(t.head[c]))) and not any(re.search(r"[*/]|SUM|COUNT", t.written[r][c], re.I) for r in self.counted)
        self.cols = [c for c in others if numbers(c) and not self.count[c]["words"] and not self.count[c]["day"] and not looked(c)]
        self.gone += [f"{t.head[c]}（列，不是数）" for c in others if looked(c)]
        self.not_all = [c for c in others if c not in self.cols and 2 * (numbers(c) + meant(c)) >= max(1, self.count[c].total()) and not looked(c)]  # meant as numbers, and words stand between them
        self.clocks = [c for c in others if c not in self.cols and c not in self.not_all and 2 * sum(bool(CLOCK.fullmatch(t.body[r][c])) for r in self.counted) > self.count[c].total() > 0]  # 加班时长: 3:15
        self.picked_cols: list[int] = []
        self.picked_rows: list[int] = []
        self.named: dict[str, tuple[list[int], list[int]]] = {"bars": ([], []), "lines": ([], [])}  # 柱子：…, 折线：…: these columns, or these rows
        self.lines: list[int] = []
        self.two, self.line_share = False, ""

    def axes(self) -> None:
        """横轴：销售额，纵轴：门店 is right for bars that lie, and some mean the same by it for columns: what holds words goes along the axis, what holds numbers is what is drawn."""
        t, w = self.t, self.w
        if w.kind == "散点图":  # it has numbers along both
            return
        words = lambda at: bool(at) and sum(k[at[0]] in ("words", "day") for k in t.kind) * 2 > len(t.body)
        along, up = _found(w.axis, t.head), _found(bare_name(w.up), t.head)
        if words(up) and not words(along):
            w.axis, w.up = w.up, w.axis
        elif "条形" in w.kind and along and not up and not words(along) and not _WHEN.fullmatch(t.head[along[0]]):
            w.axis, w.up = "", w.axis
        w.unit = w.unit or (w.up if is_unit(w.up) else unit_of(w.up))

    def called(self, c: int) -> str:
        """The name of a column, or its letter."""
        return self.t.head[c] or (f"{column_name(self.t.there.columns[c])} 列" if self.t.there is not None else f"第 {c + 1} 列")

    def bad(self, c: int, lead: str = "") -> str:
        """Why this column is not drawn: what the first cell says that holds no number. A cell of a file has an address and needs no 里面."""
        return ("" if self.t.there is not None else lead) + next((self.t.why(r, c) for r in self.counted if self.t.kind[r][c] in ("words", "day")), "")

    def asked(self) -> None:
        """What the line says about the axis, and which rows and columns it names."""
        t, w, head, only = self.t, self.w, self.t.head, [*self.w.only]
        months = are_times([head[c] for c in self.cols])
        if w.axis and _found(w.axis, head):
            self.by = self.by or "列"
        elif w.axis and months:  # 横轴：月份, and the months are the columns
            self.by = self.by or "行"
        elif w.axis and self.names is not None:
            self.notes.append(f"没有叫「{w.axis}」的列，横轴用的是「{head[self.names]}」这一列")
        if w.each and self.names is not None and _found(w.each, head) == [self.names]:
            self.by = self.by or "行"
        elif months and _WHEN.fullmatch(w.each.removeprefix("各")):
            self.by = self.by or "列"
        elif w.each:
            only += [x.strip() for x in re.split(r"[、,，;；/]", w.each) if x.strip()]
        if w.up and not only and not is_unit(w.up):
            up = [bare_name(x.strip()) for x in re.split(r"[、,，;；/]", w.up) if x.strip()]
            if all(_found(x, head) or _found(x, self.label) for x in up):
                only = up
            elif not w.title:  # what the numbers are, where the names of the columns do not say it: 1月, 2月
                w.title = bare_name(w.up)
        for name in only:
            a, b = self.meant(name)
            self.picked_cols += a
            self.picked_rows += b
        for what, names in (("bars", w.bars), ("lines", w.lines)):
            for name in names:
                a, b = self.meant(name if _found(name, head) or _found(name, self.label) else bare_name(name))
                self.named[what][0].extend(a)
                self.named[what][1].extend(b)
        if its := [x for x in self.named.values() if any(x)]:
            if any(a for a, _ in its) and any(b for _, b in its):
                raise Cannot("「柱子：…」「折线：…」里有的是一列，有的是一行，分不清一组数是一行还是一列。都写列的名字，或者都写行的名字。")
            way = int(not any(a for a, _ in its))
            self.by = self.by or "列行"[way]
            picked = (self.picked_cols, self.picked_rows)[way]
            if w.bars and w.lines or picked:  # then nothing else is drawn
                picked += [x for pair in its for x in pair[way] if x not in picked]
        if t.there is not None and not w.axis and self.names is not None and self.by != "行" and t.there.columns and not t.there.names() and (len(head) == 1 or self.cols):
            raise Cannot(f"这{'一列' if len(head) == 1 else '几列'}都是数，没有一列是名字，看不出哪个数是谁的。名字在别处的，写「区域：…」把它也包进去；没有就" + (f"{OWN}，第一列写名字" if w.file else "先用 cells 在旁边补一列名字")
                         + (f"；要拿其中一列当横轴，写「横轴：{head[0] or 'A列'}」。" if len(head) > 1 else "。"))
        if not self.cols:
            why = self.bad(some[0], "格子里") if (some := self.not_all or self.clocks) else ""
            raise Cannot(f"表里没有整列都是数的，画不成图：{why}。" if why else "这张表里没有数，画不成图。")
        its = said_in(w.title, head) if not self.picked_cols else []
        if (c := next((c for c in its if c in self.not_all or c in self.clocks), None)) is not None and not any(c in self.cols for c in its):  # what else there is would stand under this title and be something else
            raise Cannot(f"标题说的是「{head[c]}」，这一列里{'，' * (t.there is not None)}{self.bad(c)}。")
        self.notes += [f"「{self.called(c)}」没有画：{self.bad(c, '里面')}" for c in self.not_all if not _NAMES.fullmatch(head[c]) and not self.picked_cols]
        self.gone += [f"{self.called(c)}（列，是时间，不是数）" for c in self.clocks if not _WHEN.fullmatch(head[c]) and not self.picked_cols]

    def meant(self, name: str | int) -> tuple[list[int], list[int]]:
        """The columns, or the rows, that the line calls so."""
        t, w, head = self.t, self.w, self.t.head
        some = [([name], [])] if isinstance(name, int) else [
            (_found(x, head), _found(x, self.label)) for x in ([name] if _found(name, head) or _found(name, self.label) else re.split(r"[和与及]", name))]
        cols, rows = [], []
        for x, (a, b) in zip([name] if len(some) == 1 else re.split(r"[和与及]", str(name)), some):
            if not a and not b and t.there is not None and _found(name, t.there.unseen):
                raise Cannot(f"「{name}」这一列是隐藏的，" + ("没有取。" if w.file else "Excel 不画隐藏的格子。") + "请用户先取消隐藏。")
            if not a and not b and len(its := [y for y in (*head, *self.label) if y and _same(x if len(some) > 1 else name) in _same(y)]) > 1:
                raise Unknown(f"「{name}」对得上好几个：{listed(its)}。写全名。")
            if not a and not b:
                raise Unknown(f"表里没有叫「{name}」的列或行。列有：{listed([x for i, x in enumerate(head) if i != self.names and x], 12)}；行有：{listed([x for x in self.label if x], 12)}。")
            if a and a[0] != self.names and a[0] not in self.cols:
                raise Cannot(f"「{head[a[0]]}」这一列里" + (f"{'，' * (t.there is not None)}{self.bad(a[0])}。" if a[0] in self.not_all or a[0] in self.clocks else "没有数，画不了。"))
            cols += a if a and a[0] != self.names else []
            rows += self.all_called(b[0]) if b and not a else []
        return cols, rows

    def all_called(self, r: int) -> list[int]:
        """This row and all others with its name. Two sums called 小计 look the same in a chart."""
        t, name = self.t, self.label[r]
        its = [i for i, x in enumerate(self.label) if x == name]
        if len(its) > 1 and all(i in self.sum_rows for i in its):
            part = next((x for k in range(its[0] - 1, -1, -1) if k not in self.sum_rows and (x := t.body[k][0]) and t.kind[k][0] == "words"), "")
            raise Cannot(f"叫「{name}」的有 {len(its)} 行，画出来分不清是谁的。" + (OWN if self.w.file else "先用 cells 给它们改成不一样的名字" if t.there is not None else "给它们写上不一样的名字")
                         + (f"，例如「{part}{name}」" if part and not self.w.file else "") + "。")
        return its

    def product(self) -> tuple[int, int, int] | None:
        """The same as _amount, by =B2*C2: what comes out is not known yet."""
        t = self.t
        letters = {column_name(c if t.there is None else t.there.columns[c]): i for i, c in enumerate(self.cols)}
        for i, c in enumerate(self.cols):
            its = {(m[1].upper(), m[3].upper()) if (m := _TIMES.search(x)) else None for r in self.counted if (x := t.written[r][c])}
            if len(its) == 1 and (pair := its.pop()) and all(x in letters for x in pair) and i not in (two := [letters[x] for x in pair]) and any("价" in t.head[self.cols[k]] for k in two):
                return i, *sorted(two, key=lambda k: "价" not in t.head[self.cols[k]])
        return None

    def trimmed(self) -> None:
        """Without the sums, the averages, and what is no number of anything."""
        t, w, head = self.t, self.w, self.t.head
        names, numbers = [head[c] for c in self.cols], [[self.number[r][c] for r in self.counted] for c in self.cols]
        paid = _amount(names, numbers) or self.product()
        sums = [self.cols[i] for i in _sums(names, numbers, [[t.written[r][c] for r in self.counted] for c in self.cols], True) if not paid or i != paid[0]]
        both, (kept_cols, kept_rows) = "＋" in w.kind, ([x for its in self.named.values() for x in its[i]] for i in (0, 1))  # 折线：合计 is wanted, though it is a sum
        if both and not kept_cols and not kept_rows and not self.picked_cols and not self.picked_rows and (total := self.total(sums)):  # 线上, 线下 and 合计: that is the line
            (kept_cols if total[0] == "列" else kept_rows).append(total[1])
            self.named["lines"][int(total[0] == "行")].append(total[1])
            self.by = total[0]
        no_use = {c: "是编号" if _NAMES.fullmatch(head[c]) else "不是数量" for c in self.cols if c not in self.picked_cols and c not in kept_cols and (_NAMES.fullmatch(head[c]) or _WHEN.fullmatch(head[c]))}
        spoken = [c for c in said_in(w.title, head) if c in self.cols and c not in no_use]
        only = list(self.cols)
        if self.picked_cols:
            only = [c for c in self.cols if c in self.picked_cols]
        elif w.kind in ROUND and self.by != "行" and len(self.counted) > 1 and (len(spoken) == 1 or sums):  # a pie shows one: that of which its title speaks, else the sum of them all
            only = spoken if len(spoken) == 1 else sums[-1:]
        elif not w.all and len(spoken) == 1 and spoken[0] in sums and not both:  # 各店合计
            only = spoken
            self.notes.append(f"标题说的是「{head[only[0]]}」，只画了它")
        elif paid and not w.all and spoken in ([], [self.cols[paid[0]]]) and not both:
            only = [self.cols[paid[0]]]
            self.notes.append(f"「{names[paid[0]]}」是「{names[paid[1]]}」乘「{names[paid[2]]}」，只画了它")
        elif left := [c for c in self.cols if c not in no_use and (w.all or c not in sums)]:
            only = left
        only = [c for c in self.cols if c in only or c in kept_cols] if kept_cols else only
        self.one_of = w.kind in ROUND and len(only) == 1 < len([c for c in self.cols if c not in no_use]) and not self.picked_cols
        if self.one_of and not any("只画了它" in x for x in self.notes):
            self.notes.append(f"{w.kind}只画一组，画的是「{head[only[0]]}」")
        rows = sorted({*(range(len(t.body)) if w.all else self.counted), *self.picked_rows, *kept_rows})
        rows = [r for r in rows if self.label[r] or any(t.kind[r][c] for c in only)] or rows  # (a line of nothing in a CSV)
        aside = {r for r in rows if REMARK.fullmatch(self.label[r]) and not any(x for c, x in enumerate(t.body[r]) if c != self.names)}
        rows = [r for r in rows if r in self.picked_rows or not self.picked_rows and r not in aside] or rows
        if not self.picked_rows:
            self.gone += [f"{self.label[r][:12]}（行，没有数）" for r in sorted(aside)] + [f"{t.total.get(r) or self.label[r] or '最后一行'}（行）" for r in self.sum_rows if r not in rows]
        if not self.picked_cols:
            quiet = re.compile(r".*(?:序号|编号)|id|no\.?|#", re.I)
            self.gone += [f"{self.called(c)}（列{'，' + no_use[c] if c in no_use else ''}）" for c in self.cols if c not in only and not (c in no_use and quiet.fullmatch(head[c]))]
        self.cols, self.rows = only, rows

    def total(self, sums: list[int]) -> tuple[str, int] | None:
        """The column, or the row, that is the sum of all the others, when they are what a chart of these would show and count the same."""
        t, head = self.t, self.t.head
        months = are_times([head[c] for c in self.cols if c not in sums])
        rows = [r for r in self.counted if r not in self.sum_rows]
        if months and self.by != "列" and len(self.sum_rows) == 1 and len(rows) > 1:
            way, one, rest, held = "行", self.sum_rows[0], rows, lambda r: [(r, c) for c in self.cols if c not in sums]
            name = lambda r: self.label[r]
        elif not months and self.by != "行" and len(sums) == 1:
            way, one, rest, held = "列", sums[0], [c for c in self.cols if c not in sums], lambda c: [(r, c) for r in rows]
            name = lambda c: head[c]
        else:
            return None
        its = [_measure(name(x), [k for r, c in held(x) if (k := t.kind[r][c])], [t.body[r][c] for r, c in held(x) if t.kind[r][c]]) for x in rest]
        return (way, one) if len(rest) > 1 and all(m.beside(its[0]) and m.what not in SHARES for m in its) else None

    def turned(self) -> None:
        """Which way round: columns are the series, or rows."""
        t, w, head, label = self.t, self.w, self.t.head, self.label
        cols, rows = self.cols, self.rows
        months = are_times([head[c] for c in cols]) and not any(is_time(label[r]) for r in rows)

        def differ(names: list[str], cells: list[list[tuple[int, int]]]) -> bool:
            """Do these rows, or columns, count different things?"""
            held = [[(t.kind[r][c], t.body[r][c]) for r, c in its if t.kind[r][c]] for its in cells]
            what = [m for x, its in zip(names, held) if (m := _measure(x, [k for k, _ in its], [v for _, v in its])).what not in ("percent", "%", "")]
            return any(not m.beside(what[0]) for m in what)

        def refused(way: str, names: list[str]) -> Cannot:
            return Cannot(f"这几{way}数的不是同一种东西（{listed(names, 3)}），画在一张图里没法比。挑一样的写「数据：…」，或者不画，并告诉用户。")
        both, beside = "＋" in w.kind, [c for its in self.named.values() for c in its[0]]
        if months and both and self.by != "行" and len(rows) > 1 and (more := [c for c in cols if not _TIME.match(head[c]) and c not in beside]):  # 2023年, 2024年, and 同比增长率 is the line
            some = [c for c in more if self.named["bars"][0] and _AIM.fullmatch(head[c]) or _measure(head[c], [k for r in rows if (k := t.kind[r][c])], [t.body[r][c] for r in rows if t.kind[r][c]]).what in SHARES]
            if not self.named["lines"][0] and (self.named["bars"][0] or len(cols) - len(more) <= 4 and not differ([label[r] for r in rows], [[(r, c) for c in cols if c not in more] for r in rows])):
                beside += some
                self.by = "列" if some else self.by
        if months and beside and differ([label[r] for r in rows], [[(r, c) for c in cols if _TIME.match(head[c])] for r in rows]):
            raise refused("行", [label[r] for r in rows])
        if months and not self.picked_cols:
            if (hole := next((c for c in self.not_all if is_time(head[c])), None)) is not None:
                raise Cannot(f"「{head[hole]}」这一列里{'，' * (t.there is not None)}{self.bad(hole)}。少了它，图里就缺一段。")
            out = [c for c in cols if not _TIME.match(head[c]) and c not in beside and not (w.all and _SUMS.fullmatch(head[c]))]  # 单价 before 1月, 2月, 3月
            self.gone += [f"{head[c]}（列，不是时间）" for c in out]
            cols = [c for c in cols if c not in out]

        def shares(names: list[str], cells: list[list[tuple[int, int]]]) -> int:
            """How many of these rows, or columns, are shares."""
            return sum(_measure(x, [k for r, c in its if (k := t.kind[r][c])], [t.body[r][c] for r, c in its if t.kind[r][c]]).what in SHARES for x, its in zip(names, cells))
        mixed = 1 < len(rows) <= 60 and not any(any(_measure(head[c], ["number"], [])) for c in cols) and differ([label[r] for r in rows], [[(r, c) for c in cols] for r in rows])
        if mixed and len(cols) == 1 and self.by != "行" and not self.picked_rows:  # 销售额（万元） over 客流（人）: each row has a scale of its own
            raise refused("行", [label[r] for r in rows])
        if len(rows) == 1 and self.by != "列" and not self.picked_cols and differ([head[c] for c in cols], [[(rows[0], c)] for c in cols]):
            raise refused("列", [head[c] for c in cols])
        across = self.names is None or self.by == "行" or self.by != "列" and len(cols) > 1 and (
            len(rows) == 1 or w.kind not in ROUND and (mixed or months and (both or w.kind in ONWARD or len(cols) > len(rows)))
            or both and 0 < shares([label[r] for r in rows], [[(r, c) for c in cols] for r in rows]) < len(rows) and not shares([head[c] for c in cols], [[(r, c) for r in rows] for c in cols]))  # 销售额 over 增长率
        if months and len({unit_of(head[c]) for c in cols if _TIME.match(head[c]) or c not in beside}) > 1:
            raise Cannot(f"各列的单位不一样（{'、'.join(dict.fromkeys(unit_of(head[c]) or '没写单位' for c in cols if _TIME.match(head[c]) or c not in beside))}），画在一起比不出大小。换成同一个单位。")
        names = Counter(label[r] for r in rows)
        twice = next((x for x, n in names.items() if n > 1 or not x), None)
        if twice and not across and w.axis:
            self.notes.append(f"「{twice}」有 {names[twice]} 行，图里各是各的，名字一样")
        elif names[""] and not across and t.there is not None:
            self.notes.append(f"有 {names['']} 行没有名字")
        if twice is not None and not across and not w.axis:
            by = next((c for c in range(len(head)) if c != self.names and c not in self.not_all and (self.count[c]["words"] or _WHEN.fullmatch(head[c])) and len({t.body[r][c] for r in rows}) > 1), None)
            if by is not None:
                one, other = head[self.names] or "名字", head[by] or "别的列"
                raise Cannot(f"「{one}」这一列里" + (f"「{twice}」有好几行" if twice else "有空格子") + "，是一行一条记的，画出来是乱的。" + (
                    f"先另做一张汇总表（一行一个{one}，一列一个{other}），图放在那张表下面" if t.there is None else f"先汇总，{OWN}（一行一个{one}，一列一个{other}）" if w.file else
                    f"先用 cells 在旁边空的地方列一块汇总（一行一个{one}，数用 =SUMIF(…)），同一次里写「区域：…」画那一块") + f"；要一条一根柱子，写「横轴：{other}」。")
            if t.there is not None and twice and not is_time(twice):
                one = head[self.names] or "名字"
                raise Cannot(f"「{one}」这一列里「{twice}」有好几行，画出来分不清。{f'先汇总，{OWN}（一行一个{one}）' if w.file else f'先用 cells 在旁边空的地方列一块汇总（一行一个{one}，数用 =SUMIF(…)），同一次里写「区域：…」画那一块'}；就要一行一根柱子，写「横轴：{one}」。")
        self.across, self.series, self.places = across, *((rows, cols) if across else (cols, rows))

    def name(self, s: int) -> str:
        return (self.label[s] or f"第 {s + 1} 行") if self.across else self.t.head[s] or f"第 {s + 1} 列"

    def place(self, p: int) -> str:
        return self.t.head[p] if self.across else self.label[p]

    def at(self, some: list[list], s: int, p: int):
        return some[s][p] if self.across else some[p][s]

    def measures(self) -> dict[int, _Measure]:
        """What each series counts."""
        t = self.t
        cells = {s: [p for p in self.places if self.at(t.kind, s, p)] for s in self.series}
        return {s: _measure(self.name(s), [self.at(t.kind, s, p) for p in its], [self.at(t.body, s, p) for p in its]) for s, its in cells.items()}

    def chief(self, some: list[int], measure: dict[int, _Measure]) -> int:
        """The one of these series that the others have to go with."""
        spoken = next((some[i] for i in said_in(self.w.title, [self.name(s) for s in some])), None)
        first = some[0] if spoken is None else spoken
        if spoken is None and self.w.unit and (its := [s for s in some if may_be_in(self.name(s), measure[s].what in SHARES, self.w.unit)]):  # 单位：万元 is not said of 客流
            return its[0]
        if spoken is None and not measure[first].unit and measure[first].what in ("", "years"):  # its name says little: the first that says more (someone's age is seldom what a chart is for)
            return next((s for s in some if measure[s].what not in (*SHARES, "years", "")), first)
        return first

    def paired(self) -> None:
        """柱形图＋折线图: which of the series are columns, and which are lines. Those that count something else than the columns get an axis of their own, at the right."""
        t, w, measure = self.t, self.w, self.measures()
        bars, lines = ([s for s in self.series if s in self.named[x][int(self.across)]] for x in ("bars", "lines"))
        for names, its in ((w.bars, bars), (w.lines, lines)):
            if names and not its:
                raise Cannot(f"「{names[0]}」是一{'列' if self.across else '行'}，现在一{'行' if self.across else '列'}画成一组。写「{'按列' if self.across else '按行'}」。")
        free = [s for s in self.series if s not in bars and s not in lines]
        say = lambda some, most=4: listed([self.name(s) for s in some], most)
        if len(self.series) < 2:
            raise Cannot(f"柱形图＋折线图要两组数，这里只有「{self.name(self.series[0])}」一组。" + (f"没有画：{listed(self.gone, 8)}。" if self.gone else "") + "只画它，用柱形图或者折线图。")
        if bars and lines:
            bars = [s for s in self.series if s not in lines]  # (数据：… names some more)
        elif bars:
            lines = free
        elif not lines:
            shares = [s for s in free if measure[s].what in SHARES]
            main = measure[self.chief(free, measure)]
            others = [s for s in free if not measure[s].beside(main)]
            aims = [s for s in free if _AIM.fullmatch(bare_name(self.name(s)))]
            lines = shares if 0 < len(shares) < len(free) else others or (aims if 0 < len(aims) < len(free) else free[1:] if len(free) == 2 else [])
        bars = bars or [s for s in self.series if s not in lines]
        if not lines or not bars:
            if w.lines or w.bars:
                what, other = ("折线", "柱子") if w.lines else ("柱子", "折线")
                raise Cannot(f"{say(self.series, 6)}都画成{what}，就没有{other}了。{what}里少写一组，或者换成{'折线图' if w.lines else '柱形图'}。")
            raise Cannot(f"{say(self.series, 6)}，看不出哪一组画成折线。写明白：「折线：{self.name(self.series[-1])}」，别的就画成柱子。")
        for some, what in ((bars, "柱子"), (lines, "折线")):
            first = self.chief(some, measure)
            for s in [s for s in some if not measure[s].beside(measure[first])]:
                if s in (self.picked_rows if self.across else self.picked_cols) or s in self.named["bars"][int(self.across)] + self.named["lines"][int(self.across)]:
                    raise Cannot(f"「{self.name(first)}」和「{self.name(s)}」不是一种数，都画成{what}就要用同一个刻度，没法比。只能一种画成柱子，一种画成折线；再多的分成两张图。")
                some.remove(s)
                self.gone.append(f"{self.name(s)}（和「{self.name(first)}」不是一种数）")
        one, other = measure[self.chief(bars, measure)], measure[self.chief(lines, measure)]
        tops = [max((abs(v) for s in some for p in self.places if (v := self.at(t.value, s, p)) is not None), default=0) for some in (bars, lines)]
        if w.second is False and not other.beside(one):
            raise Cannot(f"{say(bars)}和{say(lines)}不是一种数，放在一个刻度上，小的那种就看不见了。去掉「右轴：无」，或者分成两张图。")
        self.two = w.second if w.second is not None else not other.beside(one) or "" in (one.what, other.what) and 0 < min(tops) < max(tops) / 10
        self.series = bars
        self.fitting(one, bool(self.picked_cols if self.across else self.picked_rows))
        self.series, self.lines = bars + lines, lines
        self.share, self.line_share = (m.what if m.what in ("percent", "%") else "" for m in (one, other))

    def measured(self) -> None:
        """One measure in one chart: that of the first series, or of the first of which the title speaks."""
        w, picked, measure = self.w, self.picked_rows if self.across else self.picked_cols, self.measures()
        first = self.chief(self.series, measure)
        main = measure[first]
        share = lambda m: m.what in ("percent", "%")
        over = w.unit or w.near  # what stands over the table is said of the first: of 产量, and not of 人数 beside it
        fits = lambda s: not over or may_be_in(self.name(s), share(measure[s]), over)
        for s in [s for s in self.series if not measure[s].beside(main) or fits(first) and not fits(s)]:
            m, two = measure[s], f"「{self.name(first)}」和「{self.name(s)}」"
            if not picked:
                self.gone.append(f"{self.name(s)}（{'百分比，和别的不是一个刻度' if share(m) else '数，和别的不是一个刻度' if share(main) else f'单位是{m.unit}，和别的不一样' if m.unit else '和别的不是一种数'}）")
                self.series.remove(s)
            elif share(m) or share(main):
                raise Cannot(f"{two}一个是数、一个是百分比，{w.kind}只有一个刻度，放不下两种。换成「柱形图＋折线图，折线：{self.name(s if share(m) else first)}」，或者分成两张图。")
            elif _scale(m.unit)[1] == _scale(main.unit)[1] and m.unit and main.unit:
                raise Cannot(f"{two}单位不一样大（{main.unit}、{m.unit}），画在一起比不出大小。换成同一个单位。")
            else:
                self.notes.append(f"{two}不是一种数，画在了一个刻度上，分成两张图更清楚")
        self.fitting(main, bool(self.picked_cols if self.across else self.picked_rows))
        self.share = main.what if share(main) else ""

    def fitting(self, main: _Measure, picked: bool) -> None:
        """Without the places whose cells hold something else than the series do: a row 同比 under the numbers. picked: the line has named the places."""
        t, share = self.t, lambda m: m.what in ("percent", "%")
        if main.what != "%":
            def odd(p: int) -> bool:
                n = Counter(k for s in self.series if (k := self.at(t.kind, s, p)))
                if not n["number"] + n["percent"]:  # formulas alone: 毛利率 says what comes out
                    return main.what != "percent" and bool(n["formula"]) and share(_measure(self.place(p), ["formula"], []))
                return (n["percent"] > n["number"] + n["formula"]) != (main.what == "percent")
            out = [p for p in self.places if odd(p)]
            if 0 < len(out) < len(self.places):
                rest = [p for p in self.places if p not in out]
                if picked:
                    turn = f"写「{'按列' if self.across else '按行'}」，再换成「柱形图＋折线图」；或者" if len(self.series) > 1 else ""
                    raise Cannot(f"「{self.place(rest[0])}」和「{self.place(out[0])}」一个是数、一个是百分比，一组里放不下两种。{turn}分成两张图。")
                self.gone += [f"{self.place(p)}（不是一个刻度）" for p in out]
                self.places = rest

    def whole(self) -> None:
        """Without what is made of all the others: on top of them, or beside them in a pie, it would be there twice."""
        w, t = self.w, self.t
        value = lambda s, p: self.at(t.value, s, p)
        same = lambda v, rest: v is not None and v and abs(v - sum(x or 0 for x in rest)) <= NEAR * abs(v)
        piled = [s for s in self.series if s not in self.lines]
        if "堆积" in w.kind and len(self.places) > 1:
            if len(piled) > 2 and not (self.picked_rows if self.across else self.picked_cols):
                for s in piled:
                    if all(same(value(s, p), [value(o, p) for o in piled if o != s]) for p in self.places):
                        self.gone.append(f"{self.name(s)}（是别的几组加起来的）")
                        self.series = [o for o in self.series if o != s]
                        break
            if self.share and len(piled) > 1:
                top = max(sum(value(s, p) or 0 for s in piled) for p in self.places)
                if top > (1.03 if self.share == "percent" else 103):
                    raise Cannot(f"这几组百分比加起来超过 100%，不是一个整体的几份，堆起来没有意义。换成{'折线图' if '面积' in w.kind else '柱形图'}。")
        elif w.kind in ROUND and len(self.series) == 1 and len(self.places) > 2:
            s, names = self.series[0], [self.place(p) for p in self.places]
            for i, p in enumerate(self.places):
                if (any(map(_REST.search, names)) or names[i + 1:] and names[i + 1].startswith("其中")) and same(value(s, p), [value(s, o) for o in self.places if o != p]):
                    self.gone.append(f"{names[i]}（是别的几块加起来的）")
                    self.places = [o for o in self.places if o != p]
                    break
            else:  # 人工费, 其中：工资, 社保: what is in it is there already
                out: list[int] = []
                for i, p in enumerate(self.places[:-1]):
                    parts = self.places[i + 1:]
                    end = next((n for n in range(len(parts), 1, -1) if names[i + 1].startswith("其中") and same(value(s, p), [value(s, o) for o in parts[:n]])), 0)
                    out += parts[:end] if p not in out else []
                out += [p for p, x in zip(self.places, names) if x.startswith("其中") and p not in out]
                if out and len(self.places) - len(out) > 1:
                    self.gone.append(f"{listed([self.place(p) for p in self.places if p in out], 4)}（已经算在前一块里）")
                    self.places = [p for p in self.places if p not in out]

    def choice(self) -> Choice:
        w, series, places = self.w, self.series, self.places
        if w.kind in ROUND and len(series) > 1:
            if self.picked_rows if self.across else self.picked_cols:
                raise Cannot(f"{w.kind}只能画一组数。{'、'.join(map(self.name, series))}要放在一起，用柱形图或堆积柱形图。")
            self.gone += map(self.name, series[1:])
            self.notes.append(f"{w.kind}只画一组，画的是「{self.name(series[0])}」")
            series, self.one_of = series[:1], True
        if len(series) > MOST:
            raise Cannot(f"有 {len(series)} 组数，画在一张图里看不清，最多 {MOST} 组。用「数据：…」挑出要比的几组，或者分成几张图。")
        if w.kind in ROUND and len(places) > MOST:
            raise Cannot(f"有 {len(places)} 块，画成{w.kind}分不清。换成条形图，或者先把小的合成「其他」。")
        if self.t.there is not None and len(places) > 200 and w.kind not in ONWARD and not w.axis and not w.area and not are_times([self.place(p) for p in places]):
            raise Cannot(f"有 {len(places)} {'列' if self.across else '行'}，一{'列' if self.across else '行'}一根柱子挤成一片。{f'先汇总，{OWN}' if w.file else '先用 cells 在旁边空的地方列一块汇总（数用 =SUMIF(…)），同一次里写「区域：…」画那一块'}；或者用「区域：…」只画一部分。")
        if len(series) * len(places) < 2:
            raise Cannot("只有一个数，画不成图，直接写出来就行。" + (f"没有画：{listed(self.gone, 8)}。" if self.gone else ""))
        if self.gone:
            self.notes.append(f"没有画：{listed(self.gone, 8)}")
        return Choice(self.names, self.across, series, places, self.notes, self.one_of, self.share, self.lines, self.two, self.line_share)

    # ---------- 散点图 ----------

    def dotted(self) -> Choice:
        """One column of numbers goes along the axis, another one up, or several of a kind, and every row is a point. Which is which is not guessed when there are more."""
        t, w, head = self.t, self.w, self.t.head
        numbers = lambda c: bool(self.count[c]) and not self.count[c].keys() - {"number", "percent", "formula"}
        own = None if self.names is None or numbers(self.names) and not (w.marks and _found(w.marks, head) == [self.names]) else self.names  # the names of the points
        cols = sorted({*self.cols, *([self.names] if self.names is not None and self.names != own and numbers(self.names) else [])})
        free = [c for c in cols if not _NAMES.fullmatch(head[c])]
        free = its if len(its := [c for c in free if not _WHEN.fullmatch(head[c])]) > 1 else free
        parts = lambda said: [said] if _found(said, head) else [x.strip() for x in re.split(r"[、,，;；/]", said) if x.strip()]
        called = lambda some, most=8: listed([f"「{self.called(c)}」" for c in some], most)

        def column(name: str | int) -> int:
            at = [name] if isinstance(name, int) else _found(name, head) or _found(bare_name(name), head)
            if not at and t.there is not None and _found(name, t.there.unseen):
                raise Cannot(f"「{name}」这一列是隐藏的，" + ("没有取。" if w.file else "Excel 不画隐藏的格子。") + "请用户先取消隐藏。")
            if not at and _found(name, self.label):
                raise Cannot(f"「{name}」是一行。散点图的横轴和纵轴都要是一整列数，一行一个点：把表格的行和列对调，再画。")
            if not at:
                raise Unknown(f"表里没有叫「{name}」的列。整列都是数的有：{called(cols) or '没有'}。")
            if at[0] not in cols:
                raise Cannot(f"「{head[at[0]]}」这一列" + (f"里{'，' * (t.there is not None)}{self.bad(at[0])}。" if at[0] in self.not_all or at[0] in self.clocks else "不是数，散点图的横轴和纵轴都要是数。"))
            return at[0]
        along = column(w.axis) if w.axis else None
        up = [column(x) for x in parts(w.up)] if w.up else []
        some = [column(x) for x in w.only]
        if w.each and all(_found(x, head) and _found(x, head)[0] in cols for x in parts(w.each)):
            some += [column(x) for x in parts(w.each)]
        elif w.each:
            w.lost.append(f"系列：{w.each}")
        named = along is not None and bool(up) or bool(some)
        if along is None and not up and len(some) == 2:
            along, up = some[0], some[1:]
        elif some and not up:
            up = [c for c in some if c != along]
        at = lambda c: _same(w.title).find(_same(bare_name(head[c])))
        said = sorted((c for c in said_in(w.title, head) if c in free and c != along and c not in up), key=at)  # 广告费和销售额的关系
        if len(said) == 2 and re.search("随|受|取决于", _same(w.title)[at(said[0]):at(said[1])]):  # 销售额随广告费的变化
            said.reverse()
        rest = [c for c in free if c != along and c not in up]
        if along is None and not up:
            along, *up = two if len(two := said if len(said) == 2 else rest) == 2 else [None]
        elif not up:
            up = said if len(said) == 1 else rest if len(rest) == 1 else []
        elif along is None:
            along = said[0] if len(said) == 1 else rest[0] if len(rest) == 1 else None
        if along is None or not [c for c in up if c != along]:
            if len(free) < 2:
                bad = next(iter([*self.not_all, *self.clocks]), None)
                raise Cannot(f"散点图要两列数，一列当横轴，一列当纵轴，这张表里{f'只有{called(free)}一列' if free else '一列也没有'}。" + (f"「{self.called(bad)}」画不了：{self.bad(bad, '里面')}。" if bad is not None else "一个名字一个数的，用柱形图。"))
            x = along if along is not None else next((c for c in free if c not in up), free[0])
            y = next((c for c in (*up, *free) if c != x), x)
            raise Cannot(f"散点图要一列数当横轴，一列数当纵轴，这张表里有 {len(free)} 列：{called(free)}。写明是哪两列：「横轴：{self.called(x)}，纵轴：{self.called(y)}」。")
        up = [c for c in dict.fromkeys(up) if c != along]
        its = lambda c: _measure(head[c], [k for r in self.counted if (k := t.kind[r][c])], [t.body[r][c] for r in self.counted if t.kind[r][c]])
        if (other := next((c for c in up if not its(c).beside(its(up[0]))), None)) is not None:
            raise Cannot(f"「{self.called(up[0])}」和「{self.called(other)}」不是一种数，纵轴只有一个刻度，没法比。分成两张图。")
        if len(up) > MOST:
            raise Cannot(f"有 {len(up)} 组数，画在一张图里看不清，最多 {MOST} 组。")
        if own is None and self.names is not None and self.names not in (along, *up) and (not (x := head[self.names]) or _WHEN.fullmatch(x) or _NAMES.fullmatch(x)):  # 2021, 2022: the names of the points
            own = self.names
        there = lambda r, c: t.kind[r][c] in ("number", "percent", "formula")
        rows = [r for r in (range(len(t.body)) if w.all else self.counted) if any(t.body[r])]
        places = [r for r in rows if there(r, along) and any(there(r, c) for c in up)]
        short = [r for r in rows if r not in places and any(there(r, c) for c in (along, *up))]
        if len(places) < 2:
            raise Cannot(f"能画的点只有 {len(places)} 个，画不成散点图。")
        say = lambda r: (t.body[r][own] if own is not None else "") or f"第 {r + 1} 行"
        if short:
            self.notes.append(f"{listed([say(r) for r in short], 4)}少了一个数，没有画")
        self.gone += [f"{t.total.get(r) or self.label[r] or '最后一行'}（行）" for r in self.sum_rows if r not in rows] + ([] if named else [f"{self.called(c)}（列）" for c in free if c not in (along, *up)])
        if self.gone:
            self.notes.append(f"没有画：{listed(self.gone, 8)}")
        if w.marks and own is not None and _found(w.marks, head) != [own]:
            self.notes.append(f"没有叫「{w.marks}」的列，点的名字用的是「{head[own]}」这一列")
        return Choice(own, False, up, places, self.notes, along=along)


def choose(rows: list[list[str]], w: Wish, there: Any = None) -> Choice:
    """The columns and rows of a table that a chart is made of. By itself: the first column stands along the axis, every column of numbers is a series (or every row, when it is the
    columns that go on in time), and what would lie there is left out. there: the same table as it stands in a file (office_tables.Table)."""
    c = _Choosing(rows, w, there)
    if w.kind == "散点图":
        return c.dotted()
    c.asked()
    c.trimmed()
    c.turned()
    c.paired() if "＋" in w.kind else c.measured()
    c.whole()
    return c.choice()


def only_these(names: list[str]) -> str:
    """，数据：A、B"""
    return "，数据：" + "、".join(f"「{x}」" if re.search("[、,，;；/]", x) else x for x in names if x)


def _names_in(names: list[str]) -> str:
    return "、".join(f"「{x}」" if re.search("[、,，;；/]", x) else x for x in names if x)


def two_of(head: list[str]) -> list[str]:
    """，横轴：A，纵轴：B, for a 散点图 of these columns: the first one goes along the axis."""
    return [f"，横轴：{_names_in(head[:1])}，纵轴：{_names_in(head[1:])}"] if all(head) and len(head) > 1 else []


def pairs(names: list[str], lines: list[str], second: bool, both: bool = False) -> list[str]:
    """，折线：A, for a 柱形图＋折线图 in which these are the lines. second: with an axis of their own; both: with the names of the columns too."""
    bars, lines = _names_in([x for x in names if x not in lines]), _names_in(lines)
    ways = [f"，折线：{lines}"] * (not both) + [f"，柱子：{bars}，折线：{lines}"]
    return [x + y for x in ways for y in ("", f"，右轴：{lines}" if second else "，右轴：无")] if lines and bars else []


def again(kind: str, title: str, table: list[list[str]], named: bool = False, across: bool = False, found: Any = None) -> str:
    """The line that makes the chart of this table again, in which every series is a column: with 按列, 全画 or the names, when the table alone would be drawn otherwise.
    named: always with the names, for the file has more in its table; across: there the series are rows; found: what else is known of a 柱形图＋折线图 or a 散点图 (office.Drawn)."""
    names, rows = table[0][1:] if table else [], len(table) - 1
    only = only_these([*names, *(table[1][:1] if rows == 1 else [])]) if any(names) else ""
    if found is not None and names and (kind == "散点图" or found.lines):
        dots = kind == "散点图"
        line = f"图表：{kind}" + (f"，标题：{title}" if title else "") + "，加趋势线" * found.trend
        end = found.marks + f"，单位：{found.unit}" * bool(found.unit)
        its, lead = (found.table(), int(any(found.points))) if dots else ([list(x) for x in zip(*table)] if across else table, 0)
        ways = two_of(table[0]) if dots else [x + "，按行" * across for x in pairs(names, found.lines, found.second, named)]
        for more in ways if named else ["", *ways]:
            try:
                c = choose(its, wish(line + more) or Wish())
            except (Cannot, IndexError):
                continue
            own = [(its[s + 1][0] if across else its[0][s]) for s in c.lines]
            if len(c.series) == len(names) and len(c.places) == rows and (c.along == lead if dots else c.across == across and own == found.lines and c.two == found.second):
                return line + more + end
        return line + (ways[0] if ways else "") + end
    line = f"图表：{kind}" + (f"，标题：{title}" if title else "") + (f"，单位：{found.unit}" if found is not None and found.unit else "") + only * named
    turned, way = [list(x) for x in zip(*table)] if across else table, "，按行" if across else "，按列"
    for more in (*([] if across and len(names) == 1 else [""]), way, "，全画", way + "，全画", *([] if named else [only])):
        try:
            c = choose(turned, wish(line + more) or Wish())
        except (Cannot, IndexError):
            continue
        if c.across == across and len(c.series) == len(names) and len(c.places) == rows:
            return line + more
    return line
