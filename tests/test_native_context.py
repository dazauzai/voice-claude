"""native_context.py: what the model was given stays, word for word, over restarts and accidents; what grows too long is cut
where nothing breaks."""
from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from voiceclaude import files, native_context as nc

GONE = "（没有了）"


def user(text):
    return {"role": "user", "content": text}


def says(text, *calls, **more):
    m = {"role": "assistant", "content": text, **more}
    return {**m, "tool_calls": [{"id": c, "type": "function", "function": {"name": "read_file", "arguments": '{"path": "a"}'}} for c in calls]} if calls else m


def result(call, text="内容"):
    return {"role": "tool", "tool_call_id": call, "content": text}


def picture(call=""):
    parts = [{"type": "text", "text": "图："}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]
    return {"role": "tool", "tool_call_id": call, "content": parts} if call else {"role": "user", "content": parts}


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.file = Path(t.name) / "c.context.jsonl"

    def context(self, *turns):
        """turns: (id, message, message, ...)"""
        ctx = nc.Context(self.file, "deepseek")
        for turn, *messages in turns:
            for m in messages:
                ctx.add(turn, m)
        return ctx

    def sound(self, ctx):
        """The shape every vendor asks for: each call is followed by its result, and there is no result without a call."""
        open_calls = []
        for m in ctx.messages:
            if m["role"] == "tool":
                self.assertIn(m["tool_call_id"], open_calls)
                open_calls.remove(m["tool_call_id"])
            else:
                self.assertEqual(open_calls, [])
                open_calls = [c["id"] for c in m.get("tool_calls") or []]
        self.assertEqual(open_calls, [])


class DiskTests(Case):
    def test_it_comes_back_word_for_word(self):
        ctx = self.context(("t1", user("看 a"), says("", "c1", reasoning_content="想"), result("c1"), picture("c2"), says("好")), ("t2", user("然后呢")))
        back = nc.Context.load(self.file, "deepseek")
        self.assertEqual((back.items, back.summed), (ctx.items, ""))
        back.add("t2", says("没了"))
        self.assertEqual(nc.Context.load(self.file, "deepseek").items, ctx.items + [("t2", says("没了"))])

    def test_not_for_another_vendor_nor_from_nowhere(self):
        self.context(("t1", user("一")))
        self.assertIsNone(nc.Context.load(self.file, "kimi"))
        self.assertIsNone(nc.Context.load(self.file.with_name("none"), "deepseek"))
        for junk in (b"", b"\n\n", b"[1]\n", b"\xff\xfe\n"):
            self.file.write_bytes(junk)
            self.assertIsNone(nc.Context.load(self.file, "deepseek"), junk)

    def test_the_program_went_away_in_the_middle_of_a_call(self):
        self.context(("t1", user("跑"), says("", "c1", "c2"), result("c1")))
        back = nc.Context.load(self.file, "deepseek")
        self.sound(back)
        self.assertIn("不知道有没有执行完", back.messages[-1]["content"])

    def test_a_file_that_ends_in_the_middle_of_a_line(self):
        ctx = self.context(("t1", user("一"), says("二"), user("三"), says("四")))
        raw = self.file.read_bytes()
        for k in range(raw.index(b"\n") + 1, len(raw)):
            self.file.write_bytes(raw[:k])
            back = nc.Context.load(self.file, "deepseek")
            self.assertEqual(back.items, ctx.items[:len(back.items)])
            back.add("t2", user("五"))  # nothing is written behind half a line
            self.assertEqual(nc.Context.load(self.file, "deepseek").items, back.items)

    def test_a_full_disk_does_not_end_the_conversation(self):
        ctx = self.context(("t1", user("一")))
        with mock.patch("builtins.open", side_effect=OSError("no room")), mock.patch.object(files, "write", side_effect=OSError("no room")):
            ctx.add("t1", says("二"))
            ctx.add("t2", user("三"))
        ctx.add("t2", says("四"))
        self.assertEqual([m["content"] for m in ctx.messages], ["一", "二", "三", "四"])
        self.assertEqual(nc.Context.load(self.file, "deepseek").items, ctx.items)  # all of it, once there was room

    def test_a_key_is_not_written_down(self):
        with mock.patch.object(nc.session_store, "hide_keys", lambda s: s.replace("sk-secret", "sk-…")):
            ctx = self.context(("t1", user("sk-secret")))
        self.assertNotIn(b"sk-secret", self.file.read_bytes())
        key = "sk-0123456789abcdef0123456789"
        call = {"id": "c1", "type": "function", "function": {"name": "write_file", "arguments": json.dumps({"content": f"KEY=\n{key}\n\t{key}"})}}
        self.context(("t1", user(f"我的 key：\n{key}"), {**says("好\r\n" + key), "tool_calls": [call]}, result("c1", f"\t{key}")))
        self.assertNotIn(key.encode(), self.file.read_bytes())  # at the beginning of a line too
        self.assertEqual(ctx.messages[0]["content"], "sk-secret")

    def test_a_session_that_starts_anew_goes_on_with_it_and_the_old_one_is_silent(self):
        old = self.context(("t1", user("跑"), says("", "c1")))
        new = old.again()
        old.add("t1", result("c1", "晚了"))
        old.save()
        self.sound(new)
        self.assertEqual((new.messages[-1]["content"], len(old.items)), (nc.STOPPED, 2))
        self.assertEqual(nc.Context.load(self.file, "deepseek").items, new.items)


class ShapeTests(Case):
    def test_turns_taken_back(self):
        ctx = self.context(("t1", user("一"), says("好")), ("q1", user("记一条"), says("记了")), ("t2", user("二"), says("", "c1"), result("c1")), ("t3", user("三")))
        self.assertFalse(ctx.cut(["t9"]))
        self.assertTrue(ctx.cut(["t2", "t3"]))
        self.assertEqual(ctx.turns, ["t1", "t1", "q1", "q1"])
        self.assertEqual(nc.Context.load(self.file, "deepseek").turns, ctx.turns)

    def test_results_the_vendor_does_not_take_give_way(self):
        ctx = self.context(("t1", user("查"), says("我查一下。", "c0"), result("c0", "早先的"), says("", "c1", "c2"), result("c1"), picture("c2")))
        back = ctx.withdraw(GONE)
        self.assertEqual([m["content"] for m in ctx.messages], ["查", "我查一下。", "早先的", "", GONE, GONE])
        self.sound(ctx)
        self.assertIsNone(ctx.withdraw(GONE))  # nothing else is new
        back()
        self.assertEqual(ctx.messages[4], result("c1", GONE))  # they stay out

    def test_before_a_new_sentence_it_is_the_last_answer(self):
        ctx = self.context(("t1", user("一"), says("不收的回答", reasoning_content="想")), ("t2", user("二")))
        back = ctx.withdraw(GONE)
        self.assertEqual(ctx.messages, [user("一"), says(GONE), user("二")])
        back()
        self.assertEqual(ctx.messages[1], says("不收的回答", reasoning_content="想"))
        self.assertIsNone(nc.Context(None, "", [("t1", user("一"))]).withdraw(GONE))  # the user's own words are not touched

    def test_what_was_refused_leaves(self):
        ctx = self.context(("t1", user("一"), says("好")), ("t2", user("不收的话")))
        self.assertTrue(ctx.refuse("t2"))
        self.assertEqual(ctx.messages, [user("一"), says("好")])
        ctx = self.context(("t2", user("查"), says("", "c1"), result("c1", "收了的"), says("", "c2"), result("c2", "不收的")))
        self.assertFalse(ctx.refuse("t2"))  # what was done before stays known
        self.assertEqual(ctx.messages, [user("查"), says("", "c1"), result("c1", "收了的")])

    def test_only_the_latest_pictures_stay(self):
        ctx = self.context(("t1", user("看"), says("", "c1", "c2", "c3"), picture("c1"), picture("c2"), picture("c3"), picture(), says("红的")))
        self.assertEqual(ctx.pictures(), 4)
        ctx.blind(keep=2)
        self.assertEqual((ctx.pictures(), ctx.messages[2]["content"][:2]), (2, "图："))
        ctx.blind()
        self.assertEqual((ctx.pictures(), nc.Context.load(self.file, "deepseek").items), (0, ctx.items))
        self.sound(ctx)


class LongTests(Case):
    def long(self, turns=12, words=800):
        return self.context(*[(f"t{i}", user(f"第 {i} 件事"), says("", f"c{i}"), result(f"c{i}", "字" * words), says(f"第 {i} 件办好了")) for i in range(turns)])

    def test_the_seam_is_never_between_a_call_and_its_result(self):
        ctx = self.long()
        for keep in range(0, ctx.size() + 500, 130):
            at = ctx.seam(keep)
            self.assertLess(at, len(ctx.items))
            self.assertNotEqual(ctx.items[at][1]["role"], "tool")
            self.sound(nc.Context(None, "", ctx.items[at:]))
            if at:
                kept = sum(nc.weight(m) for _, m in ctx.items[at:])
                self.assertTrue(kept <= keep or at >= len(ctx.items) - 4, (keep, kept))

    def test_a_summary_takes_the_place_of_the_older_part(self):
        ctx = self.long()
        at = ctx.seam(1000)
        latest = ctx.items[at:]
        ctx.replace_before(at, "摘要")
        self.assertEqual(ctx.items, [("", user("摘要")), *latest])
        back = nc.Context.load(self.file, "deepseek")
        self.assertEqual((back.items, back.summed), (ctx.items, latest[0][0] if latest[0][1]["role"] != "user" else ctx.summed))
        self.sound(ctx)

    def test_a_summary_alone_is_not_summed_up_again(self):
        ctx = nc.Context(None, "", [("", user("摘要")), ("t1", says("", "c1")), ("t1", result("c1", "字" * 9000))], "t1")
        self.assertEqual(ctx.seam(100), 0)

    def test_without_one_the_oldest_goes_first(self):
        ctx = self.long(turns=30)
        ctx.items.insert(0, ("", user("摘要")))
        limit = ctx.size() // 2
        self.assertTrue(ctx.trim(limit))
        self.assertLessEqual(ctx.size(), int(limit * nc.TRIM_TO) + 1)
        self.assertEqual((ctx.items[0], ctx.items[-4:]), (("", user("摘要")), self.long(turns=30).items[-4:]))
        self.sound(ctx)
        self.assertFalse(ctx.trim(limit))

    def test_every_call_has_a_result_also_behind_a_picture(self):
        """Three calls, the first gave a picture, and then it was stopped."""
        told = (user("看三张"), says("", "c1", "c2", "c3"), result("c1"), picture())
        ctx = self.context(("t1", *told))
        ctx.settle("没有执行")
        self.assertEqual([m.get("tool_call_id") or m["role"] for m in ctx.messages], ["user", "assistant", "c1", "c2", "c3", "user"])
        self.sound(ctx)
        self.assertEqual(nc.Context.load(self.file, "deepseek").items, ctx.items)
        before = list(ctx.items)
        ctx.settle("没有执行")
        self.assertEqual(ctx.items, before)
        self.context(("t1", *told), ("t2", user("接着"), says("", "d1")))  # as an earlier version left it
        ctx = nc.Context.load(self.file, "deepseek")
        self.sound(ctx)
        self.assertEqual([m["tool_call_id"] for m in ctx.messages if m.get("content") == nc.WENT_AWAY], ["c2", "c3", "d1"])

    def test_and_after_a_summary_that_ended_in_the_middle_of_a_turn(self):
        ctx = self.long()
        at = next(i for i, (_, m) in enumerate(ctx.items) if m.get("tool_calls"))
        ctx.replace_before(at, "摘要")
        self.assertTrue(ctx.trim(ctx.size() - 1))
        self.assertEqual(ctx.messages[0], user("摘要"))
        self.sound(ctx)

    def test_the_turn_at_work_keeps_its_latest_results(self):
        ctx = self.context(("t1", user("做一件大事"), *[m for i in range(12) for m in (says("", f"c{i}"), result(f"c{i}", f"{i} " + "字" * 5000))], says("快好了")))
        self.assertTrue(ctx.trim(20_000))
        texts = [m["content"] for m in ctx.messages if m["role"] == "tool"]
        self.assertTrue(all("已省略" in t for t in texts[:6]))
        self.assertTrue(all(len(t) > 5000 for t in texts[-4:]))
        self.assertEqual(ctx.messages[0], user("做一件大事"))
        self.sound(ctx)

    def test_how_much_it_weighs(self):
        self.assertEqual((nc.tokens("字" * 1000), nc.tokens("a" * 1000), nc.tokens("")), (600, 300, 0))
        self.assertGreater(nc.weight(picture("c1")), nc.IMAGE_TOKENS)
        self.assertGreater(nc.weight(says("好", "c1", reasoning_content="想" * 100)), 60)


if __name__ == "__main__":
    unittest.main()
