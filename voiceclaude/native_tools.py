"""What the native engine can do by itself: files, documents, commands, the web. voice-claude's own tool server offers
the document tools to Claude Code and Codex from here too, so there is one way a file is changed: the user sees what
will change and says yes (once per file and turn), what was there is kept, and the change can be taken back.

"""
from __future__ import annotations

import fnmatch
import json
import logging
import os
import re
import threading
import time
import uuid
from collections import Counter
from pathlib import Path
from typing import Any, Callable, Iterator

from . import access, changed, deletes, documents, files, moves, native_files, office_wish, paths, pdf, risk, session_store, todos, transcripts, watch, web_search, wipes

log = logging.getLogger(__name__)

MAX_RESULT_CHARS = 30_000  # what the model is given of one result; the whole of a longer one is kept in a file
MAX_COMMAND_CHARS = 20_000
KEEP_OUTPUTS = 60
COMPARING = 8.0  # seconds after a command for finding the cells and words that it changed; the files that are left then are only kept, to be put back


def _stat(p: Path) -> os.stat_result | None:
    try:
        return p.stat()
    except OSError:
        return None


def _tool(name: str, description: str, required: tuple = (), **props: tuple[str, str]) -> dict[str, Any]:
    return {"type": "function", "function": {"name": name, "description": description, "parameters": {
        "type": "object", "properties": {k: {"type": t, "description": d} for k, (t, d) in props.items()}, "required": list(required)}}}


# (mcp_server.py tells the other engines the same)
CHARTS_INTO = ("给已有的 Word、PPT 加图表，一行一张，例如“图表：柱形图，标题：各店销售额”，能画的种类和能写的话同 write_document。画的是文件里的表格，有好几张的写明哪张：“，表：第 2 张”；"
               "数在一份 Excel 里的写“，文件：费用.xlsx，表：六月”；用户另给的数，在这一行上面写成 Markdown 表格。放在哪里：Word 默认在那张表格下面，或写“，位置：「二、销售情况」后面”“，位置：文末”；"
               "PPT 默认在那张表格的页上找空的地方，或写“，位置：第 3 页”“，位置：第 3 页后面新开一页”。"
               "文件里已有的图也用它改，别处不动：“改图：第 3 页的图，换成折线图”，还能写“，标题：各店上半年”“，折线：增长率”（这一组改成折线，别的是柱子）“，更新数，表：第 2 张”（数换成那张表格里的，或“，文件：费用.xlsx，表：六月”）；"
               "不要了写“删图：第 3 页的图”。哪张图：写第几页、图的标题，或者“第 2 张图”")
KNOWN = ("桌面", "文档", "下载")  # paths.known_folders, those that something new is put into by that name too
# (mcp_server.py tells the other engines the same)
MOVE_RULES = ("从上到下，一个文件归第一条对得上的。例如 [{\"files\": \"图片\", \"to\": \"图片/{year}-{month}\"}, {\"files\": \"*.pdf\", \"to\": \"资料\"}]，"
              "或 [{\"files\": \"*.jpg\", \"rename\": \"旅行-{n}\"}]。to 和 rename 里能用 {year} {month} {day} {date} {type} {name}（原名），rename 里还有 {n}（编号，从 5 开始写 {n+4}）。"
              "日期：照片看拍摄时间，名字里写着日期的看名字，别的看修改时间")
DATES = "2025、2026-03、2026-01..2026-06，或 90d（九十天没改过）"


def schemas() -> list[dict[str, Any]]:
    path = ("string", "文件路径：绝对路径，或相对于工作目录")
    return [
        _tool("read_file", "读一个文件。文本带行号返回，行号和后面的冒号不是文件内容；Word、Excel、PPT、PDF 转成文字返回，扫描件也能认出字；"
              "图片（png、jpg、gif、webp、bmp）直接给你看。", ("path",),
              path=path, start_line=("integer", "从第几行开始，默认 1"), end_line=("integer", "到第几行，默认读到够长为止"),
              pages=("string", "只对 PDF：看第几页，例如 3 或 5-12，默认从头读到够长为止")),
        _tool("edit_file", "改已有文件里的一段：把 old_text 换成 new_text，别处一个字不动。改已有文件优先用它。Word 和 PPT 也用它改，"
              "原来的格式不变：old_text 照 read_file 给你的写，可以是一段、几段，或表格的整行（| 甲 | 乙 |）；new_text 多写几行就是加段落、加行。"
              "给已有的 Word、PPT 加图表、改里面的图也用它：写 charts，只动图时不写 old_text 和 new_text。会先自动问用户，你不用先问；用户不同意就不要再试。", ("path",),
              path=path, old_text=("string", "要换掉的原文，和文件里一字不差，并且只出现一次（多带几行上下文）"),
              new_text=("string", "换成的内容"), replace_all=("boolean", "把每一处都换掉，默认只换唯一的一处"),
              track=("boolean", "只对 Word：用修订标出改动，用户可以在 Word 里逐条接受或拒绝。默认直接改"),
              charts=("string", CHARTS_INTO.replace("write_document", "write_file"))),
        _tool("edit_sheet", "改 Excel 文件里的格子，也能给它加图表、改里面的图；别的格子、公式、样式和图都不动。会先自动问用户。", ("path",), path=path,
              cells=("object", '格子和新内容，例如 {"B3": "1200", "销售!C4": "=SUM(C2:C3)", "D1": ""}。不写表名是第一张表；空的是清空；'
                               "数字、日期、百分比照平常写；要当文字的数字前面加 '"),
              charts=("string", "加图表，一行一张，例如“图表：柱形图，标题：各店销售额”。能画的种类和能写的话同 write_file。表它自己找，图放在表格右边，格子改了图跟着变。"
                                "文件里有好几块数据的，写明画哪块：“，表：一月”“，区域：A3:D8”；还能写“，数据：C列”“，横轴：A列”“，位置：H2”（别的表：汇总!H2）。"
                                "已有的图也用它改：“改图：第 1 张图，换成折线图”，还能写“，标题：上半年”“，折线：增长率”（这一组改成折线）“，区域：A1:D8”（换一块格子画）“，更新数”（把这次新加的行也画进来）；不要了写“删图：第 1 张图”。和 cells 一起给时先改格子再动图")),
        _tool("write_file", "新建一个文件，或把整个文件重写。重写已有文件会先自动问用户。只改一部分、给已有的 Word 和 PPT 加图表或改图用 edit_file，给已有的 Excel 改格子、加图表或改图用 edit_sheet。path 以 .docx 结尾就做成真的 Word 文件，"
              "content 写 Markdown（标题、列表、表格、加粗、图片都行，版式会排好）；以 .xlsx 结尾做成 Excel，content 写 Markdown 表格或 CSV，"
              "一行“# 名字”开一张新表，= 开头的是公式；以 .pptx 结尾做成 PPT：# 是封面（后面再出现的是章节页），每个 ## 一页，下面写要点、表格、图片，"
              "写不下会接着排到下一页；一页里有两三个 ### 就左右并排；“备注：”开头的一行是讲稿；最前面写一行“主题：红”选颜色（蓝、红、绿、紫、橙、灰）。"
              "用户要图表时，Word、Excel、PPT 里都是在表格下面写一行“图表：柱形图，标题：各店销售额”，做出来是 Office 自己的图，数能接着改。能画柱形图、堆积柱形图、条形图、堆积条形图、折线图、饼图、圆环图、面积图、堆积面积图、散点图、柱形图＋折线图；"
              "默认一列数画成一组，合计不画；表头是月份、季度时，折线图一行一组。后面还能写：“，数据：一月、二月”只画这几列或这几行，“，按行”“，按列”换个方向，“，横轴：城市”，“，单位：万元”，“，全画”合计也画。"
              "金额和增长率、占比要放一张的，写“图表：柱形图＋折线图，折线：增长率”，刻度分左右；看两列数有没有关系，写“图表：散点图，横轴：广告费，纵轴：销售额”，一行一个点，还能加“，加趋势线”。"
              "PPT 里图会代替那张表，加“，带表格”就都留；图在右边，字在左边。Word 里表格留着，图在它下面；加“，不带表格”只留图。"
              "数在一份 Excel 或 CSV 里的，做 Word、PPT 时不要抄，写“图表：柱形图，文件：费用.xlsx，表：六月”，程序自己取；一张表里有好几块数据，再写“，区域：A3:D8”。格子里只写数，单位写在表头里。",
              ("path", "content"),
              path=path, content=("string", "文件的完整内容")),
        {"type": "function", "function": {"name": "move_files", "description":
            "移动、改名文件，一个或一批：按类型、月份、名字放进文件夹，批量改名、编号。程序会先把整张清单给用户看，用户同意才动；已有的文件不会被盖掉，"
            "重名的自动加 (2)；用户说一声就能全部放回原处。整理文件、改文件名都用它，不要用命令搬。", "parameters": {"type": "object", "properties": {
                "path": {"type": "string", "description": "要整理的文件夹，或者一个文件。用户的下载、桌面、文档、图片、视频、音乐文件夹直接写名字"},
                "rules": {"type": "array", "description": MOVE_RULES, "items": {"type": "object", "properties": {
                    "files": {"type": "string", "description": "哪些文件：*.pdf、*合同*、文件名，或类型：截图、图片、视频、音乐、文档（Word、PDF、txt 都算）、表格、PPT、压缩包、安装包、其他。几种用分号隔开。"
                                                               "文件夹本身写 名字/（全部写 */），里面的文件写 名字/*。不写就是这一层的所有文件"},
                    "dates": {"type": "string", "description": "只要这段时间的：" + DATES},
                    "to": {"type": "string", "description": "放进哪个文件夹：path 里面的相对路径，桌面、下载，或完整路径，没有会新建。不写就留在原来的地方"},
                    "rename": {"type": "string", "description": "新名字，不写扩展名（改名不能转换格式）"},
                    "find": {"type": "string", "description": "换掉名字里的这一段：原文，或正则表达式"},
                    "replace": {"type": "string", "description": "换成什么，不写就是去掉；正则的第一组写 \\1"},
                    "skip": {"type": "boolean", "description": "true：这些不动，写在最前面"}}}},
                "recursive": {"type": "boolean", "description": "子文件夹里的也算，默认不算"},
                "sort": {"type": "string", "enum": ["name", "date"], "description": "编号的先后：按名字（默认）或按日期"},
                "dry_run": {"type": "boolean", "description": "true：只列清单，不动"}}, "required": ["path", "rules"]}}},
        _tool("delete_files", "删除文件或文件夹，一个或一批：放进 Windows 的回收站，用户说一声就能全部拿回来。每次都会先把整张清单给用户看，用户同意才删，你不用先问。"
              "删文件都用它，不要用命令删。没有回收站的地方（U 盘、网络文件夹）删不了。放进回收站还占着空间：要腾出来，请用户自己清空回收站。", ("path",),
              path=("string", "要删的东西在哪个文件夹里，或者就是要删的那一个文件。用户的下载、桌面、文档、图片、视频、音乐文件夹直接写名字"),
              files=("string", "删哪些：*.tmp、*合同*、文件名，或类型：截图、图片、视频、音乐、文档、表格、PPT、压缩包、安装包、空文件夹、其他。几种用分号隔开。"
                               "删整个文件夹写 名字/（全部写 */），只删里面的文件写 名字/*，这一层的所有文件写 *"),
              dates=("string", "只要这段时间的：" + DATES), skip=("string", "这些不删：*.pdf、文件名、文件夹名，或者名字里的一个词（合同）。几种用分号隔开"),
              recursive=("boolean", "子文件夹里的也算，默认不算"), dry_run=("boolean", "true：只列清单，不删")),
        _tool("list_dir", "列出一个文件夹里的文件和子文件夹。", path=("string", "文件夹路径，默认工作目录")),
        _tool("search_files", "在文件夹里（含子文件夹）找：给 pattern 就按内容找，返回 文件:行号: 内容；只给 glob 就按文件名找。Word、Excel、PPT、PDF 里的字也能找。",
              pattern=("string", "要找的文字或正则表达式，不分大小写"), glob=("string", "只看这样的文件名，例如 *.py、*合同*"),
              path=("string", "从哪个文件夹找起，默认工作目录")),
        _tool("run_shell", "在工作目录里运行一条命令，等它结束，返回退出码和输出。这台电脑是 Windows，默认用 PowerShell 5.1（没有 && 和 ||，"
              "用 ; 隔开）；要用 cmd 的写法就给 shell=\"cmd\"。删除、覆盖、结束程序、改系统、往外发东西的命令会先自动问用户，被拒绝就不要换个写法再试。"
              "看文件、改文件、移动、改名、删除用上面的工具，不要用命令。要跑超过两分钟的用 run_in_background。", ("command",),
              command=("string", "命令"), shell=("string", "powershell（默认）或 cmd"), timeout=("integer", "最多等多少秒，默认 120，最多 600")),
        _tool("web_search", "上网搜索，返回标题、网址和摘要。没搜成会说原因，那不等于没有这回事。", ("query",), query=("string", "搜什么"), limit=("integer", "几条，1 到 10，默认 5")),
        _tool("web_fetch", "读一个网页的正文。长的分几部分给，接着读下一部分用 part。", ("url",), url=("string", "http:// 或 https:// 开头的网址"),
              part=("integer", "第几部分，默认 1")),
        {"type": "function", "function": {"name": "todo_write", "description":
            "把手上的活列成几步，用户在窗口里看着它往前走。要三步以上的活，动手前先列；每开始下一步就把整张清单重写一次，和那一步的工具一起调用，"
            "不要单独占一轮。同一时间只有一步是 in_progress；做成了才标 completed，不做了的标 cancelled。一两步的小事、聊天、回答问题不用列。",
            "parameters": {"type": "object", "properties": {"todos": {"type": "array", "description": "整张清单，按先后，每次都写全", "items": {
                "type": "object", "properties": {"content": {"type": "string", "description": "这一步做什么，用用户看得懂的话，二十字以内"},
                                                 "status": {"type": "string", "enum": ["pending", "in_progress", "completed", "cancelled"]}},
                "required": ["content", "status"]}}}, "required": ["todos"]}}},
    ]


NAMES = tuple(t["function"]["name"] for t in schemas())
# voice-claude's tool server has these for the other engines: here the built-in ones are used
OF_THE_SERVER = {"read_document": "read_file", "write_document": "write_file", "edit_document": "edit_file", "edit_sheet": "edit_sheet", **{name: name for name in risk.LISTS}}
BUILT_IN_TOO = {"web_search", "web_fetch", *OF_THE_SERVER}
NO_EYES = ("这个模型看不了图，图没有给你，不要编图里的样子。告诉用户你看不了图，要看得换一个能看图的模型；"
           "这个对话里之前看过图、写在回答里的，可以照着说，说明是之前看到的。")
READ_OFF = ("这个模型看不了图。下面是电脑从图里认出来的字：数字、“一”和标点可能有错。图里别的东西你不知道，不要编；"
            "用户要问样子，告诉用户得换一个能看图的模型。")


def shorten(text: str, limit: int) -> str:
    """A long result as the model gets it: how it begins and how it ends (errors stand there), and where the rest is."""
    if len(text) <= limit:
        return text
    where = ""
    try:
        paths.OUTPUTS_DIR.mkdir(parents=True, exist_ok=True)
        f = paths.OUTPUTS_DIR / f"{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:4]}.txt"
        f.write_text(text, "utf-8", errors="replace")
        where = f"全文在 {f}，要看中间的用 read_file 或 search_files"
        for old in sorted(paths.OUTPUTS_DIR.glob("*.txt"))[:-KEEP_OUTPUTS]:
            old.unlink(missing_ok=True)
    except OSError:
        log.warning("a long result could not be kept", exc_info=True)
    return session_store.both_ends(text, limit, where)


def _several(raw: Any) -> Any:
    """A list of names that came written as text, as a list again."""
    try:
        some = json.loads(raw) if isinstance(raw, str) and raw.lstrip().startswith("[") else None
    except ValueError:
        some = None
    return some if isinstance(some, list) and some and all(isinstance(x, str) for x in some) else raw


class Job:
    """The turn a tool call belongs to."""

    def __init__(self, turn_id: str):
        self.id = turn_id
        self.stop = threading.Event()
        self.approved: set[str] = set()  # files the user already said yes to in this turn, or that it made itself
        self.made: set[str] = set()  # those it made itself
        self.todos: dict[str, Any] = {}  # the list of steps it wrote last (todos.py)
        self.list_refused = False  # the user has just said no to a list of files, or what should be different in it


class Toolbox:
    """ask(action, question, detail, facts) -> (yes, why not); emit(job, "diff", record) shows a change."""

    def __init__(self, cwd: str, ask: Callable[..., tuple[bool, str]], store: session_store.SessionStore,
                 emit: Callable[[Job, str, Any], None], eyes: Callable[[], bool], cfg: Any = None):
        self.cwd, self.ask, self.store, self.emit, self.eyes, self.cfg = cwd, ask, store, emit, eyes, cfg

    def run(self, job: Job, name: str, args: dict[str, Any]) -> tuple[bool, str, list[str]]:
        """(done, what to tell the model, pictures as data: URLs)"""
        r = getattr(self, "_" + name)(job, args)
        return r if len(r) == 3 else (*r, [])

    def run_for_server(self, job: Job, name: str, args: dict[str, Any]) -> tuple[bool, str]:
        """The same work for an engine with file tools of its own: documents, and moving and deleting files."""
        try:
            p = self._path(args.get("path"))
            if name not in risk.LISTS and p.suffix.lower() not in documents.SUFFIXES | {".xlsb"} and not (name == "edit_sheet" and args.get("charts")):
                return False, f"{p.name} 不是 Word、Excel、PPT、PDF 文件，用你自己读写文件的工具。"
            ok, out, _ = self.run(job, OF_THE_SERVER[name], args)
        except (OSError, TypeError, ValueError) as e:
            ok, out = False, f"没有做成：{e}"
        return ok, shorten(access.redact(out), MAX_RESULT_CHARS)

    def _path(self, raw: Any, itself: bool = False) -> Path:
        """itself: of a link the link, and not what it leads to."""
        text = str(raw or "").strip().strip('"')
        if not text:
            raise ValueError("要给 path")
        p = Path(os.path.expandvars(os.path.expanduser(text)))
        known = paths.known_folders().get(p.parts[0]) if p.parts else None  # 下载, as the user says it
        if known and not (Path(self.cwd) / p.parts[0]).exists() and (p.parts[0] in KNOWN or known.joinpath(*p.parts[1:]).exists()):
            p = known.joinpath(*p.parts[1:])
        p = p if p.is_absolute() else Path(self.cwd) / p
        if os.name == "nt" and ":" in p.name:  # Windows would make an empty file called 会议 15, and hide in it what is written
            raise ValueError(f"文件名里不能有冒号：{p.name}。换成别的字。")
        return Path(os.path.abspath(p.parent.resolve() / p.name)) if itself and p.name not in ("", "..") else p.resolve()

    # ---------- reading ----------

    def _read_file(self, job: Job, args: dict) -> tuple:
        p = self._path(args.get("path"))
        why = native_files.refuse_read(p)
        if why:
            return False, why
        if p.is_dir():
            return self._list_dir(job, {"path": str(p)})
        if not p.is_file():
            return False, f"没有这个文件：{p}"
        if p.suffix.lower() in native_files.IMAGE_TYPES:
            if self.eyes():
                return True, f"图片 {p}", [native_files.load_image(p)]
            try:
                words = pdf.recognised(p)
            except documents.Unreadable:
                words = ""
            if words:
                self.store.note_down(job.id, "read", path=str(p), first=1, last=1, of=1, unit="张", scan=True)
            return (True, f"图片 {p}。{READ_OFF}\n{words}") if words else (False, f"没有打开 {p.name}：{NO_EYES}")
        if transcripts.is_recording(p):
            return False, f"{p.name} 是录音或视频：用 transcribe 转成文字，再读转出来的 .txt。"
        doc = documents.kind(p)
        try:
            if doc == "pdf":
                seen: dict[str, Any] = {}
                text, pictures = pdf.read(p, str(args.get("pages") or ""), eyes=self.eyes(), seen=seen)
                self.store.note_down(job.id, "read", path=str(p), **seen)
                return True, f"{p}（PDF 文件，" + text.replace("\n", "）\n", 1), pictures
            text = documents.text(p) if doc else native_files.read_text(p).text
        except documents.Unreadable as e:
            return False, f"{p.name} {e}。"
        except native_files.NotText as e:
            return False, f"{p.name} 读不成文字：{e}（{p.stat().st_size} 字节）。要看里面的东西，用能打开它的程序或脚本转出来。"
        lines = text.splitlines()
        if not text.strip():
            return True, f"{p} 是空的。"
        start = max(1, int(args.get("start_line") or 1))
        if start > len(lines):
            return False, f"{p.name} 只有 {len(lines)} 行。"
        end, out, size = min(len(lines), int(args.get("end_line") or len(lines))), [], 0
        for i in range(start, end + 1):
            line = lines[i - 1]
            line = line if len(line) <= 2000 else line[:2000] + "…（这一行太长，没有显示完）"
            out.append(line if doc else f"{i}: {line}")  # a table has numbers of its own
            size += len(out[-1]) + 1
            if size > MAX_RESULT_CHARS - 1500:
                end = i
                break
        self.store.note_down(job.id, "read", path=str(p), first=start, last=end, of=len(lines), unit="行", scan=False)
        more = f"\n（到第 {end} 行，共 {len(lines)} 行；接着读用 start_line={end + 1}）" if end < len(lines) else ""
        return True, f"{p}（{documents.NAMES[doc] + ' 文件，' if doc else ''}共 {len(lines)} 行）\n" + "\n".join(out) + more

    def _list_dir(self, job: Job, args: dict) -> tuple:
        p = self._path(args.get("path") or ".")
        if not p.is_dir():
            return False, f"没有这个文件夹：{p}"
        rows, months, kinds = [], Counter(), Counter()
        for e in sorted(os.scandir(p), key=lambda e: (not e.is_dir(), e.name.lower())):
            try:
                s = e.stat()
                day = time.strftime("%Y-%m-%d", time.localtime(s.st_mtime))
                rows.append(f"{e.name}/" if e.is_dir() else f"{e.name}  {s.st_size} 字节  {day}")
                if not e.is_dir():
                    months[day[:7]] += 1
                    kinds[Path(e.name).suffix.lower() or "没有扩展名"] += 1
            except OSError:
                rows.append(e.name)
        more = ""
        if len(rows) > 300:  # what a plan for all of them needs to know
            by_month = [f"{m} {n} 个" for m, n in sorted(months.items(), reverse=True)]
            by_kind = [f"{k} {n} 个" for k, n in kinds.most_common()]
            more = (f"\n（还有 {len(rows) - 300} 个没有列出，用 search_files 的 glob 找。一共 {months.total()} 个文件，{len(rows) - months.total()} 个文件夹。"
                    f"\n按修改的月份：{'，'.join(by_month[:36])}{'……' if len(by_month) > 36 else ''}。"
                    f"\n按类型：{'，'.join(by_kind[:20])}{'……' if len(by_kind) > 20 else ''}。）")
        return True, f"{p}\n" + ("\n".join(rows[:300]) or "（空的）") + more

    SKIP_DIRS = {".git", ".venv", "venv", "node_modules", "__pycache__", ".mypy_cache", ".pytest_cache", ".idea", "dist", "build"}
    NOT_YOURS = {"appdata", "application data", "local settings", "$recycle.bin", "system volume information", "windows",
                 "program files", "program files (x86)", "programdata"}  # what programs keep, when a whole user folder or drive is searched

    def _walk(self, root: Path) -> Iterator[tuple[str, list[str], list[str]]]:
        """The folders to search. In the user folder (or the drive) the user's own places come first."""
        home = os.path.normcase(str(Path.home()))
        whole = os.path.normcase(str(root)) in {home, *(os.path.normcase(str(p)) for p in Path.home().parents)}
        first = [f for f in paths.known_folders().values() if f.is_dir()] if whole else []
        done = {os.path.normcase(str(f)) for f in first}

        def under(top: Path, skip: set[str]) -> Iterator[tuple[str, list[str], list[str]]]:
            for folder, dirs, names in os.walk(top):
                dirs[:] = sorted(d for d in dirs if d not in self.SKIP_DIRS and os.path.normcase(os.path.join(folder, d)) not in skip
                                 and not (whole and (d.lower() in self.NOT_YOURS or d.startswith("."))))
                yield folder, dirs, sorted(names)
        for f in first:
            yield from under(f, set())
        yield from under(root, done)

    def _search_files(self, job: Job, args: dict) -> tuple:
        root, pattern, glob = self._path(args.get("path") or "."), str(args.get("pattern") or ""), str(args.get("glob") or "").strip()
        if not pattern and not glob:
            return False, "pattern 和 glob 至少给一个。"
        try:
            rx = re.compile(pattern, re.I)
        except re.error:
            rx = re.compile(re.escape(pattern), re.I)
        hits, deadline, cut, cloud = [], time.monotonic() + 20, "", 0
        pdfs: list[tuple[Path, str]] = []  # they take longest: last
        for folder, _, names in self._walk(root) if root.is_dir() else [(str(root.parent), [], [root.name])]:
            for fn in names:
                if job.stop.is_set() or time.monotonic() > deadline or len(hits) >= 200:
                    cut = "\n…（太多了，没有列完；范围缩小一点再找）" if len(hits) >= 200 else "\n…（找了 20 秒还没找完，范围缩小一点再找）"
                    break
                f = Path(folder) / fn
                rel = os.path.relpath(f, root) if root.is_dir() and f.is_relative_to(root) else str(f) if root.is_dir() else fn
                if glob and not (fnmatch.fnmatch(fn, glob) or fnmatch.fnmatch(rel.replace("\\", "/"), glob)):
                    continue
                if not pattern:
                    hits.append(rel)
                    continue
                try:
                    st = f.stat()
                    if getattr(st, "st_file_attributes", 0) & 0x401000:  # only in the cloud: reading would download it
                        cloud += 1
                        continue
                    if native_files.secret_file(f):
                        continue
                    if f.suffix.lower() == ".pdf":
                        pdfs.append((f, rel))
                        continue
                    doc = f.suffix.lower() in documents.office.TYPES and not fn.startswith("~$")
                    if st.st_size > (20 if doc else 2) * 1024 * 1024:
                        continue
                    text = documents.text(f) if doc else native_files.read_text(f).text
                except (OSError, ValueError):
                    continue
                for i, line in enumerate(text.splitlines(), 1):
                    m = rx.search(line[:4000])
                    if m:
                        at = max(0, m.start() - 80) if len(line) > 200 else 0
                        hits.append(f"{rel}:{i}: {line[at:at + 200].strip()}")
                        if len(hits) >= 200:
                            break
            if cut:
                break
        for i, (f, rel) in enumerate(pdfs if not cut else []):
            try:
                for n, text in pdf.pages_of(f, 0 if job.stop.is_set() or len(hits) >= 200 else deadline):
                    hits += [f"{rel} 第 {n} 页: {line.strip()[:200]}" for line in text.splitlines() if rx.search(line[:4000])]
            except TimeoutError:
                cut = f"\n…（还有 {len(pdfs) - i} 个 PDF 没有找，范围缩小一点，或者用 glob 说出文件名）"
                break
            except (OSError, ValueError):
                continue
        more = f"\n（有 {cloud} 个文件只在云端，没有下载下来看）" if cloud else ""
        return True, ("\n".join(hits) or "没有找到。") + cut + more

    # ---------- changing ----------

    def _approve(self, job: Job, p: Path, question: str, detail: str, kind: str) -> str:
        """The spoken yes to change this file: once per file and turn. "" = go ahead."""
        key = os.path.normcase(str(p))
        if key in job.approved:
            return ""
        ok, why = self.ask("native_write", question, f"{p}\n{detail}"[:3000], {"kind": "file_change", "changes": [{"path": str(p), "kind": kind}]})
        if not ok:
            return why or "用户没有同意，没有改。"
        if job.stop.is_set():
            return "（被用户打断了，没有改）"
        job.approved.add(key)
        return ""

    def _changed(self, job: Job, p: Path, before: bytes | None, after: bytes, existed: bool) -> str:
        """Keep what it was, write it, and show the difference."""
        p.parent.mkdir(parents=True, exist_ok=True)
        rec = self.store.record_file_diff(job.id, str(p), before, after, existed=existed, was=_stat(p))
        try:
            files.overwrite(p, after, before)
            rec["number"] = moves.which(p)
        except OSError as e:
            self.store.forget_file_diff(job.id, rec["id"])
            if existed and isinstance(e, PermissionError) and os.access(p, os.W_OK) and p.suffix.lower() in documents.office.TYPES:
                raise ValueError(f"{p.name} 正开着，写不进去。请用户在 Word、Excel 或 WPS 里关掉它再说一声") from e
            raise
        job.approved.add(os.path.normcase(str(p)))
        if not existed:
            job.made.add(os.path.normcase(str(p)))
        return self._noted(job, p, rec)

    def _noted(self, job: Job, p: Path, rec: dict[str, Any]) -> str:
        self.emit(job, "diff", {"id": rec["id"], "turn_id": job.id, "path": str(p), "action": rec["action"], "diff": rec["diff"], "name": rec.get("name", ""),
                                **{k: rec[k] for k in ("deleted", "told", "yours") if rec.get(k)}})
        return changed.text(rec.get("told") or {}) or rec["diff"]

    def _move_files(self, job: Job, args: dict) -> tuple:
        how = self._how(job, args)
        return self._carry_out(job, args, moves.planned(self._path(args.get("path")), args.get("rules"), sort=str(args.get("sort") or ""), **how))

    def _delete_files(self, job: Job, args: dict) -> tuple:
        how, (files, skip) = self._how(job, args), map(_several, (args.get("files"), args.get("skip")))
        return self._carry_out(job, args, deletes.planned(str(self._path(args.get("path"), itself=True)), files, dates=str(args.get("dates") or ""), skip=skip, **how))

    def _how(self, job: Job, args: dict) -> dict[str, Any]:
        moves.sound(str(args.get("path") or "").strip().strip('"'))
        return {"recursive": str(args.get("recursive") or "").strip().lower() in ("true", "1"), "refuse": native_files.refuse_move, "cwd": self.cwd, "stop": job.stop}

    def _carry_out(self, job: Job, args: dict, m: moves.Moves) -> tuple:
        """A whole list of files: past the user, and then as it was shown."""
        if not m.items:
            return moves.AS_IT_IS in m.left and not m.missing and not m.still, "\n".join([m.NOTHING, *m.staying(), *m.hints()])
        if str(args.get("dry_run") or "").strip().lower() not in ("", "false", "0"):  # in doubt nothing is moved
            return True, f"还没有动，清单是这样（{m.title}）：\n{m.listing()}"
        why = self._approve_list(job, m)
        if why:
            return False, why
        if job.stop.is_set():
            return False, "（被用户打断了，没有动）"
        meant = len(m.items)
        with self.store.carrying(job.stop, "deleted" if m.deleted else "moves") as stop:
            rec = self.store.record_moves(job.id, m)
            if rec is None:
                return False, "没能记下这些文件原来在哪，所以没有动。可能是硬盘满了。"
            (deletes if m.deleted else moves).carry_out(m, stop)
            if m.items:
                self.store.moves_made(rec, m)
            else:
                self.store.forget_file_diff(job.id, rec["id"])
            wanted_back = self.store.halt.is_set()
        for p, why in m.failed.items():
            self.store.note_down(job.id, "failed", path=p, why=why, deleted=m.deleted)
        failed = [f"{Path(p).name}：{why}" for p, why in m.failed.items()]
        said = "没动成：\n" + "\n".join(failed[:20] + ([f"…还有 {len(failed) - 20} 个"] if len(failed) > 20 else [])) if failed else ""
        said += "\n请用户把正开着的关掉，再调一次，files 只写这几个文件" if any("开着" in why for why in m.failed.values()) else ""
        if not m.items:
            return False, "一个也没有动。" + said
        self._noted(job, Path(m.folder), rec)
        if wanted_back:
            return False, f"{m.DO}到一半，用户说要放回原处：已经{m.DID}的 {len(m.items)} 个正在放回去。先别再{m.DO}，听用户说。"
        now, taken = moves.places([(a, b) for a, b, _ in m.steps]), {moves.key(i.dst) for i in m.items} - {moves.key(i.src) for i in m.items}
        for some in (job.approved, job.made):  # a yes goes with its file, and is none for another one that is there now
            went = {p: moves.key(now(p)) for p in some}
            some.clear()
            some.update(q for p, q in went.items() if q != p or p not in taken)
        return not failed, "\n".join(x for x in (f"{'做了一部分' if failed else '好了'}：{m.title}{f'，原来要动 {meant} 个' if failed else ''}。", m.listing(60), said, *m.hints()) if x)

    def _approve_list(self, job: Job, m: moves.Moves) -> str:
        """The yes to the whole list, every time: a yes to change a file is none to put it elsewhere. Not asked about: files this
        turn made itself, moved within its own work. (Deleting is asked about whatever they are.) "" = go ahead."""
        facts = {"kind": "delete_files" if m.deleted else "move_files", "folder": m.folder,
                 "changes": [{"path": i.src, "kind": "delete"} if m.deleted else {"path": i.src, "to": i.dst, "kind": "move"} for i in m.items]}
        why = risk.classify("native_write", "", "", facts)[1]
        if not why and all(moves.key(i.src) in job.made for i in m.items) and not any(native_files.outside(d, self.cwd) for d in {os.path.dirname(i.dst) for i in m.items}):
            return ""
        ok, no = self.ask("native_write", m.question(), m.listing(moves.MOST), facts)  # all of it: what is not named there, nobody has said yes to
        job.list_refused = not ok
        return "" if ok else no or "用户没有同意，没有动。"

    @staticmethod
    def _diff(p: Path, before: bytes | None, after: bytes) -> tuple[str, str]:
        """What is to be changed: (in a few words, all of it)."""
        told = changed.to_be(changed.told(p.name, before, after))
        words = changed.text(told, changed.ALONE)
        return changed.brief(told), (words + "\n" if words else "") + session_store.make_unified_diff(str(p), session_store._as_text(before), session_store._as_text(after), max_lines=60)

    def _change(self, job: Job, args: dict, edited: Callable[[Path, bytes], tuple[bytes, list[str]]]) -> tuple:
        """An existing file with a change: worked out, asked about, worked out anew if the file changed meanwhile."""
        p = self._path(args.get("path"))
        if not p.is_file():
            return False, f"没有这个文件：{p}"
        why = native_files.refuse_write(p)
        if why:
            return False, why
        try:
            before = p.read_bytes()
            after, notes = edited(p, before)
            if before == after:
                return True, "改前改后一样，没有动。"
            words, detail = self._diff(p, before, after)
            why = self._approve(job, p, f"要修改 {p.name}{f'：{words}' if words else ''}，可以吗？", detail, "update")
            if why:
                return False, why
            now = p.read_bytes()
            if now != before:  # changed while the question was up
                before, (after, notes) = now, edited(p, now)
        except native_files.NotText as e:
            return False, f"{p.name} 改不了：{e}。"
        except office_wish.Cannot as e:
            return False, f"没有改 {p.name}：{e}"
        except documents.Unreadable as e:
            return False, f"{p.name} {e}。"
        return True, "\n".join([f"改好了 {p}。", *notes, self._changed(job, p, before, after, True)[:4000]])

    def _edit_file(self, job: Job, args: dict) -> tuple:
        missing = [k for k in ("old_text", "new_text") if args.get(k) is None]
        if missing and not (args.get("charts") and len(missing) == 2):  # without new_text the old one would be gone
            return False, f"少了 {'、'.join(missing)}，没有执行。补上再来一次。"

        def edited(p: Path, raw: bytes) -> tuple[bytes, list[str]]:
            if args.get("charts"):
                return documents.with_charts(p, raw, args, self._path)
            if documents.kind(p):
                after = documents.edited(p, raw, args)
                return after, documents.left_behind(raw, after)
            old = native_files.read_text(p)
            return old.encode(native_files.replaced(old, str(args.get("old_text") or ""), str(args.get("new_text") or ""),
                                                    every=bool(args.get("replace_all")))), []
        return self._change(job, args, edited)

    def _edit_sheet(self, job: Job, args: dict) -> tuple:
        return self._change(job, args, lambda p, raw: documents.with_cells(p, raw, args.get("cells"), args.get("charts")))

    def _write_file(self, job: Job, args: dict) -> tuple:
        p, content = self._path(args.get("path")), args.get("content")
        if not isinstance(content, str):
            return False, "要给 content（文件的完整内容）。"
        if p.is_dir():
            return False, f"{p} 是文件夹。"
        why = native_files.refuse_write(p)
        if why:
            return False, why
        ext, doc = p.suffix.lower(), ""
        if ext in documents.MAKES:
            doc = documents.NAMES[ext[1:]] + " 文件"
        elif ext == ".pdf":
            return False, "PDF 不能直接做。先做成 Word（.docx），再转成 PDF：办法在技能 office-files 里。"
        elif ext in documents.SUFFIXES:
            return False, f"做不了 {ext}。能做的有 {' 和 '.join(sorted(documents.MAKES))}。"
        charts: list[str] = []
        try:
            made = self._document(p, content, charts) if doc else b""
        except office_wish.Cannot as e:
            return False, f"没有写：{e}"
        existed, before = session_store.snapshot(p)
        if not existed:
            if native_files.outside(p, self.cwd):
                why = self._approve(job, p, f"要在 {p.parent} 里新建 {p.name}，可以吗？", content[:1500], "outside")
                if why:
                    return False, why
                if p.exists():
                    return False, f"问用户的这段时间里 {p} 已经有了，没有写。先读一遍再决定。"
            after = made if doc else native_files.new_file_bytes(p, content)
            self._changed(job, p, None, after, p.exists())
            return True, "\n".join([f"新建了 {p}（{doc or f'{len(content)} 字'}）。", *charts])
        try:
            old = None if doc else native_files.read_text(p)
        except native_files.NotText:
            old = None
        try:
            after = made if doc else native_files.rewritten_bytes(old, content) if old else content.encode("utf-8")
        except native_files.NotText as e:
            return False, f"{p.name} 改不了：{e}。"
        if after == before or doc and documents.same(before, after):
            return True, "内容和原来一样，没有动。"
        why = self._approve(job, p, f"要把 {p.name} 整个重写，可以吗？", self._diff(p, before, after)[1], "update")
        if why:
            return False, why
        if session_store.snapshot(p) != (True, before):  # they said yes to the difference from what it was
            return False, f"问用户的这段时间里 {p.name} 变了，没有写。重新读一遍再改。"
        diff = self._changed(job, p, before, after, True)
        return True, "\n".join([f"重写了 {p}（{doc or f'{len(content)} 字'}）。", *charts, diff[:4000]])

    def _document(self, p: Path, content: str, told: list[str]) -> bytes:
        """The Word, Excel or PowerPoint file; told gets what has become of the charts in it. office_wish.Cannot: why one cannot be drawn."""
        data = documents.made(p, content, told, self._path)
        told += office_wish.missed(content, documents.words(data))
        return data

    # ---------- commands, the web ----------

    def _run_shell(self, job: Job, args: dict) -> tuple:
        cmd = str(args.get("command") or "").strip()
        if not cmd:
            return False, "要给 command。"
        never = wipes.judge(cmd, self.cwd)
        why = "" if never else native_files.refuse_command(cmd, self.cwd)
        if why:
            return False, why
        found = risk.dangers(cmd, cwd=self.cwd)
        if found or never:  # (the gate says no to it by itself, and notes it down)
            ok, why = self.ask("native_shell", f"要运行：{risk.quoted(cmd, found)}（{'、'.join(w for _, w, _ in found)}），可以吗？", cmd,
                               {"kind": "shell", "command": cmd, "cwd": self.cwd})
            if not ok or never:
                return False, never.told if never else why or "用户没有同意，没有运行。"
        timeout = max(5, min(600, int(args.get("timeout") or 120)))
        began, held = time.time(), {p: (raw, _stat(p)) for p, raw in native_files.held_now(cmd, self.cwd, 3 * session_store.MAX_SNAPSHOT_BYTES)}
        with watch.Watch(((p, raw) for p, (raw, _) in held.items()), began) as seen:
            code, out, ended = native_files.run_command(cmd, self.cwd, timeout, job.stop, str(args.get("shell") or ""), 200_000, seen.look)
            whose = {p: seen.whose(p) for p in held}
        did, until = [], time.monotonic() + COMPARING
        theirs, too, unsure = [], [], []  # files that somebody else has changed: only they; before or after the command did; nobody knows which of it
        for p, (who, before, after, now) in whose.items():  # what it did to them is shown and can be taken back, like an edit
            first, was = held[p]
            if (who != watch.ITS or (before, after) != (first, now)) and native_files.drives_office(cmd, self.cwd):
                who, before, after = watch.ITS, first, now
            if after == before or now is None and p.is_file():
                continue
            if who == watch.YOURS or session_store.by_another(p, now, self.store.line_id, began):
                theirs.append(p)  # taking it back would take away what you, or another conversation, have saved
                continue
            rec = self.store.record_file_diff(job.id, str(p), before, after, existed=True, was=was, look=time.monotonic() < until and not job.stop.is_set(),
                                              yours="perhaps" if who == watch.PERHAPS else "after" if after != now else "")
            (unsure if who == watch.PERHAPS else too if (before, after) != (first, now) else []).append(p)
            words = self._noted(job, p, rec)
            did += [f"{p.name}：{words}"] if rec.get("told") else []
        out = shorten(access.redact(out), MAX_COMMAND_CHARS)
        words = ["改动（程序对比出来的）：", *did] if did else []  # how the cells and words are now, and not only what the script says of itself
        if theirs:
            self.store.saved_by_others(job.id, [str(p) for p in theirs])
        for some, say in ((theirs, "命令跑的时候，{} 被别的程序或别的对话改过，不是这条命令改的。"), (too, "命令跑的时候，用户自己也存过 {}，上面只写了命令改的。"),
                          (unsure, "命令跑的时候，{} 也在 Excel 或 WPS 里开过，上面的改动里可能有用户自己存的，分不清是谁改的。")):
            if some:
                words.append(say.format("、".join(p.name for p in some[:5]) + (f" 等 {len(some)} 个文件" if len(some) > 5 else "")))
        if words:
            out = (f"{out.rstrip()}\n\n" if out.strip() else "") + shorten("\n".join(words), 4000)
        if ended == "stopped":
            return False, "（被用户打断，命令已经停掉）\n" + out
        if ended == "timeout":
            return False, f"等了 {timeout} 秒还没结束，已经停掉。要跑很久的用 run_in_background。\n{out}"
        return code == 0, (f"退出码 {code}\n" if code else "") + (out or "（没有输出）")

    def _todo_write(self, job: Job, args: dict) -> tuple:
        plan = todos.read("todo_write", args)
        if plan is None:
            return False, "todos 要写成一个列表，每一步是 {\"content\": …, \"status\": …}。"
        job.todos = plan
        return True, todos.told(plan)

    def _web_search(self, job: Job, args: dict) -> tuple:
        res = web_search.search(str(args.get("query") or ""), limit=int(args.get("limit") or 5),
                                provider=str((getattr(self.cfg, "search", {}) or {}).get("provider") or "auto"), api_key=access.search_api_key(),
                                who=self.store.line_id, stop=job.stop)
        return bool(res.get("ok")), str(res.get("message") or "")

    def _web_fetch(self, job: Job, args: dict) -> tuple:
        res = web_search.fetch_url(str(args.get("url") or ""), part=int(args.get("part") or 1), stop=job.stop)
        return bool(res.get("ok")), str(res.get("message") or "")
