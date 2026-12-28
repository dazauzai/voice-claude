"""The tool calls of a model that is not always tidy (DeepSeek, mostly): arguments that are almost JSON, a tool by nearly its
name, a call written out as text, a call cut off in the middle, the same call over and over. What can be read without
guessing is read; for the rest the model is told what is wrong, so it can do it again. Nothing here ends a turn, and a
call that was mended still goes past the user like any other.
"""
from __future__ import annotations

import difflib
import hashlib
import json
import re
import uuid
from typing import Any, Callable, Iterable

MARK = "<｜DSML｜"  # how DeepSeek writes a call down; now and then one lands in the answer instead
_CALL = re.compile(r'<｜DSML｜invoke\s+name="([^"]+)"\s*>(.*?)</｜DSML｜invoke>', re.S)
_PARAMETER = re.compile(r'<｜DSML｜parameter\s+name="([^"]+)"(?:\s+string="(true|false)")?\s*>(.*?)</｜DSML｜parameter>', re.S)
_SAME_TOOL = {"bash": "run_shell", "shell": "run_shell", "powershell": "run_shell", "run_command": "run_shell", "execute_command": "run_shell",
              "read": "read_file", "view": "read_file", "open_file": "read_file", "write": "write_file", "create_file": "write_file",
              "edit": "edit_file", "str_replace": "edit_file", "grep": "search_files", "ls": "list_dir", "list_files": "list_dir",
              **dict.fromkeys(("mv", "move", "rename", "move_file", "rename_file", "rename_files", "organize_files"), "move_files"),
              **dict.fromkeys(("rm", "del", "rmdir", "delete", "remove", "unlink", "trash", "delete_file", "delete_folder", "delete_directory", "remove_file",
                               "remove_files", "trash_file", "trash_files", "move_to_trash", "recycle"), "delete_files"),
              "webfetch": "web_fetch", "fetch_url": "web_fetch", "websearch": "web_search", "search_web": "web_search"}
_SAME_ARGUMENT = {"path": ("file_path", "filename", "file", "filepath", "dir", "directory", "folder", "source"), "content": ("text", "contents", "file_text"),
                  "old_text": ("old_string", "old_str", "old"), "new_text": ("new_string", "new_str", "new"), "charts": ("chart",),
                  "command": ("cmd", "script"), "query": ("q", "keyword", "keywords"), "url": ("link", "uri")}
_TO_DELETE = {"files": ("pattern", "patterns", "glob", "names", "name"), "skip": ("exclude", "excludes", "except", "keep", "ignore"), "dates": ("date",)}
CUT_SHORT = "写到一半断了：一次写不了这么长，没有执行。分几次做：先把前面一段写进文件，再用 edit_file 一段一段接上。"
TOLD = "同一步已经做了 {} 次，结果都一样。不要再重复：换一个办法，想不出就停下来，告诉用户卡在哪里。"
TELL_AT, STOP_AT = 3, 6
FAILING = "已经连着 {} 步没有做成。先停下来想想哪里不对，换个办法；还是不行就告诉用户卡在哪里。"
FAILING_AT, GIVE_UP_AT = 8, 16


# ---------- a call written into the answer ----------

class Visible:
    """What the user gets to see of an answer while it comes in: not a call that was written down as text."""

    def __init__(self, say: Callable[[str], None]):
        self._say, self._held, self._call = say, "", False

    def __call__(self, chunk: str) -> None:
        self._held += chunk
        if self._call:
            return
        at = self._held.find(MARK)
        if at < 0:  # the last letters may be how one begins
            at = next((len(self._held) - k for k in range(min(len(MARK) - 1, len(self._held)), 0, -1) if self._held.endswith(MARK[:k])), len(self._held))
        else:
            self._call = True
        if at:
            self._say(self._held[:at])
        self._held = self._held[at:]

    def end(self) -> None:
        if self._held and not self._call:
            self._say(self._held)
        self._held = ""


def written_out(content: str, names: Iterable[str]) -> tuple[str, list[dict[str, Any]], bool]:
    """(the words, the calls in it as if they had been made, whether there was one that cannot be read)"""
    at = content.find(MARK)
    if at < 0:
        return content, [], False
    known, calls = set(names), []
    for name, body in _CALL.findall(content[at:]):
        if name not in known:
            return content[:at].rstrip(), [], True
        args = {}
        for key, is_text, value in _PARAMETER.findall(body):
            try:
                args[key] = value if is_text == "true" else json.loads(value)
            except ValueError:
                args[key] = value
        calls.append({"id": "call_" + uuid.uuid4().hex[:12], "type": "function", "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}})
    return content[:at].rstrip(), calls, not calls


# ---------- the name and the arguments ----------

def tool_name(name: str, names: Iterable[str]) -> str:
    """The tool that is meant, or the name as it came when none is."""
    known = list(names)
    if name in known:
        return name
    last = re.split(r"__|[.:/]", name.strip())[-1].lower()
    same = [n for n in known if n.lower() == last or n.lower().endswith("__" + last)]
    if len(same) == 1:
        return same[0]
    other = _SAME_TOOL.get(last, "")
    return other if other in known else name


def no_such_tool(name: str, names: Iterable[str]) -> str:
    known = {n.rsplit("__", 1)[-1]: n for n in names}
    near = [known[n] for n in difflib.get_close_matches(name.rsplit("__", 1)[-1], known, 3, 0.5)]
    return f"没有叫 {name} 的工具。" + (f"名字接近的：{'、'.join(near)}。" if near else "")


def _tidied(text: str) -> str:
    """Outside of its strings: no comma before a closing bracket. Inside: every backslash that begins nothing is one."""
    out, inside, i = [], False, 0
    while i < len(text):
        c = text[i]
        if inside:
            if c == "\\" and i + 1 < len(text):
                good = text[i + 1] in '"\\/bfnrt' or re.match(r"u[0-9a-fA-F]{4}", text[i + 1:i + 6])
                out.append(text[i:i + 2] if good else "\\\\")
                i += 2 if good else 1
                continue
            inside = c != '"'
        elif c == '"':
            inside = True
        elif c == "," and re.match(r"\s*[}\]]", text[i + 1:]):
            i += 1
            continue
        out.append(c)
        i += 1
    return "".join(out)


def _object(raw: str) -> Any:
    """ValueError when it cannot be read."""
    text = raw.strip().removeprefix("\ufeff")
    fenced = re.fullmatch(r"```\w*\s*(.*?)\s*```", text, re.S)
    text = fenced[1] if fenced else text
    if not text:
        return {}
    wrong = None
    for t in (text, _tidied(text)):
        try:
            value, end = json.JSONDecoder(strict=False).raw_decode(t)  # not strict: a line break in a string is one
        except ValueError as e:
            wrong = wrong or e
            continue
        if not t[end:].strip(" \r\n\t}])"):  # one bracket too many is a common slip
            return value
        wrong = wrong or ValueError(f"后面多出来一段：{t[end:end + 40]}")
    raise wrong or ValueError("")


def _as(value: Any, kind: str) -> Any:
    """The value in the type the tool wants, when that is what it plainly is."""
    if kind == "string" and not isinstance(value, str):
        return json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else "" if value is None else str(value)
    if isinstance(value, str):
        text = value.strip()
        if kind == "boolean" and text.lower() in ("true", "false"):
            return text.lower() == "true"
        if kind in ("integer", "number") and re.fullmatch(r"-?\d+(\.\d+)?", text):
            return int(float(text)) if kind == "integer" else float(text)
        if kind in ("object", "array") and text[:1] in ("{", "["):
            try:
                return _object(text)
            except ValueError:
                return value
    if kind == "integer" and isinstance(value, float) and value == int(value):
        return int(value)
    return value


_CONTROL = str.maketrans({"\n": "\\n", "\t": "\\t", "\r": "\\r", "\b": "\\b", "\f": "\\f"})


def not_known(args: Iterable[str], known: Iterable[str]) -> str:
    """For a tool that would do more than was meant if it went on without this argument."""
    known = list(known)
    return next((f"没有 {k} 这一项，没有执行。能写的有 {'、'.join(known)}" for k in args if k not in known), "")


def arguments(raw: str, schema: dict | None, strict: bool = False) -> tuple[dict | None, str]:
    """(the arguments, "") or (None, what is wrong with them, for the model). strict: every one of them has to be known."""
    props, required = (schema or {}).get("properties") or {}, (schema or {}).get("required") or []
    try:
        args = _object(raw)
        for _ in range(2):  # written as a string once more, or put into a box
            if isinstance(args, str):
                args = _object(args)
            if isinstance(args, dict) and len(args) == 1 and (key := next(iter(args))) in ("arguments", "parameters", "args", "input") and key not in props:
                args = args[key]
    except ValueError as e:
        at = getattr(e, "pos", None)
        where = f"第 {at + 1} 个字附近（…{raw.strip()[max(0, at - 30):at + 10]}…）" if at is not None else str(e)
        return None, f"参数不是完整的 JSON，没有执行。{where}。把这次调用重写一遍。"
    if not isinstance(args, dict):
        return None, "参数要写成 {\"名字\": 值} 的样子，没有执行。把这次调用重写一遍。"
    for name in [*required, *(n for n in ("old_text", "new_text", "charts") if n in props and n not in required)]:
        if name not in args:
            other = next((a for a in _SAME_ARGUMENT.get(name, ()) if a in args and a not in props), None)
            if other:
                args[name] = args.pop(other)
    missing = [n for n in required if args.get(n) is None]
    if missing:
        return None, f"少了 {'、'.join(missing)}，没有执行。补上再来一次。"
    if strict:
        for name in _TO_DELETE.keys() & props.keys() - args.keys():
            if len(others := [a for a in _TO_DELETE[name] if a in args]) == 1:
                args[name] = args.pop(others[0])
        if wrong := not_known(args, props):
            return None, wrong
    kinds = {k: str((props.get(k) or {}).get("type") or "") for k in args}
    out = {k: _as(v, kinds[k]) for k, v in args.items() if v is not None or not kinds[k]}  # null: not given (as a text it would be an empty one, and new_text: null would take the old one away)
    if isinstance(out.get("path"), str):
        out["path"] = out["path"].translate(_CONTROL)  # "C:\new" written with one backslash
    return out, ""


# ---------- the same again ----------

class Repeats:
    """Is the model going round in circles? The same call that comes to the same end again and again, or one failure after
    the other. Looking again at something that changes is no repeat."""

    def __init__(self) -> None:
        self._last: dict[str, tuple[str, int]] = {}
        self._failed = 0

    def heed(self, name: str, args: dict | None, ok: bool, out: str, looks: bool) -> tuple[str, bool]:
        """(what the model is to be told, "" for nothing, and whether to stop here). looks: the call only looks something
        up; pressing the same button six times may well be getting somewhere."""
        self._failed = 0 if ok else self._failed + 1
        key = name + json.dumps(args, ensure_ascii=False, sort_keys=True, default=str)
        end = hashlib.sha256(out.encode("utf-8", "replace")).hexdigest() if ok else "failed"
        last, n = self._last.get(key, ("", 0))
        n = n + 1 if last == end and (looks or not ok) else 1
        self._last[key] = (end, n)
        if n >= TELL_AT:
            return TOLD.format(n), n >= STOP_AT
        if self._failed and self._failed % FAILING_AT == 0:
            return FAILING.format(self._failed), self._failed >= GIVE_UP_AT
        return "", False


# ---------- an answer in pieces ----------

GO_ON = "（上面写到一半断了。从断口接着写：先把下面这几个字原样写一遍，马上往下写。再前面的不要重复，不用解释；本来要用工具，现在就用。）\n"


def go_on(said: str) -> str:
    """How the model is asked for the rest. With the last few words to begin from it finds its place, in a table and in
    the middle of a number too, and Joined can tell where the new part starts."""
    line = said.rstrip("\n").rsplit("\n", 1)[-1]
    return GO_ON + (line if len(line) >= 4 else said)[-24:]


class Joined:
    """The next piece of an answer that broke off: said on from there, without what it says again."""
    ENOUGH = 60  # letters, to tell

    def __init__(self, said: str, say: Callable[[str], None]):
        self._said, self._say, self._held, self._open = said, say, "", False

    def __call__(self, chunk: str) -> None:
        if self._open:
            self._say(chunk)
            return
        self._held += chunk
        if self._said.startswith(self._held) or len(self._held) < self.ENOUGH:
            return  # perhaps it begins all over, or it is too short to tell
        self.end()

    def end(self) -> None:
        if self._open:
            return
        self._open = True
        new = self.new(self._said, self._held)
        if new:
            self._say(new)

    @staticmethod
    def new(said: str, more: str) -> str:
        """`more` without what was there already."""
        if more.startswith(said):
            return more[len(said):]
        if len(more) >= 8 and said.startswith(more):
            return ""
        fence = re.match(r"\s*```\w*\n", more) if said.count("```") % 2 else None
        more, end = more[fence.end():] if fence else more, said.rstrip()  # the block of code is still open
        for k in range(min(len(end), len(more), 200), 2, -1):  # one or two letters may well be meant (天天, 500 and 0)
            if end.endswith(more[:k]):
                return more[k:].removeprefix(said[len(end):])  # a line that was ended already
        letters = re.match(r"[A-Za-z]", more) and re.search(r"[A-Za-z]$", said)
        return " " + more if letters else more
