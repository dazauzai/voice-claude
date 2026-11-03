"""The pet's mind, table-tested: tool names -> kinds, a burst of tools -> one steady phase, the layers' events, the
decider's priorities, the words, the bubble's geometry. No window."""
import os
import tempfile
import unittest

os.environ["VOICECLAUDE_HOME"] = tempfile.mkdtemp()
os.environ["VOICECLAUDE_TESTING"] = "1"

from voiceclaude import pet_state as ps  # noqa: E402


class ToolKindTests(unittest.TestCase):
    def test_table(self):
        for name, kind in {"Read": "reading", "Grep": "reading", "Glob": "reading", "Edit": "writing", "Write": "writing",
                           "MultiEdit": "writing", "Bash": "running", "PowerShell": "running", "WebSearch": "browsing",
                           "WebFetch": "browsing", "mcp__Claude_Browser__navigate": "browsing",
                           "mcp__desktop__click": "desktop", "mcp__computer-use__screenshot": "desktop",
                           "Agent": "other", "mcp__voiceclaude__set_voice": "other", "": "other"}.items():
            self.assertEqual(ps.tool_kind(name), kind, name)


class ToolPhaseTests(unittest.TestCase):
    def test_the_first_tool_sets_the_phase_at_once(self):
        p = ps.ToolPhase()
        self.assertEqual(p.feed("Read", 0.0), "reading")

    def test_a_burst_does_not_flicker(self):
        """Read → Grep → Bash → Read → Edit → Bash within two seconds: she stays on reading."""
        p = ps.ToolPhase()
        seen = [p.feed(n, t) for n, t in [("Read", 0.0), ("Grep", 0.3), ("Bash", 0.6), ("Read", 0.9), ("Edit", 1.2), ("Bash", 1.5)]]
        self.assertEqual(set(seen), {"reading"})

    def test_another_kind_twice_in_a_row_takes_over_after_the_hold(self):
        p = ps.ToolPhase()
        p.feed("Read", 0.0)
        self.assertEqual(p.feed("Bash", 2.0), "reading")
        self.assertEqual(p.feed("Bash", 2.5), "running")
        self.assertEqual(p.current(3.0), "running")

    def test_a_single_long_command_takes_over_by_time(self):
        p = ps.ToolPhase()
        p.feed("Read", 0.0)
        p.feed("Bash", 1.0)
        self.assertEqual(p.current(2.0), "reading", "not yet: the hold")
        self.assertEqual(p.current(3.1), "running", "latest for 2 s")

    def test_the_hold_delays_the_switch(self):
        p = ps.ToolPhase()
        p.feed("Read", 0.0)
        p.feed("Bash", 0.2)
        self.assertEqual(p.feed("Bash", 0.4), "reading", "two in a row, but the hold is not over")
        self.assertEqual(p.current(1.6), "running")

    def test_a_desktop_tool_takes_over_at_once(self):
        p = ps.ToolPhase()
        p.feed("Read", 0.0)
        self.assertEqual(p.feed("mcp__desktop__click", 0.1), "desktop")

    def test_reset(self):
        p = ps.ToolPhase()
        p.feed("Read", 0.0)
        p.reset()
        self.assertEqual(p.current(5.0), "")


class LayerTests(unittest.TestCase):
    def test_status_words_move_the_layers(self):
        L = ps.Layers()
        L.status("在听…", 0)
        self.assertTrue(L.mic)
        L.status("思考中…", 1)
        self.assertEqual(L.task, "thinking")
        L.status("正在跑命令…", 2)
        self.assertEqual(L.task, "thinking", "tool words are ignored: tool events drive the tool layer")
        L.status("等你回答", 3)
        self.assertEqual(L.task, "question", "the fallback when no ask event came")
        L.status("后台服务断开", 4)
        self.assertEqual(L.task, "error")
        L.status("空闲", 5)
        self.assertEqual((L.task, L.mic), ("idle", False))

    def test_ask_kinds(self):
        L = ps.Layers()
        L.ask("approve", 0)
        self.assertEqual(L.task, "approval")
        L.status("等你回答", 0)
        self.assertEqual(L.task, "approval", "the status word does not downgrade an approval to a question")
        L.ask("question", 1)
        self.assertEqual(L.task, "question")

    def test_tools_then_text_then_done(self):
        L = ps.Layers()
        L.status("思考中…", 0)
        self.assertEqual(L.tool("Read", 1), "reading")
        self.assertEqual(L.task, "tool_running")
        L.text(2)
        self.assertEqual(L.task, "thinking", "reply text: the tools are over, it is answering")
        self.assertEqual(L.tools.current(2), "", "and the phase is forgotten")
        L.done("ok", 3)
        self.assertEqual(L.task, "done")
        L.settle(3.5)
        self.assertEqual(L.task, "done")
        L.settle(4.6)
        self.assertEqual(L.task, "idle")

    def test_error_and_pat_end_by_themselves(self):
        L = ps.Layers()
        L.done("error", 0)
        L.pat(0)
        L.settle(1.3)
        self.assertEqual(L.temp, "")
        self.assertEqual(L.task, "error")
        L.settle(1.6)
        self.assertEqual(L.task, "idle")

    def test_voice(self):
        L = ps.Layers()
        self.assertEqual(L.voice, "silent")
        L.status("在听…", 0)
        self.assertEqual(L.voice, "listening")
        L.speak(True)
        self.assertEqual(L.voice, "speaking")
        L.speak(False)
        self.assertEqual(L.voice, "listening", "speaking over, it is still listening")

    def test_stale(self):
        L = ps.Layers()
        L.tool("Bash", 0)
        self.assertFalse(L.stale(100))
        self.assertTrue(L.stale(121))
        L.tool("Bash", 121)
        self.assertFalse(L.stale(122), "an event makes it fresh again")


class DecideTests(unittest.TestCase):
    def look(self, now=0.0, **events):
        L = ps.Layers()
        for name, arg in events.items():
            getattr(L, name)(*arg) if isinstance(arg, tuple) else getattr(L, name)(arg, now)
        return L, ps.decide(L, now)

    def test_idle(self):
        _, k = self.look()
        self.assertEqual((k.face, k.motion, k.marker), ("idle", "idle", ""))

    def test_listening_is_a_face_only_when_nothing_else_is_on(self):
        _, k = self.look(status="在听…")
        self.assertEqual(k.face, "listening")
        L = ps.Layers()
        L.status("在听…", 0)
        L.status("思考中…", 0)
        self.assertEqual(ps.decide(L, 0).face, "thinking")

    def test_speaking_picks_the_motion_not_the_face(self):
        """Running a command while reading out: sleeves up, nodding."""
        L = ps.Layers()
        L.tool("Bash", 0)
        L.speak(True)
        k = ps.decide(L, 0)
        self.assertEqual((k.face, k.motion), ("running", "speak"))
        L.speak(False)
        self.assertEqual(ps.decide(L, 0).motion, "work")

    def test_an_approval_during_a_tool_keeps_the_marker_red(self):
        L = ps.Layers()
        L.tool("Bash", 0)
        L.ask("approve", 1)
        k = ps.decide(L, 1)
        self.assertEqual((k.face, k.marker), ("approval", "red"))
        L.ask("question", 2)
        self.assertEqual(ps.decide(L, 2).marker, "amber")

    def test_priorities(self):
        L = ps.Layers()
        L.done("error", 0)
        self.assertEqual(ps.decide(L, 0).face, "error")
        L.pat(0)
        self.assertEqual(ps.decide(L, 0).face, "patted", "a pat lies over everything")
        L.carry(True)
        self.assertEqual(ps.decide(L, 0).face, "carried")
        L.carry(False)
        L.settle(2)
        L.done("ok", 2)
        self.assertEqual(ps.decide(L, 2).face, "done")

    def test_tool_faces_and_the_other_kind(self):
        L = ps.Layers()
        L.tool("Agent", 0)
        self.assertEqual(ps.decide(L, 0).face, "thinking", "an unknown kind of work has no face of its own")
        L.set_task("idle", 1)
        L.tool("WebSearch", 1)
        self.assertEqual(ps.decide(L, 1).face, "browsing")

    def test_a_stale_tool_goes_back_to_thinking(self):
        L = ps.Layers()
        L.tool("Bash", 0)
        self.assertEqual(ps.decide(L, 60).face, "running")
        k = ps.decide(L, 130)
        self.assertEqual((k.face, k.stale), ("thinking", True))


class WordTests(unittest.TestCase):
    def test_status(self):
        L = ps.Layers()
        self.assertEqual(ps.status_words(L, 0), "桌宠在家 · 闲着")
        L.tool("Bash", 0)
        L.speak(True)
        L.space = "target"
        self.assertEqual(ps.status_words(L, 0), "桌宠在它的光标旁 · 在跑命令 · 在说话")
        L.speak(False)
        L.ask("approve", 1)
        L.status("在听…", 1)
        L.space = "card"
        self.assertEqual(ps.status_words(L, 1), "桌宠在卡片旁 · 等你授权 · 在听你说")
        self.assertEqual(ps.status_words(L, 1, shown=False), "桌宠收起了")

    def test_ask_words(self):
        self.assertEqual(ps.ask_words("要我打开记事本吗？", "approve"), "要我打开记事本吗？　说「可以」或「不行」")
        self.assertEqual(ps.ask_words("叫什么名字？\n", "question"), "叫什么名字？　直接说答案")


class BubbleTests(unittest.TestCase):
    def test_wrap(self):
        self.assertEqual(ps.wrap("短"), "短")
        self.assertEqual(ps.wrap("一" * 40), "一" * 36 + "\n" + "一" * 4)
        cut = ps.wrap("一" * 100)
        self.assertEqual(cut.count("\n"), 1)
        self.assertTrue(cut.endswith("…"))
        self.assertEqual(len(cut.split("\n")[1]), 36)

    def test_above_the_head_centred(self):
        self.assertEqual(ps.bubble_place((500, 400, 200, 250), (300, 60), (0, 0, 1920, 1040)), (450, 336))

    def test_below_the_feet_at_the_top(self):
        self.assertEqual(ps.bubble_place((500, 10, 200, 250), (300, 60), (0, 0, 1920, 1040)), (450, 264))

    def test_away_from_the_target(self):
        x, _ = ps.bubble_place((500, 400, 200, 250), (300, 60), (0, 0, 1920, 1040), avoid=(480, 390))
        self.assertEqual(x, 600, "the target is on her left: the bubble goes right")
        x, _ = ps.bubble_place((500, 400, 200, 250), (300, 60), (0, 0, 1920, 1040), avoid=(760, 390))
        self.assertEqual(x, 300)

    def test_inside_the_work_area(self):
        self.assertEqual(ps.bubble_place((1800, 900, 200, 250), (300, 60), (0, 0, 1920, 1040)), (1620, 836))
        self.assertEqual(ps.bubble_place((0, 900, 200, 250), (300, 60), (0, 0, 1920, 1040))[0], 0)
        _, y = ps.bubble_place((0, 1000, 200, 250), (300, 60), (0, 0, 1920, 1040))
        self.assertEqual(y, 936, "feet below the work area: still not over the taskbar")


if __name__ == "__main__":
    unittest.main()
