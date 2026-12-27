# 窗口和后台服务之间的协议

整体结构见 [architecture.md](architecture.md)。这是两个进程之间的约定：**后台服务**（`voiceclaude/daemon.py`）和**窗口**（工作台 `voiceclaude/workbench.py`，或小窗口 `voiceclaude/app.py`）。窗口只通过 `voiceclaude/client.py` 里的 `DaemonClient` 和后台服务说话，不直接碰线路、模型进程或工具服务器。工作台自己的网页和窗口进程之间另有一套请求，见[第 9 节](#9-工作台的网页)。

一条**线路**就是一个对话。编号：`manager`（总机）、`scratch`（杂项）、`chat-xxxxxxxx`（工作台里新建的对话）、`p-xxxxxxxx`（一个项目，由文件夹算出来）。

## 1. 怎么连

- 后台服务启动后把 `{"port", "pid", "born", "token", "control_port", "board_token", "protocol", "started"}` 写进 `~/.voice-claude/daemon.json`。`born` 是 Windows 记的进程启动时刻：Windows 关机时文件会留下，下次登录后同一个 `pid` 可能是别的程序，对不上就当没有。同一个数据文件夹只跑一个后台服务，后来的自己退出。
- `DaemonClient.connect(start_if_missing=True)`：读这个文件，连 `127.0.0.1:port`，第一行发 `{"hello": token, "role": "frontend", "pid": 窗口的进程号, "markdown": bool, "by_alarm": bool}`。文件不存在或连不上，就脱离启动后台服务（`pythonw -m voiceclaude.daemon`，没有终端、独立进程组），等它写好文件再连。
- `markdown`：真 = 回答写给人看（列表、表格、代码块），假 = 写给人听（短句，不用符号）。以后改用 `answer_style`。
- 同一时间只允许一个窗口连着；新连接会把旧的挤掉（旧的收到 `bye`）。`by_alarm` 为真（定时任务到点前自己开的窗口）时不挤：已经有窗口连着，就回 `{"ok": false}`，它自己关掉。
- 连接是一条 TCP 长连接，UTF-8，一行一个 JSON。窗口发**命令**（带 `id`，后台一定回一行同 `id` 的应答；`id` 和 `cmd` 归这条线自己用，命令和应答里的内容不能叫这两个名字），后台随时推**事件**（带 `event`，没有 `id`）。

## 2. `DaemonClient`（窗口用的全部命令）

```python
from voiceclaude.client import DaemonClient

client = DaemonClient(on_event)          # on_event(kind: str, data: dict)，在客户端自己的事件线程上按顺序调用；里面可以调 client 的命令
info = client.connect()                  # {"protocol", "daemon": {...}} 加上 status() 的全部内容
client.active                            # 正在前面的线路，随 'line' 事件自动更新
client.close()                           # 只断开连接；后台服务和线路继续活着（退出时先 shutdown）

# 说话
client.say(line, text, turn="", heard="") # 把用户的一句话发给一条线；turn = 窗口给这一轮起的编号，应答里的 "turn" 是实际用的；heard = 用嘴说的那句识别成了什么，和 text 一起存着
client.interrupt(line)                   # 打断这条线正在答的这一轮
client.plan(line, on)                    # 先出方案：开着时这条线只能看，改动都会被拒绝，直到用户同意方案；message = 还在后台跑的任务，没有就空着
client.words_wait(line, turn)            # 窗口里有话等着这一轮结束（turn 为空 = 没有了），见第 6 节
client.stop_all()                        # 所有线路的当前一轮和工具一起停（脱离运行的后台任务不停）
client.stop_job(id)                      # 停掉一个后台任务（用户自己点的，不再问）
client.answer(request, yes, text="", always=False, picked=None)   # 回答一个 'ask'：yes；拒绝时附带的话、提问类的回答放 text；always = 点了「都允许」；picked = 选了第几个（从 0 数）
client.phrase(key)                       # 窗口听出的固定说法（第 5 节）；返回 {"ok", "spoken": 要念的话}
client.reply(request, result)            # 回应一个 'request' 事件（第 4 节）

# 对话
client.list_chats()                      # {"active", "chats": [一项一个对话，最近用过的在前], "deleted": 「最近删除」里有几个}；不含总机
client.create_chat(title="", cwd="", provider="", alone=False)   # 新建并切过去；cwd 空 = 默认文件夹；alone = 没有 AI 也开，只做程序自己会做的（录音转成文字）；返回 {"line", "chat", "turns"}
client.select_chat(line, alone=False)    # 切过去（没开着就打开）；返回 {"line", "chat", "turns"}
client.chat_history(line, earlier=False) # 只看，不切换也不打开；最近 120 轮在 "turns"，更早的有 "earlier" 轮（earlier=True 只取它们）；正在答的那一轮已经说出的话在 "reply"，正在想的在 "thinking"（secs = 轮到它有几秒了，在想时还有 id、text、at、after，见 thoughts），没做完的步骤在 "todos"，录音正转到哪在 "progress"，现在记着用户的哪些事在 "remembered"；程序自己做的、没有模型参与的一轮有 "own"
client.search_chats(words)               # 在所有对话里找，新的在前：{"chats": [{"line", "title", "cwd", "updated_at", "hits": [{"turn", "at", "who": "you"/"answer"/"file", "text", …}], "more": 还有几处}], "cut": 更早的没有列出}；几个词都要有
client.export_chat(line, path="")        # 存成 .docx / .md / .txt，返回 "path"；path 空 = 在那个对话的文件夹里起个新名字
client.save_shortcut(name, text, was="") # 存一条常用语；was = 它原来的名字，空 = 新的一条（重名就不存）
client.drop_shortcut(name)
client.save_word(heard, means, was="")   # 记一个认错的词，或改一个（was = 它原来的 heard）；heard == means = 这个词不改
client.drop_word(heard, means="", before=None)   # 配置文件 [replacements] 里的去不掉，记成「不改」。means、before 照 `word` 事件给：刚记的那次撤销，原来记着什么就恢复什么
client.learn_words(heard, text, back="") # 听成 heard 的话，用户改成 text 再发出去：从里面学。back = 放回输入框时的样子，那时已经是对的不再学
client.fix_words(line, turn, text)       # 「改错字」：存着的那句话换成 text（返回 "text"），从里面学，下一句话前面告诉模型
client.rename_chat(line, title)
client.delete_chat(line, force=False)    # 放进「最近删除」，返回 "kept" = 在那里的 id（没说过话的直接删掉，"kept" 是空的）。正在做事时不删，返回 "busy": True；force=True 照删
client.deleted_chats()                   # 「最近删除」：{"days": 留几天, "chats": [{"id", "title", "cwd", "deleted_at", "days": 还留几天, "turn_count", …}]}，刚删的在前
client.restore_chat(which)               # 恢复一个：它的 id，或者只有一个这样叫的名字，空 = 最近删的；返回 "line"、"title"、"message"。原来的编号有别的对话在用，就换一个新的。不切过去
client.purge_chat(which="", every=False) # 彻底删除一个；every=True 是全部
client.switch(line)                      # 换到一条开着的线（窗口的线路列表用）
client.rewind(line="", turn=None, steps=1)          # 撤回到一句话之前（5b）
client.session_diffs(line="", limit=10)  # 这个对话改过的文件：每项 path、action、name、diff、told（哪几格、哪几个字，同 `diff` 事件，没有就是空的）、yours（同 `diff` 事件）、turn_id、rolled_back
client.rollback_diffs(line="", turn_id="", what="") # 把一轮改的、移动的、删掉的文件改回去；不给 turn_id = 最近一次还没改回的，
                                         # what="edits" 只找改过内容的，"moves" 只看最后一次移动、改名、删除，"deleted" 只把删掉的拿回来
client.delivered(line, turn, n)          # 这一轮交付单（`note`）上第 n 个文件现在在哪："path"；窗口自己打开。不在了、在回收站里，"ok" 为假，"message" 说明
client.board_of(line)                    # 这条线的白板：{"project": 打开白板页要给的编号, "name"}

# 状态和设置
client.status()                          # {"active", "access", "transparent", "lines": [...], "jobs": [...], "unread": n}
client.usage()                           # 用量（5c）
client.spoke(line, provider, chars, cny) # 用要花钱的声音给这个对话念了多少字、多少元（5c）
client.service_settings()                # {"permissions": {键: ask/allow/deny}, "transparent", "search", "allowed": 前面那个对话里点过的「都允许」, "allowed_in": 它的名字, "memory": {"on", "list": [{"text", "folder"（空 = 哪里都算）, "at"}]}, "words": 认错的词，同事件 words, "awake": {"on": 干活时电脑不自动睡眠, "why": 现在为了什么没睡，空 = 可以睡}}
client.remember(text, instead_of="")     # 设置页里添一条记忆，或改一条（instead_of = 原来那条的原话）
client.forget(what)                      # 去掉一条：原话，或其中几个字
client.set_memory(on)
client.set_keep_awake(on)                # 干活时电脑不自动睡眠；随后发 awake 事件
client.set_permission(name, value)       # 在窗口里点的，不再问
client.tasks()                           # 定时任务：{"more": "还有 1 个这一版读不懂……"（没有就空）, "closed": voice-claude 关着的时候也做, "startup": 开机启动项有什么问题（没有就空）, "tasks": [{"task": 编号, "title", "what", "when": "每天上午9点", "next": 下一次的说法, "at": 它的时间（0 = 没有了）, "state": 正在做 / 等你回答 / 为什么还没开始, "last": 上次怎样, "bad": 上次没成, "cny": 上次花的钱, "on", "running", "remind": 只是提醒, "once": 只做一次, "line": 它的对话（空 = 还没做过）, "unseen"}]}，看过就不再算没看过的失败
client.task(task, do)                    # do：on / off / now / skip（跳过下一次）/ delete；提醒的「知道了」是 seen；task 写 ""，closed_on / closed_off = 关着的时候也做 / 不做，应答里 "problem" 为真 = 改了，但开机启动项有问题（见 message）
client.forget_allowed(what="", line="")  # 收回「都允许」：what = 其中一项的 what，空 = 全部
client.set_search_provider(provider)     # auto / bing_cn / baidu / parallel / bocha
client.own(do, **字段)                    # 自己加的技能和 MCP 工具，do 见下表
client.answer_style(markdown)            # 回答写给人看还是写给人听；开着的线路从下一句起照新的来
client.persona_switch(name)
client.shutdown(jobs="ask", lines_confirmed=False)   # 关掉后台服务（6a）
```

`client.own(do, …)`：看过的东西有一个编号 `look`，装的就是看过的那一份。只留最近看过的 5 份，更早的编号回 `ok: false`。

| do | 给什么 | 返回什么 |
|---|---|---|
| `list` | | `policy`：「权限」里「使用自己加的工具」是 ask / allow / deny；`skills`：`name`、`description`、`from`（来源）、`at`、`on`、`problem`、`changed`（装好以后被改过）；`tools`：`name`、`from`、`at`、`on`、`ask`（用之前问）、`problem`、`count`（几个工具）、`line`（命令或网址）、`keys`（有没有 key） |
| `look` | `text`：文件夹、zip、SKILL.md 的路径，或 MCP 的配置、网址、启动命令 | `look`、`kind`：skill / tool、`source`、`items`：`i`、`name`、`there`（已经有同名的）、`bundled`（和自带的技能重名）、`about`、`to`（会连到）、`runs`：`what`、`why`（为什么要留意）、`more`（还有几条命令没列）、`rights`、`files`、`size`、`holes`（要用户填的：`id`、`label`、`hint`、`secret`、`optional`）、`missing`（不空 = 装不了，为什么） |
| `shown` | `look` | 和 `look` 一样；模型说好了只要其中几个的，只有那几个，`i` 不变 |
| `add` | `look`、`picks`：`i`、`name`（换个名字）、`fields`（空的编号 → 填的值） | `done`：`i`、`ok`、`name`、`message`，一项一项算 |
| `cancel` | `look` | 停下正在连的那次 `add` |
| `change` | `kind`、`name`、`what`：on / off / remove，MCP 工具还有 ask / allow / retry / fields（带 `fields`）；改过的技能 on 时带 `seen`，和现在的文件对不上就不启用 | |
| `see` | `kind`、`name` | 技能：`about`、`from`、`runs`、`more`、`rights`、`files`、`changed`（改过的文件）、`seen`（这一刻的文件的指纹）、`folder`；MCP 工具：`about`、`from`、`to`、`runs`、`more`、`rights`、`tools`（`name`、`title`、`about`、`looks` 只查看、`strong` 删除 / 发出去 / 付款）、`fields`（`id`：环境变量或请求头的名字，在参数、网址里的是 `args/3/…`、`url/…`，改的时候原样送回；`label`、`shown` 是 key 的只有最后几位、`secret`） |
| `see` | `kind: "skill"`、`name`、`file`；或 `look`、`i`、`file` | 这个文件的 `text` |

接入和服务商的命令在 7a、7b。每个命令都阻塞到后台应答（一般 15 秒，`say` 和撤回 120 秒，超时抛 `TimeoutError`；后台不在了抛 `ConnectionError`）。应答都是 `{"ok": bool, "message": str, ...}`。

**每一轮有一个编号**，窗口起的（`voice_loop.Sending`），随 `say` 发过去；没给或已经用过就由后台另起。这一轮的事件都带着它，窗口只认自己正在等的那一个：被叫停的一轮后面还会来的东西，不会当成下一句的回答。叫停之后马上说的下一句，后台等上一轮真正结束再送出（最多 30 秒）；等的时候又被叫停，就不送，应答是"停了，这句没有发出去"。Claude Code 还没收到这句就退出了：有新的程序接上，后台自己把这句送给新的；没有接上，`say` 回 `ok: false`，模型没见过这句，也不会有 `done`。Codex 不自己再送，直接回 `ok: false`；它起不来的时候，写着原因的 `done` 会先到。回 `ok: false` 的句子窗口都留着，写明原因。

`chats` 的一项：`line`、`title`、`cwd`、`provider`、`engine`、`model`、`state`、`unread`、`active`、`planning`（先出方案开着）、`task`（是哪个定时任务的对话，空 = 不是）、`kind`、`updated_at`、`turn_count`、`effort`（想多深）和 `efforts`（能选的 `[[level, 名字], …]`）。`turns` 的一项是 `session_store.py` 里存的一轮：`id`、`user`、`assistant`、`status`、`tool_calls`、`diffs` 等；`note` = 这件活的交付单（`delivery` 事件里的那一份），在它的最后一轮；`thoughts` = 它想过什么（`id`、`text`、`secs`、`at` = 想的时候回答写到第几个字、`after` = 用过几个工具以后）；`plan` = 这一轮开始时先出方案的状态，没开就没有。

## 3. 事件（后台 → 窗口）

| kind | data | 窗口该做什么 |
|---|---|---|
| `text` | `{"line", "turn", "text", "at"}` | 回答的一小段。`at` = 它在这一轮回答里从第几个字开始：半路加载了历史的窗口据此不重复。正在前面的线才朗读。服务商拒绝时（余额不足、key 无效、限流），原因也这样到达，随后 `done` 的 `status` 是 `error` |
| `tool` | `{"line", "turn", "name", "detail", "input", "id"}` | 开始用一个工具，显示一行 |
| `tool_result` | `{"line", "turn", "id", "name", "ok", "output", …}` | 那个工具做完了 |
| `todos` | `{"line", "turn", "now", "todos": [{"text", "state": "todo"/"doing"/"done"/"dropped"}]}` | 模型列的步骤变了：`now` 是一句"第 3 步，共 6 步：画图"。没有 `now` = 没有没做完的步骤了，收起来。各家模型列步骤的工具（`todo_write`、`TodoWrite`、`update_plan`）在 `tool` 事件里的 `input` 也是这个样子，见 `todos.py` |
| `diff` | `{"line", "turn", "id", "path", "action", "diff"}` | 自己的引擎改了一个文件（紧跟在改它的那次 `tool` 后面）；`action` = 新建、修改还是删除。`action` 是 `move` 时是一次移动或改名（`move_files`）：`path` 是整理的文件夹，`name` 是一句"移动 37 个文件"，`diff` 是整张清单。删除（`delete_files`）也是 `move`，移进回收站，另有 `"deleted": true`。命令改的文件，命令跑着时用户也在 Excel、WPS 里开着它，另有 `yours`：`"perhaps"` = 分不清是谁改的，`"after"` = 用户在它后面又存过。表格、Word、PPT 另有 `told`（`changed.py`）：`{"says": "动了 3 格", "rows": [{"at": "B2", "of": "房租，金额", "was": "1200", "now": "1500"} 或 {"at", "of", "says"}], "more": 没列出的处数, "check": {要核对的}}`；`was` 为空 = 原来是空的，`now` 为空 = 清空了，`of`、`check` 可能没有 |
| `thought` | `{"line", "turn", "id", "text", "from", "secs", "done"}` | 它在想的一小段（最多每 0.15 秒一次）。`id` 在一轮里从 0 数起，`from` = `text` 从这一段想法的第几个字开始，`secs` = 从轮到它起过了几秒，`done` = 想完了。给屏幕看的，不念。小窗口不显示，只数秒 |
| `writing` | `{"line", "turn", "tool", "chars", "seconds", "done"}` | 一个很长的工具参数还在写（比如写一个大文件），免得人以为卡住了 |
| `minutes` | `{"line", "turn", "title", "text", "plain", "key", "call"}` | 会议纪要写好了，或者改过了（`minutes.py`）：`text` 是 Markdown，`plain` 是不带记号的。同一轮里再来一次、`key` 一样，就换掉先前那份。显示，不念。历史里在那一轮的 `minutes` 里，是一个列表 |
| `progress` | `{"line", "turn", "text"}` | 录音转到哪了：「2/3 周会.m4a 23:10 / 58:12」；空 = 刚开始 |
| `done` | `{"line", "turn", "status": "ok"/"error"/"interrupted", "last": 最后一句, "kind": "needs_you"（它在问你）/"error"/""}` | 这一轮结束：念完剩余，把排队的话 `say` 出去。每一轮一定有一个，而且在下一轮开始之前到。是定时任务自己做的那一轮时带 `"task": 编号`，它的结果由 `task_over` 说。带 `"goes_on": true` 时活还没做完，是为排队的话停下的：队里没有话了，就 `say` 一句"（接着做）"。程序自己转录音的那一轮带 `"news"`：转好了 / 有的没有转成 / 没转完 / 没有转成（通知的标题）；叫停过的还带 `"said"`：转得怎样、怎么接着转（窗口叫停以后不再理会那一轮的 `text`） |
| `delivery` | `{"line", "turn", "note": {"files": [{"path", "name", "says": "新建", "there", "code", "list", "call", "number", "told", "of"}], "undone": [{"text", "call"}], "check": [{"text", "call"}], "more"}}` | 交付单（`delivery.py`）：这件活做了哪些文件、哪些没做成、哪些要核对。在 `done` 之后到，`turn` 是这件活的最后一轮；改回文件、后台任务结束以后会再来一次，`note` 为空 = 没有单子了。`there` = 能打开，`list` = 移动或删除的一批，`call` = 说的是哪一次工具调用（空 = 没有哪一次），`number` = 文件在硬盘上的号，改了名、换了地方也不变，`told` = 和这件活开始之前比动了哪几处（同 `diff` 事件，最多 20 条；没有就是空的或者不带），`of` = 新做的文件是和哪个比的（"改之前的 费用.xlsx" = 和它在这件活之前的样子比），`unkept` = 改之前的样子没有留下，`more` = 还有几个没列出。打开第几个用 `client.delivered`，不用 `path` |
| `ask` | `{"request", "line", "line_name", "action", "question", "detail", "kind": "approve"/"choose"/"question", "always", "options": […], "many": bool, "seconds", "background": bool}` | 出一张卡片并念 `question`，听答复，`client.answer(request, …)`。`always` 不空 = 多一个按钮，写这几个字（「都允许」）。`choose`：从 `options` 里选（`many` = 能选几个），也可以自己说一句；`question`：把用户整句话作为 `text` 送回；其中 `action` 是 `plan` 的是一份方案，`detail` 是 Markdown，按钮送回的也是话（「就这么做」「算了」）。`approve` 里 `action` 是 `move_files`、`delete_files` 的是一张整理或删除文件的清单：可以、不行以外的话也是答复（"PDF 不要动"），`yes` 为假，整句话作为 `text` 送回；什么算同意见 `text.list_answer`（"删吧"只对删除算）。`seconds` = 后台等多久，0 = 一直等。同时可以有好几个。刚连上时，还没答的重新发一遍，带 `"again": true` |
| `ask_closed` | `{"request"}` | 那个申请不用答了（过了时间、那条线停了或关了）：收起卡片 |
| `allowed` | `{"line", "name"}` | 用户点了「都允许」：这个对话里以后不问 `name` |
| `line` | `{"line", "name", "kind", "state", "busy", "turn", "active", "unread", "provider", "engine"}` | 更新线路列表；`active` 为真的那条在前面（`client.active` 已更新）。`busy` = 还有一轮没结束，`turn` 是它的编号；为它排着的话等 `busy` 变成假再发 |
| `notice` | `{"text"}`，刚连上时的开场白另有 `"greeting": true` | 念出来并显示（"接到 Atlas 项目"、"后台任务 3 做完了"） |
| `job` | `{"job", "line", "state": "running"/"done"/"failed"/"cancelled", "note", "tail"}` | 更新任务列表；要不要念由后台决定（会另发 `notice`） |
| `usage`、`spent`、`limits`、`balance` | 见 5c | 用量 |
| `memory` | `{"on": bool, "texts": […]}` | 记着的事变了：现在有这些。模型记下一条时，对话里那次 `remember` 的结果是 `记住了：……`；它的原话不在 `texts` 里，就是去掉了 |
| `shortcuts` | `{"list": [{"name", "text", "at"}]}` | 常用语变了：现在有这些，新的在前。名字由窗口换成全文再 `say`，后台收到的就是全文 |
| `words` | `{"list": [{"heard": 听成, "means": 写成, "at", "given": 是配置文件里的}]}` | 认错的词变了：现在有这些，新的在前。改正由窗口做（`words.right`），后台收到的 `text` 已经是对的，听到的原话在 `heard` 里 |
| `word` | `{"heard", "means", "kept", "message", "before": 因此改掉的那几行}` | 刚从一次改正里学到一个词。`kept`：记上了，窗口给个「不要」（`drop_word`，带上 `means`、`before`）；否则拿不准（听成的是个平常的词、另一个缩写，或者两个人都在那句话里），窗口问要不要都改，要就 `save_word` |
| `tasks_changed` | `{"all": 一共几个（连这一版读不懂的）, "on": 开着几个, "bad": 没做成、你还没看的几个, "closed": 关着的时候也做, "ask_closed": 有任务开着，这一条还没问过用户, "next": 下一次的时间，0 = 没有}` | 定时任务变了；刚连上时也发一次。`bad` 只算对话里看不到的（错过了、一开始就没成） |
| `remind` | `{"task", "text", "time"}` | 到点的提醒：出卡片、念一遍，直到用户说知道了（`client.task(task, "seen")`）。刚连上时，还没说知道了的重新发一遍 |
| `remind_over` | `{"task"}` | 那张提醒卡片收起来 |
| `task_over` | `{"task", "line", "line_name", "turn", "how": "ok"/"asks"/"failed"/"stopped", "why", "text"}` | 一个定时任务做完了一次：`text` 是它的回答，`asks` = 它以问句结束。`turn` 为空 = 一轮也没开始。窗口有空时念出来；那一轮正在前面、已经边答边念过的就不再念 |
| `own` | `{}` | 自己加的技能或 MCP 工具变了：重新取一遍 `own("list")` |
| `chats_changed` | `{}` | 有对话恢复了，或者彻底删除了：重新取 `list_chats()` |
| `goto` | `{"line", "turn"}` | 用户要看以前的一处（模型用 `open_chat`）：那个对话已经在前面了，滚到这一轮 |
| `rewound` | `{"line", "turn", "text"}` | 对话退回到这一句之前了，不管是谁发起的 |
| `rolled_back` | `{"line", "turn"}` | 这一轮改的文件改回去了，移动的、删掉的放回原处了，或者其中一部分（对话不变） |
| `transparent` | `{"on": bool}` | 通透模式开了或关了 |
| `awake` | `{"on": bool}` | 「干活时电脑不自动睡眠」开了或关了，或者没睡的原因变了（原因在 `service_settings` 的 `awake.why`） |
| `board` | `{"line", "want": "look"}` | 模型往白板上画了东西，窗口可以打开它 |
| `relay_waiting`、`relay_reply`、`relay_done` | 见 5d | 发给别的 Claude 会话的消息 |
| `request` | `{"request", "path", "data"}` | 只有窗口能做的事（第 4 节）；做完 `client.reply(request, {...})` |
| `bye` | `{"reason", "restart": bool, "done_until": 时间}` | 后台服务关闭，或被另一个窗口挤掉。`restart` 为真 = 新版本马上起来，窗口也跟着关。`done_until`（只有关闭时有）：到这时为止该做的定时任务都管过了，以后的归闹钟（`alarm.py`） |

**谁先念。** 用户接着说的"好的"，是对最后听到的那句说的，所以这几样不挨着念：提醒等用户这句话说完，正有问题在听回答时最多等一分钟，念完提醒把问题再念一遍；任务的结果等对话和问题都停下；任务的话念完，过两秒再问问题。一个问题念完以后又念了别的，再说"可以"不算，问题再念一遍。

线路的 `state`：`starting` / `idle` / `working` / `waiting`（它问了你一个问题或在等批准）/ `dead`（进程没了，下次说话时重连）/ `closed`（太久没用，关掉了，再打开会接着上次的对话）。`engine`：`claude` / `codex` / `native`。

## 4. 转给窗口做的事（`request` 事件）

工具服务器在后台服务那边，有些事只有窗口能做，后台就把它们原样转过来。`data` 是工具调用的参数，`reply` 返回 `{"ok", "message"}`：

`get_settings`、`list_devices`、`set_microphone`、`set_speaker`、`set_font_size`、`set_theme`、`set_silence_seconds`、`set_end_by`、`set_live_text`、`set_read_aloud`、`set_notify`、`set_tts_engine`、`list_voices`、`set_voice`、`set_speed`、`apply_persona`、`open_settings`、`open_board`、`standby`、`set_wake_word`、`check_update`、`update`、`clipboard`、`add_own`（`{look}`：模型要加一个还差 key 的 MCP 工具，打开填的那一页；小窗口没有地方填，回 `ok: false`）。

窗口 15 秒不回（`check_update` 40 秒，`update` 240 秒），后台替它回"语音端没有响应"；没有窗口连着时回"语音端没有连接，这件事做不了"。

其余控制请求（`ask`、`ask_user`、`present_plan`、`forget_allowed`、`desktop_check`、`switch_model`、`set_permission`、`run_in_background`、`new_chat`、`web_search`、`read_document` / `write_document` / `edit_document` / `edit_sheet`、`move_files`、`delete_files`、`search_chats` / `read_chat` / `open_chat` / `deleted_chats` / `export_chat`、`save_shortcut` / `shortcuts`、`fix_word`、`delivery_note`、`transcribe`（`files`、`again`：录音转成文字，全部转完才回；`message` 只说文字在哪，不说内容）、`minutes`（写会议纪要：每调一次给模型一部分文字，收下它交的几条，`message` 说接下来给什么）、`own_tools` / `use_own_tool` / `add_own` / `change_own`、`schedule_create` / `schedule_list` / `schedule_change`、`rollback_diffs`、`self_dev_*`、总机的几个工具等，见 `switchboard.control_request`）都在后台服务里处理。要口头确认的，后台会发 `ask` 事件。

## 5. 固定说法（窗口听，后台做）

窗口用 `text.fixed_phrase(文字)` 在本地判定，命中就**不发给线路**。说法全在 `text._FIXED`。（"转成文字"、"继续"、"重新转"、"存成 Word"不在里面：窗口照常 `say`，后台看附了什么、上一轮做了什么，再决定自己做还是交给模型。）下面这些由后台做：窗口调 `client.phrase(key)`，然后念返回的 `spoken`。

| key | 用户说的 | 后台做的 |
|---|---|---|
| `back_to_manager` | 回到总机 | 换到总机；开场白以 `notice` 到达 |
| `scratch` | 接杂项 | 换到杂项线 |
| `background_mode` | 进入后台模式 | 当前线继续干，换到总机；当前线没在干活就只回一句 |
| `progress` | 做到哪了、还要多久、做完了吗 | 只在当前线有一轮没结束时算口令，平时是发给模型的话。`spoken` = 清单里的第几步、正在用什么工具、多久了 |
| `delivery` | 交付单、做了哪些文件 | 念当前线最近一张交付单 |
| `changes` | 改了哪几格、动了哪几段、改了哪几个字 | 念最近一件改过表格、Word、PPT 的活动了哪几处 |
| `background_status` | 后台怎么样了 | 不换线；`spoken` 是各条线和任务的口头汇总 |
| `keep_awake_on` / `keep_awake_off` | 干活时电脑不自动睡眠：开 / 关 | 立即，随后发 `awake` 事件 |
| `shutdown_daemon` | 关掉后台服务 | 有任务或有线路在忙就先问，然后关掉所有线路退出；窗口随后收到 `bye` |
| `rewind_last` | 撤回上一句 | `rewind(当前线, steps=1)`，`spoken` 就是那句总结 |
| `usage_status` | 用量怎么样 | 念一句总结 |
| `network` | 查一下网络 | 念连不连得上当前线那一家、key 能不能用，或者断在哪一段；连不上时要十来秒 |
| `money` | 花了多少钱、余额还有多少 | 念今天、这个月、当前线花的钱，账户余额 |
| `forget_allowed` | 以后还是问我 | 收回当前线里的「都允许」 |
| `memories` | 你都记得我什么 | 念记着用户的哪些事 |
| `restore_chat` | 把删掉的对话找回来 | 恢复最近删除的那个对话，并切过去 |
| `export_chat` | 导出这个对话 | 当前线的对话存成 Word，`spoken` 说叫什么、在哪 |
| `shortcuts` | 有哪些常用语 | 念出名字 |
| `own` | 有哪些自己加的工具 | 念出加过的技能和 MCP 工具 |
| `words` | 有哪些认错的词 | 念出写成什么 |
| `tasks` | 有哪些定时任务 | 念出每个任务的时间、下一次、上次怎样 |
| `transparent_on` / `transparent_off` | 打开 / 关闭通透模式 | 见 5a |
| `think_deeper` / `think_less` / `think_deep` / `think_on` / `think_off` | 思考调深一点 / 思考调浅一点 / 打开深度思考 / 打开思考 / 关掉思考 | `choose_depth(当前线, …)`，见 7b |

这些由窗口自己做：停一下（`stop`，= 单按打断）、别念了（`hush`，这一轮剩下的不念，活照做），两个都只在有东西可停时算口令；知道了（`got_it`，不在 `text._FIXED` 里：有念过的提醒、或刚念完任务的结果时才算，对结果"好的""谢谢"也算）；新对话、把文件改回去（`rollback_files`）、放回原处（`put_back_files`）、把删掉的文件拿回来（`bring_back_files`）、打开 / 关掉朗读、打开 / 关掉通知、打开 / 关掉边说边出字、再问一遍、撤销排队、看我剪贴板、打开白板、打开接入页、退回上一版、说完了模式 / 停顿模式。"结束对话"也是窗口自己处理。

## 5a. 通透模式

开着时，权限表里所有"询问"的动作（含一串步骤）直接执行；"禁止"的仍禁止。仍然会问的，问题前面先说原因：

- **删除**、**修改或覆盖已有文件**（"删除：…，可以吗？"、"会覆盖已有文件 a.docx：…"）；
- 会另开一个 Claude 的命令，在别的 Claude 会话的窗口里打字或点击；
- 以后每次开机都会自动运行的：登记开机启动、往「启动」文件夹里放；把文件移到别的电脑上（`move_files`）；删文件（`delete_files`）。这三样 `native_write` 设成允许也问，删文件在自我修改的副本里也问，都没有「都允许」；
- 把文件放到别的电脑上的命令（"会放到别的电脑上：…"）：往共享文件夹、网络盘里写或复制，用 `scp`、`sftp`、`rsync` 传过去。没有「都允许」；`native_shell` 设成允许就不问。只是连过去看、取的（"会连到别的电脑上"），平时问，通透模式不问；
- `config.ALWAYS_ASK` 里的两项：发消息给别的 Claude 会话、自我修改并重启；更新 voice-claude 算覆盖程序文件，也问。

同意了也不做的（`voiceclaude/wipes.py`）：删整个盘、整个用户文件夹、系统文件夹，格式化，删还原点；用命令删整个桌面、文档这样的大文件夹。`gate`、`gate_batch` 在看权限表之前就回 `ok: false`，`message` 以“不做：”开头，不发 `ask`；这一轮的记录里多一条 `asked`，`barred` 是 `"never"`（怎么都不做）、`"listed"`（只能走 `delete_files`）或 `"slip"`（命令写错了：名字没有值、文件夹不存在），`q` 是它本来会做的事（“删掉整个 D 盘”）。后两种，同一轮里后来照说的做成了，交付单就不提。

判断在 `voiceclaude/risk.py`，看动作本身，不靠模型，拿不准就问。Claude Code 自己的 Bash / Write 在它的 auto 模式里，不经我们的门，通透与否都一样。

- 配置：`[permissions] transparent = false`；`cfg.transparent`。
- `transparent_on`：**总是先问**，原话："开启通透模式：除了删除、修改或覆盖已有文件、把文件放到别的电脑上，所有操作直接执行，不再询问。设为禁止的仍然禁止。可以吗？"。`phrase` 立即返回 `spoken=""`，问题以 `ask` 事件到达，答可以后发 `notice` 和 `transparent` 事件。`transparent_off` 立即生效。
- 状态：握手回复和 `status()` 里有 `"transparent": bool`；变化时发 `transparent` 事件。
- 线路工具 `set_transparent(on)`：开 = 同样先确认，关 = 立即。
- 工具服务器在 `/ask` 里传 `facts`（单步 `{kind, keys|text|target|command|changes}`，一串步骤是列表），后台据此判断；没有 `facts` 时扫描问题和细节文字。

## 5b. 撤回（rewind）

- 用的是那句话的编号（见第 2 节；排队的几句一起发出时共用一个），事件和存下来的对话里是同一个。工作台的「撤回重说」、小窗口右键的「从这里重来」用它。
- `client.rewind(line="", turn=None, steps=1)` → `{"ok", "message", "text", "files_restored", "heard"}`。`line` 为空 = 当前线。给了 `turn`：这一句和之后的都撤掉；没给：撤掉最后 `steps` 句。`text` 是被撤掉的第一句的原文（窗口把它放回输入框）；`heard` 是它识别出来的样子，打字的是空的；`message` 是要念的一句话（"撤回到「…」之前。N 个文件已改回去。"）。那条线正在回答时拒绝："正在回答，先打断再撤回。"
- 撤掉的几轮改过文件时，后台先发一个 `ask`（action `rewind_files`）："这几轮改过 N 个文件，要一起改回去吗？"（移动过的说"要一起放回原处吗"，两样都有时说"要一起恢复原样吗"）。自己的引擎用 `session_store.py` 留的底改回，之后又被别人改过的不动；Claude Code 线路用它自己的文件检查点改回；Codex 线路只能撤回对话，`message` 会说文件没动。
- 做法：自己的引擎直接截断存下来的对话，重启以前说的也能撤；Claude Code 线路以 `--resume <对话> --resume-session-at=<保留的最后一条>` 重新接上（只撤一轮时再加 `--resume-drops-turn` 做核对），新对话编号照常记进 lines.json；Codex 线路用 `thread/fork` 的 `lastTurnId`。重新接上之前不算成功；接不上就报失败，那条线留在原来的对话上。
- 事件 `{"event": "rewound", "line", "turn", "text"}`：任何一次撤回之后都发（口头说的也是）。
- 固定说法"撤回上一句""退回上一句""回到上一句"等 = `rewind(当前线, steps=1)`；单说"撤回"不算，那是给模型的话。窗口自己走 `client.rewind(steps=1)`（等得更久，并把那句放回输入框）。

### 只改回文件（rollback）

- `client.rollback_diffs(line, turn_id, what)`：把一轮改过的文件放回那一轮之前的样子，移动、改名过的放回原处，删掉的从回收站拿回来，对话不动。内容的改动只有自己的引擎的线路记得；别的引擎的线路上，能放回的是用 `move_files`、`delete_files` 移动和删掉的，没有就返回 `ok: false` 和原因。
- 里面可能有用户自己存的内容的（`yours` 是 `"perhaps"`，或者两次改动之间有别人改过），不和别的一起退：用户点的或说的，另发一个 `ask`（也是 `rewind_files`）单独问，"要把 费用.xlsx 改回去吗？里面可能有你自己存的内容，也会没了。"；模型的工具退不了它们，`message` 里说明。撤回对话时也这样单独问。
- 先问一次：用户自己点的或说的以 `ask`（action `rewind_files`）确认；只是把移动过的放回原处、而且点的就是那一轮（或者它是最后一次动文件的）时不问。模型的工具 `rollback_diffs` 走权限表的 `native_write`。
- 没给 `turn_id` 时：说"把文件改回去"找最近一次改过内容的（`what="edits"`，没有就找移动过的），说"放回原处"只看最后一次移动、改名、删除（`what="moves"`），说"把删掉的文件拿回来"只看最后一次删除、只退那一轮里删掉的（`what="deleted"`），放回去过了就说"已经放回去了"，不接着退更早的。
- 正在移动时说"放回原处"：先停下，再把已经移动的放回去。后面又移动过、删掉过同样文件的，要先退后面那一次。
- 删掉的东西放回它原来的文件夹；那个文件夹后来移动过，就放回它现在的地方。
- 之后又被改过的文件不动，`message` 里说明；移动过的，原来的位置被别的文件占了就留在现在的地方，也说明，占着的挪开以后可以再放一次。做完发 `rolled_back`，那几条改动在 `session_diffs` 和存下来的对话里带上 `rolled_back`。用户自己改回去的，模型随用户的下一句话知道（那一行说明只给模型，不进对话记录）。

## 5c. 用量（token、钱和额度）

- 事件 `{"event": "usage", "line", "provider", "model", "turn", "tokens": {"input", "output", "cache_read", "cache_write"}, "cost_usd", "cost_basis", "cost_cny", "chat_cny"}`：每轮结束后发一次；Codex 不报用量，没有这个事件。`tokens` 是这一轮的；`turn` 为 `null` 的是后台自己用的（一个话题结束时整理记录），不属于哪一句；`cost_usd` 是这一轮按标价折算的美元（Claude Code 的 `total_cost_usd` 与上一轮之差），只在 Claude 线路上有；`cost_cny` 是 DeepSeek、Kimi 按官网价格算的元（`money.py`，每次请求按它开始的时间算）；不知道的为 `null`。`chat_cny` 是这个对话一共花的元，撤回的也算。窗口在回答下面显示。
- 每一轮的这些数也存在对话里：`client.chat_history(line)` 的每轮有 `used`（`tokens, cost_usd, cost_cny, chat_cny`），整个对话有 `spent_cny`（0 = 没花，或者开头那些轮是不记钱的旧版本做的，不知道一共多少）。
- 用 DeepSeek 的声音朗读也花钱：窗口每念一段就用 `client.spoke` 告诉后台，后台记进合计（`read_aloud` = 字数）和这个对话的 `spent_cny`，发事件 `{"event": "spent", "line", "chat_cny"}`。
- 事件 `{"event": "balance", "provider", "amount", "currency": "CNY"/"USD", "at", "problem"}`：向 DeepSeek、Kimi 问到了账户余额。没问到时 `problem` 是原因，`amount` 还是上一次的（从没问到过就没有）。后台在一轮结束后问（最多二十分钟一次，剩下不到 20 元时一分钟一次），`client.usage()` 时也问（最多一分钟一次，一共只等 4 秒，还没回的 `problem` 是「对方没有回」）。低于 2 元时另发一句要念的通知，再低一半时再说一次。只问厂商自己的地址，`base_url` 是别处的不问。
- 事件 `{"event": "limits", "provider": "claude", "status", "windows": {"five_hour": {"used", "resets_at"}, "seven_day": {...}, ...}, "overage"}`：Claude Code 报 `rate_limit_event` 时发（订阅才有；`used` 是 0–1）。状态变成 `allowed_warning` / `rejected` 时后台另发一句要念的通知。
- `client.usage()` → `{"ok", "today": {provider: 合计}, "month": {provider: 合计}, "since_start": {provider: 合计}, "balances": {provider: 最近一次 balance，还没有就是 {}}, "top_up": {provider: 充值的网页}, "dear_until": DeepSeek 贵一倍的时段几点结束（不在时段里 = 0）, "limits": {provider: 最近一次 limits 或 null}, "last_turn": {line: 最近一次 usage}}`，合计 = `turns, input, output, cache_read, cache_write, web_search, read_aloud, cost_usd, cost_cny`。按天的合计记在 `~/.voice-claude/usage.json`。
- 固定说法 `usage_status`（"用量怎么样""还剩多少额度"等）：后台念一句总结（额度用了多少、今天多少 token、余额）。`money`（"花了多少钱""余额还有多少"）：今天、这个月、当前线花的钱和余额。模型的工具 `usage_status` 两句都给。

## 5d. 发给其他 Claude 会话（桌面应用 Code 标签）

- 线路用 Claude Code 自带的 ListAgents / SendMessage 找到并发给本机桌面应用里的 Claude Code 会话（按名字，不按文件夹）。消息写成"用户口述：…"，不改写用户的话。
- SendMessage 每次都过口头申请：后台在 claude.exe 启动时用控制协议登记一个 PreToolUse 钩子（`initialize` 里的 `hooks`，只认 SendMessage），每次调用都会来一个 `hook_callback`，后台走 `switchboard.gate`（权限项 `send_to_session`，默认"询问"，通透模式不跳过），回 allow / deny；出错、超时都算 deny。
- 我们自己的线路不接受别的会话发来的消息（`crossSessionInbound`），免得半路多出一轮。
- 送出以后发 `relay_waiting`（`line`、`to`、`session`、`relay` = 这条消息的编号），窗口在等到之前不算空闲。对方回答后，后台从对方会话的记录里读出回答，发 `relay_reply`（另有 `text`，`done` 为假 = 只说到一半）；没等到就发 `relay_done`（`ok`、`why`）。窗口以对方的名字显示并念出来。这是对方会话的话，只给用户看和听，不交给线路当指令。

## 6. 三级打断在接口上的样子

- ①（开口）：全在窗口里：压低、停朗读、排队，这一轮的 `done` 到了再把排队的话 `say` 出去。窗口只告诉后台有话在等（`client.words_wait`，撤销了就用空的 `turn` 再说一次）：DeepSeek、Kimi、OpenAI key 的对话做完手上这一步就结束这一轮，听完接着做；Claude Code 和 Codex 等这一轮自己做完。
- 「先别动手」「先给我个方案」（`text.plan_words`）：不等，马上打断这一轮，连同排队的话一起 `say` 出去；后台收到时就只许看了。
- ②（右 Ctrl 单按）：`client.interrupt(client.active)`，本地清空排队和朗读。
- ③（按住右 Ctrl）：本地立刻停朗读，然后 `client.stop_all()`。后台对每条线发打断，0.5 秒还没停就杀掉它的进程、下次接着原来的对话，然后发 `notice`"已紧急停止"；若有后台任务在跑，再用一个 `ask` 问要不要停。

## 6a. 关掉后台服务（窗口的退出按钮）

`client.shutdown(jobs="ask")`：`"ask"`（默认）= 有线路在忙或有后台任务在跑就先问（随后来 `ask` 事件，答完才关）；`"stop"` = 先停掉所有运行中的任务再关；`"keep"` = 不问、不停任务直接关。`lines_confirmed=True` = 窗口已经问过正在忙的线路。返回 `{"ok", "message"}`，马上就关时还有 `"done_until"`：定时任务处理到了什么时候，和 `bye` 里的一样，窗口不等 `bye` 就关掉时用它。窗口用自己的对话框问过了就传 `"stop"` 或 `"keep"`。关闭前，有新内容的项目线路先把记录写完（最多等几秒）。关闭时后台发一个 `bye`（"后台服务已关闭"）再断连接；客户端收到过 `bye` 就不再自己补"连接断了"的 `bye`。"keep" 的前提是任务进程真的脱离了后台：从 run.bat 起的后台是普通脱离进程，任务不随它停；经任务计划程序起的后台，任务可能随计划任务结束被一起停掉，不保证保留。

## 7. 窗口启动顺序

1. 建窗口，同时在后台线程里加载语音模型（工作台不等它，先能打字）。
2. `client.connect()`；拿到 `active` 和 `lines`。
3. 每次窗口连上，后台都会发一条带 `greeting` 的 `notice`（"我是总机，要去哪个项目？"，或者"现在接着 Atlas。你不在的时候…"）。小窗口念出来，从配置 `start_with` 说的那条线开始：`"manager"`（默认）= 总机，或者一个项目名。工作台不念它，直接打开最近的对话；一个对话都没有就停在新对话的空页面。
4. 之后一切都是事件驱动。

## 7a. 接入：后台怎么连上默认的那一家

后台服务启动时判断默认那家能不能用（`voiceclaude/access.py`）。DeepSeek、Kimi 和 OpenAI 看有没有 key（`method` 是 `<编号>_key`）。Claude：有 API key（`~/.voice-claude/auth.json` 或环境变量 `ANTHROPIC_API_KEY`）→ `api_key`；否则找到并已登录的 Claude Code → `subscription`。登录了 Codex 的 GPT → `codex_login`。都没有 → `none`：后台照常运行，但除了规则总机**不起任何线路**，`access.ok` 为假，`say()` 返回 `{"ok": false, "message": "还没接入…"}`，窗口据此打开「AI 服务商」页。

- `status()` / 握手回复里有 `access: {"ok", "method", "message", "claude": 程序路径, "account": 账号或遮掩后的 key, "provider", "provider_name", "model"}`。
- `client.access_status()` → 同上。
- `client.set_api_key(key)` → 校验样子（sk-ant- 开头）、存进 auth.json（只有本用户可读）、重新检测；接入变可用时后台自动把总机线起来（随后有 `line`/`notice` 事件）；线路已经开着时各线这一轮结束后重连。返回 `{"ok", "message", "access"}`。
- `client.clear_api_key()` → 删 key，重新检测（有登录的 Claude Code 就回到订阅方式）。
- `client.test_access()` → 用当前方式真起一次 Claude 问一个字，5–20 秒，**在 UI 线程外调**；返回 `{"ok", "message", "seconds", "access"}`。
- `set_api_key`、`clear_api_key`、`test_access` 是 7b 里 `provider="claude"` 的简写。
- Claude Code 程序的查找顺序：PATH 里的 `claude` → `~/.local/bin/claude.exe` → pip 包 `claude-agent-sdk` 自带的 `_bundled/claude.exe`。
- 连不连得上（`voiceclaude/network.py`）：填 key、换一家、开一条用 Claude Code 的项目线路、定时任务到点之前先握一次手（`access.check_reach`；自己的引擎、Codex 和总机不等这一步，连不上由那一轮自己说），走的是请求真正走的路：地址是设置里的那个，代理看环境变量，没有再看 Windows 的设置（Claude Code 只看环境变量）。不通就再看一次：同时去连百度和必应，有代理时不走代理也各连一次，加上 Windows 自己说的联网状态，合起来说成一句（没联网、代理软件没开、代理的节点坏了、只有这一家连不上……）。一轮里没有回答时也这样，这一句接上“正在重试。”写进回复里；最后还是不行，回复里写“试了几次，还是连不上。”，`done` 的 `why` 是完整的那一句。隔不到 45 秒又问的（定时任务在等网），十分钟里答一样的话，不再去连百度和必应。固定说法 `network` 和模型的工具 `check_network` 还会用 key 要一次模型名单（`GET …/models`，不花钱），看 key 能不能用。只看，不改代理设置。
- **总机不依赖接入**：`access.ok` 为假时总机仍然上线，只是换成不用模型的"规则总机"（`voiceclaude/managers.py`：认项目名、新建项目、后台怎么样了、有哪些项目、以后叫它 X、切到哪一家；没接入时转接不了），开场白说缺什么、去哪里填；接入好了它自动换成真正的脑子。配置 `[manager] engine = auto | claude | rules`。窗口不用区分，事件一样。
- 日志和事件里永远只出现遮掩后的 key（…后四位）。

## 7b. 几家并存（Claude / DeepSeek / Kimi / GPT）

provider（谁答话）是每条线路的属性，默认值在 `[providers] default`。引擎跟着接入方式走：DeepSeek、Kimi 和 OpenAI key 用自己的引擎（`native`），Claude 用 Claude Code，ChatGPT 订阅用 Codex（7b-1）。「AI 服务商」页用下面这些命令列出每一家，每家一个 key 框，可保存 / 测试 / 清除、选默认。

- `client.list_providers()` → `{"ok", "default": "deepseek", "providers": [每家一项], "lines": [{"line", "name", "provider", "model"}]}`。每家：`id`（`claude` / `deepseek` / `kimi` / `openai`，按这个顺序）、`name`（显示名）、`fields`（要填的框：`[{"key": "api_key", "label", "secret": true, "hint"}]`；Claude 的 hint 说"有自己登录的 Claude Code 可以不填"）、`configured`（填了 key）、`account`（遮掩后的 key，或 Claude 的登录账号）、`ok`（现在能用）、`message`（为什么能 / 不能）、`model`（这家现在用的模型 ID）、`models`（口头能说的名字，如 `["flash", "pro"]`）、`model_ids`（名字 → 模型 ID）、`installed`（引擎或翻译层装了没）、`install_hint`（没装时的一句话）、`is_default`、`key_prefix`（窗口校验样子用）、`url`（申请 key 的网页）、`subscription`（这家能用厂商自己的程序登录：claude 和 openai 为真；详见 7b-1 的 `methods`）。
- `client.set_provider_key(provider, key, switch=False)` → `{"ok", "message", "provider": {同上一家}, "default", "access"}`。校验样子（claude 要 `sk-ant-` 开头；deepseek / kimi / openai 要 `sk-` 开头、没空格、至少 20 个字符）、存 `~/.voice-claude/auth.json`、重新检测。`switch=true`（「AI 服务商」页的“保存并使用”）= 存好后若这家能用就切成默认；否则只在当时的默认那家不可用而这家刚变可用时自动切（message 里会说）；默认那家的 key 变了，各线这一轮结束后重连。`ok` 只表示 key 存没存成功（样子不对才 false）；这家现在能不能答看 `provider.ok` / `provider.message`。清掉默认那家的 key 时，默认退到 claude / deepseek / kimi / openai 里第一个能用的，一家都没有就规则总机。
- `client.clear_provider_key(provider)` → 同上形状。
- `client.test_provider(provider)` → `{"ok", "message", "seconds", "provider"}`：真的问这家一个字。自己的引擎直连，一两秒；Claude Code 和 Codex 要起进程，5–40 秒。**UI 线程外调**，客户端最多等 240 秒。
- `client.switch_provider(provider, line="")` → `line=""` 改默认：新线用它，已开的项目线路和总机这一轮结束后重连到它；`line="p-…"` 只换那一条。从窗口调不再问（点击即批准）。返回 `{"ok", "message", "default", "access"}`。口头说的"切到 DeepSeek / 换成 GPT / 用 Claude"由线路里的 `switch_provider` 工具发起 → 权限门 `switch_provider`（默认每次问）：对线路说只换这条线，对总机说换默认和所有项目线路。
- `client.choose_model(line, model)` → 换这条线的型号，只能是它那一家的（`model_ids` 里的 ID 或口头名字）；正在答就等这一轮结束。口头说的走 `switch_model` 工具和权限门。
- `client.choose_depth(line, level)` → 这条线以后想多深，不问。`level` 是 `off` / `low` / `medium` / `high` / `xhigh` / `max`，也认口头的（"深一点""不思考"）；这个模型有哪几档、现在是哪一档，在 `chats` 那一项的 `efforts`（`[[level, 名字], …]`，不能调就是空的；没打开的对话没有这两项）和 `effort` 里。不能不思考的模型，说"不思考"就是它最浅的那一档。返回的 `message` 说什么时候生效：自己的引擎马上，Claude Code 这一轮结束后（重新接上，不发通知），Codex 下一句起。工具是 `switch_model(thinking=…)`。
- `status()` / 握手：`access` 里有 `provider`（默认那家的 id）、`provider_name`、`model`；`lines[*]` 里有 `provider`、`model`；`line` 事件里有 `provider`。`access.method` 对 Claude 仍是 `subscription` / `api_key` / `none`，对别家是 `deepseek_key` / `kimi_key` / `openai_key`（规律：`<id>_key`；以 `_key` 结尾 = 用 key 接入）。
- 翻译层（LiteLLM）只在 `[providers.<编号>] via = "litellm"` 时用，默认哪家都不用；设了但没装时那家 `installed=false`，`test_provider` / `switch_provider` 返回 `ok=false` 和 `install_hint`。
- 没接入时的规则总机也认"切到 / 换成 / 用 DeepSeek|GPT|Claude"，照样先口头问再改默认。
- 换了引擎，新引擎接不上旧引擎自己的会话，由 `session_store.py` 把前面说过的话和改过的文件交代给它：自己的引擎拿到前面的原话（和这家聊过的，连工具的结果一起接着来），Claude Code 和 Codex 拿到一段说明，太长的只带后面一截。引擎没变但 `--resume` 失败时，后台以新对话重起那条线，并发 `notice`"对话重新开始"。

### 7b-1. ChatGPT 订阅 / Codex 引擎

- `providers[*]` 里还有：`methods`（这家支持的接入方式：claude `["login", "key"]`、openai `["login", "key"]`、deepseek / kimi `["key"]`）、`login_command`（登录按钮运行的命令：`claude auth login` / `codex login`，没有就 `""`）、`login_state`（`"logged_in"` / `"not_logged_in"` / `"not_installed"` / `""`）、`engine`（这家当前接入方式对应的引擎：`"claude"` / `"codex"` / `"native"`）。GPT 这一家：装了 Codex 且已登录 → `method = "codex_login"`、`engine = "codex"`、`account = "ChatGPT（Codex 已登录）"`，优先于 key；否则用 key，`engine = "native"`。
- `client.login_provider(provider, mode="browser")` → 后台起该家自己的登录命令，**不等它完成**就返回 `{"ok", "message", "url", "code", "pending", "provider", "default", "access"}`：openai 的 `"browser"` = `codex login`（弹浏览器，`url` 备用）、`"device"` = `codex login --device-auth`（`code` + `url` 给窗口显示并朗读，用户在手机或浏览器输入）；claude = 在一个新控制台里起 `claude auth login`。登录在浏览器里完成、由厂商自己的程序保存；窗口之后调 `access_status` / `list_providers` 重新检测（后台不轮询）。deepseek / kimi 返回 `ok=false`"填 key 就行"。
- `client.logout_provider(provider)`：openai = `codex logout`；claude 只回一句"在终端里用 claude 自己退出"。同形返回。
- `access.method` 可以是 `codex_login`。
- 权限表里有 `codex_shell`（Codex 想在沙箱外运行命令或联网）、`codex_edit`（Codex 想改工作区外的文件），默认 ask；沙箱内的命令 Codex 自己放行（和 Claude Code 的 auto 模式一个层次），我们自己的工具照旧走权限门。
- `test_provider("openai")` 在 `codex_login` 下真跑一轮 Codex（约 5 秒，花 ChatGPT 额度）。

## 8. 后台服务不在时

`connect()` 会自己启动它。启动失败会抛异常，窗口把原因显示出来（"后台服务起不来…"），并提供重试。`python -m voiceclaude.daemon --status` 在终端里能看后台服务的状态。

**怎么保证它不随窗口一起死**：从资源管理器双击 run.bat 起的窗口，普通的脱离启动就够了。但嵌在别的程序里的终端（Claude Desktop 的终端面板、一些 IDE）会把它开的进程都放进一个"宿主关闭就全杀"的 Windows Job 对象里，子进程逃不掉，宿主程序一重启（比如自动更新）后台服务就跟着死。所以 `spawn_detached()` 先检测自己在不在 Job 里；在的话先试"脱离 Job"启动并核实子进程确实不在 Job 里，不行就改经 **Windows 任务计划程序**启动（任务名 `voice-claude-daemon`（VOICECLAUDE_HOME 不是默认目录时带 HOME 的哈希后缀，自检的临时后台不会覆盖或 /run 用户的任务），由系统服务拉起，不属于任何窗口的 Job；`schtasks /create … /sc once /st 00:00 /f` 再 `/run`，任务留在那里不会再自己触发）。后台服务自己启动时也检测：发现在 Job 里就经任务计划程序把自己重拉一次再退出（`--no-relaunch` 防止循环）。任务计划程序起的进程只带用户的登录环境，不带窗口的环境变量，而 `/tr` 命令行又限 261 个字符，所以窗口先把所有 `VOICECLAUDE_*`（和 `CLAUDE_CONFIG_DIR`、`CODEX_HOME`）写进 `~/.voice-claude/launch-env.json`，启动器 `scripts/run_daemon.py --env-file` 读回来再起服务；密钥不走这条路（后台自己读 auth.json）。两个容易疑惑的点：(a) venv 里的 python.exe / pythonw.exe 是 Python 自带的重定向启动器，它把真正的解释器放进自己建的 job（允许子进程静默脱离、启动器退出即杀），所以经 venv 起的进程 `IsProcessInJob` 永远为真，哪怕是从资源管理器双击的；判断“要不要逃”用 `in_host_job()`：经重定向时查启动器（父进程）在不在 job，日志里写明是哪一种。(b) `schtasks /create` 建的任务默认“运行超过 72 小时就停止”“用电池不启动、切到电池就停止”，停止 = 杀掉任务的整棵进程树，所以任务改由 XML 定义注册（`~/.voice-claude/daemon-task.xml`：不限时、不管电池、无触发器只由 /run 启动、普通优先级）；XML 方式被拒时退回 `/sc once` 并在 daemon.log 里警告。

## 9. 工作台的网页

工作台的窗口是一个 Edge WebView2 页面（`voiceclaude/workbench_ui/`）。网页不直接连后台服务，它和窗口进程里的 `workbench_server.py` 说话：只听 127.0.0.1 的一个随机端口，每次启动换一个口令。

- 页面在 `/?token=口令` 打开；之后每个请求带 `X-VC-Token` 头。没有口令一律 403。
- `GET /api/state`、`/api/history?line=…`（`&earlier=1` = 更早的那些轮）、`/api/settings`、`/api/devices`、`/api/usage`、`/api/tasks`、`/api/own`：取现状。
- `POST /api/send`、`/api/stop`、`/api/answer`、`/api/rewind`、`/api/rollback`、`/api/chats/…`、`/api/providers/…`、`/api/voice/…`、`/api/attach/…`、`/api/settings`、`/api/tasks`、`/api/own/…`（`look` 也收 `{pick: "folder" / "zip"}`，由窗口开选择框）、`/api/action` 等：做一件事，收发都是 JSON，应答 `{"ok", "message", …}`。全部列在 `WorkbenchController.routes()`。
- `GET /api/events?token=…`：一条 server-sent events 流。第 3 节里属于对话的事件（`text`、`thought`、`tool`、`tool_result`、`diff`、`writing`、`progress`、`done`）原样转过来，其余的变成网页自己的事件（`chats`、`ask`、`ask_heard`、`ask_over`、`voice`、`note`、`tasks`、`reminders`、`own`、`own_add`（`{look}`：打开要填的那一页）、`reload` 等；`state` 里的 `asks` 是还没答的卡片）。每个事件有递增的 `seq`；网页落后太多就收到 `reload`，重新取一遍现状。
- 发出去的话先放在 `WorkbenchController.outbox`，后台收下了才拿掉；没发出去的留在里面，算进那个对话的 `history`，网页重新加载也还在。网页收到 `turn_failed` 后给两个选择：改了再发（`POST /api/unsent/take`，话和附件放回输入框）、去掉。
- 白板的页面在后台服务那边（`control_port`，口令是 `board_token`），见 `board.py`。
