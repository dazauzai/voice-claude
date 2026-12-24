"""todos.py: the list of steps a model keeps, out of the calls of every engine; what the user is told of it."""
from __future__ import annotations

import unittest

from voiceclaude import todos


def plan(*rows):
    return todos.read("todo_write", {"todos": [{"content": t, "status": s} for t, s in rows]})


def turn(*lists, status="ok", assistant="好了。", **more):
    return {"status": status, "assistant": assistant, "tools": [{"name": "read_file", "input": {"path": "a"}}] + [{"name": "todo_write", "input": p} for p in lists], **more}


class ReadTests(unittest.TestCase):
    def test_every_engine_writes_it_its_own_way(self):
        want = {"now": "第 2 步，共 3 步：画图", "todos": [{"text": "读表", "state": "done"}, {"text": "画图", "state": "doing"}, {"text": "写结论", "state": "todo"}]}
        self.assertEqual(plan(("读表", "completed"), ("画图", "in_progress"), ("写结论", "pending")), want)
        self.assertEqual(todos.read("TodoWrite", {"todos": [{"content": "读表", "status": "completed", "activeForm": "正在读表"}, {"content": "画图", "status": "in_progress"},
                                                            {"content": "写结论", "status": "pending"}]}), want)
        self.assertEqual(todos.read("update_plan", {"plan": [{"step": "读表", "status": "completed"}, {"step": "画图", "status": "inProgress"}, {"step": "写结论", "status": "pending"}]}), want)
        self.assertEqual(todos.read("todo_write", want), want)  # as it is kept
        for name, args in (("edit_file", {"todos": []}), ("todo_write", {}), ("todo_write", {"todos": "读表"}), ("todo_write", None), ("mcp__x__todo_write", {"todos": []})):
            self.assertIsNone(todos.read(name, args), (name, args))

    def test_what_makes_no_sense_does_not_stop_it(self):
        got = todos.read("todo_write", {"todos": ["读 表\n格", {"content": ""}, None, 7, {"title": "x" * 300, "status": 3}, {"content": "丢掉", "status": "Cancelled"}]})
        self.assertEqual([(t["text"][:5], t["state"]) for t in got["todos"]], [("读 表 格", "todo"), ("7", "todo"), ("xxxxx", "todo"), ("丢掉", "dropped")])
        self.assertEqual(len(got["todos"][2]["text"]), 120)
        self.assertEqual(todos.read("todo_write", {"todos": []}), {"now": "", "todos": []})
        self.assertEqual(len(todos.read("todo_write", {"todos": ["步"] * 500})["todos"]), todos.MOST)

    def test_where_it_is_in_words(self):
        for rows, now in (((("甲", "pending"), ("乙", "pending")), "分成 2 步"), ((("甲", "completed"), ("乙", "pending")), "做完 1 步，共 2 步"),
                          ((("甲", "completed"), ("乙", "completed")), "2 步都做完了"), ((("甲", "cancelled"), ("乙", "in_progress"), ("丙", "pending")), "第 1 步，共 2 步：乙"),
                          ((("甲", "cancelled"),), "不做了")):
            self.assertEqual(plan(*rows)["now"], now)
        self.assertEqual(todos.aloud(plan(("甲", "in_progress"), *((c, "pending") for c in "乙丙丁戊"))), "第 1 步，共 5 步：甲。后面是乙、丙、丁，还有 1 步。")
        self.assertEqual(todos.aloud(plan(("甲", "in_progress"))), "第 1 步，共 1 步：甲。")

    def test_what_the_model_hears_back(self):
        self.assertEqual(todos.told(plan(("甲", "completed"), ("乙", "in_progress"))), "记下了。现在做：乙")
        self.assertEqual(todos.told(plan(("甲", "completed"), ("乙", "pending"))), "记下了。还没做的：乙")
        self.assertIn("都做完了", todos.told(plan(("甲", "completed"))))
        self.assertEqual({todos.told(plan(*rows)) for rows in ((("甲", "completed"), ("乙", "cancelled")), (("甲", "cancelled"),), ())}, {"记下了。"})
        many = todos.read("todo_write", {"todos": [{"content": f"第{i}个", "status": "completed" if i < 41 else "pending"} for i in range(60)]})
        self.assertEqual(many["now"], "做完 41 步，共 60 步")
        self.assertTrue(todos.told(many).endswith("第50个 等 19 步"), todos.told(many))


class WhereTests(unittest.TestCase):
    half = plan(("甲", "completed"), ("乙", "in_progress"), ("丙", "pending"))
    last = plan(("甲", "completed"), ("乙", "in_progress"))
    over = plan(("甲", "completed"), ("乙", "completed"))

    def test_the_latest_one_of_the_latest_turn(self):
        self.assertEqual(todos.at([]), {})
        self.assertEqual(todos.at([turn()]), {})
        self.assertEqual(todos.at([turn(self.half, self.last, status="running")]), self.last)
        self.assertEqual(todos.at([turn(self.over, status="running")]), self.over)  # until the turn is over
        self.assertEqual(todos.at([turn(self.half, self.over)]), {})
        self.assertEqual(todos.at([turn(todos.read("todo_write", {"todos": []}), status="running")]), {})

    def test_what_is_left_stays_for_the_next_turn_and_goes_when_that_does_not_touch_it(self):
        for status in ("ok", "interrupted", "error"):
            self.assertEqual(todos.at([turn(self.half, status=status)]), self.half)
        self.assertEqual(todos.at([turn(self.half), turn(status="running")]), self.half)
        self.assertEqual(todos.at([turn(self.half), turn(self.last, status="running")]), self.last)
        self.assertEqual(todos.at([turn(self.half), turn()]), {})
        self.assertEqual(todos.at([turn(self.half), turn(), turn(status="running")]), {})

    def test_words_said_meanwhile_and_failures_do_not_end_the_work(self):
        on, failed, now = {"goes_on": True}, turn(status="error"), turn(status="running")
        for turns in ([turn(self.half, **on), turn(**on), now], [turn(self.half, **on), turn(**on), turn()], [turn(self.half, **on), turn(**on), turn(**on), now],
                      [turn(self.half, **on), failed], [turn(self.half, **on), failed, now], [turn(self.half, **on), failed, failed, turn()], [turn(self.half), failed, now]):
            self.assertEqual(todos.at(turns), self.half, turns)
        self.assertEqual(todos.at([turn(self.half, **on), turn(), turn()]), {})
        self.assertEqual(todos.at([turn(self.last, **on), turn()]), {})  # it ended well after your words
        self.assertEqual(todos.at([turn(self.last, **on), now]), self.last)
        self.assertEqual(todos.at([turn(self.last, **on), failed]), self.last)
        self.assertEqual(todos.at([turn(self.last), failed]), {})  # over before another sentence failed

    def test_the_step_it_was_at_is_done_when_it_ended_well(self):
        self.assertEqual(todos.at([turn(self.last)]), {})
        for more in ({"status": "interrupted"}, {"status": "error"}, {"goes_on": True}, {"assistant": "这样行吗？"}):
            self.assertEqual(todos.at([turn(self.last, **more)]), self.last, more)


if __name__ == "__main__":
    unittest.main()
