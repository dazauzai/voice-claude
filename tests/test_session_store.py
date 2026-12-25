"""session_store.py: the conversation on disk, and a rollback that loses nobody's work."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import paths, session_store


class StoreCase(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        self.store = session_store.SessionStore("s1", path=self.tmp / "s" / "s1.json")

    def change(self, turn, name, after: bytes | None):
        """What the engine does: note the old bytes, write the new ones, record both."""
        p = self.tmp / name
        existed, before = session_store.snapshot(p)
        p.unlink() if after is None else p.write_bytes(after)
        return self.store.record_file_diff(turn["id"], str(p), before, after, existed=existed)

    def again(self):
        return session_store.SessionStore("s1", path=self.store.path)


class RollbackTests(StoreCase):
    def test_edit_create_delete_are_put_back_exactly(self):
        gbk = "一\r\n二\r\n".encode("gb18030")
        (self.tmp / "old.txt").write_bytes(gbk)
        folder = self.tmp / "旧" / "里"
        folder.mkdir(parents=True)
        for name in ("a.txt", "b.txt"):
            (folder / name).write_bytes(b"keep me")
        t = self.store.begin_turn("改")
        self.assertEqual(self.change(t, "old.txt", b"new")["action"], "edit")
        self.assertEqual(self.change(t, "new.txt", b"x")["action"], "create")
        for name in ("a.txt", "b.txt"):
            self.assertEqual(self.change(t, f"旧/里/{name}", None)["action"], "delete")
        folder.rmdir()  # and somebody took the folders away after that
        folder.parent.rmdir()
        r = self.again().rollback_turn(t["id"])
        self.assertTrue(r["ok"], r)
        self.assertEqual((self.tmp / "old.txt").read_bytes(), gbk)
        self.assertEqual([p.read_bytes() for p in folder.iterdir()], [b"keep me"] * 2)
        self.assertFalse((self.tmp / "new.txt").exists())

    def test_a_dry_run_changes_nothing(self):
        (self.tmp / "a.txt").write_bytes(b"1")
        t = self.store.begin_turn("改")
        self.change(t, "a.txt", b"2")
        self.assertTrue(self.store.rollback_turn(t["id"], dry_run=True)["ok"])
        self.assertEqual((self.tmp / "a.txt").read_bytes(), b"2")

    def test_a_change_is_kept_with_the_call_that_made_it(self):
        t = self.store.begin_turn("改")
        self.assertEqual(self.change(t, "a.txt", b"1")["call"], "")
        for call, name in (("c1", "a.txt"), ("c2", "b.txt")):
            self.store.record_tool_call(t["id"], tool_id=call, name="run_shell", arguments={"command": "…"})
            self.change(t, name, b"2")
            self.store.record_tool_call(t["id"], tool_id=call, name="run_shell", arguments={}, output="好了")
        self.assertEqual([(d["call"], Path(d["path"]).name) for d in self.again().turns[0]["diffs"]],
                         [("", "a.txt"), ("c1", "a.txt"), ("c2", "b.txt")])

    def test_a_binary_file_that_was_there_is_never_deleted(self):
        (self.tmp / "p.bin").write_bytes(b"\x00\x01old")
        t = self.store.begin_turn("改")
        self.assertEqual(self.change(t, "p.bin", b"\x00new")["action"], "edit")
        self.store.rollback_turn(t["id"])
        self.assertEqual((self.tmp / "p.bin").read_bytes(), b"\x00\x01old")

    def test_a_file_too_large_to_keep_is_left_alone(self):
        p = self.tmp / "big.txt"
        p.write_bytes(b"after")
        t = self.store.begin_turn("改")
        self.store.record_file_diff(t["id"], str(p), None, b"after", existed=True)
        r = self.store.rollback_turn(t["id"])
        self.assertFalse(r["ok"])
        self.assertEqual((r["skipped"], p.read_bytes()), ([str(p)], b"after"))

    def test_what_somebody_changed_since_is_left_alone(self):
        (self.tmp / "a.txt").write_bytes(b"1")
        t = self.store.begin_turn("改")
        self.change(t, "a.txt", b"2")
        self.change(t, "b.txt", b"made")
        (self.tmp / "a.txt").write_bytes(b"the user's own")
        (self.tmp / "b.txt").write_bytes(b"the user's too")
        r = self.store.rollback_turn(t["id"])
        self.assertFalse(r["ok"])
        self.assertEqual(len(r["changed"]), 2)
        self.assertIn("后来又被改过", r["message"])
        self.assertEqual((self.tmp / "a.txt").read_bytes(), b"the user's own")
        self.assertTrue((self.tmp / "b.txt").exists())

    def test_several_turns_go_back_to_before_the_first(self):
        (self.tmp / "a.txt").write_bytes(b"0")
        ids = []
        for i in (1, 2, 3):
            t = self.store.begin_turn(f"第 {i} 次")
            ids.append(t["id"])
            self.change(t, "a.txt", str(i).encode())
        self.store.rollback(ids[1:])
        self.assertEqual((self.tmp / "a.txt").read_bytes(), b"1")

    def test_a_large_new_file_where_one_was_deleted_is_left_alone(self):
        (self.tmp / "data.csv").write_bytes(b"old")
        t = self.store.begin_turn("删掉")
        self.change(t, "data.csv", None)
        with mock.patch.object(session_store, "MAX_SNAPSHOT_BYTES", 10):
            (self.tmp / "data.csv").write_bytes(b"new " * 10)  # too large to keep a copy of
            r = self.store.rollback_turn(t["id"])
        self.assertEqual((r["ok"], len(r["changed"])), (False, 1), r)
        self.assertEqual((self.tmp / "data.csv").read_bytes(), b"new " * 10)

    def test_further_back_after_the_last_turn_was_put_back(self):
        (self.tmp / "a.txt").write_bytes(b"0")
        (self.tmp / "b.txt").write_bytes(b"0")
        ids = []
        for v in (b"1", b"2"):
            t = self.store.begin_turn("改")
            ids.append(t["id"])
            self.change(t, "a.txt", v)
            self.change(t, "b.txt", v)
        (self.tmp / "b.txt").write_bytes(b"mine")
        self.assertTrue(self.store.rollback_turn()["ok"])  # a is at 1 again, b was changed by somebody
        self.assertEqual(((self.tmp / "a.txt").read_bytes(), (self.tmp / "b.txt").read_bytes()), (b"1", b"mine"))
        store = self.again()
        r = store.rollback(ids)
        self.assertEqual(((self.tmp / "a.txt").read_bytes(), (self.tmp / "b.txt").read_bytes()), (b"0", b"mine"), r)
        self.assertEqual([Path(p).name for p in r["changed"]], ["b.txt"])

    def test_a_full_disk_leaves_the_file_as_it_is(self):
        p = self.tmp / "a.txt"
        p.write_bytes(b"old" * 100)
        t = self.store.begin_turn("改")
        self.change(t, "a.txt", b"new" * 100)
        real = Path.write_bytes

        def full(path, data):
            if path == p and data[:3] == b"old" and p.read_bytes()[:3] == b"new" and not full.done:
                full.done = True
                real(path, data[:10])
                raise OSError(28, "No space left on device")
            return real(path, data)
        full.done = False
        with mock.patch.object(Path, "write_bytes", full):
            r = self.store.rollback_turn(t["id"])
        self.assertEqual((full.done, r["ok"], len(r["skipped"])), (True, False, 1))
        self.assertEqual(p.read_bytes(), b"new" * 100)

    def test_without_an_id_the_latest_changes_not_yet_put_back(self):
        for i in (1, 2):
            self.change(self.store.begin_turn("改"), f"{i}.txt", b"x")
        self.store.begin_turn("只是问问")
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual([p.name for p in self.tmp.glob("*.txt")], ["1.txt"])
        self.assertTrue(self.store.rollback_turn()["ok"])
        self.assertEqual(list(self.tmp.glob("*.txt")), [])
        self.assertFalse(self.store.rollback_turn()["ok"])

    def test_records_of_the_first_version_still_work(self):
        p = self.tmp / "a.txt"
        p.write_bytes(b"new")
        self.store.path.parent.mkdir(exist_ok=True)
        self.store.path.write_text(json.dumps({"line_id": "s1", "version": 1, "turns": [
            {"id": "t1", "user": "改", "assistant": "好", "tools": [], "diffs": [
                {"id": "d1", "path": str(p), "action": "edit", "before": "old", "after": "new", "diff": ""}]}]}), "utf-8")
        self.assertTrue(self.again().rollback_turn("t1")["ok"])
        self.assertEqual(p.read_bytes(), b"old")


class ConversationTests(StoreCase):
    def turn(self, user, reply, status="ok"):
        t = self.store.begin_turn(user)
        self.store.finish_turn(t["id"], reply, status)
        return t["id"]

    def test_it_is_all_there_after_a_restart(self):
        t = self.store.begin_turn("你好\n第二行", provider="deepseek", turn_id="t-abc")
        rec = self.store.record_tool_call(t["id"], tool_id="c1", name="read_file", arguments={"path": "a"}, running=True)
        self.assertTrue(rec["running"])  # the page shows it as such when it is loaded anew
        self.store.record_tool_call(t["id"], tool_id="c1", name="read_file", arguments={"path": "a"}, output="内容", duration_ms=5)
        self.assertNotIn("running", rec)
        self.store.finish_turn(t["id"], "好")
        s = self.again()
        self.assertEqual(s.meta()["title"], "你好")
        self.assertEqual([x["output"] for x in s.turns[0]["tools"]], ["内容"])
        self.assertEqual(s.export_chat_messages(), [{"role": "user", "content": "你好\n第二行"}, {"role": "assistant", "content": "好"}])

    def test_a_turn_cut_off_by_a_crash_is_kept_and_marked(self):
        self.store.begin_turn("做到一半")
        s = self.again()
        self.assertEqual(s.turns[0]["status"], "interrupted")
        self.assertIn("没有答完", s.export_chat_messages()[1]["content"])

    def test_what_was_spent_stays(self):
        a, b = self.store.begin_turn("一")["id"], self.store.begin_turn("二")["id"]
        self.assertEqual(self.store.note_used(a, {"input": 5}, None, 0.2), 0.2)
        self.assertEqual(self.store.note_used(b, {"input": 7}, 0.01, None), 0.2)  # a dollar price is not added to the yuan
        self.assertEqual(self.store.note_used("gone", {"input": 9}, None, 0.05), 0.25)
        self.store.truncate_before(b)
        self.store.save()
        again = self.again()
        self.assertEqual((again.spent_cny, [t["used"]["chat_cny"] for t in again.turns]), (0.25, [0.2]))

    def test_a_part_of_what_was_spent_is_not_said(self):
        self.store.begin_turn("以前", provider="deepseek", turn_id="t0")
        self.store.finish_turn("t0", "好")  # paid before anybody counted
        self.store.begin_turn("现在", provider="deepseek", turn_id="t1")
        self.assertEqual(self.store.note_used("t1", {"input": 5}, None, 0.05), 0)
        self.assertEqual((self.again().spent_cny, self.store.turns[-1]["used"]["cost_cny"]), (0, 0.05))
        for provider, status in (("claude", "ok"), ("deepseek", "error")):  # nothing was paid in yuan
            s = session_store.SessionStore("s2", path=self.store.path.with_name(f"{provider}.json"))
            s.begin_turn("以前", provider=provider, turn_id="t0")
            s.finish_turn("t0", "好", status=status)
            self.assertEqual(s.note_used("t1", {"input": 5}, None, 0.05), 0.05)

    def test_what_is_noted_later_does_not_bring_it_to_the_top(self):
        self.turn("一", "好")
        self.store.data["updated_at"] = 1000.0
        self.store.note_used("", {"input": 5}, None, 0.2)
        self.assertEqual(self.store.meta()["updated_at"], 1000.0)

    def test_work_that_stopped_for_your_words(self):
        self.store.begin_turn("做三件事", turn_id="t1")
        self.store.finish_turn("t1", "", goes_on=True)
        self.assertTrue(self.store.unfinished())
        self.assertEqual(self.store.export_chat_messages()[1]["content"], "（做到这里用户说了下一句，剩下的还没做）")
        self.store.begin_turn("用红色", turn_id="t2")
        self.store.finish_turn("t2", "", status="error")
        self.assertTrue(self.store.unfinished())  # it did not go through
        self.store.begin_turn("用红色", turn_id="t3")
        self.store.finish_turn("t3", "好了")
        self.assertFalse(self.store.unfinished())

    def test_starting_over_keeps_the_words_to_read_only(self):
        self.turn("以前", "好")
        self.store.start_over()
        self.turn("现在", "好")
        self.assertEqual(len(self.store.turns), 2)
        self.assertEqual([m["content"] for m in self.store.export_chat_messages()], ["现在", "好"])

    def test_starting_over_in_the_middle_of_a_work(self):
        def begins(words, goes_on=False):
            t = self.store.begin_turn(words)
            self.store.record_tool_call(t["id"], name="todo_write", arguments={"now": "", "todos": [{"text": words, "state": "todo"}]})
            self.store.finish_turn(t["id"], "", goes_on=goes_on)
            return t["id"]
        one = begins("周三的", goes_on=True)
        self.assertEqual((self.store.unfinished(), self.store.steps()["todos"][0]["text"]), (True, "周三的"))
        self.store.start_over()
        self.assertEqual((self.store.unfinished(), self.store.steps(), self.store.handed_on()), (False, {}, []))
        begins("周四的", goes_on=True)
        two = begins("改一下")
        self.store.start_over()
        three = begins("周五的")
        self.assertEqual([t["user"] for t in self.store.known()], ["周五的"])
        self.store.truncate_before(three)
        self.store = self.again()
        self.store.truncate_before(two)  # back to before it started over: it goes on from there
        self.assertEqual(([t["user"] for t in self.store.known()], self.store.unfinished()), (["周四的"], True))
        self.store.truncate_before(self.store.turns[-1]["id"])
        self.assertEqual([t["id"] for t in self.store.known()], [one])

    def test_rewinding_drops_the_rest_and_its_file_copies(self):
        self.turn("一", "1")
        t = self.store.begin_turn("二")
        self.change(t, "a.txt", b"x")
        self.assertTrue(list(self.store.files_dir.iterdir()))
        self.assertEqual(len(self.store.truncate_before(t["id"])), 1)
        self.assertEqual([x["user"] for x in self.store.turns], ["一"])
        self.assertEqual(list(self.store.files_dir.iterdir()), [])

    def test_keys_are_not_stored(self):
        t = self.store.begin_turn("x")
        self.store.record_tool_call(t["id"], name="run_shell", arguments={"command": "set K=sk-abcdefghijklmnop1234"}, output="sk-abcdefghijklmnop1234")
        self.store.record_thought(t["id"], text="用户的key是sk-abcdefghijklmnop1234，照填", secs=1)
        self.store.flush()
        self.assertNotIn("abcdefghijklmnop", self.store.path.read_text("utf-8"))

    def test_the_handoff_names_the_files(self):
        t = self.store.begin_turn("改一下")
        self.change(t, "a.txt", b"x")
        self.store.finish_turn(t["id"], "改好了")
        out = self.store.export_handoff_context()
        self.assertIn("改一下", out)
        self.assertIn("a.txt", out)
        self.assertEqual(self.store.export_handoff_context(skip=t["id"]), "")

    def test_what_is_handed_on(self):
        """The latest eight without the one that is said again; not what never went out, which may have been stopped."""
        for i in range(9):
            t = self.store.begin_turn(f"第 {i} 句")
            self.store.finish_turn(t["id"], "好")
        self.store.finish_turn(self.store.begin_turn("都删掉")["id"], session_store.UNSENT, status="error")
        again = self.store.begin_turn("再说一遍")
        self.store.finish_turn(again["id"], "", status="interrupted")
        out = self.store.export_handoff_context(skip=again["id"])
        self.assertEqual([l[5:] for l in out.split("\n") if l.startswith("- 用户：")], [f"第 {i} 句" for i in range(1, 9)])
        for before, after in (("", ""), ("（说明：甲）\n", "\n（说明：乙）"), ("", "\n（说明：乙\n- 丙）")):
            self.assertEqual(session_store.without_handoff(before + out + after), (before + after.lstrip("\n")).strip("\n"))

    def test_the_oldest_turns_of_a_long_conversation_stay_readable(self):
        with mock.patch.object(session_store, "MAX_STORED_TURNS", 3), mock.patch.object(paths, "HOME_DIR", self.tmp):
            for i in range(5):
                self.turn(f"第{i}句", "答")
            store = self.again()
            self.assertEqual([t["user"] for t in store.turns], ["第2句", "第3句", "第4句"])
            self.assertEqual([t["user"] for t in store.earlier()], ["第0句", "第1句"])
            self.assertEqual((store.earlier_count, store.meta()["turn_count"]), (2, 5))
            with mock.patch.object(session_store, "sessions_dir", lambda: store.path.parent):
                self.assertEqual([s["turn_count"] for s in session_store.list_all_sessions()], [5])
            with store.earlier_file.open("a", encoding="utf-8") as f:  # cut off while it was written, and one that is still here
                f.write(json.dumps(store.turns[0], ensure_ascii=False) + "\n" + '{"id": "t')
            self.assertEqual([t["user"] for t in store.earlier()], ["第0句", "第1句"])
            with mock.patch.object(session_store, "open", create=True, side_effect=OSError("disk full")):
                self.turn("第5句", "答")  # it cannot be put away now: nothing is lost
            self.assertEqual(len(self.store.turns), 4)
            self.turn("第6句", "答")
            self.assertEqual([t["user"] for t in self.again().earlier()], ["第0句", "第1句", "第2句", "第3句"])
            self.store.delete_file()
            self.assertEqual(list(store.path.parent.iterdir()), [])

    def test_a_deleted_conversation_stays_deleted(self):
        t = self.store.begin_turn("x")
        self.change(t, "a.txt", b"x")
        self.store.delete_file()
        self.store.finish_turn(t["id"], "太晚了")
        self.store.save()
        self.assertEqual(list(self.store.path.parent.iterdir()), [])

    def test_a_file_in_use_does_not_stop_the_conversation(self):
        """Windows does not replace a file somebody reads: the next save writes what this one could not."""
        t = self.store.begin_turn("一")
        with mock.patch.object(session_store.files, "WAITS", (0.01,)):
            with mock.patch.object(session_store.files.os, "replace", side_effect=PermissionError(13, "in use")):
                self.store.finish_turn(t["id"], "答一")
                self.assertEqual(self.store.record_file_diff(t["id"], str(self.tmp / "a.txt"), "旧", "新")["before_file"], "")
                self.assertFalse(self.store.set_meta(title="新名字"))
            self.assertEqual(self.again().turns[0]["status"], "interrupted")  # as it was at the start of the turn
        self.store.flush()
        after = self.again()
        self.assertEqual((after.turns[0]["assistant"], after.data["title"]), ("答一", "新名字"))

    def test_a_file_that_cannot_be_read_is_never_written_over(self):
        self.store.finish_turn(self.store.begin_turn("一")["id"], "答一")
        with mock.patch.object(session_store.files, "read_text", side_effect=PermissionError(13, "in use")):
            blind = self.again()
        blind.finish_turn(blind.begin_turn("二")["id"], "答二")
        self.assertEqual((len(blind.turns), [t["user"] for t in self.again().turns]), (1, ["一"]))

    def test_something_else_in_the_file_is_kept_aside_too(self):
        self.store.begin_turn("一")
        self.store.path.write_text('["mine"]', "utf-8")
        self.assertEqual(self.again().turns, [])
        self.assertEqual(self.store.path.with_suffix(".broken").read_text("utf-8"), '["mine"]')

    def test_half_an_emoji_is_written_down(self):
        self.store.begin_turn("窗口 \ud83d")
        self.assertEqual(self.again().turns[0]["user"], "窗口 ?")

    def test_an_unreadable_file_is_kept_aside(self):
        self.store.path.parent.mkdir(exist_ok=True)
        self.store.path.write_text("{broken", "utf-8")
        self.assertEqual(self.again().turns, [])
        self.assertTrue(self.store.path.with_suffix(".broken").exists())


if __name__ == "__main__":
    unittest.main()
