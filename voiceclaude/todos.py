"""The list a model keeps of the steps of its work, whatever engine it runs on: what the window shows above the text box
and what 做到哪了 is answered with.

It is read out of the tool calls a conversation has kept (session_store.py), so it is there again after a restart, and
gone with a turn that is taken back. As it is kept and shown: {"now": "第 3 步，共 6 步：画图", "todos": [{"text", "state"}]},
state one of todo, doing, done, dropped; {} = no list."""
from __future__ import annotations

import re
from typing import Any

from . import text as textmod

TOOLS = {"todo_write", "TodoWrite", "update_plan"}  # the native engine's, Claude Code's, Codex's (engine_codex.py)
_STATES = {"doing": ("inprogress", "doing", "active", "current", "running", "started"),
           "done": ("completed", "complete", "done", "finished"),
           "dropped": ("cancelled", "canceled", "dropped", "skipped", "deleted")}
MOST = 300
NAMED = 10  # so many steps are told to the model by name


def _state(word: Any) -> str:
    word = re.sub(r"[^a-z]", "", str(word or "").lower())
    return next((state for state, words in _STATES.items() if word in words), "todo")


def _row(item: Any) -> dict[str, str] | None:
    d = item if isinstance(item, dict) else {"text": item}
    text = next((str(d[k]) for k in ("text", "content", "step", "title", "task", "description", "activeForm") if d.get(k)), "")
    text = " ".join(text.split())
    return {"text": text if len(text) <= 120 else text[:119] + "…", "state": _state(d.get("state") or d.get("status"))} if text else None


def read(name: str, args: Any) -> dict[str, Any] | None:
    """The list this call writes. None: it writes none."""
    if name not in TOOLS or not isinstance(args, dict):
        return None
    rows = next((args[k] for k in ("todos", "plan", "items", "steps") if isinstance(args.get(k), list)), None)
    if rows is None:
        return None
    todos = [r for r in map(_row, rows[:MOST]) if r]
    return {"now": _now(todos), "todos": todos}


def _now(todos: list[dict[str, str]]) -> str:
    live = [t for t in todos if t["state"] != "dropped"]
    done = sum(t["state"] == "done" for t in live)
    at = next((i for i, t in enumerate(live) if t["state"] == "doing"), None)
    if at is not None:
        return f"第 {at + 1} 步，共 {len(live)} 步：{live[at]['text']}"
    if not live:
        return "不做了" if todos else ""
    return f"{done} 步都做完了" if done == len(live) else f"做完 {done} 步，共 {len(live)} 步" if done else f"分成 {len(live)} 步"


def left(plan: dict[str, Any]) -> list[str]:
    """The steps not begun."""
    return [t["text"] for t in plan.get("todos") or [] if t["state"] == "todo"]


def by_name(steps: list[str]) -> str:
    return "、".join(steps[:NAMED]) + (f" 等 {len(steps)} 步" if len(steps) > NAMED else "")


def broke_off(turns: list[dict[str, Any]]) -> bool:
    """Did the work stop in the middle, for the user's next words? A turn that failed since does not count: nothing came of
    it, and the words come again."""
    last = next((t for t in reversed(turns) if t.get("status") != "error"), None)
    return bool(last and last.get("goes_on"))


def at(turns: list[dict[str, Any]]) -> dict[str, Any]:
    """Where the conversation is: the list of its last turn, or an earlier one's while a turn is still at work, went on with
    the same work, or failed."""
    ended = None  # the latest turn of this work that is over
    for k in range(len(turns) - 1, -1, -1):
        turn, status, took_up = turns[k], turns[k].get("status"), broke_off(turns[:k])
        plan = next((p for c in reversed(turn.get("tools") or []) if (p := read(str(c.get("name") or ""), c.get("input"))) is not None), None)
        if ended is None and status != "running" and (status != "error" or took_up or plan is not None):
            ended = turn
        if plan is not None:
            return plan if plan["todos"] and (ended is None or _open(plan, ended)) else {}
        if status not in ("running", "error") and not took_up:
            break
    return {}


def _open(plan: dict[str, Any], turn: dict[str, Any]) -> bool:
    """Is there anything left after this turn? One that ended well did the step it was at too: models forget to say so."""
    if left(plan):
        return True
    ended = turn.get("status") == "ok" and not turn.get("goes_on") and not textmod.asks(str(turn.get("assistant") or ""))
    return not ended and any(t["state"] == "doing" for t in plan["todos"])


def told(plan: dict[str, Any]) -> str:
    """What the model hears back."""
    doing = next((t["text"] for t in plan["todos"] if t["state"] == "doing"), "")
    if doing:
        return f"记下了。现在做：{doing}"
    if left(plan):
        return f"记下了。还没做的：{by_name(left(plan))}"
    done = plan["todos"] and all(t["state"] == "done" for t in plan["todos"])
    return "记下了。都做完了；结果还没说的话，告诉用户。" if done else "记下了。"


def aloud(plan: dict[str, Any]) -> str:
    rest = left(plan)
    after = "后面是" + "、".join(rest[:3]) + (f"，还有 {len(rest) - 3} 步" if len(rest) > 3 else "") + "。" if rest else ""
    return f"{plan['now']}。{after}"
