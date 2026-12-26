"""最近删除 (chat_bin.py): a conversation that was deleted is kept for 30 days with all that belongs to it, where nobody else looks, and is as it
was when it is brought back. Made-up conversations in a made-up home."""
from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import test_conversations as tcv, test_page as tp, test_task_runs as ttr, test_workbench as twb
from tests.test_conversations import until
from voiceclaude import chat_bin, files, native_api, past, paths, plan, projects, session_store, switchboard, task_runs
from voiceclaude.switchboard import Switchboard

DAY = 86400.0


class BinTests(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        for p in (mock.patch.object(paths, "HOME_DIR", self.tmp / "home"), mock.patch.object(files, "WAITS", (0.01,))):
            p.start()
            self.addCleanup(p.stop)

    def made(self, line_id, *said):
        """A conversation in which every sentence was written into a file."""
        s, f = session_store.SessionStore(line_id), self.tmp / f"{line_id}.txt"
        for words in said:
            t = s.begin_turn(words)
            existed, before = session_store.snapshot(f)
            f.write_text(words, "utf-8")
            s.record_file_diff(t["id"], str(f), before, words.encode(), existed=existed)
            s.finish_turn(t["id"], "好")
        s.context_file.write_text(f"what the model has of {line_id}", "utf-8")
        return s

    def kept(self, line_id, *said):
        return chat_bin.put(self.made(line_id, *said))

    def there(self, deleted=False):
        """Every file of the conversations that are there, or of the deleted ones."""
        d = session_store.sessions_dir()
        some = {p.relative_to(d): p.read_bytes() for p in d.rglob("*") if p.is_file()}
        return {p.as_posix(): b for p, b in some.items() if (p.parts[0] == "deleted") is deleted}

    def titles(self):
        return [r["title"] for r in chat_bin.listing()]

    def test_it_is_as_it_was(self):
        with mock.patch.object(session_store, "MAX_STORED_TURNS", 3):
            store = self.made("chat-1", "报价单", "二", "三", "四", "五")
        was, row = self.there(), session_store.list_all_sessions()[0]
        self.assertEqual({p.split(".", 1)[1].split("/")[0] for p in was}, {"json", "earlier.jsonl", "context.jsonl", "files"})
        self.assertTrue(past.search("报价单"))
        name = chat_bin.put(store)
        self.assertEqual((self.there(), session_store.list_all_sessions(), past.search("报价单"), past.read("chat-1")[0]), ({}, [], [], False))
        got, = chat_bin.listing()
        self.assertEqual((got["id"], got["title"], got["turn_count"], got["days"]), (name, "报价单", 5, 30))
        self.assertAlmostEqual(got["deleted_at"], time.time(), delta=60)
        self.assertEqual(chat_bin.back(name), "chat-1")
        self.assertEqual((self.there(), self.there(deleted=True), session_store.list_all_sessions()), (was, {}, [row]))
        self.assertEqual((chat_bin.listing(), chat_bin.back(name)), ([], ""))  # only once
        again = session_store.SessionStore("chat-1")
        self.assertTrue(again.rollback_turn(again.turns[-1]["id"], dry_run=False)["ok"])  # what the files were before is there too
        self.assertEqual((self.tmp / "chat-1.txt").read_text("utf-8"), "四")

    def test_one_with_nothing_in_it_is_just_gone(self):
        empty = session_store.SessionStore("chat-1")
        empty.set_meta(title="新对话")
        self.assertEqual([chat_bin.put(s) for s in (empty, session_store.SessionStore("nope"))], ["", ""])
        self.assertEqual((self.there(), self.there(deleted=True), chat_bin.listing()), ({}, {}, []))

    def test_a_file_in_use(self):
        """All of it goes, or nothing; and it comes back the same way."""
        store, real = self.made("chat-1", "报价单"), files.os.replace
        was = self.there()
        for end in (".files", ".context.jsonl", ".json"):
            held = mock.patch.object(files.os, "replace", lambda a, b, end=end: real(a, b) if not str(a).endswith("chat-1" + end) else self.held())
            with self.subTest(end), held, self.assertLogs(chat_bin.log, "WARNING"):
                self.assertIsNone(chat_bin.put(store))
            self.assertEqual((self.there(), list((session_store.sessions_dir() / "deleted").iterdir())), (was, []))
            store = session_store.SessionStore("chat-1")
            name = chat_bin.put(store)
            inside = self.there(deleted=True)
            with self.subTest(end, back=True), held, self.assertRaises(OSError):
                chat_bin.back(name)
            self.assertEqual((self.there(), self.there(deleted=True), self.titles()), ({}, inside, ["报价单"]))
            self.assertEqual((chat_bin.back(name), self.there()), ("chat-1", was))
            store = session_store.SessionStore("chat-1")

    def held(self):
        raise PermissionError(13, "in use")

    def test_there_is_another_one_in_its_place(self):
        """A project's conversation has always the same id."""
        first = self.kept("p-1", "旧的", "还是旧的")
        self.made("p-1", "新的")
        now = self.there()
        line_id = chat_bin.back(first)
        self.assertRegex(line_id, r"^chat-[0-9a-f]{8}$")
        self.assertLessEqual(now.items(), self.there().items())
        old = session_store.SessionStore(line_id)
        self.assertEqual((old.meta()["line_id"], [t["user"] for t in old.turns]), (line_id, ["旧的", "还是旧的"]))
        self.assertEqual({r["line_id"]: r["title"] for r in session_store.list_all_sessions()}, {line_id: "旧的", "p-1": "新的"})
        self.assertEqual(old.context_file.read_text("utf-8"), "what the model has of p-1")
        self.assertTrue(old._kept(old.turns[-1]["diffs"][0]["before_file"]))
        name = chat_bin.put(session_store.SessionStore("p-1"))
        self.assertNotEqual(chat_bin.back(name, {"p-1"}), "p-1")  # just opened, with nothing on the disk yet
        (session_store.sessions_dir() / "chat-9.files").mkdir()
        self.assertNotEqual(chat_bin.back(self.kept("chat-8", "八")), "chat-9")
        name = self.kept("chat-9", "九")
        (session_store.sessions_dir() / "chat-9.files").mkdir()  # what is left of another
        self.assertNotIn(chat_bin.back(name), ("chat-9", ""))

    def test_deleted_twice(self):
        first, second = self.kept("p-1", "旧的"), self.kept("p-1", "新的")
        self.assertEqual([(r["id"], r["title"]) for r in chat_bin.listing()], [(second, "新的"), (first, "旧的")])
        self.assertEqual((chat_bin.back(first), session_store.list_all_sessions()[0]["title"], self.titles()), ("p-1", "旧的", ["新的"]))

    def test_thirty_days(self):
        self.kept("chat-1", "一")
        now = time.time()
        for days, left in ((-400, 30), (0.5, 30), (1.5, 29), (29.5, 1), (30.01, None)):  # (the computer's clock was set back)
            with self.subTest(days), mock.patch.object(chat_bin.time, "time", lambda: now + days * DAY):
                chat_bin.forget_old()
                self.assertEqual([r["days"] for r in chat_bin.listing()], [left] if left else [])
        self.assertEqual(list((session_store.sessions_dir() / "deleted").iterdir()), [])

    def test_for_good(self):
        a, b, c = (self.kept(f"chat-{n}", n) for n in "一二三")
        outside = self.made("chat-4", "四")
        was = self.there()
        for name in ("", ".", "..", "../chat-4", "chat-4", a + "/..", a.upper()):
            self.assertEqual((chat_bin.drop(name), chat_bin.back(name)), (True, ""), name)  # there is none of that name
        self.assertEqual(self.titles(), ["三", "二", "一"])
        with mock.patch.object(files.shutil, "rmtree", side_effect=PermissionError(13, "in use")), self.assertLogs(chat_bin.log, "WARNING"):
            self.assertFalse(chat_bin.drop(b))
        self.assertTrue(chat_bin.drop(b))
        self.assertEqual((self.titles(), chat_bin.back(b)), (["三", "一"], ""))
        self.assertTrue(chat_bin.drop(None))
        self.assertEqual((self.there(deleted=True), self.there(), outside.turns[0]["user"]), ({}, was, "四"))

    def test_what_a_turn_that_is_ending_still_writes(self):
        store = self.made("chat-1", "一")
        t = store.begin_turn("二")
        chat_bin.put(store)
        was = self.there(deleted=True)
        store.record_file_diff(t["id"], str(self.tmp / "晚.txt"), None, b"late")
        store.finish_turn(t["id"], "太晚了")
        store.save()
        self.assertEqual((self.there(), self.there(deleted=True)), ({}, was))
        self.assertFalse((session_store.sessions_dir() / "chat-1.files").exists())

    def test_one_that_cannot_be_read_is_not_taken_for_an_empty_one(self):
        self.made("chat-1", "一")
        with mock.patch.object(files, "read_text", side_effect=PermissionError(13, "in use")), self.assertLogs(session_store.log, "WARNING"):
            store = session_store.SessionStore("chat-1")
        self.assertEqual(store.turns, [])
        self.assertTrue(chat_bin.put(store))
        self.assertEqual(self.titles(), ["一"])

    def test_what_was_not_saved_yet(self):
        store = self.made("chat-1", "一")
        with mock.patch.object(files, "write_json", side_effect=PermissionError(13, "in use")), self.assertLogs(session_store.log, "WARNING"):
            store.set_meta(title="新名字")
        self.assertTrue(chat_bin.put(store))
        self.assertEqual(self.titles(), ["新名字"])

    def test_what_else_lies_there(self):
        name = self.kept("chat-1", "一")
        d = session_store.sessions_dir() / "deleted"
        (d / "笔记.txt").write_text("x")
        (d / "我的").mkdir()
        (d / name / "chat-1.json").write_text("{", "utf-8")  # damaged
        self.assertEqual(chat_bin.listing(), [])
        with mock.patch.object(chat_bin.time, "time", lambda: 4e9):
            chat_bin.forget_old()
        self.assertTrue(chat_bin.drop(None))
        self.assertEqual(sorted(p.name for p in d.iterdir()), ["我的", "笔记.txt"])


class ServiceTests(tcv.Case):
    """In the service: what of it is kept, who can bring it back, and that nobody else sees it."""

    def setUp(self):
        self.patch(mock.patch.object(Switchboard, "_engine_for", return_value="claude"))  # what a line on a fake says it is
        super().setUp()

    def chat(self, *said, title="", cwd=""):
        lid = self.sb.create_chat(title=title, cwd=cwd or str(self.work))["line"]
        self.said(lid, *said)
        return lid

    def said(self, lid, *said):
        for words in said:
            self.sb.say(lid, words)
            self.sb.lines[lid].session.answers("好。")

    def deleted(self):
        return [c["title"] for c in self.sb.deleted_chats()["chats"]]

    def test_gone_and_back(self):
        a, b = self.chat("列个提纲", title="论文"), self.chat("在吗")
        turns = [dict(t) for t in self.sb.lines[a].store.turns]
        r = self.sb.delete_chat(a)
        self.assertEqual((r["ok"], bool(r["kept"])), (True, True))
        now = self.sb.list_chats()
        self.assertEqual(([c["line"] for c in now["chats"]], now["deleted"], self.deleted()), ([b], 1, ["论文"]))
        for path, d in (("read_chat", {"chat": a}), ("open_chat", {"chat": a}), ("export_chat", {"chat": a})):
            self.assertFalse(self.sb.control_request(b, path, d)["ok"], path)
        self.assertIn("没有找到", self.sb.control_request(b, "search_chats", {"words": "提纲"})["message"])
        self.assertFalse(self.sb.select_chat(a)["ok"])
        self.events.clear()
        got = self.sb.restore_chat(r["kept"])
        self.assertEqual((got["ok"], got["line"], got["message"], len(self.of("chats_changed"))), (True, a, "「论文」恢复了。", 1))
        now = self.sb.list_chats()
        self.assertEqual(({c["line"] for c in now["chats"]}, now["deleted"], self.sb.active_id), ({a, b}, 0, b))  # you stay where you are
        back = self.sb.select_chat(a)
        self.assertEqual((back["chat"]["title"], back["turns"]), ("论文", turns))
        self.assertEqual(self.sb.lines[a].session.resume, "s-" + a)  # the engine's own conversation goes on
        self.assertEqual(self.sb.restore_chat(r["kept"]), {"ok": False, "message": "「最近删除」里是空的。"})

    def test_what_the_model_still_has_to_hear(self):
        a = self.chat("改一下")
        self.sb.lines[a].pending_note = "（文件改回去了）"
        self.sb.delete_chat(a)
        self.sb.restore_chat()
        self.sb.select_chat(a)
        self.assertEqual(self.sb.lines[a].pending_note, "（文件改回去了）")

    def test_deleted_while_it_works(self):
        a = self.sb.create_chat()["line"]
        self.sb.say(a, "写一段")
        self.sb.lines[a].session.line.on_session("text", "说到一半")
        self.assertTrue(self.sb.delete_chat(a, force=True)["kept"])
        self.sb.restore_chat(open_it=True)
        t, = self.sb.lines[a].store.turns
        self.assertEqual((self.sb.active_id, t["user"], t["assistant"], t["status"]), (a, "写一段", "说到一半", "interrupted"))

    def test_nothing_was_said_in_it(self):
        a = self.sb.create_chat()["line"]
        self.chat("在吗")
        self.assertEqual((self.sb.delete_chat(a)["kept"], self.sb.list_chats()["deleted"]), ("", 0))

    def test_something_holds_on_to_it(self):
        a = self.chat("一")
        with mock.patch.object(chat_bin, "put", lambda store: None):
            self.assertEqual(self.sb.delete_chat(a)["message"], "没有删掉：文件正被占着，再试一次")
        r = self.sb.delete_chat(a)
        with mock.patch.object(chat_bin, "back", side_effect=PermissionError(13, "in use")), self.assertLogs(switchboard.log, "WARNING"):
            self.assertEqual(self.sb.restore_chat(r["kept"]), {"ok": False, "message": "没有恢复：文件正被占着，再试一次。"})
        with mock.patch.object(chat_bin, "back", return_value=""):  # somebody has just deleted it for good
            self.assertEqual(self.sb.restore_chat(r["kept"]), {"ok": False, "message": "「最近删除」里没有这个对话。"})
        with mock.patch.object(chat_bin, "drop", lambda which: False):
            self.assertFalse(self.sb.purge_chat(r["kept"])["ok"])
        self.assertTrue(self.sb.restore_chat(r["kept"])["ok"])

    def test_a_projects_own(self):
        """Its engine's conversation stands in lines.json: it goes, and comes back; and when there is a new one by then, it stays beside that."""
        self.sb.switch_to_project("Work")
        lid, key = self.sb.active_id, projects.norm_key(str(self.work))
        self.said(lid, "在吗")
        self.sb.rename_chat(lid, "旧的")
        lines = lambda: json.loads(paths.LINES_FILE.read_text("utf-8"))  # noqa: E731
        self.assertTrue(lid.startswith("p-"))
        self.sb._save_lines()
        self.assertEqual(lines()[key]["session_id"], "s-" + lid)
        self.sb.delete_chat(lid)
        self.assertEqual((lines(), self.deleted()), ({}, ["旧的"]))  # called what the list called it
        self.assertEqual(self.sb.restore_chat()["line"], lid)
        self.assertEqual((lines()[key]["session_id"], session_store.SessionStore(lid).data["session"]), ("s-" + lid, None))  # told in one place
        self.sb.switch_to_project("Work")
        self.assertEqual((self.sb.lines[lid].session.resume, [t["user"] for t in self.sb.lines[lid].store.turns]), ("s-" + lid, ["在吗"]))
        self.sb._close_line(self.sb.lines[lid], "test")  # closed, it is deleted with what belongs to it all the same
        self.sb.lines.pop(lid)
        self.sb.delete_chat(lid)
        self.assertEqual((lines(), self.deleted()), ({}, ["旧的"]))
        self.sb.switch_to_project("Work")
        self.assertEqual((self.sb.lines[lid].session.resume, self.sb.lines[lid].store.turns), ("", []))
        other = self.sb.restore_chat()["line"]  # nothing is on the disk of the new one yet
        self.assertRegex(other, "^chat-")
        self.said(lid, "新的")
        got = self.sb.select_chat(other)
        self.assertEqual((got["chat"]["title"], got["chat"]["cwd"], self.sb.lines[other].session.resume), ("旧的", str(self.work), "s-" + lid))
        self.assertEqual({c["line"]: c["title"] for c in self.sb.list_chats()["chats"]}, {lid: "新的", other: "旧的"})

    def test_a_project_that_is_not_there_any_more(self):
        """Its folder was moved away: what lines.json has goes all the same, or the next conversation there would go on from it."""
        self.sb.switch_to_project("Work")
        lid = self.sb.active_id
        self.said(lid, "旧的")
        self.sb._save_lines()
        self.sb._close_line(self.sb.lines.pop(lid), "test")
        self.sb.index = []
        store, saved = session_store.SessionStore(lid), json.loads(paths.LINES_FILE.read_text("utf-8"))
        store.set_meta(title="", provider="")  # as an older version left it
        next(iter(saved.values()))["provider"] = "kimi"
        paths.LINES_FILE.write_text(json.dumps(saved), "utf-8")
        self.assertTrue(self.sb.delete_chat(lid)["kept"])
        self.assertEqual(json.loads(paths.LINES_FILE.read_text("utf-8")), {})
        self.sb.restore_chat()
        got = self.sb.select_chat(lid)["chat"]
        self.assertEqual((self.sb.lines[lid].session.resume, len(self.sb.lines[lid].store.turns), got["title"], got["provider"]), ("s-" + lid, 1, "旧的", "kimi"))

    def test_nothing_of_another_project_goes(self):
        """What another project goes on from stays; and so does this one's own when it could not be deleted."""
        other = self.tmp / "other"
        other.mkdir()
        self.sb.index.append(projects.Project(key=projects.norm_key(str(other)), name="Other", display_name="Other", cwd=str(other), session_id=""))
        some = []
        for name in ("Work", "Other"):
            self.sb.switch_to_project(name)
            some.append(self.sb.active_id)
            self.said(some[-1], "在吗")
        self.sb._save_lines()
        for lid in some:
            self.sb._close_line(self.sb.lines.pop(lid), "test")
        self.sb.active_id = switchboard.MANAGER  # (the one in front is opened again when it could not be deleted)
        has = lambda: {r["session_id"] for r in json.loads(paths.LINES_FILE.read_text("utf-8")).values()}  # noqa: E731
        both = {"s-" + lid for lid in some}
        with mock.patch.object(chat_bin, "put", lambda store: None):
            self.assertFalse(self.sb.delete_chat(some[1])["ok"])
        self.assertEqual((len(both), has()), (2, both))
        self.sb.delete_chat(some[1])
        self.assertEqual((has(), self.sb.deleted_chats()["chats"][0]["cwd"]), ({"s-" + some[0]}, str(other)))
        self.sb.restore_chat()
        self.assertEqual(has(), both)

    def test_the_odd_jobs(self):
        """杂项 is always the same one: when there is a new one by then, the old one comes back beside it, in its folder."""
        lid = self.sb._ensure_scratch().id
        self.said(lid, "随手记一下")
        self.sb.delete_chat(lid)
        self.assertEqual(self.sb.restore_chat()["line"], lid)
        self.sb.delete_chat(lid)
        self.sb._ensure_scratch()
        got = self.sb.select_chat(self.sb.restore_chat()["line"])
        self.assertRegex(got["line"], "^chat-")
        self.assertEqual((got["chat"]["title"], got["chat"]["cwd"], got["chat"]["provider"]), ("随手记一下", str(paths.SCRATCH_DIR), "deepseek"))

    def test_asked_for_in_words(self):
        here, *some = self.chat("在吗", title="这里"), self.chat("一", title="报价单"), self.chat("二", title="报价单二"), self.chat("三", title="合同")
        tool = lambda restore="": self.sb.control_request(here, "deleted_chats", {"restore": restore})  # noqa: E731
        self.assertEqual(tool()["message"], "「最近删除」里是空的：删掉超过 30 天的已经没有了。")
        for lid in some:
            self.sb.delete_chat(lid)
        rows = tool()["message"].splitlines()
        self.assertEqual([r.split("」")[0] for r in rows[1:]], ["1. 「合同", "2. 「报价单二", "3. 「报价单"])
        self.assertRegex(rows[1], rf"说过 1 轮，\d+月\d+日删的，还留 30 天，文件夹 .+，id={some[2]}\.\d+$")
        self.assertNotIn("好。", tool()["message"])  # nothing of what was said
        for which, words in (("报价", "有几个对话都叫这个。"), ("发票", "「最近删除」里没有这个对话。")):
            r = tool(which)
            self.assertEqual((r["ok"], r["message"]), (False, words + "不给 restore 看有哪些，restore 写那里的 id。"))
        r = tool("报价单")
        self.assertEqual((r["ok"], r["message"]), (True, f"「报价单」恢复了。在列表里，chat={some[0]}。用户要过去看，就用 open_chat。"))
        self.assertEqual((self.deleted(), tool(rows[1].split("id=")[1])["ok"], self.deleted()), (["合同", "报价单二"], True, ["报价单二"]))
        self.assertTrue(plan.looks("mcp__voiceclaude__deleted_chats"))
        self.assertNotIn("deleted_chats", task_runs.ALONE)

    def test_by_voice(self):
        self.assertEqual(self.sb.phrase("restore_chat"), {"ok": True, "spoken": "「最近删除」里是空的。"})
        a, b, c = self.chat("一", title="甲"), self.chat("二", title="乙"), self.chat("三", title="丙")
        self.sb.delete_chat(a)
        self.sb.delete_chat(b)
        self.assertEqual((self.sb.phrase("restore_chat")["spoken"], self.sb.active_id), ("「乙」恢复了。", b))  # the latest, and you are in it
        self.assertEqual((self.sb.phrase("restore_chat")["spoken"], self.sb.active_id, self.deleted()), ("「甲」恢复了。", a, []))
        self.sb.delete_chat(c)
        with mock.patch.object(self.sb, "select_chat", lambda lid: {"ok": False, "message": "丙起不来：没有 key"}):
            self.assertEqual(self.sb.phrase("restore_chat")["spoken"], "「丙」恢复了，但是丙起不来：没有 key")

    def test_for_good(self):
        for n in "一二三":
            self.sb.delete_chat(self.chat(n))
        self.events.clear()
        self.assertTrue(self.sb.purge_chat(self.sb.deleted_chats()["chats"][0]["id"])["ok"])
        self.assertEqual((self.deleted(), len(self.of("chats_changed"))), (["二", "一"], 1))
        self.assertTrue(self.sb.purge_chat("")["ok"])  # none is called so: not all of them
        self.assertEqual(len(self.deleted()), 2)
        self.assertEqual((self.sb.purge_chat(None)["ok"], self.deleted()), (True, []))


class OwnEngineTests(tcv.Case):
    """With the real DeepSeek engine; only the vendor is scripted."""
    llm, call, write, turn = (getattr(tcv.NativeTests, k) for k in ("llm", "call", "write", "turn"))

    def setUp(self):
        self.script, self.payloads = [], []
        self.patch(mock.patch.object(native_api, "stream", self.llm))
        self.factory = lambda line, resume: tcv.Scripted(line, resume) if line.kind == switchboard.MANAGER else self.sb._claude_session(line, resume)
        super().setUp()
        self.line = self.sb.create_chat()["line"]

    def test_the_model_knows_what_was_said_and_files_go_back(self):
        self.answered()
        (self.work / "a.txt").write_text("原来的", "utf-8")
        self.turn("把它改了", self.write("a.txt", "新的"), "改好了。")
        kept = self.sb.delete_chat(self.line)["kept"]
        self.sb.create_chat()
        self.assertTrue(self.sb.restore_chat(kept)["ok"])
        self.sb.select_chat(self.line)
        self.turn("还记得吗", "记得。")
        sent = self.payloads[-1]["messages"]
        self.assertEqual([m["role"] for m in sent[1:]], ["user", "assistant", "tool", "assistant", "user"])  # word for word, not told in short
        self.assertIn("把它改了", sent[1]["content"])
        self.assertTrue(self.sb.roll_back_files(self.line)["ok"])
        self.assertEqual((self.work / "a.txt").read_text("utf-8"), "原来的")


class TaskTests(ttr.Case):
    def test_a_tasks_conversation(self):
        self.set()
        line = self.run_it("晴。")
        self.sb.delete_chat(line.id)
        self.sb.restore_chat()
        self.assertEqual(next(c for c in self.sb.list_chats()["chats"] if c["line"] == line.id)["task"], "1")
        self.assertEqual(self.run_it("雨。", at="2027-03-05 09:00").id, line.id)  # it goes on there
        self.sb.delete_chat(line.id)
        self.assertNotEqual(self.run_it("雪。", at="2027-03-06 09:00").id, line.id)  # begun without it by now
        self.sb.restore_chat()
        self.assertEqual({c["line"]: c["task"] for c in self.sb.list_chats()["chats"]}, {self.a: "", line.id: "", self.task().chat: "1"})


class WindowTests(twb.Case):
    """From the page through the window to the service, and back."""

    def deleted(self, line):
        r = self.page("chats/delete", {"line": line})
        self.assertTrue(r["ok"], r)
        return r["kept"]

    def bus(self, **want):
        self.assertTrue(until(lambda: all((self.page.of("chats") or [{}])[-1].get(k) == v for k, v in want.items())), (want, self.page.of("chats")[-1:]))

    def test_from_the_page(self):
        self.say("列个提纲").done()
        self.voice(busy=False)
        self.page("chats/rename", {"line": self.first, "title": "论文"})
        other = self.page("chats/new", {})["line"]
        self.page("chats/select", {"line": self.first})
        kept = self.deleted(self.first)
        st = self.page("state")
        self.assertEqual((st["active"], st["deleted"], [c["line"] for c in st["chats"]]), (other, 1, [other]))
        self.bus(deleted=1)
        got = self.page("deleted")
        self.assertEqual((got["days"], [(c["id"], c["title"], c["days"], c["cwd"]) for c in got["chats"]]), (30, [(kept, "论文", 30, str(self.work))]))
        back = self.page("chats/restore", {"id": kept, "open": True})  # 撤销: it was in front
        self.assertEqual((back["ok"], back["line"], [t["user"] for t in back["history"]["turns"]], self.ctrl.client.active), (True, self.first, ["列个提纲"], self.first))
        self.bus(deleted=0, active=self.first)
        self.page("chats/select", {"line": other})
        kept = self.deleted(self.first)
        self.assertEqual(self.page("chats/restore", {"id": kept}), {"ok": True, "line": self.first, "title": "论文", "message": "「论文」恢复了。"})
        self.assertEqual(self.ctrl.client.active, other)
        self.assertFalse(self.page("chats/restore", {"id": kept})["ok"])

    def test_the_model_brings_one_back(self):
        """What the page did not do itself: the list at the left has it all the same."""
        self.say("列个提纲").done()
        self.voice(busy=False)
        other = self.page("chats/new", {})["line"]
        kept = self.deleted(self.first)
        self.bus(deleted=1)
        self.assertTrue(self.sb.control_request(other, "deleted_chats", {"restore": kept})["ok"])
        self.bus(deleted=0)
        self.assertIn(self.first, [c["line"] for c in self.page.of("chats")[-1]["chats"]])

    def test_for_good(self):
        """All of them only when just that is said."""
        kept = []
        for _ in range(3):
            line = self.page("chats/new", {})["line"]
            self.say("你好").done()
            self.voice(busy=False)
            kept.append(self.deleted(line))
        left = lambda: [c["id"] for c in self.page("deleted")["chats"]]  # noqa: E731
        for d in ({}, {"id": ""}, {"every": "true"}, {"every": 1}, {"id": "nope"}):
            self.page("chats/purge", d)
        self.assertEqual(left(), kept[::-1])
        self.assertTrue(self.page("chats/purge", {"id": kept[1]})["ok"])
        self.assertEqual(left(), [kept[2], kept[0]])
        self.assertTrue(self.page("chats/purge", {"every": True})["ok"])
        self.assertEqual((left(), self.page("state")["deleted"]), ([], 0))


@unittest.skipUnless(tp.NODE, "no Node here")
class PageTests(unittest.TestCase):
    """The question before it, 撤销 after it, the row under the list, and the page 最近删除."""
    BEGIN = tp.WordTests.PRESS + """
        const chat = (line, title, more = {}) => ({ line, title, cwd: 'C:\\\\活\\\\论文', state: 'idle', turn_count: 2, updated_at: 1766600000, unread: 0, ...more });
        const gone = (id, title, more = {}) => ({ id, line_id: 'chat-' + id, title, cwd: 'C:\\\\活\\\\论文', deleted_at: 1766600000, days: 12, turn_count: 2, ...more });
        const soon = () => rest(5), body = () => $('pageBody'), dialog = () => ($('dialog').hidden ? null : [$('dialogPanel').querySelector('h3').textContent, $('dialogPanel').querySelector('p').textContent]);
        const answer = async (word) => { await press(word, $('dialogPanel')); await soon(); }, rows = () => body().children.map((r) => [r.querySelector('.what'), ...r.querySelectorAll('button')].map((e) => e.textContent || e.attrs['aria-label']).join(' | '));
        S.chats = [chat('l1', '论文'), chat('l2', '空的', { turn_count: 0 }), chat('l3', '忙的', { state: 'working', turn_count: 0 })];
        answers.state = () => ({ ok: true, ready: true, active: 'l1', chats: S.chats, deleted: S.deleted, asks: [], dialogs: [], jobs: [], reminders: [], attachments: [], tasks: {}, shortcuts: [], voice: {}, providers: { providers: [] } });
    """

    def test_the_question_and_the_way_back(self):
        r = tp.run(self.BEGIN + """
            out.asked = []; const remove = async (n, word) => { const going = removeChat(S.chats[n]); await soon(); out.asked.push(dialog()); await answer(word); await going; await soon(); };
            for (const n of [0, 1, 2]) await remove(n, '取消');
            out.none = of('chats/delete').length;
            answers['chats/delete'] = { ok: true, kept: 'l1.1' }; await remove(0, '删除'); out.sent = [of('chats/delete').pop()[1], notes()];
            answers['chats/restore'] = { ok: true, line: 'l1', history: { ok: true, line: 'l1', turns: [{ id: 't1', user: '列个提纲', assistant: '好。', status: 'ok' }] } };
            await press('撤销', $('toast')); await soon(); out.back = [of('chats/restore').pop()[1], S.turns.map((t) => t.said)];
            $('toast').replaceChildren(); await remove(2, '停下并删除'); out.other = of('chats/delete').pop()[1];
            await press('撤销', $('toast')); await soon(); out.stays = [of('chats/restore').pop()[1], S.active];
            $('toast').replaceChildren(); answers['chats/delete'] = { ok: true, kept: '' }; await remove(1, '删除'); out.empty = notes();
            answers['chats/delete'] = { ok: false, message: '没有删掉：文件正被占着，再试一次' }; await remove(0, '删除'); out.held = notes();""")
        self.assertEqual(r["asked"][:3], [["删除「论文」", "30 天内能从「最近删除」里恢复。"], ["删除「空的」", ""], ["删除「忙的」", "它还在做事，会一起停下。30 天内能从「最近删除」里恢复。"]])
        self.assertEqual((r["none"], r["sent"]), (0, [{"line": "l1", "force": False}, ["删除了「论文」 | 撤销"]]))
        self.assertEqual(r["back"], [{"id": "l1.1", "open": True}, ["列个提纲"]])
        self.assertEqual((r["other"], r["stays"]), ({"line": "l3", "force": True}, [{"id": "l1.1", "open": False}, "l1"]))
        self.assertEqual((r["empty"], r["held"]), ([], ["没有删掉：文件正被占着，再试一次"]))

    def test_under_the_list(self):
        r = tp.run(self.BEGIN + """
            const row = () => $('chats').querySelectorAll('.deleted').map((b) => b.textContent); drawChats(); out.none = row();
            onEvent('chats', { active: 'l1', chats: S.chats, deleted: 2 }); out.two = [row(), $('chats').lastChild.matches('.deleted')];
            answers.deleted = { ok: true, days: 30, chats: [gone('a', '报价单')] }; await $('chats').querySelector('.deleted').click(); await soon(); out.opens = [S.page, rows().length];
            const n = of('deleted').length; onEvent('chats', { active: 'l1', chats: S.chats, deleted: 1 }); await rest(250); out.same = of('deleted').length - n; // nothing moves under the mouse
            answers.deleted = { ok: true, days: 30, chats: [] }; onEvent('chats', { active: 'l1', chats: S.chats, deleted: 0 }); await rest(250); out.over = [row(), rows()];""")
        self.assertEqual(r, {"none": [], "two": [["最近删除 2"], True], "opens": ["deleted", 2], "same": 0, "over": [[], ["没有删掉的对话"]]})

    def test_the_page(self):
        r = tp.run(self.BEGIN + """
            const day = new Date(1766600000000).toLocaleDateString('zh-CN'), list = [gone('a', '报价单'), gone('b', '没有文件夹的', { cwd: '', days: 1 })];
            answers.deleted = () => ({ ok: true, days: 30, chats: list }); await openSettings('deleted'); await soon(); out.rows = rows().map((t) => t.replace(day, '那天'));
            answers['chats/restore'] = { ok: true, line: 'chat-a', message: '「报价单」恢复了。' }; list.shift(); await press('恢复', body()); await soon();
            out.back = [of('chats/restore').pop()[1], notes(), rows().length];
            answers['chats/select'] = { ok: true, line: 'chat-a', history: { ok: true, line: 'chat-a', turns: [] } }; await press('打开', $('toast')); await soon(); out.opened = [of('chats/select').pop()[1], S.page];
            await openSettings('deleted'); await soon(); out.asked = [];
            for (const [word, yes] of [['彻底删除', '彻底删除'], ['清空', '清空']]) for (const say of ['取消', yes]) {
              const n = of('chats/purge').length; press(word, body()); await soon(); out.asked.push(dialog()); await answer(say); out.asked.push(of('chats/purge').slice(n).map((a) => a[1]));
            }
            answers.deleted = { ok: false, message: '后台服务 15 秒没有回应' }; await drawPage(true); await soon(); out.fails = rows();""")
        self.assertEqual(r["rows"], ["2 个对话删除后留 30 天 | 清空", "报价单论文 · 那天 删除 · 还留 12 天 | 恢复 | 彻底删除", "没有文件夹的那天 删除 · 还留 1 天 | 恢复 | 彻底删除"])
        self.assertEqual(r["back"], [{"id": "a"}, ["「报价单」恢复了。 | 打开"], 2])
        self.assertEqual(r["opened"], [{"line": "chat-a"}, None])
        one, every = ["彻底删除「没有文件夹的」", "不能恢复。"], ["清空「最近删除」", "1 个对话都彻底删除，不能恢复。"]
        self.assertEqual(r["asked"], [one, [], one, [{"id": "b"}], every, [], every, [{"every": True}]])
        self.assertEqual(r["fails"], ["后台服务 15 秒没有回应"])


if __name__ == "__main__":
    unittest.main()
