**中文** | [English](README.en.md)

# voice-claude

在 Windows 上用说话指挥 AI 干活：查资料、改文件、跑命令、操作桌面。不方便说话时打字，效果一样。

DeepSeek 和 Kimi 填上 API key 就能用，国内直连；也能接 Claude 和 GPT。语音识别（SenseVoice）和朗读（Kokoro）都在本机 CPU 上跑，中英文可以在一句话里混着说。删东西、改已有的文件、跑有风险的命令之前，它先开口问你，你说"可以"才做。

<img src="docs/ui/workbench.png" width="820" alt="voice-claude 工作台：左边是对话列表，右边是正在进行的对话">

## 要花什么

装之前先算账。识别和朗读在你自己的电脑上跑，不花钱；要花的是"谁来回答你"这一步，至少接一家：

| 谁回答 | 要什么 | 国内直连 |
|---|---|---|
| DeepSeek、Kimi | 到对方平台注册、充值、拿 API key，按用量计费；不用另装别的 | **可以（推荐）** |
| Claude | Claude 订阅或 Anthropic API key；都要装 Claude Code | 不行，要能访问 anthropic.com |
| GPT | OpenAI API key；或 ChatGPT 订阅，要另装 Codex | 不行 |

在线朗读（DeepSeek、MiniMax、OpenAI、Fish Audio）是可选项，不接就用本机声音。磁盘约 1.2 GB，第一次下载约 870 MB。一家都接不上时程序能装、能开，但没人回答你。

## 五分钟上手

**最省事的装法**：从 [最新 release](https://github.com/dazauzai/voice-claude/releases/latest) 下载 `voice-claude.exe`（GitHub 打不开时用[加速链接](https://gh-proxy.com/https://github.com/dazauzai/voice-claude/releases/latest/download/voice-claude.exe)），放进一个新文件夹双击。它会把程序、Python 运行环境和语音模型（约 870 MB）下载到那个文件夹，校验后拉起程序；以后双击它就是启动，顺手查更新。连不上 GitHub 时自动改走加速代理。第一次双击 Windows 会弹「已保护你的电脑」：点「更多信息」→「仍要运行」（启动器没有签名，靠下载量攒信誉）。

**手动装**：需要 Windows 10 或 11、约 1.2 GB 磁盘空间和 Python 3.11 以上。还没有 Python 就装 3.13（[官网下载](https://www.python.org/ftp/python/3.13.17/python-3.13.17-amd64.exe)，[国内镜像](https://registry.npmmirror.com/-/binary/python/3.13.17/python-3.13.17-amd64.exe)），安装时勾选「Add python.exe to PATH」。

1. 在[仓库页](https://github.com/dazauzai/voice-claude)点 Code → Download ZIP，解压（GitHub 打不开时用[加速链接](https://gh-proxy.com/https://github.com/dazauzai/voice-claude/archive/refs/heads/main.zip)）；会用 git 的话直接克隆：

   ```
   git clone https://github.com/dazauzai/voice-claude
   ```

2. 双击 `install.bat`（Windows 隐藏扩展名时它显示成「install」）。它先问要不要用 Claude（只有 Claude 要多装 130 MB），然后创建 `.venv`、装依赖、下载语音模型（约 640 MB）。下载源自动挑快的；中途失败就再双击一次，从断掉的地方接着来。
3. 双击 `run.bat`，打开工作台。第一次点「填 API key」：粘上 DeepSeek、Kimi 或 GPT 的 key，保存就能用；Claude 点登录，用你自己的 Claude Code；GPT 用 ChatGPT 订阅的话先装 [Codex](https://github.com/openai/codex/releases)。可以配好几家，随时换。
4. 打字，或者按一下右 Ctrl 说话、再按一下发出去。要它在某个文件夹里干活，点「新对话」旁边的文件夹按钮选那个文件夹。

手动安装、各家服务商的细节在[使用手册](docs/guide.md#安装)。

## 怎么用

左边是所有的对话，每个对话有自己的文件夹、模型和上下文，关掉再开也接得上；换一家模型，前面说过的话会带过去。它想了什么、用了什么工具、改了哪些文件都列在对话里，点开看全部内容；表格、Word 写得出[动了哪几处](docs/guide.md#改了哪几格)（B2：1200 → 1500）；改动不满意，点「改回文件」。活做完，回答下面有一张[交付单](docs/guide.md#交付单)：做了哪些文件（点一下就打开）、哪些没做成、哪些要你核对。

| 按键 | 效果 |
|---|---|
| 右 Ctrl 单按 | 开始录音，再按一下发出去；它在干活或说话时按，就是打断它 |
| 右 Ctrl 双按 | 开 / 关连续对话：你说完它就回答，答完接着听 |
| 右 Ctrl 按住 0.8 秒 | 紧急停止：所有对话和工具 |
| 右 Alt 单按 | 麦克风静音 / 恢复；有申请时 = 可以 |
| 右 Alt 双按 | 叫停这一轮，马上发你刚插的话 |

说话时，听到的字当场显示；说完整句再认一遍，才发出去。连续对话时戴着耳机，直接开口它就停止朗读，你的话排队。停顿不到 2 秒不会被切断；想停多久都行，说"切到说完了模式"，句尾说"说完了"才发。

有些话单独说一句就行（前面可以带"好""帮我"），程序自己处理，不经过模型：

| 说什么 | 它做什么 |
|---|---|
| "开个新对话" | 新开一个对话 |
| "撤回上一句" | 对话退回那句之前，那句话放回输入框 |
| "停一下"、"别念了" | 停下正在做的事；只是不念了，活继续做 |
| "把文件改回去" | 它最近一次改的文件改回去，先问你 |
| "放回原处"、"把删掉的文件拿回来" | 它刚移动、改名、删除的文件全部放回去 |
| "交付单"、"做了哪些文件" | 念这件活做了什么、哪些没做成、哪些要你核对 |
| "改了哪几格"、"改了哪几段" | 念刚改的表格、Word 动了哪几处：B2 从 1200 改成 1500 |
| "打开白板"、"白板过来" | 这个文件夹的画板，它放图、你画，点「让它看」 |
| "看我剪贴板"、"把刚复制的发给它" | 剪贴板里的文件或截图附在下一句话上；文件也可以直接拖进窗口或 Ctrl+V |
| "转成文字" | 拖进来的录音、视频，在你的电脑上[转成带时间的文字](docs/guide.md#录音和视频转成文字)，不用 AI |
| "关掉朗读" / "打开朗读" | 回答只显示，或者念出来 |
| "思考调深一点" / "关掉深度思考" | 以后多想想再答，或者不想、马上答 |
| "打开通透模式" / "关闭通透模式" | 少问几句（见下） |
| "回到总机" | 总机知道你有哪些项目：再说"去 Atlas"，就接到那个项目 |
| "花了多少钱"、"后台怎么样了" | 念花的钱和账户余额、后台任务的情况 |
| "退回上一版" | 换回更新前的程序 |

其他的话随便怎么说，它听懂了就用自己的工具做："切到 DeepSeek"、"换成深色"、"字号放大两个号"、"停顿长一点"、"用 DeepSeek 的声音"、"检查更新"。改了就记住。

还有这些，细节都在[使用手册](docs/guide.md)：

- [Word、Excel、PPT、PDF](docs/guide.md#wordexcelpptpdf)：看合同和扫描件、做表格、加图表、改图表、出 PPT、改一处不动别处，不用装 Office。
- [会议纪要](docs/guide.md#会议纪要)：拖进会议的录音，整理出定下来的、要做的、还没定的，每条带录音里的时间，点一下存成 Word。
- [上网](docs/guide.md#上网)：搜索依次用 Bing 中国、百度、Parallel（国外），不用 key；没搜成会说明原因。
- [操作桌面](docs/guide.md#桌面控制)：装了 [ok-use](https://github.com/ok-oldking/ok-use) 就在后台操作窗口和浏览器，不占你的鼠标键盘。
- [后台任务](docs/guide.md#后台任务)：下载、编译这类要很久的放到后台，你接着说别的；活没做完，插着电的电脑不会自己睡着。
- [朗读](docs/guide.md#朗读)：默认本机声音；要真人语调换 DeepSeek（和回答用同一个 key，每千字约 0.3 元）、MiniMax、OpenAI 或 Fish Audio（公开音色库，报个名字就能搜）。切过去先试念一句，不能用就不换；读不出来时自动换回本机声音并说原因。
- [白板](docs/guide.md#白板)：每个文件夹一块 Excalidraw 画布，鼠标、触屏、笔都能画。
- [以前的对话](docs/guide.md#以前的对话)：说过的每一句都搜得到，也可以直接问"上周那个表格放哪了"；一整个对话能导出成 Word。
- [常用语](docs/guide.md#常用语)：反复要做的事存一次，以后说"周报"两个字，或者在输入框里打 `/`，就照着做。
- [认错的词](docs/guide.md#认错的词)：名字、产品、术语听错了，改一次，以后就写对。
- [自己加的技能和 MCP 工具](docs/guide.md#自己加的技能和-mcp-工具)：别处现成的，选文件夹、贴一段配置，或者说"帮我接上高德地图的 MCP"就装上，每一家模型都能用；装之前看得到来源、会运行什么、要哪些权限。
- [定时任务](docs/guide.md#定时任务)："每天早上九点告诉我天气和新闻"，到点它自己做，打开一个开关后，voice-claude 关着也做；"半小时以后叫我"，到点提醒你。
- [记忆](docs/guide.md#记忆)：说一次"以后报告都用宋体小四"，每个对话都照着做；它记着什么，在设置里看、改、删。
- [记录](docs/guide.md#记录)：每个文件夹一份，一个话题告一段落时记下做了什么、为什么、结果如何，下次开口它还记得。
- [值守和唤醒词](docs/guide.md#值守和唤醒词)：双击 `standby.bat`，说"hi chat"就打开一个小窗口开始听。
- [人设](docs/guide.md#人设)：名字 + 声音 + 说话风格，说"换成某某人设"就切；程序不预置，它带你建。
- [让它改自己](docs/guide.md#让它改自己)：在一份副本里改代码、跑测试，你同意了才换上；新版 60 秒没起来就自动退回。
- [连不上的时候](docs/guide.md#连不上的时候)：电脑没联网、代理软件没开、服务商那边有问题，还是 key 不对，它自己查，用一句话告诉你怎么办。
- [更新](docs/guide.md#更新)：连不上 GitHub 时自动改走加速代理或 Gitee 镜像。
- [自带技能](docs/guide.md#自带技能)：给模型读的使用手册，多步骤的事它先摊牌让你选，再一路做完。

想要一个放在屏幕角落的小窗口：在程序文件夹里运行 `run.bat --classic`。

## 它什么时候问你

看文件、上网、跑普通命令、新建文件，它直接做。下面这些先问：

- 改、移动、改名已有的文件，删除，覆盖；
- 有风险的命令：结束程序、改系统设置、安装软件、把文件放到别的电脑上、往外发东西；
- 占用你的鼠标键盘；
- 换模型、换厂商、放后台跑任务、更新程序、发消息给别的 Claude 会话。

问的时候念出来，同时出现一张卡片：

> 要修改 报告.md，可以吗？

说"可以"或"不行"，点按钮，或按右 Alt = 可以、右 Ctrl = 不行。话里带否定就算不行；不回答它就等着，你在看别的窗口时弹一条 Windows 通知。这道门在代码里，不靠模型自觉。同一类的可以点「都允许」，这个对话里不再问；每一项也能在「权限」页或口头改成允许或禁止。

删整个盘、整个用户文件夹、系统文件夹，格式化，删系统还原点：这几种命令[你同意了它也不做](docs/guide.md#同意了也不做的)。Codex 在它自己的沙箱里跑的不在内。

用 Claude 或 ChatGPT 订阅时，命令和文件由 Claude Code 的 auto 模式、Codex 的沙箱把关，不走上面的前两条。

**通透模式**：嫌它问得多就打开。开着时只有删除、修改或覆盖已有文件、把文件放到别的电脑上还会先说原因再问；发消息给别的会话、换上它自己改的程序也照样问。细节见[使用手册](docs/guide.md#它什么时候问你)。

## 配置

所有设置在 `~/.voice-claude/config.toml`（从 `config.example.toml` 生成，每一项都有注释），API key 在 `~/.voice-claude/auth.json`，只有你的账户能读。设置页里改、口头改，都会写回去。

## 隐私

- 声音只在你的电脑上处理，录音不保存、不上传。把录音、视频转成文字也在你的电脑上做；你问里面的内容、让它写会议纪要时，文字才发给回答你的那一家。
- 识别出的文字、它读到的文件和网页、它记着的你的习惯，发给你选的那家服务商。
- 上网时，搜索词先发给 Bing 中国、百度，没有可用的结果再发给 Parallel；接连两次没有，之后半小时先发给 Parallel。Parallel 是美国公司，条款允许它拿搜索词训练自己的模型；不想发给它，在设置 → 搜索里选 Bing 中国或百度。填了博查的 key 就先发给博查。网页由你的电脑直接打开。
- 模型看屏幕时，截图会发给那家服务商。装了 ok-use 时看窗口不先问；不想让它看，把「看屏幕」设成禁止。
- 总机的提示词里带着项目索引：`~/.claude/projects` 里每个项目的路径、最近使用时间、别名和 `MEMORY.md` 的前几行。
- 对话、它改过的文件的旧内容、日志都是本地文件，可以删：`~/.voice-claude/` 里的 `sessions/`、`memory.json`、`words.json`、`records/`、`daemon.log`、`manager/log/`、`jobs/`，程序文件夹里的 `voice-claude.log`、`desktop.log`。API key 不会写进日志。
- 附件只传路径，不复制文件；模型自己去读。只有从剪贴板粘贴的截图会存成 `~/.voice-claude/clips/` 里的一个 PNG，可以删。

## 已知问题

- 中文句子里夹的英文词有时会识别错，[改一次](docs/guide.md#认错的词)就记住。
- Kokoro 念中文里夹的英文，发音一般。
- 当前窗口是以管理员身份运行的程序时，快捷键不起作用。

## 遇到问题

- 先看屏幕上那句话：它写的是哪一步坏了、该做什么。
- 日志在程序文件夹的 `voice-claude.log`（窗口）和 `~/.voice-claude/daemon.log`（后台）。里面有你说过的话，没有密钥。
- 到 [Issues](https://github.com/dazauzai/voice-claude/issues/new/choose) 提一条，照模板填三件事：你做了什么、它说了什么（原话或截图）、日志最后几十行。
- 安全问题（密钥可能泄露、能绕过口头确认的路子）不要发公开 issue，走 [SECURITY.md](SECURITY.md) 里的私下通道。

## 卸载

删掉程序文件夹（启动器装的：exe 所在的整个文件夹；手动装的：里面有 `.venv` 和 `models`）和 `~/.voice-claude`。开过「开机自动运行守卫」或「voice-claude 关着的时候也做」的，先在设置里关掉；已经打不开的，删掉「启动」文件夹（Win+R 输入 `shell:startup`）里的 `voice-claude 值守.lnk`、`voice-claude 定时任务.lnk`，重启电脑再删。如果在别的程序的内置终端里启动过后台服务，再运行 `schtasks /delete /tn voice-claude-daemon /f` 删掉留下的计划任务。

## 文档和参与

- [使用手册](docs/guide.md)（[English](docs/guide.en.md)）：窗口说明、全部配置项、权限表、朗读、白板、更新、测试
- 设计文档：[整体结构](docs/architecture.md)（英文）、[窗口和后台服务之间的协议](docs/protocol.md)、[桌面控制](docs/desktop-control.md)
- [参与开发](CONTRIBUTING.md)、[第三方组件和许可证](NOTICE.md)

## 许可证

MIT，见 [LICENSE](LICENSE)。语音模型不在仓库里，安装时下载，各有自己的许可证，见 [NOTICE.md](NOTICE.md)。

这是独立项目，与 Anthropic、OpenAI、DeepSeek、月之暗面没有关联，也没有得到它们的认可。Claude、Claude Code 是 Anthropic 的商标，Codex、ChatGPT 是 OpenAI 的商标。Claude Code 和 Codex 都要你自己安装、自己登录，voice-claude 不替你登录，也不碰登录令牌。这个项目在开发中大量使用了 Claude Code。
