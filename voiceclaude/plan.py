"""先出方案: the user wants a plan before anything is changed. Until they have said yes to one, only what is on this list
runs, whoever asks for it (switchboard.control_request, gate and desktop_check, engine_native._execute, claude.py's hook;
a Codex turn has its read-only sandbox). A tool that is not on it counts as one that changes something."""
from __future__ import annotations

import re

from .risk import LISTS

NOTE = "（先出方案：现在只能看，改动会被拦下。要做的事先看清楚，用 present_plan 交方案，用户同意了再动手。）"  # with each of the user's messages
REFUSED = "先出方案：现在只能看，没有执行。看清楚了用 present_plan 交方案，用户同意了再动手。"
OVER = "（不用先出方案了。）"  # with the first message after it: no yes to anything, only that nothing is held back any more
WAITS = "没有执行：先看用户对方案说了什么。"  # to what the model called in the same breath as present_plan
UNATTENDED = ("用户开着通透模式，平常不等同意。用户这次说了要先看方案，就把方案写在回答里，停下来等；没说过的，直接照方案做。")
BY_ITSELF = "这是定时任务自己在做，用户可能不在，不等同意：照方案做。会改掉、删掉东西的步骤，程序照常会问。"  # (task_runs.py)
TOO_OLD = "Claude Code 太旧，先出方案用不了：运行 claude update 升级。"  # it has no hook that could hold its own tools
MOST = 12_000  # characters of a plan; what is refused has to be written, and paid for, once more

LOOKS = {
    # the native engine's own, and the same for the others (mcp_server.py)
    "read_file", "list_dir", "search_files", "web_search", "web_fetch", "todo_write", "read_document", "minutes", "delivery_note", "session_diffs", "self_dev_diff",
    # the desktop: the screenshot kind of ok_use_mcp.DESKTOP_KINDS
    "screenshot", "zoom", "inspect_window", "find_elements", "element_text", "list_controls", "list_windows", "clipboard_read",
    "ok_use_status", "wait",
    # to the user, and voice-claude's own notes, board, conversations and settings
    "ask_user", "present_plan", "record", "remember", "forget", "memories", "set_memory", "search_chats", "read_chat", "open_chat", "deleted_chats",
    "save_shortcut", "shortcuts", "fix_word", "own_tools", "use_own_tool", "schedule_list", "board_show", "board_look", "board_focus", "board_pan", "board_zoom", "board_page_list",
    "board_page_new", "board_page_switch", "board_status", "open_board", "job_status", "job_cancel", "usage_status", "check_network", "switch_line", "background", "new_chat",
    "clipboard", "check_update", "standby", "open_settings", "get_settings", "set_voice", "set_speed", "set_silence_seconds", "set_end_by", "set_live_text",
    "set_wake_word", "set_notify", "set_keep_awake", "set_tts_engine", "set_read_aloud", "set_theme", "set_search", "set_font_size", "set_microphone",
    "set_speaker", "list_devices", "list_voices", "tts_ready", "provider_ready", "get_permissions", "set_permission", "set_transparent",
    "forget_allowed", "switch_model", "switch_provider", "persona_list", "persona_create", "persona_switch",
    # Claude Code's own (what its subagents call comes through the same hook)
    "Read", "Glob", "Grep", "WebFetch", "WebSearch", "TodoWrite", "ToolSearch", "WaitForMcpServers", "Agent", "Task", "SubagentHandback",
}
CHECKED = {"ask", "desktop_check", "brake", "point", "frontend_pid"}  # how the tool servers talk to the service: the first two look here themselves


def looks(tool: str, args: dict | None = None) -> bool:
    name, args = re.sub(r"^mcp__(?:voiceclaude|desktop)__", "", tool), args or {}
    if name == "Skill":  # ours are manuals; loading one of the user's own may run commands
        return str(args.get("skill") or "").startswith("voice-claude:")
    if name in LISTS:  # only the list
        return str(args.get("dry_run") or "").lower() in ("true", "1")
    if name == "minutes" and args.get("save_as"):
        return False
    return name in LOOKS and not args.get("isolation")  # a subagent of Claude Code's in a copy of the project: that makes one
