**中文** | [English](README.en.md)

# voice-claude

在 Windows 上用语音和 Claude Code 对话，不用打字。

中英文可以在一句话里混着说。语音识别（SenseVoice）和朗读（Kokoro）都在本机 CPU 上跑；除了 Claude，也能用 DeepSeek、Kimi 和 GPT。凡是要动你电脑的事，它先开口问你，你说"可以"才做。

<img src="docs/ui/preview-small-speaking.png" width="315" alt="voice-claude 正在朗读回答">

## 要花什么

装之前先算账。识别和朗读在你自己的电脑上跑，不花钱；要花的是"谁来回答你"这一步，至少接一家：

| 谁回答 | 要什么 | 国内直连 |
|---|---|---|
| DeepSeek、Kimi | 到对方平台注册、充值、拿 API key（**原生直连引擎**，不需要装 Claude Code 或 LiteLLM） | **完全可以（推荐）** |
| Claude | Claude 订阅（登录你自己的 Claude Code），或 Anthropic API key | 不行，要能访问 anthropic.com |
| GPT | ChatGPT 订阅（另装 Codex 走 `codex app-server`），或 OpenAI API key（原生直连） | 不行 |

在线朗读（MiniMax、OpenAI、Fish Audio）是可选项，不接就用本机声音。磁盘约 1.2 GB，第一次下载约 870 MB。一家都接不上时程序能装、能开，但没人回答你。

## 五分钟上手

**最省事的装法**：从 [最新 release](https://github.com/dazauzai/voice-claude/releases/latest) 下载 `voice-claude.exe`，放进一个新文件夹双击。它会把程序、Python 运行环境和语音模型（约 870 MB）下载到那个文件夹，校验后拉起程序；以后双击它就是启动，顺手查更新。连不上 GitHub 时自动改走加速代理。第一次双击 Windows 会弹「已保护你的电脑」：点「更多信息」→「仍要运行」（启动器没有签名，靠下载量攒信誉）。

**手动装**：需要 Windows 10 或 11、Python 3.11 以上、约 1.2 GB 磁盘空间。Python 从 [python.org](https://www.python.org/downloads/windows/) 下载（国内可用 [npmmirror 镜像](https://registry.npmmirror.com/binary.html?path=python/)），安装时勾选「Add python.exe to PATH」。

1. 下载或克隆仓库：

   ```
   git clone https://github.com/dazauzai/voice-claude
   ```

2. 双击 `install.bat`（Windows 隐藏扩展名时它显示成「install」）。它会创建 `.venv`、装依赖、下载语音模型（约 640 MB），没装 Claude Code 的话再装一份自带的。国内用 `install.bat --mirror`；中途失败就再运行一次。
3. 双击 `run.bat`。第一次会打开「AI 服务商」页，选谁来回答你：Claude 点「登录…」用你自己的 Claude Code，或者填 Anthropic API key；DeepSeek、Kimi 填 API key；GPT 用 ChatGPT 订阅要先装 [Codex](https://github.com/openai/codex/releases)，或填 OpenAI API key。可以配好几家，口头切换。
4. 听到"我是总机，要去哪个项目？"后，按一下右 Ctrl 说话，再按一下发出去。说出项目名，总机就把你接到那个项目；还没有项目就说"新建一个叫某某的项目"，它会问放在哪个文件夹。

手动安装、各家服务商的细节在[使用手册](docs/guide.md#安装)。

## 怎么用

| 操作 | 效果 |
|---|---|
| 右 Ctrl 单按 | 开始录音，再按一下发出去；它在干活或说话时按，就是打断它 |
| 右 Ctrl 双按 | 开 / 关连续对话：你说完它就回答，答完接着听 |
| 右 Ctrl 按住 0.8 秒 | 紧急停止：所有线路和工具 |
| 右 Alt 单按 | 麦克风静音 / 恢复；有申请时 = 可以 |
| 右 Alt 双按 | 叫停这一轮，马上发你刚插的话 |

连续对话时戴着耳机，直接开口它就停止朗读，你的话排队。停顿不到 2 秒不会被切断；想停多久都行，说"切到说完了模式"，句尾说"说完了"才发。不方便说话时在输入框里打字，回车发送，效果一样。

有些话单独说一句就行（前面可以带"好""帮我"），窗口自己处理，不经过模型：

| 说什么 | 它做什么 |
|---|---|
| "去 Atlas"、"回到总机" | 换线路（接项目前会先问你一次） |
| "切到 DeepSeek"、"把模型切换成 sonnet" | 换厂商或模型，先问你 |
| "撤回上一句" | 对话退回那句之前，那句话放回输入框 |
| "打开白板"、"白板过来" | 这个项目的画板，它放图、你画，点「让它看」 |
| "看我剪贴板"、"把刚复制的发给它" | 剪贴板里的文件或截图附在下一句话上；文件也可以直接拖进窗口或 Ctrl+V |
| "用 MiniMax 的声音"、"换成某某的声音" | 换朗读引擎、换音色 |
| "检查更新"、"更新一下"、"退回上一版" | 只换程序文件（几 MB），重启生效；退回用的是更新前的备份 |
| "用量怎么样"、"后台怎么样了" | 念今天的用量、后台任务的情况 |
| "打开通透模式" / "关闭通透模式" | 少问几句（见下） |
| "停顿长一点"、"把字号放大两个号" | 口头改设置，改了就记住 |

还有这些，细节都在[使用手册](docs/guide.md)：

- [朗读](docs/guide.md#朗读)：默认本机声音；要真人语调换 MiniMax、OpenAI 或 Fish Audio（公开音色库，报个名字就能搜）。切过去先试念一句，不能用就不换；读不出来时自动换回本机声音并说原因。
- [白板](docs/guide.md#白板)：每个项目一块 Excalidraw 画布，鼠标、触屏、笔都能画。
- **现代桌面工作台（默认界面）**：基于 `pywebview` 渲染，类 Claude / ChatGPT 桌面端体验——左侧常驻对话栏与显眼的「+ 新建对话」/选项目目录按钮、一键切换历史对话、浅色/深色主题切换、Markdown 代码高亮、内联可折叠工具卡与彩色 Diff 回滚卡，同时完整保留本地语音和全局快捷键（如需退回原版轻量浮窗，运行 `python -m voiceclaude --classic`）。
- **统一底座（v2 Harness）**：跨模型统一会话历史（`~/.voice-claude/sessions/`，切模型自动交接上下文）、点击工具行可展开完整入参/输出、文件写入/修改自动记录 unified diff 支持弹窗查看与一键回滚，并内置国内直连网页搜索（Bing 中国 / 百度 / 可选 Bocha）。
- **ok-use 桌面与浏览器控制**：默认通过 [`ok-use`](https://github.com/ok-oldking/ok-use) MCP 替代传统截图点击（后台不抢键鼠、支持 UIA 控件树、Playwright 浏览器和 UAC），仅高危操作（删文件、运行系统命令、结束进程）弹窗/口头确认，常规操作自动执行。
- **安全自我修改接口（`self_dev` + 看门狗）**：直接让它修改自身功能时，自动在隔离 `git worktree` 中修改并强制跑 `py_compile` + 单元测试验收，确认后由不可变看门狗 `scripts/watchdog.py` 重启（15 秒未报健康心跳自动回滚到安全版本）；受保护内核文件（风险门、密钥、看门狗）禁止静默自改。
- [值守和唤醒词](docs/guide.md#怎么用)：双击 `standby.bat`，说"hi chat"就打开窗口开始听。
- [记录](docs/guide.md#窗口)：每个项目一份，一个话题告一段落时记下做了什么、为什么、结果如何。
- [人设](docs/guide.md#人设)：名字 + 声音 + 说话风格，说"换成某某人设"就切；程序不预置，线路带你建。
- [更新](docs/guide.md#更新)：连不上 GitHub 时自动改走加速代理或 Gitee 镜像。
- [自带技能](docs/guide.md#自带技能)：给模型读的使用手册，多步骤的事它先摊牌让你选，再一路做完。

## 申请和桌面控制

凡是要动你电脑的事，它都先开口问你，同时按钮上方出现一张黄色申请卡。要打字时，它会说出输进哪个窗口：

> 我想打开记事本，然后在记事本里输入文字 hello，可以吗？

只有你答应了才执行。说"可以"或"不行"，或按右 Alt = 可以、右 Ctrl = 不行；话里带否定就算不行，60 秒没回答算不行。这道门在工具代码里，不靠模型自觉。每个动作都可以在「权限」页或口头设成询问、允许或禁止。把鼠标甩到屏幕左上角，鼠标键盘动作立刻停止。

**通透模式**：嫌它问得多，就口头或在「权限」页打开。开着时设成询问的动作直接执行，只有删除和覆盖已有文件还会先说原因再问。它只管 voice-claude 自己的工具；Claude Code 自己跑的命令和改的文件由 Claude Code 的 auto 模式把关。细节见[使用手册](docs/guide.md#桌面控制)。

## 配置

所有设置在 `~/.voice-claude/config.toml`（从 `config.example.toml` 生成，每一项都有注释），API key 在 `~/.voice-claude/auth.json`，只有你的账户能读。设置页里改、口头改，都会写回去。

## 隐私

- 声音只在你的电脑上处理，录音不保存、不上传。
- 识别出的文字发给你选的那家服务商。
- 模型看屏幕时，整个屏幕的截图会发给那家服务商；会先问你，除非「看屏幕」设成了允许或开着通透模式。
- 总机的提示词里带着项目索引：`~/.claude/projects` 里每个项目的路径、最近使用时间、别名和 `MEMORY.md` 的前几行。
- 日志里有你说过的话，都是本地文件，可以删：程序文件夹里的 `voice-claude.log`、`desktop.log`，`~/.voice-claude/` 里的 `daemon.log`、`manager/log/`、`jobs/`。API key 不会写进日志。
- 附件只传路径，不复制文件；模型自己去读。只有从剪贴板粘贴的截图会存成 `~/.voice-claude/clips/` 里的一个 PNG，可以删。

## 已知问题

- 中文句子里夹的英文词有时会识别错，可以在配置的 `[replacements]` 里加一条替换。
- Kokoro 念中文里夹的英文，发音一般。
- 当前窗口是以管理员身份运行的程序时，快捷键不起作用。

## 遇到问题

- 先看屏幕上那句话：它写的是哪一步坏了、该做什么。
- 日志在程序文件夹的 `voice-claude.log`（窗口）和 `~/.voice-claude/daemon.log`（后台）。里面有你说过的话，没有密钥。
- 到 [Issues](https://github.com/dazauzai/voice-claude/issues/new/choose) 提一条，照模板填三件事：你做了什么、它说了什么（原话或截图）、日志最后几十行。
- 安全问题（密钥可能泄露、能绕过口头确认的路子）不要发公开 issue，走 [SECURITY.md](SECURITY.md) 里的私下通道。

## 卸载

删掉程序文件夹（启动器装的：exe 所在的整个文件夹；手动装的：里面有 `.venv` 和 `models`）和 `~/.voice-claude`。开过「开机自动进入值守」的，先在设置里关掉它，或删掉「启动」文件夹（Win+R 输入 `shell:startup`）里的 `voice-claude 值守.lnk`。如果在别的程序的内置终端里启动过后台服务，再运行 `schtasks /delete /tn voice-claude-daemon /f` 删掉留下的计划任务。

## 文档和参与

- [使用手册](docs/guide.md)（[English](docs/guide.en.md)）：窗口说明、全部配置项、权限表、朗读、白板、桌宠、更新、测试
- 设计文档：[整体结构](docs/architecture.md)（英文）、[窗口和后台服务之间的协议](docs/protocol.md)、[桌面控制](docs/desktop-control.md)
- [参与开发](CONTRIBUTING.md)、[第三方组件和许可证](NOTICE.md)

## 许可证

MIT，见 [LICENSE](LICENSE)。语音模型不在仓库里，安装时下载，各有自己的许可证，见 [NOTICE.md](NOTICE.md)。

这是独立项目，与 Anthropic、OpenAI 没有关联，也没有得到它们的认可。Claude、Claude Code 是 Anthropic 的商标，Codex、ChatGPT 是 OpenAI 的商标。Claude Code 和 Codex 都要你自己安装、自己登录，voice-claude 不替你登录，也不碰登录令牌。这个项目在开发中大量使用了 Claude Code。
