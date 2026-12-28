"""The line "图表：柱形图，标题：各店销售额" at a table: which lines ask for a chart, and what for. People and models write it in many ways; what is only said about a chart
(图表：见第 5 页的折线图) stays a sentence."""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from .office_make import ChartWords, chart_words, is_table, table_at


class Cannot(ValueError):
    """Why this is not drawn, for the model to tell the user."""


class Unknown(Cannot):
    """There is no column and no row with the name that the line has."""


@dataclass
class Wish:
    """What the line asks for."""
    kind: str = ""  # "": it does not say which kind, so it is a line like any other
    title: str = ""
    only: list[str | int] = field(default_factory=list)  # these columns, or rows; a number: that column
    axis: str = ""  # the column whose words stand along the axis
    up: str = ""  # what the other axis counts
    each: str = ""  # what has a colour of its own: 门店, 月份
    by: str = ""  # 行: every row is a series, 列: every column, "": as the table looks
    unit: str = ""
    under: str = ""  # the heading that the line stands under, in a document or on a slide
    near: str = ""  # the unit that only stands above the table: it goes with numbers that can be in it
    all: bool = False  # sums too
    bars: list[str] = field(default_factory=list)  # 柱形图＋折线图: what the columns show, and what the lines
    lines: list[str] = field(default_factory=list)
    second: bool | None = None  # 右轴：增长率: the lines have an axis of their own, whatever they count; 右轴：无: they have none
    marks: str = ""  # 散点图: the column with the names of the points
    unmarked: bool = False  # 标签：无
    marked: list[str] = field(default_factory=list)  # the names that stand at the points of a chart that is there: the column that holds them is taken again
    trend: bool = False  # and a line through them
    untitled: bool = False  # 标题：无
    table: bool | None = None  # is the table to be seen as well? None: as it is done there: on a slide the chart takes its place, in a document it stands below it
    file: str = ""  # the Excel file that the numbers come from
    remark: bool = False  # it is only called their source, 数据来源：费用.xlsx: a table by the line goes before it
    sheet: str = ""  # in a file that is there already: on which sheet, which of its cells are the table, and where the chart is to stand
    area: str = ""
    place: str = ""
    lost: list[str] = field(default_factory=list)  # what stands there and means nothing here

    def by_its_table(self) -> None:
        """The chart is of a table that stands there: the file was only said to be where the numbers are from."""
        self.lost += [f"数据来源：{self.file}"] * bool(self.file)
        self.file = ""


# ---------- names and units ----------

_BRACKET = re.compile(r"(?<!\s)\s*[（(【\[]\s*(?:单位\s*[:：]?\s*)?([^（()）【】\[\]]*?)\s*[)）】\]]\s*$")
_ONE = (r"(?:[十百千万亿]{0,3}(?:元|人次|人|户|家|个|件|台|套|辆|次|单|笔|吨|公斤|千克|克|斤|米|公里|千米|平方米|平米|平方公里|公顷|亩|立方米|升|毫升|度|千瓦时?|小时|分钟|秒|天|日|周|个?月|年|岁|箱|盒|袋|瓶|包|份|张|本|册|条"
        r"|支|只|头|棵|桶|批|场|位|名|席|间|栋|股|点|分|票|桌|杯|页|字|工时|人天|美元|美金|欧元|英镑|日元|港元|港币|人民币)|[十百千万亿]{1,3}|[%％‰]|rmb|cny|usd|eur|gbp|jpy|hkd|[kmμu]?g|t|[kcmn]?m[²³23]?|㎡|m?l"
        r"|[kmg]?wh?|[kmgt]b|℃|°c|h|min|m?s|[¥￥$€£])")
_UNIT = re.compile(rf"{_ONE}(?:\s*[/／每]\s*{_ONE})?", re.I)
_SAME_UNIT = {"人民币": "元", "rmb": "元", "cny": "元", "¥": "元", "￥": "元", "usd": "美元", "$": "美元", "美金": "美元", "％": "%", "平米": "平方米", "㎡": "平方米", "m²": "平方米", "m2": "平方米", "港币": "港元"}
_same = lambda s: re.sub(r"[\s（）()【】\[\]_—-]", "", s).lower()
bare_name = lambda s: _BRACKET.sub("", s) or s  # 销售额（万元） -> 销售额


def alike(a: str, b: str) -> bool:
    """Does the second say what the first says?"""
    return bool(a) and _same(a) in _same(b)


def is_unit(s: str) -> bool:
    return bool(_UNIT.fullmatch(s.strip()))


_IN_UNITS = r"(?:金额|数量|计量|货币|数据)?单位\s*[:：]\s*(?:人民币\s*(?=[十百千万亿元]))?"


def unit_line(s: str) -> str:
    """What the numbers of a table are in, when that stands above it: 单位：万元."""
    m = re.fullmatch(rf"[（(]?\s*{_IN_UNITS}(.{{1,8}}?)\s*[)）]?", s.strip())
    return m[1] if m and is_unit(m[1]) else ""


def with_unit(title: str) -> str:
    """销售情况表（单位：万元） and 销售情况表  单位：万元 -> 销售情况表（万元）"""
    m = re.fullmatch(rf"(.*?\S)\s*(?:[（(【\[]\s*{_IN_UNITS}(.{{1,8}}?)\s*[)）】\]]|(?<=\S)\s+{_IN_UNITS}(\S{{1,8}}))", title.strip())
    return f"{m[1]}（{m[2] or m[3]}）" if m and is_unit(m[2] or m[3]) else title


def unit_in(name: str) -> str:
    """销售额（单位：万元） -> 万元, as it is written there; "" when what stands in brackets there is no unit."""
    m = _BRACKET.search(name)
    return m[1] if m and is_unit(m[1]) else ""


def unit_of(name: str) -> str:
    """The same, to be compared: 万元, and 元 for RMB."""
    said = re.sub(r"\s", "", unit_in(name)).lower()
    return _SAME_UNIT.get(said, said)


# ---------- kinds ----------

_PILE = r"(?:堆[积叠][式型]?的?|stacked\s?)"
_COLUMN = r"(?:(?:簇状|分组|并列|普通)?柱[形状]?(?:统计)?图?|柱子|条[形状](?:统计)?图?|直方图|(?:column|bar)(?:\s?chart)?)"
_LINED = r"(?:(?:次(?:要)?(?:坐标)?轴上?的?)?(?:折线(?:统计)?图?|曲线图?|线图?)|line(?:\s?chart)?)"
_MIXED = r"(?:组合|混合|复合|双轴)"
_WITH = r"\s?(?:[+＋加&]|配上?|叠加|-|–|—)\s?"
_BOTH = (rf"(?:双(?:坐标|纵)?[yＹ]?轴的?)?(?:{_PILE}?{_COLUMN}{_WITH}{_LINED}(?:的?{_MIXED}图?)?|{_LINED}{_WITH}{_PILE}?{_COLUMN}(?:的?{_MIXED}图?)?|{_PILE}?{_COLUMN}\s?[和与及、/]?\s?{_LINED}的?{_MIXED}图?"
         rf"|{_LINED}\s?[和与及、/]?\s?{_PILE}?{_COLUMN}的?{_MIXED}图?|{_PILE}?柱[形状]?图?折?线图|折线柱[形状]图)(?!\s?[+＋])"
         rf"|(?:双(?:坐标|纵)?[yＹ]?轴|主次(?:坐标)?轴|{_MIXED}){_MIXED}?(?:统计)?图|(?:combo|combination|mixed)(?:\s?chart)?")  # 柱形图＋折线图, 柱线图, 双轴图
_KINDS = (("柱形图＋折线图", _BOTH), ("堆积柱形图", r"堆[积叠][式型]?(?:柱[形状]?(?:统计)?)?图|stacked\s?(?:column|bar)(?:\s?chart)?"),
          ("堆积条形图", r"堆[积叠][式型]?(?:条[形状]|横条|横向柱[形状]?)(?:统计)?图|横向堆[积叠][式型]?柱[形状]?图"),
          ("条形图", r"(?:簇状)?条[形状](?:统计)?图|横[向条]?(?:柱[形状]?|条[形状]?)?(?:统计)?图"),
          ("柱形图", r"(?:簇状|分组|并列|普通)?柱[形状]?(?:统计)?图|直方图|(?:column|bar)(?:\s?chart)?"),
          ("折线图", r"(?:多条?|普通)?折线(?:统计)?图|曲线图|线图|趋势图|走势图|line(?:\s?chart)?"), ("饼图", r"[圆扇]?饼[形状]?(?:统计)?图|扇[形面](?:统计)?图|pie(?:\s?chart)?"),
          ("圆环图", r"(?:圆环|环[形状]?|甜甜圈)(?:统计)?图|空心(?:圆|饼)图|(?:doughnut|donut)(?:\s?chart)?"), ("堆积面积图", r"堆[积叠][式型]?的?面积(?:统计)?图|stacked\s?area(?:\s?chart)?"),
          ("面积图", r"(?:普通)?面积(?:统计)?图|area(?:\s?chart)?"), ("散点图", r"(?:XY\s?)?散[点布](?:分布|统计)?图|XY图|scatter(?:\s?(?:chart|plot))?"))
_SHORT = (("柱形图", "柱[形状]"), ("条形图", "条[形状]"), ("折线图", "折线"), ("饼图", "饼[形状]"), ("圆环图", "圆环"), ("散点图", "散点"))  # right behind the colon only
KINDS = "柱形图、堆积柱形图、条形图、堆积条形图、折线图、饼图、圆环图、面积图、堆积面积图、散点图、柱形图＋折线图"
ROUND = ("饼图", "圆环图")  # one series, whose numbers are the pieces of a whole
ONWARD = ("折线图", "面积图", "堆积面积图")  # what goes on from place to place
_OTHERS = (r"(?:百分比(?:堆[积叠][式型]?)?的?面积|气泡|雷达|蜘蛛网?|瀑布|漏斗|树状|矩形树|旭日|箱[形型线]|股价|K线|曲面|热力|甘特|桑基|词云|(?:百分比)?堆[积叠]的?折线|复合饼|"
           r"百分比(?:堆[积叠])?(?:柱[形状]?|条形)?|仪表盘|流程|思维导|组织架构)图|地图|词云")
_ANY = "|".join(words for _, words in _KINDS)
_TWO = re.compile(rf"(?:{_ANY}|{_OTHERS})\s?[+＋和与及加、/]\s?(?:{_ANY}|{_OTHERS})", re.I)
_TWO_AXES = re.compile(r"双(?:坐标|纵)?[yＹ]?轴的?$", re.I)  # 双轴折线图
_INSIDE = r"((?:[^（()）]|[（(][^（()）]*[)）]){1,80})"
_EACH = [(re.compile(rf"{a}\s?[（(]\s?{_INSIDE}[)）]\s?(?:[+＋加&和与及、，,]\s?)?{b}\s?[（(]\s?{_INSIDE}[)）]", re.I), way) for a, b, way in (  # 柱形图（销售额）＋折线图（增长率）
    (rf"{_PILE}?{_COLUMN}", _LINED, 1), (_LINED, rf"{_PILE}?{_COLUMN}", -1))]
_EACH += [(re.compile(rf"(?!标题|堆[积叠]|簇状|分组|并列|普通|双|组合|柱|条[形状]|折线|曲线)([^，,；;。+＋:：（()）]{{1,40}}?)的?{a}\s?[+＋]\s?(?!柱|条[形状]|折线|曲线|线图)([^，,；;。+＋:：（()）]{{1,40}}?)的?{b}(?=\s?(?:$|[，,；;。]))", re.I), way) for a, b, way in (  # 目标柱形图＋实际折线图
    (rf"{_PILE}?{_COLUMN}", _LINED, 1), (_LINED, rf"{_PILE}?{_COLUMN}", -1))]
_EACH += [(re.compile(rf"(?!标题)([^，,；;。+＋:：]{{1,40}}?)(?:都|也)?(?:用|画成?|做成|是|为)\s?{a}\s?[+＋加和与及、，,]\s?([^，,；;。+＋:：]{{1,40}}?)(?:都|也)?(?:用|画成?|做成|是|为)\s?{b}(?=\s?(?:$|[，,；;。]))", re.I), way) for a, b, way in (  # 销售额用柱形图，增长率用折线图
    (rf"{_PILE}?{_COLUMN}", _LINED, 1), (_LINED, rf"{_PILE}?{_COLUMN}", -1))]
_PREFIX = re.compile(r"^(?:(?:(?:图表)?类型|种类|type)\s?[:：=]\s?|(?:3D|三维|立体)\s?)", re.I)
_FLAT = re.compile(r"横着的?|横的|横向的?|水平的?|horizontal\s?", re.I)
_PILED = re.compile(r"堆[积叠][式型]?的?|stacked\s?", re.I)
_TALK = re.compile(r"^(?:详见|见(?!习|效|闻|面)|参见|参[照考](?!价|值|线|指标|数)|不(?:要|用|能|必|需|再|宜|画|做)|别(?:用|画|再|做)|由|下次|另附|请(?:用|画|做|换|改|把|在|见|看|参))"
                   r"|(?:(?:统一|一律|全部|都|只|要|不|别|改|换|采|宜|适合|建议|可以|继续|还是)用|改成|换成|改为|换为|负责做|负责画|来做|来画|要做|要画|需要|另附|附上)$")  # 见第 5 页的折线图, 不要用饼图


# ---------- what stands behind the kind ----------

_KEYS = {**dict.fromkeys(("标题", "图表标题", "图标题", "主标题", "图名", "名称", "题目", "title"), "title"), **dict.fromkeys(("数据", "数据列", "只画", "列", "data"), "only"), **dict.fromkeys(("系列", "数据系列", "图例", "series"), "each"),
         **dict.fromkeys(("类型", "种类"), "kind"), "趋势线": "trend",
         **dict.fromkeys(("纵轴", "纵坐标", "纵坐标轴", "y轴", "y坐标", "ｙ轴", "y"), "up"), **dict.fromkeys(("横轴", "横坐标", "横坐标轴", "x轴", "x坐标", "ｘ轴", "x", "分类", "类别"), "axis"), "单位": "unit",
         **dict.fromkeys(("折线", "折线图", "折线数据", "折线系列", "线", "曲线"), "lines"), **dict.fromkeys(("柱形", "柱形图", "柱状", "柱状图", "柱子", "柱", "柱形数据", "柱形系列"), "bars"),
         **dict.fromkeys(("右轴", "右边的轴", "右侧轴", "右纵轴", "右侧纵轴", "右y轴", "次轴", "次坐标", "次坐标轴", "次要坐标轴", "次纵轴", "副轴", "副坐标轴", "第二纵轴", "第二y轴", "y2", "y2轴"), "right"),
         **dict.fromkeys(("左轴", "左边的轴", "左侧轴", "左纵轴", "左侧纵轴", "左y轴", "主轴", "主坐标", "主坐标轴", "主要坐标轴", "主纵轴", "第一纵轴", "y1", "y1轴"), "left"),
         **dict.fromkeys(("标签", "数据标签", "点名", "点的名字", "标注"), "marks"),
         **dict.fromkeys(("表", "工作表", "表名", "工作表名", "表格", "数据表", "哪张表", "sheet", "table"), "sheet"), **dict.fromkeys(("放在", "位置", "起始格子", "position", "anchor"), "place"),
         **dict.fromkeys(("文件", "数据文件", "源文件", "原文件", "excel", "excel文件", "excel 文件", "表格文件", "工作簿", "取自", "来自", "file", "workbook"), "file"),
         **dict.fromkeys(("区域", "范围", "数据区域", "数据范围", "数据源", "单元格", "单元格区域", "格子", "range"), "area"),
         **dict.fromkeys(("颜色", "配色", "大小", "尺寸", "宽", "宽度", "高", "高度", "样式", "风格", "字体", "字号", "来源", "数据来源", "说明", "备注", "排序", "顺序", "坐标轴", "网格线",
                          "横轴标题", "纵轴标题", "x轴标题", "y轴标题", "副标题", "要求", "效果"), "")}
_FLAGS = (r"按\s?[行列]|[一每]行(?:是|为)?[一]?[组条个]|[一每]列(?:是|为)?[一]?[组条个]|全部?画|堆[积叠]|(?:同时|另外|也)?(?:带|附|留着?|保留)(?:上|着|有)?(?:原来?的?|数据)?表格?"
          r"|(?:不[要带用写加]|没有?|无|去掉)(?:图表?)?标题|不[带要放留附](?:上|着)?(?:原来?的?|数据)?表格?|去掉(?:原来?的?|数据)?表格?|只[要放留]图表?"
          r"|(?:原来?的?|数据)?表格?(?:也|同时)?(?:保留|留着|留下|要|都要)|图表?(?:和|与|加|＋|\+)(?:数据)?表格?(?:都要|都放|都有|都保留|都留着|并排|一起放|同时保留)?")
_TREND = re.compile(r"(?:并|再|另外|同时)?(?:显示|标出|标上|绘制|画[上出]?|添加|增加|附加|加[上入]?|包?含|带上?|附上?|有|不[要带加画]|不显示|无|没有|去掉|隐藏)?(?:一?条)?(?:线性|直线)?(?:趋势线|回归线|拟合线)")
_KEY = "|".join(sorted(_KEYS, key=len, reverse=True))
_OPTION = re.compile(rf"(?:^|[\s，,；;。、（(|])\s?(?:({_KEY})\s?[:：=]|({_FLAGS}|{_TREND.pattern})(?!\w)|(只)(?:画|要|看|显示)\s?(?=[^\s，,:：]))", re.I)
_THERE = re.compile(_OPTION.pattern + r"|(?:^|[，,；;|])\s?(?!\$?[A-Za-z]{1,3}\s?[:：]\s?\$?[A-Za-z]{1,3}(?![A-Za-z]))([A-Za-z_][A-Za-z_ ]{0,20}|[\u4e00-\u9fff]{1,6})\s?[:：=]", re.I)  # and what no option is called: x_label：店
_NONE = re.compile(r"(?:无|没有|不[要带用写加])(?:标题)?|空|none|no", re.I)
_MORE = re.compile(r"(?:显示|标出|标注|标上|加上?|带上?|附上?|去掉|隐藏|不要|不带|不显示)?(?:每.{1,6}的)?(?:数据|数值|数字|百分比|占比)?(?:标签|图例|网格线?|坐标轴|趋势线|平均线|数值|数字|具体数据)"
                   r"|图例(?:显示|放|位于)?在?[^，,；;]{0,3}[左右上下顶底][边侧面方部]?|(?:显示|标出|标注|标上|加上?|带上?)(?:百分比|占比|合计|总数|总计)"
                   r"|从.{1,3}[到往].{1,3}(?:排.{0,2})?|(?:按.{0,8})?(?:[升降]序|倒序)(?:排.{0,2})?|按?.{0,8}排[序列]|(?:用|配)?(?:深|浅|暗|亮)?[红橙黄绿青蓝紫灰黑粉棕]色?系?(?:色?调|配色|为主)?|(?:大|小|宽|窄|高|矮)一?[点些]")  # what charts cannot be told
_BOOK = re.compile(r"(?:\.(?:xls[xmb]?|xlt[xm]?|ett?|csv|tsv))+(?![A-Za-z0-9])", re.I)
_PARTS = re.compile(r"[，,；;|]|[:：](?![\\/])|(?<![A-Za-z])[:：]|[（(](?![^（）()]*[）)])")  # what may stand before the name of a file that no 文件： leads in; not the colon of a drive, nor a bracket in the name
_FROM = re.compile(r"^(?:(?:数据?)?(?:根据|按照|从|用|读取?)(?:\s+|(?=[「『《“\"']))|[^\\/:：.「『《“\"']{0,12}?(?:来自|取自|来源于)\s*)")
_AT = re.compile(r"'?[]!！#:：]\s*'?([^!！]+?)'?(?:[!！]\s*([$A-Za-z\d:：\s]+))?")  # !六月!A1:C4, ]六月'!$A$1:$C$4
_CELLS = re.compile(r"\$?[A-Za-z]{1,3}\$?\d{1,7}(?:\s*[:：]\s*\$?[A-Za-z]{1,3}\$?\d{1,7})?|\$?[A-Za-z]{1,3}\s*[:：]\s*\$?[A-Za-z]{1,3}")
_FURTHER = re.compile(rf"(?:[*+•-]\s+|\d{{1,2}}[.)、]\s*)?((?:(?:图表)?(?:类型|种类|kind|type)|{_KEY})\s?[:：]\s?(?!来自|来源|取自|截至|\s*$).+|(?:{_FLAGS}))", re.I)
_REMARKS = re.compile(r"(?:数据)?来源|说明|备注|要求|效果|列|x|y|(?:工作)?表(?:格|名)?|数据表|哪张表|sheet|table|(?:数据)?(?:区域|范围)|数据源|单元格(?:区域)?|格子|range|放在|柱[形状]图?|折线图|曲线|[柱线]|点?名字|标[签注]", re.I)  # these begin a line of words more often than they go on with a chart


# ---------- what is said in a sentence, and not behind a colon ----------

_HOW = r"(?P<how>折线(?:图|的?形式)?|曲线图?|柱[子形状]图?|柱[形状]的形式)(?:来)?(?:画|表示|显示|呈现|展示|体现)?"
_THIS_ONE = r"(?:其中|把|将|让)?(?P<name>(?:(?!柱|折线|曲线)[^，,；;：:]){1,60}?)\s*(?:都|也|单独|另外|则|就)?\s*"
_DO = r"(?:(?:使|采|选|改|换)?用|以|画[成为]?|(?:做|修?改|更?换|更改|变更?|调整|转换|切换|替换|设置?|显示|表示|呈现|展示|绘制)[成为]|当[作成]?|作为?|走|是|为)"
_DRAWN = re.compile(rf"{_THIS_ONE}{_DO}\s*{_HOW}|(?:用)?(?P<so>折线|曲线|柱[子形状])图?(?:来)?(?:表示|显示|画|呈现|展示|体现|代表|是|为)\s*(?P<what>[^，,；;：:]{{1,60}})", re.I)  # 增长率用折线, 折线表示增长率
_ENDS_SO = re.compile(rf"{_THIS_ONE}{_HOW}", re.I)  # 组合图，销售额柱形图，增长率折线图
_SO = re.compile(rf"(?P<name>[^，,；;：:（()）]{{1,40}}?)\s?[:：]\s?{_HOW}", re.I)  # 目标：柱形图，实际：折线图
_IN_BRACKETS = re.compile(r"\s?([^，,；;：:（()）、]{1,40}?)\s?[（(]\s?用?(折线图?|曲线图?|柱[子形状]图?|条[形状]图?)\s?[)）]\s?[、和与及]?")  # 目标（柱形）、实际（折线）
_NOBODY = re.compile(r"(?:图表?)?的?(?:类型|种类|样式|形式|格式)?(?:也|都|全部?|一律|统一|整[张个体])?(?:请|要|改|换|设置?|调整|转换|变更|修改|更改|更换|切换|替换|变|转|画|做|作|采|使|选)?[成为用]?")  # 改为折线图, 类型：折线图: that names nothing
_AXLE = r"(?:轴|刻度|坐标)"
_STANDS = r"(?:(?:使|采)?用|走|看|在|放置?[在到]?|(?:移|挪|改|画|标|显示|绘制|设置?)[在到为]|位于|置于|对应[到于]?|属于|以|参[照考])"
_SIDE = rf"(?:图的?)?(?:(?P<side>左|右|主|次|副|第[一二])(?:要|边|侧|面)?的?(?:纵|[yＹ])?(?:坐标)?{_AXLE}|(?P<bare>左|右)[边侧面])(?:上|为准)?"
_ON = re.compile(rf"(?:其中|把|将|让)?(?P<name>[^，,；;：:]{{0,60}}?)\s*的?(?:数值|(?P<its>{_AXLE}轴?|纵轴))?\s*(?:都|也|单独|另外|则|就)?\s*{_STANDS}\s*{_SIDE}", re.I)  # 增长率放在右轴
_AXIS_OF = re.compile(rf"{_SIDE}(?:用来)?(?:显示|表示|画|放|是|为|对应|代表|给)\s*(?P<name>[^，,；;：:]{{1,60}})", re.I)  # 右轴是增长率
_TWICE = re.compile(rf"(?:(?:使|采)?用|带|要|有|加|做成|画成)?(?:(?:左右)?(?:各一个|双|两[个条]?|主次)|右[边侧]?的?|次要?|副|第二)(?:坐标|纵|[yＹ])*{_AXLE}的?", re.I)  # 双坐标轴, 右轴
_ALL_LINES, _ALL_COLUMNS = (re.compile(rf"(?:{x})(?:部分|数据|系列)?") for x in ("折线图?|曲线图?|线", "柱[子形状]图?|柱"))
_LIES = re.compile(r"(?P<key>[横纵](?:坐标)?轴|[横纵]坐标|[xyＸＹ](?:轴|坐标)|单位|标题)(?:的?(?:是|为|用|取|显示|放))\s*(?P<a>[^，,；;：:]{1,60})|(?:用|以|把|将)?(?P<b>[^，,；;：:]{1,60}?)(?:作为?|为|当作?|做|是|在|放在?|放到)(?P<along>[横纵](?:坐标)?轴|[横纵]坐标|[xyＸＹ](?:轴|坐标))上?", re.I)  # 横轴是广告费, 以广告费为横轴
_OTHER_ONES = re.compile(r"(?:其[他它余]|别|剩下|余下|另外)的?(?:[一两二三四五六几]?(?:组|列))?的?(?:都|全都|全部)?")  # 增长率画折线，其他画柱子
_PIECES = re.compile(r"(?:「[^」]*」|“[^”]*”|《[^》]*》|[^，,；;|。])+")


def drawn_so(x: str, both: bool = False) -> tuple[str, str] | None:
    """增长率用折线: (what is drawn so, 折线 or 柱子). both: there are lines and columns, so 增长率折线图 says it as well."""
    x = " ".join(x[:200].split())
    m = _DRAWN.fullmatch(x) or both and _ENDS_SO.fullmatch(x) or _SO.fullmatch(x)
    its = m.groupdict() if m else {}
    name = (its.get("name") or its.get("what") or "").strip()
    if not m or _NOBODY.fullmatch(name) or its.get("name") and _NOBODY.fullmatch(x[:m.start("how")]) or name.lower() in _KEYS or m.re is _SO and re.search("图$|类型|种类|kind|type", name, re.I):
        return None
    return name, "折线" if (its["how"] or its["so"])[0] in "折曲" else "柱子"


def on_axis(x: str) -> tuple[str, str] | None:
    """增长率放在右轴, 右轴是增长率: (what, 左轴 or 右轴); "" for what: 用右轴, 双坐标轴."""
    x = " ".join(x[:200].split())
    if _TWICE.fullmatch(x):
        return "", "右轴"
    if m := _ON.fullmatch(x) or _AXIS_OF.fullmatch(x):
        its = m.groupdict()
        if its["side"] or its.get("its"):  # 放在右边 alone may be the place of a legend
            name, way = m["name"].strip(), "左轴" if (its["side"] or its["bare"]) in ("左", "主", "第一") else "右轴"
            return "" if (_ALL_LINES if way == "右轴" else _ALL_COLUMNS).fullmatch(name) else name, way  # 折线用右轴
    return None


def _keyed(rest: str, both: bool) -> str:
    """With what is said in a sentence as an option: 增长率用折线 is 折线：增长率. What nobody understands becomes the title, and that is seen."""
    def one(m: re.Match) -> str:
        x = re.sub(r"条[形状](图?)$", r"柱形\1", " ".join(m[0].split())) if len(m[0]) <= 200 else m[0]
        if len(x) > 80 or re.search(r"[:：]", x) and not _SO.fullmatch(x):
            return m[0]
        if (its := _IN_BRACKETS.findall(x)) and (both or len(its) > 1) and not _IN_BRACKETS.sub("", x).strip():
            return "，".join(f"{'折线' if how[0] in '折曲' else '柱子'}：{name}" for name, how in its)
        if its := on_axis(x):
            return f"{its[1]}：{its[0]}" if its[0] or its[1] == "右轴" else ""
        if its := drawn_so(x, both):
            return "" if _OTHER_ONES.fullmatch(its[0]) else f"{its[1]}：{its[0]}"
        if its := _LIES.fullmatch(x):
            return f"{its['key'] or its['along']}：{(its['a'] or its['b']).strip()}"
        return m[0]
    return rest if len(rest) > 2000 else _PIECES.sub(one, rest)


def _said(s: str) -> str:
    """A value without what parts it from the next, and without a bracket that was opened before it."""
    s = s.strip(" \t，,；;、。|")
    for a, b in ("（）", "()", "[]", "【】"):
        while s.endswith(b) and s.count(b) > s.count(a):
            s = s[:-1].rstrip()
        while s.endswith(a):
            s = s[:-1].rstrip()
    return s[1:-1].strip() if len(s) > 2 and s[0] + s[-1] in ("「」", "《》", "“”", '""', "（）", "()") and s[0] not in s[1:-1] else s


def _without_more(parts: list[str], w: Wish) -> list[str]:
    """Without what stands there and is none of it: 从高到低, 蓝色."""
    out = [x for x in parts if not _MORE.fullmatch(x.strip())]
    w.lost += [x.strip() for x in parts if x not in out]
    return out


def _title(said: str, w: Wish) -> str:
    head, *parts = re.split(r"(?<=[，,；;])", said)
    return _said("".join([head, *_without_more([x.rstrip("，,；; ") + "，" * (x[-1:] in "，,；;") for x in parts], w)])) if any(_MORE.fullmatch(x.strip("，,；; ")) for x in parts) else _said(said)


_axes = lambda s: re.sub(r"(?<![A-Za-z])([xyＸＹ]\d?) (?=轴|坐标)", r"\1", s, flags=re.I)  # X 轴


def _words(m: ChartWords) -> str:
    """What the line says: behind its colon, and in the brackets before it."""
    s = _axes(" ".join((f"{m.inside}，{m.rest}" if m.inside and _kind(m.inside, True) else m.rest).split()).lstrip("，, "))
    return _PREFIX.sub("", _PREFIX.sub("", s))


def _kind(rest: str, own: bool) -> tuple[str, str, int] | None:
    """(which kind; the words before it, a title: 各店销售额柱形图; where it ends). own: it is a line of ours, and no caption."""
    if found := next(((name if "＋" not in name or not _PILED.search(k[0]) else f"堆积{name}", "", k.end()) for name, words in (*_KINDS, *_SHORT, *(("面积图", "面积"),) * own) if (k := re.match(rf"(?:{words})(?!\w)", rest, re.I))), None):
        return found
    if own and (k := next(((name, m) for name, words in _KINDS if (m := re.match(rf"([^，,；;。]{{2,{200 if _BOOK.search(rest) else 40}}}?)的?(?:{words})(?=\s?(?:$|[，,；;（()）\]】]))", rest, re.I))), None)):
        name, words, end = k[0], k[1][1], k[1].end()
        if _TALK.search(words.strip()):
            return None
        both = "＋" in name
        flat, piled = not both and _FLAT.search(words), _PILED.search(k[1][0] if both else words)
        words = _PILED.sub("", _FLAT.sub("", words) if flat else words)
        name = name.replace("柱形", "条形") if flat else name
        return "堆积" + name if piled and name in ("柱形图", "条形图", "面积图", "柱形图＋折线图") else name, words, end
    return None


def _with_file(rest: str, w: Wish) -> str:
    """Notes down which Excel file the line takes its numbers from, and gives back the line without it: its name may have in it whatever parts one option from the next."""
    for m in _BOOK.finditer(rest):
        keys = [k for k in _OPTION.finditer(rest, 0, m.start()) if k[1] and not (k[1] in "xyXY" and rest[k.end():k.end() + 1] in ("\\", "/"))]  # (X:\\ is a drive)
        key = _KEYS[keys[-1][1].lower()] if keys else ""
        noted = bool(keys) and keys[-1][1] in ("来源", "数据来源")
        if not keys or key != "file" and re.search(r"[，,；;|]", rest[keys[-1].end():m.start()]):  # 柱形图，费用.xlsx，表：六月
            cut = start = max((x.end() for x in _PARTS.finditer(rest, 0, m.start())), default=0)
            if re.search(r"见|附件|附表", rest[start:m.start()]):
                continue
            key, noted = "", False
        elif key in ("file", "only", "area", "sheet") or noted:
            cut, start = keys[-1].span()
        else:
            continue
        name = rest[start:m.end()].strip()
        name = (name if key == "file" else _FROM.sub("", name)).lstrip(" 「『《“\"'‘")  # 文件：来自门店.xlsx is called so
        name = name.replace("[", "") if "]" not in name else name  # '[费用.xlsx]六月'!A1:C4
        if name.startswith("."):
            continue
        end = min((x.start() for x in (_OPTION.search(rest, m.end()), re.compile(r"[，,；;|]").search(rest, m.end())) if x), default=len(rest))
        _from(name, noted, w)
        _where_in_it(rest[m.end():end], w)
        return _with_file(f"{rest[:cut]}，{rest[end:]}", w)
    return rest


_ONE_FILE = "一张图只能从一份文件取数，这里写了「{}」和「{}」。一份文件画一张；要放在一起比，先把数写成一张表格，这一行放在它下面，不写「文件：…」。"


def _from(name: str, noted: bool, w: Wish) -> None:
    """Notes down the file; it may stand there twice, 文件：费用.xlsx，…，数据来源：费用.xlsx."""
    was, now = ([x for x in re.split(r"[\\/]+", s.lower()) if x not in ("", ".")] for s in (w.file, name))
    if was and now:
        plain = [_BOOK.sub("", x[-1]) for x in (was, now)]
        if (was[-1] == now[-1] or plain[0] == plain[1] and (plain[0] == was[-1] or plain[1] == now[-1])) and all(a == b for a, b in zip(was[-2::-1], now[-2::-1])):
            name, noted = max(w.file, name, key=len), w.remark and noted  # (with its folder, with its ending)
        else:
            raise Cannot(_ONE_FILE.format(w.file, name))
    w.file, w.remark = name, noted


def _where_in_it(said: str, w: Wish) -> None:
    """What stands right behind the name of the file: !六月!A1:C4, 的六月表, （六月）."""
    said = said.strip(" \t」』》”\"’")
    if m := _AT.fullmatch(said):
        w.sheet, w.area = m[1].strip(), (m[2] or "").strip()
        if not w.area and _CELLS.fullmatch(w.sheet):
            w.sheet, w.area = "", w.sheet
        return
    inside = re.fullmatch(r"[（(]\s*(.+?)\s*[）)]", said)
    said = _said(inside[1] if inside else re.sub(r"^(?:里面?|中)?的?\s*", "", said).strip("）)】]' "))
    if inside or re.search(r"(?:表|sheet\s*\d*)$", said, re.I) and not re.fullmatch(r"(?:这[份个张])?(?:工作)?表", said):
        w.sheet = said
    elif other := _BOOK.search(said):
        raise Cannot(_ONE_FILE.format(w.file, said[:other.end()].strip(" 、和与及")))
    elif said and not re.fullmatch(r"(?:这[份个张])?(?:全部|所有)?的?(?:数据?|数字|内容|表格?|工作表|文件)?", said):
        w.lost.append(said)


def begins(line: str) -> bool:
    """Does it begin with the name of a chart, as in 柱形图，标题：各店销售额?"""
    return bool(re.match(rf"(?:{_ANY}|{_OTHERS})(?!\w)", _PREFIX.sub("", line.strip()), re.I))


def wish(line: str, there: bool = False) -> Wish | None:
    """What a line 图表：… asks for; None for any other line. there: the file is there already, so the line may say which of its cells. Cannot: a kind that we do not draw."""
    m = chart_words(line)
    if not m:
        return None
    rest, w = _words(m), Wish()
    if each := next(((k, way) for x, way in _EACH if (k := x.match(rest))), None):  # 柱形图（销售额）＋折线图（增长率）
        k, way = each
        w.kind, (w.bars, w.lines) = "堆积" * bool(_PILED.search(k[0])) + "柱形图＋折线图", (_several(x, w) for x in k.groups()[::way])
        _options(rest[k.end():], w, "", there)
        return w
    found = _kind(rest, m.own)
    if _TWO.match(rest) and not (found and "＋" in found[0] and not found[1]):
        raise Cannot("两种图合在一张里，只会画「柱形图＋折线图」。要合在一张里就这样写，要两张图就写两行「图表：…」。")
    if k := re.match(rf"({_OTHERS})(?!\w)", rest, re.I):
        if not m.own and re.match("流程|思维|组织|甘特|地图|词云", k[1]):  # 图：流程图, beside a table: a caption
            return w
        raise Cannot(f"{k[1]}还画不了。能画的有{KINDS}：换一种，或者不画，并告诉用户。")
    if not found:
        return w
    w.kind, before = found[0], found[1]
    if _TWO_AXES.search(before) and "＋" not in w.kind:
        raise Cannot(TWO_AXES)
    behind = rest[found[2]:]
    if "＋" in w.kind and (k := re.match(r"\s?[（(]\s?([^（()）]{1,30}?)\s?[)）]", behind)) and (re.fullmatch(_BOTH, k[1], re.I) or _TWICE.fullmatch(k[1])):  # 组合图（柱形图+折线图）, 柱形图+折线图（双轴）
        behind = "，用右轴" * bool(_TWICE.fullmatch(k[1])) + behind[k.end():]
    _options(behind, w, before, there)
    return w


TWO_AXES = "左右各一个刻度的，只会画「柱形图＋折线图」：一组画成柱子，一组画成折线。写「图表：柱形图＋折线图，柱子：销售额，折线：增长率」，或者分成两张图。"


def _several(said: str, w: Wish) -> list[str]:
    """The names in 一月、二月."""
    return [y for x in _without_more(re.findall(r"「[^」]*」|“[^”]*”|《[^》]*》|[^、,，;；/]+", said), w) if (y := _said(x))]


def _options(rest: str, w: Wish, before: str = "", there: bool = False) -> None:
    """What stands behind the kind. before: a title that stands in front of it."""
    rest = _keyed(_with_file(rest, w), "＋" in w.kind)
    if _BOOK.search(before):  # 图表：费用.xlsx 的各店销售额柱形图
        before = _with_file(before, w).strip("，, ") or (w.lost.pop() if w.lost else "")
        before = re.sub(r"^(?:来?[画做]成?|的)?(?:一?[张个])?$", "", before)
    marks = [*(_THERE if there or w.file else _OPTION).finditer(rest)]
    in_file = there or bool(w.file) or any(m[1] and _KEYS[m[1].lower()] == "file" for m in marks)
    w.title = _title((rest[:marks[0].start()] if marks else rest).lstrip(":： -–—（("), w)
    if _BOOK.search(w.title) and re.search(r"见|附件|附表", w.title):  # 图表：柱形图，数据见附件 费用.xlsx
        w.title, w.lost = "", [*w.lost, w.title]
    w.title = w.title or _said(before)
    for m, after in zip(marks, [*marks[1:], None]):
        said, key = rest[m.end():after.start() if after else len(rest)], "only" if m[3] else _KEYS.get((m[1] or "").lower(), "")
        if m[2] or key == "kind" and _PILED.fullmatch(_said(said)):  # 堆积, 类型：堆积
            what = re.sub(r"\s", "", m[2] or _said(said))
            if _TREND.fullmatch(what):
                w.lost.append(what)
            elif what[0] == "堆":
                w.kind, w.lost = ("堆积" + w.kind, w.lost) if w.kind in ("柱形图", "条形图", "面积图", "柱形图＋折线图") else (w.kind, w.lost + [what] * (w.kind[:2] != "堆积"))
            elif "标题" in what:
                w.untitled, w.title = True, ""
            elif "表" in what or what[0] == "只":
                w.table = what[0] not in "不去只"
            elif what[0] == "全":
                w.all = True
            else:
                w.by = "行" if "行" in what else "列"
        elif key == "title":
            w.title = _title(said, w)
            if _NONE.fullmatch(w.title):
                w.untitled, w.title = True, ""
        elif key == "only":
            w.only += _several(said, w)
        elif key in ("bars", "left", "lines", "right"):
            if key == "right" and _NONE.fullmatch(_said(said)):  # all along one axis
                w.second = False
                continue
            if key in ("left", "right") and is_unit(_said(said)):  # 左轴：万元
                w.unit, w.second = (_said(said), w.second) if key == "left" else (w.unit, True)
                continue
            if key in ("bars", "lines") and re.fullmatch(r"平滑|光滑|圆滑|直线|[实虚]线|是|否|true|false|[\d.]+\s?(?:px|pt|磅)?", _said(said), re.I):  # how the pen goes
                w.lost.append(f"{m[1]}：{_said(said)}")
                continue
            some = w.bars if key in ("bars", "left") else w.lines
            some += [x for x in _several(said, w) if x not in some]
            w.second = True if key == "right" else w.second
        elif key == "trend" and w.kind == "散点图" and re.fullmatch(r"(?:要|是|有|加上?|显示|画|直线|线性|一条|true|yes|1|否|false|0|不[要加画带]?|不显示|无|没有|none|no)", _said(said), re.I):
            w.trend = re.match("(?:要|是|有|加|显示|画|直|线|一|t|y|1)", _said(said), re.I) is not None
        elif key == "marks" and w.kind == "散点图":
            w.marks, w.unmarked = ("", True) if _NONE.fullmatch(_said(said)) else (_said(said), False)
        elif key == "unit" and is_unit(_said(said)):
            w.unit = _said(said)
        elif key in ("axis", "up", "each") or in_file and key in ("sheet", "area") or there and key == "place":
            setattr(w, key, _title(said, w) if key in ("axis", "up", "each") else _said(said))
        elif key == "file" and (name := _said(said)) and not _NONE.fullmatch(name):
            _from(name, False, w)
        elif key != "file":
            w.lost.append(f"{m[1] or m[4]}：{_said(said)}")
    w.remark = w.remark and not w.sheet and not w.area
    _both(w)
    if w.kind == "散点图" and (its := [x for x in w.lost if _TREND.fullmatch(x)]):
        w.trend, w.lost = not re.match("(?:并|再|另外|同时)?(?:不|无|没|去掉|隐藏)", its[-1]), [x for x in w.lost if x not in its]


def _both(w: Wish) -> None:
    """What 折线：增长率 and 柱子：销售额 make of the kind."""
    if w.bars and w.lines:  # 折线：增长率，柱子：其他
        w.bars, w.lines = ([x for x in some if not _OTHER_ONES.fullmatch(x)] for some in (w.bars, w.lines))
    if "＋" in w.kind:
        return
    if not (w.bars or w.lines):
        if w.second and w.kind and w.kind not in ("柱形图", "条形图"):
            raise Cannot(TWO_AXES)
        w.kind = "柱形图＋折线图" if w.second and w.kind else w.kind
        return
    if w.kind in ("柱形图", "堆积柱形图", "条形图", "堆积条形图") and w.lines or w.kind == "折线图" and w.bars:
        w.kind = "堆积" * ("堆积" in w.kind) + "柱形图＋折线图"
    elif w.second and w.kind in ("折线图", "柱形图", "堆积柱形图", "条形图", "堆积条形图"):
        raise Cannot(TWO_AXES)
    elif w.kind in ("折线图", "柱形图", "堆积柱形图", "条形图", "堆积条形图") and not (w.bars and w.lines):  # 折线图，折线：增长率
        w.only, w.bars, w.lines = [*w.only, *(x for x in w.bars + w.lines if x not in w.only)], [], []
    else:
        w.lost += [f"{name}：{'、'.join(some)}" for name, some in (("柱子", w.bars), ("折线", w.lines)) if some]
        w.bars, w.lines = [], []


def takes(line: str, table: bool = False) -> bool:
    """Does this line 图表：… take its numbers from an Excel file? table: there is one by the line; then a file that is only called its source is a remark."""
    m, w = chart_words(line), Wish()
    if not m:
        return False
    try:
        _options(_words(m), w)
    except Cannot:  # two files
        return True
    return bool(w.file) and not (table and w.remark)


# ---------- which lines ----------

def gathered(lines: list[str], i: int) -> tuple[str, int]:
    """The line i; when it is 图表：…, with what the lines right under it add to it (标题：…, 数据：…, 按行). And the line after that."""
    first, j, more = chart_words(lines[i]), i + 1, []
    clean = lambda k: _axes(lines[k].replace("**", "").strip())
    key = lambda k: re.split(r"\s?[:：]", m[1])[0].lower() if k < len(lines) and (m := _FURTHER.fullmatch(clean(k))) else ""
    its = (_kind(_words(first), True) or ("",))[0] if first else ""
    its_own = re.compile("柱[形状]图?|折线图|曲线|[柱线]" if "＋" in its else "x|y|标[签注]" if its == "散点图" else "(?!)", re.I)  # 组合图, and 柱形图：销售额 under it
    k = j
    while first and key(k) and _KEYS.get(key(k)) != "file":
        k += 1
    in_file = bool(first) and (bool(key(k)) or takes(lines[i], True))  # then 表：六月 and 区域：A1:C4 say where in it
    while first and j < len(lines) and (m := _FURTHER.fullmatch(clean(j)) or its == "散点图" and re.fullmatch(f"({_TREND.pattern})", clean(j))) and (not _REMARKS.fullmatch(key(j)) or its_own.fullmatch(key(j)) or in_file and _KEYS.get(key(j)) in ("sheet", "area")) and (
            not chart_words(lines[j]) or not first.rest and more and m[1].startswith(("图表类型", "图表种类"))):
        more.append(m[1])
        j += 1
    if not more:
        return lines[i], i + 1
    kind = [x for x in more if re.match(r"(?:图表)?(?:类型|种类|kind|type)", x, re.I)] if not first.rest else []
    return "，".join([lines[i].rstrip().rstrip("，,"), *(x.removeprefix("图表") for x in kind), *(x for x in more if x not in kind)]), j


def asks(line: str, alone: bool = False) -> bool:
    """Is a chart meant by this line, one that we can draw or not? alone: there is no table by it. Then a point of a list, a sentence that ends in the name of a chart, or one we do not draw are words."""
    m = chart_words(line)
    own = bool(m) and takes(line, not alone)  # it needs no table by it
    if not m or alone and not own and (m.point or not _kind(_words(m), False)):
        return False
    try:
        return bool(wish(line).kind)
    except Cannot:
        return own or not alone


def twice(a: str, b: str) -> bool:
    """Is the chart of the heading a meant by the line b under it: 图表：柱形图, and 图表：柱形图，标题：各店销售额; or 图表：各店销售额柱形图, and 图表：条形图, which leaves its title to the heading?"""
    try:
        x, y = wish(a), wish(b)
    except Cannot:
        return False
    return bool(x and y and x.kind and y.kind) and (x.kind == y.kind and (not x.title or _same(x.title) == _same(y.title)) or not y.title and (bool(x.title) or x.kind == y.kind))


def heading(line: str) -> str:
    """What stands over a sheet or a slide whose heading is a line 图表：…: its title, else the kind."""
    try:
        w = wish(line)
    except Cannot:
        return "图表"
    return w.title or w.kind if w else ""


def at_tables(lines: list[str], below: bool = False) -> list[bool]:
    """For every line: does a table stand right above or below it, with nothing but lines of charts between? below: one above it, and none below."""
    own, k = [False] * len(lines), 0
    while k < len(lines):
        if is_table(lines, k):
            after = table_at(lines, k)[2]
            own[k:after] = [True] * (after - k)
            k = after
        else:
            k += 1
    through = [not x.strip() or bool(chart_words(x)) or bool(_FURTHER.fullmatch(x.strip())) for x in lines]

    def beyond(order: range) -> list[bool]:
        out, last = [False] * len(lines), False
        for i in order:
            out[i] = last
            last = own[i] or last and through[i]
        return out
    return [a and not b if below else a or b for a, b in zip(beyond(range(len(lines))), beyond(range(len(lines) - 1, -1, -1)))]


_NAMED = re.compile(rf"\W*(?:(?:此处|这里)?(?:插入|生成|添加|[加放配画])(?:一?[个张])?)?({_ANY})(?:\s?[:：]\s?(.*)|\W*)", re.I)  # 柱形图：各店销售额


_FILED = re.compile(rf"\W*(?:图表\W*)?(?:(?:此处|这里)?(?:插入|生成|添加|[加放配画])(?:一?[个张])?)?({_ANY})\s?[，,:：（(]\s?(.*)", re.I)  # 柱形图，文件：费用.xlsx
_plain = lambda s: re.sub(r"[\s*_`#>\\-]", "", re.sub(r"^\s*\d{1,4}[.)、]\s*", "", s))


def missed(text: str, left: str | None = None) -> list[str]:
    """Lines that seem to ask for a chart and got none: they are left as words. left: all words of the file that was made of the text; without it only lines at a table are looked at."""
    if "图" not in text and "chart" not in text.lower():
        return []
    lines, out, inside = text.replace("\r\n", "\n").split("\n"), [], False
    at, own, left = at_tables(lines), [takes(x, True) for x in lines], None if left is None else _plain(left)
    stays = [left is None or bool(_plain(x)) and _plain(x) in left for x in lines]
    drawn = [(at[i] or own[i] or left is not None) and asks(gathered(lines, i)[0]) and (left is None or not stays[i]) for i in range(len(lines))]
    for i, x in enumerate(lines):
        inside ^= bool(re.match(r"\s*(?:`{3}|~{3})", x))
        if inside or drawn[i] or not stays[i] or "|" in x:
            continue
        m = chart_words(x)
        if left is not None and m and m.own and _kind(_words(m), True):
            out.append(f"「{x.strip()}」当成文字写进去了。要画成图，单独写一行，放在它的表格下面，前面不加 # 和 -；数在 Excel 里的，写「文件：费用.xlsx，表：六月」")
            continue
        filed = None if m else _FILED.fullmatch(x.replace("**", "").strip())
        if filed and takes(f"图表：{filed[1]}，{filed[2]}", True):
            out.append(f"「{x.strip()}」当成文字写进去了。要画成图，写「图表：{filed[1]}，{filed[2].strip('）) 】')}」")
            continue
        if not at[i] and not own[i]:
            continue
        named = None if own[i] else _NAMED.fullmatch(x.replace("**", "").strip())
        if named or m and not m.own and _kind(_words(m), True):
            if any(drawn[max(0, i - 3):i + 4]):
                continue  # (a caption of the chart that is there)
            kind, title, end = _kind(named[1] if named else _words(m), True)
            title, more = ((named[2] or ""), "") if named else (title, _words(m)[end:].strip("，, ") if own[i] else "")
            out.append(f"「{x.strip()}」当成文字写进去了。要画成图，写「图表：{kind}{f'，标题：{title}' if title else ''}{f'，{more}' if more else ''}」")
        elif m and _words(m) and not asks(gathered(lines, i)[0]):
            out.append(f"「{x.strip()}」没看出要画哪种图，当成文字写进去了。能画的有{KINDS}")
    return out
