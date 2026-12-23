# voice-claude 使用手册

简要说明见 [README](../README.md)。English: [guide.en.md](guide.en.md)

独立的开源项目，与 Anthropic、OpenAI、DeepSeek、月之暗面没有关联，也没有得到它们的认可。Claude、Claude Code 是 Anthropic 的商标；Codex、ChatGPT 是 OpenAI 的商标。

- 用起来：[工作台](#工作台)、[按键和说话](#按键和说话)、[固定说法](#固定说法)、[文件改动和撤回](#文件改动和撤回)、[附件](#附件)、[用量](#用量)、[小窗口](#小窗口)、[值守和唤醒词](#值守和唤醒词)
- 它能做什么：[它什么时候问你](#它什么时候问你)、[桌面控制](#桌面控制)、[上网](#上网)、[后台任务](#后台任务)、[朗读](#朗读)、[白板](#白板)、[记录](#记录)、[人设](#人设)、[让它改自己](#让它改自己)、[发给别的 Claude 会话](#发给别的-claude-会话)
- 装和维护：[安装](#安装)、[运行](#运行)、[配置](#配置)、[更新](#更新)、[隐私](#隐私)、[已知限制](#已知限制)、[卸载](#卸载)
- 给开发者：[自带技能](#自带技能)、[测试](#测试)、[结构](#结构)

## 工作台

双击 `run.bat` 打开的就是工作台。

![工作台](ui/workbench.png)

**左边是对话列表。** 每个对话有自己的文件夹、模型和上下文，互不影响；关掉再开接着上次的。

- 「＋ 新对话」（Ctrl+N）在默认的工作文件夹里开；旁边的文件夹按钮先选一个文件夹再开，它读写文件、跑命令都在那里。
- 鼠标放到一个对话上会出现改名和删除。删除连记录一起删，找不回来。
- 「搜索对话」（Ctrl+K）按名字和文件夹找。
- 蓝点 = 它在做事；数字 = 有几条你还没看。切到别的对话，这边的活照样做完。
- 右上角是深色 / 浅色和设置（Ctrl+,），列表下面是正在跑的后台任务。

**右边是正在进行的对话。** 顶上是名字、文件夹（点一下在资源管理器里打开）、白板和模型。换模型在右上角选，或者说"切到 DeepSeek"；前面说过的话会带给新模型。

- 它用的每个工具是一行，点开看完整的输入和输出；改文件的那一行点开是改动对比。改过文件的回答下面有「改回文件」。
- 要你批准的事，在输入框上面出现一张卡片，见[它什么时候问你](#它什么时候问你)。
- 你说过的话，鼠标放上去有「撤回重说」：对话退回那句之前，那句话放回输入框。
- 没发出去的话（比如断网）留在原处，点「改了再发」连附件一起放回输入框，或者「去掉」。
- 很长的对话只显示最近 120 轮，最上面点「前面还有 N 轮」看更早的。
- 用 DeepSeek、Kimi、OpenAI key 时，聊到模型装不下了会自动「整理前文」：前面的换成一份摘要（点开这一行能看），你说过的话照原样带着，最近几步一字不动。窗口里的记录一条不少。
- 回答到一半断线会自己接着写；服务商忙，会等一会儿再试，最长两分钟。同一步反复做都没有进展时，它会停下来告诉你卡在哪里。

**下面是输入框。** 回车发送，Shift+回车换行；文件直接拖进来，或者 Ctrl+V。下面一排是附件、说话、连续对话、静音和朗读的开关，右边写着它现在在干什么。它正在回答时你发的话会排队，等它做完再发；箭头变成方块时，点一下是停。

窗口里的快捷键：Ctrl+N 新对话，Ctrl+K 搜索，Ctrl+, 设置，Esc 关掉设置；没打字的时候按 Esc 是停。

设置分十页：AI 服务商、外观、麦克风和断句、朗读、唤醒和值守、人设、权限、搜索、用量、更新和文件。改了马上生效，也会记住。

![设置](ui/workbench-settings.png)

点窗口的 ×、或在「更新和文件」里点「退出」，都会停掉后台服务；有对话正在做事或后台任务在跑时先问一句。

## 按键和说话

主要用一个键（默认**右 Ctrl**），第二个键（默认**右 Alt**）管静音和"马上发"。不管哪个程序在前面都有效：

| 操作 | 效果 |
|---|---|
| 单按 | 开始录音；再单按一次发出去 |
| 双按 | 进入**连续对话**：你说完它自动回答，回答完自动继续听；再双按，或说"结束对话"，退出 |
| 它说话时单按 | 打断它；你刚说的话还在排队时，第一下只撤销排队，再按一下才打断 |
| 按住 0.8 秒 | 紧急停止：所有对话和工具 |
| 右 Alt 单按 | 麦克风静音 / 恢复 |
| 右 Alt 双按 | 不等它说完：叫停这一轮，排队的话马上发过去 |
| 有申请时 | 右 Alt = 可以，右 Ctrl = 不行；直接说"可以 / 不行"也行 |
| 连续对话中直接开口（戴耳机时） | 它停下朗读；手上的活继续，你的话排队 |

停顿 2 秒以内不会被切断（说"停顿长一点 / 短一点"可以改）；只说了"呃""嗯"的那一段不会发出去。想停多久都行：说"切到说完了模式"，之后停顿不算，句尾说"说完了"（或"好了""发吧"）才发；说"切回停顿模式"换回来。

代码块只显示，不念出来。用外放时把 `[audio] barge_in` 改成 `false`，不然它会被自己的声音打断。

## 固定说法

这些单独说（或打）一句就行，程序自己处理，不经过模型，前面可以带"好""能不能""帮我"。夹在一句话里时当普通的话发给模型。

| 说什么 | 做什么 |
|---|---|
| "新对话"、"开个新对话" | 新开一个对话；空的那个还在就用它 |
| "撤回上一句" | 对话退回那句之前，可以连着用 |
| "把文件改回去"、"改回文件" | 这个对话最近一次改的文件改回去，先问你 |
| "撤销排队" | 排着队还没发的话不发了 |
| "打开白板"、"白板过来" | 打开这个文件夹的白板，或拉到最前面 |
| "看我剪贴板"、"把刚复制的发给它" | 剪贴板里的文件或截图附在下一句话上 |
| "关掉朗读" / "打开朗读" | 回答只显示，或者念出来 |
| "切到说完了模式" / "切回停顿模式" | 怎样算你说完了 |
| "打开通透模式" / "关闭通透模式" | 少问几句，见[通透模式](#通透模式) |
| "打开 AI 服务商" | 打开填 key 的那一页 |
| "用量怎么样" | 念今天的用量 |
| "后台怎么样了" | 念各个对话和后台任务的情况 |
| "回到总机" | 接到总机，见下 |
| "放到后台" | 正在做的事留在后台，你回到总机 |
| "接杂项" | 不属于任何项目的那个对话 |
| "退回上一版" | 换回更新前的程序 |
| "关掉后台服务" | 停掉后台服务 |

**总机**知道你电脑上有哪些项目（从 `~/.claude/projects` 认出来的）。对它说"去 Atlas"就接到那个项目，说"新建一个叫 X 的项目"它会问放在哪个文件夹，说"有哪些项目"它报一遍。项目多、想全程用说的时候方便；不用它也行，工作台左边点就是了。

其他设置随便怎么说，模型听懂了用工具改："换成深色"、"字号放大两个号"、"麦克风换成 USB 那个"、"切到 pro"、"把打开程序的权限改成允许"。换模型、换厂商、改权限会先问你。

## 文件改动和撤回

它每次改文件，都会留一份改之前的内容（20 MB 以内的文件）：

![改动对比](ui/workbench-diff.png)

改错了：

- 点那个回答下面的「改回文件」，退的是那一轮；或者说"把文件改回去"，退的是最近一次；
- 文件后来又被别人改过的，不动它，并告诉你是哪个；
- 它新建的文件，改回去就是删掉它；
- 命令改的文件也认得出常见的几种（比如删除、移动、覆盖），认不出的退不回来。

"撤回上一句"退的是对话：那句话和它的回答都不算数，那句话放回输入框。退掉的几轮改过文件时，会问要不要一起改回去。

## 附件

给它看文件或图，三条路，都只传路径、不复制文件：

- **拖进窗口**：名字出现在输入框上面，点 × 去掉。一次最多 8 个，文件夹不收。
- **粘贴**：Ctrl+V。剪贴板里是截图（比如 Win+Shift+S 之后）时，先存成 `~/.voice-claude/clips/` 里的一个 PNG 再附上；是文字就照常粘进输入框。
- **口头**："看我剪贴板"。

DeepSeek 的 `deepseek-v4-pro` 只看文字：给它图片，它拿到的是电脑认出来的字；要看样子用 `deepseek-flash`。

## Word、Excel、PPT、PDF

不用装 Office 或 WPS，哪一家模型都能用：

- **看**："这份合同讲了什么""表里哪个月最高"。认 .docx、.xlsx、.pptx、.pdf；扫描的 PDF 用 Windows 自带的文字识别认字，数字要核对；老格式（.doc、.xls、.ppt）和加了密码的，先在 Word 或 WPS 里另存一份。
- **做**："写个放假通知，存成 Word""把这些数做成表格，加一行合计""用这篇文章做个 PPT，要红色的"。做出来的是普通文件，打开就能接着改。PPT 有封面、章节页、要点、表格、图片和讲稿，颜色有蓝、红、绿、紫、橙、灰。
- **改**："把租金改成 3500""把 B3 改成 1200"。只动说到的地方，字体、格式、公式都留着。说"用修订标出来"，就能在 Word 里逐条接受或拒绝。

改之前先问，改错了一样能[改回去](#文件改动和撤回)。PDF 只能看；"转成 PDF"要电脑上装了 Word 或 WPS。图表、合并单元格、公文红头做不出来；有模板的，让它在模板的副本上填。

## 用量

每轮回答下面有一行小字：这一轮的输入、输出 token，Claude 还有按标价折算的费用。设置 → 用量有今天和本次启动的合计；用 Claude 订阅时还有 5 小时和本周额度用了多少、什么时候重置，快用完时会提醒。说"用量怎么样"会念出来。

## 小窗口

想要一个放在屏幕角落、一直在最前面的小窗口：在程序文件夹的地址栏输入 cmd 回车，运行

```bash
run.bat --classic
```

用唤醒词叫出来的也是它。电脑上没有 Edge WebView2（Windows 10/11 一般都自带）或者组件没有装好时，`run.bat` 打开的也是它，里面写着缺什么、怎么补。

![在听](ui/preview-small-listening.png) ![等你回答](ui/preview-small-request.png)

- **状态条**的底色只回答一个问题：绿 = 麦克风开着，说话它听得见；琥珀 = 等你决定；灰 = 它在忙或闲着；粉 = 坏了。右上角写着接到了哪条线路，角标是没听的条数，点开是线路和后台任务。
- **申请卡**停在按钮上方，顶边的细条是剩余时间。答完搬进对话记录，写着你怎么回答的。
- **三个按钮**：说一段 / 发送 / 打断，开始 / 结束对话，静音。和快捷键是一回事。
- 它操作桌面时窗口缩成一小条移到右下角，做完或你一碰就恢复（`[ui] aside_for_desktop`）。

开场在总机，它问你要去哪个项目。窗口里的快捷键：Esc 关面板或设置页，End 回到最新，Ctrl+= / Ctrl+− 字号，Ctrl+, 设置，Ctrl+L 线路，Ctrl+T 置顶。拉到 640 像素以上宽，左边多一栏常驻的线路。

## 值守和唤醒词

双击 `standby.bat` 进入值守：只开着麦克风听唤醒词（默认"hi chat"），约占一个 CPU 核的 1%。听到后"叮"一声，几秒后小窗口打开，直接开始听你说；空闲 5 分钟后自己关掉，回到值守。唤醒词在本机识别，听到之前什么都不发出去；Windows 会一直显示麦克风在用。

设置 → 唤醒和值守：换唤醒词（英文的才稳；中文的常常叫不醒，还要先装 pypinyin）、现在就退到守卫、开机自动运行、退出时守卫留不留。口头说"唤醒词换成 xxx""开机自动运行守卫"也行。

唤醒词模型只能从 GitHub 下载，安装时连不上会跳过它，其他照常。

## 它什么时候问你

看文件、列文件夹、上网、跑普通命令、新建文件，它直接做。会先问你的：

| 权限表里的名字 | 管什么 | 默认 |
|---|---|---|
| 修改已有文件 | DeepSeek、Kimi、OpenAI key 的对话改一个已经在的文件；不管谁来回答，改已经在的 Word、Excel、PPT 文件 | 询问 |
| 运行高危系统命令 | 同上：命令会删除、覆盖、结束程序、关机、改系统设置、装卸程序、往外发东西、打开程序、运行下载来的代码 | 询问 |
| ok-use 运行系统命令 / 结束进程 / 删除或覆盖文件 | 桌面控制里会造成损失的几类 | 询问 |
| 占用鼠标键盘 | ok-use 要动你真的鼠标键盘；同意一次管 2 分钟 | 询问 |
| 看屏幕、点击、输入文字、按快捷键、滚动、打开程序 | 没装 ok-use 时每一步都问；装了 ok-use，只有「禁止」对它有效 | 询问 |
| 切换模型、切换服务商 | 口头换的时候问；自己在窗口里点的不问 | 询问 |
| 后台运行命令 | 把长任务放到后台 | 询问 |
| Codex 在沙箱外运行命令、改工作区外的文件 | 用 ChatGPT 订阅时，Codex 要出它的沙箱 | 询问 |
| 发消息给别的 Claude 会话 | 见[下面](#发给别的-claude-会话) | 询问，通透模式也问 |
| 自我修改并重启 | 见[让它改自己](#让它改自己) | 询问，通透模式也问 |
| 更新 voice-claude | 换程序文件 | 询问 |
| 一次批准一串步骤 | "打开记事本并输入 hello"问一次还是每步问 | 允许 |
| 账号里的其他连接器 | Claude 的对话挂不挂 Docs、Drive、Chrome 插件；它们动起来不经过这张表 | 禁止 |

问的时候念出来，同时出现一张卡片：

![申请](ui/workbench-request.png)

- 说"可以"，或按右 Alt，或点按钮，就做；说"不行"，或按右 Ctrl，就不做。
- 话里带"不、别、等、算了"的都算不行；听不清会再问一次，两次都没听清算不行；60 秒没回答算不行。
- 也可以在输入框里打"可以""不行"。

这道门在代码里：工具要先拿到你的"可以"才动手，不是靠模型自觉。它做没做过什么、你怎么答的，都记在日志里。

每一项在设置 → 权限里改成询问 / 允许 / 禁止，或口头说"把打开程序的权限改成允许"。

**判断不出来的事**：脚本文件里写了什么、别的程序替它删了什么，从命令上看不出来。有风险的东西放在有备份的文件夹里。

### 通透模式

嫌它问得多就打开（口头或权限页，打开前确认一次）。开着时表里"询问"的都直接执行，只有**删除、修改或覆盖已有文件**还会先说原因再问；换程序自己的文件（更新）、另起一个 Claude、标着"通透模式也问"的两项照样问。设成"禁止"的仍然禁止。

它认的是动作本身：按的键、输入的文字、命令、要改的文件；点击看的是按钮的名字。认不出的删除方式不会问。

### Claude 和 ChatGPT 订阅

这两家用的是官方程序，读写文件和跑命令归它们自己管：

- **Claude Code** 以 auto 模式运行，每个动作由它自己的风险检查把关，拿不准的直接拒绝。另外按前缀禁止了常见的删除命令和用命令行打开程序。
- **Codex** 在工作区沙箱里运行，出沙箱的命令和改工作区外的文件走上面的申请。

桌面控制、后台任务、换模型这些 voice-claude 自己的工具，不管谁来回答，都走上面那张表。

## 桌面控制

用的是开源的 [ok-use](https://github.com/ok-oldking/ok-use)：它按控件读写窗口，窗口在后台也能操作，不占你的鼠标键盘；浏览器走 Playwright。要自己装一次，在 PowerShell 里：

```powershell
uv tool install ok-use
```

没有 uv 就用 `py -m pip install --user ok-use`。装好重启 voice-claude。

- 看窗口、普通的点击和打字不问；跑命令、结束进程、启动脚本或用管理员身份启动、点"删除 / 覆盖"这类按钮、占用真的鼠标键盘，先问。
- 权限表里把「看屏幕」「点击」「输入文字」「按快捷键」「滚动」「打开程序」设成禁止，对它同样有效。
- 只有正在前面的那个对话能操作桌面，后台的不行。

没装 ok-use，或者 `[desktop] backend = "legacy"` 时，用 voice-claude 自己的桌面工具：截图、点鼠标、打字，会占用鼠标键盘，每一步都问；鼠标甩到屏幕左上角立刻中止；打开程序只认 `[desktop.apps]` 里的清单。

不想要这个功能：`[desktop] enabled = false`。设计说明在 [desktop-control.md](desktop-control.md)。

## 上网

直接说"查一下……"，或者给它一个网址。搜索用 Bing 中国，不行再用百度，都是国内直连、不用配置。要更干净的结果，在设置 → 搜索里填[博查](https://open.bochaai.com)的 key，之后先用博查。

搜索词发给搜索引擎，网页由你的电脑直接打开，内容再交给模型。要登录才能看的页面读不到。

## 后台任务

下载、编译、长脚本：说"放后台跑"，它先问你，然后脱离运行，你接着说别的。跑完会念一句。正在跑的列在左下角，说"后台怎么样了"也行。退出 voice-claude 会停掉它们，退出前先问你；窗口意外关掉不影响。

## 朗读

默认用本机的 Kokoro 声音，不联网。设置 → 朗读可以换声音、语速，或者换成在线引擎，语调更像真人；口头说"用 MiniMax 的声音""换回本机声音"也行：

- **MiniMax**：填 key 和 GroupId（都在 MiniMax 开放平台的账户页）。
- **OpenAI**：用「AI 服务商」页里 GPT 的 key。
- **Fish Audio**：填 key。默认用它的免费模型；充了额度（和网站积分分开，在 fish.audio 的开发者页充）把 `[tts] fish_model` 改成 `"s2.1-pro"`。音色来自它的公开音色库，填一个 32 位的音色 id，或者填名字让它搜用得最多的那个；说"换成某某的声音"一样。

切过去时先试念一句，不能用（余额不足、key 无效、连不上）就不换，并说明原因。用的时候某句读不出来，这一轮剩下的换回本机声音，下一轮再试。

关掉朗读时，回答可以有列表和表格；开着时它会说得短、能念。

## 白板

点右上角「白板」，或说"打开白板"。一块没有边界的画布（[Excalidraw](https://github.com/excalidraw/excalidraw)），每个文件夹一块，存在 `~/.voice-claude/boards/`，在这个文件夹里的对话共用。

- **它放**：一段文字、一张图、一个流程图；视角会跟到新放的东西那里。
- **你放**：画笔、文字、形状、贴图，鼠标、手写板、触屏都行。
- **让它看**：点「让它看」，当前视野截成图，连同图里的文字一起交给正在前面的那个对话。
- **分页**：上面一排页签，「＋」新的一页，双击当前页签删掉它（留备份）。
- 清空之前会先问你，并留一份备份。

## 记录

每个文件夹一份 Markdown，在 `~/.voice-claude/records/`：一个话题告一段落时，它记下做了什么、为什么、怎么做的、结果如何。下次在这个文件夹里开口、或者换了模型，最近的几条会读回去。说"记一下"也会记。像手机号、卡号、证件号、邮箱这样的内容会自动略去。

## 人设

一个人设 = 名字 + 声音 + 说话风格 + 语速，存在你自己的 `~/.voice-claude/personas.toml`，程序不预置任何角色。说"建一个人设"，它带你走一遍：起名字、把声音试通、写几句风格。说"换成某某人设"就切，声音先试念一句；"删掉某某人设"会先问你。

## 让它改自己

说"把你自己改一下，……"。它在 `~/.voice-claude/self-dev/` 里的一份副本上改，正在用的程序不受影响；改完要编译、导入、跑核心测试都通过，然后问你要不要换上，通透模式也问。你说可以，程序更新并重启；新版 60 秒内没起来，自动换回旧版。

权限规则、存 key 的代码、负责退回的守护程序，这几处不能这样改，只能自己动手。要求程序文件夹是用 git 克隆的；启动器装的不行。

## 发给别的 Claude 会话

用 Claude 的对话可以替你给 Claude 桌面版里开着的别的会话带话：说"跟论文写作辅助说：……"（用 Code 标签里会话的名字）。它念一遍内容，你同意才发；对方的回答以它的名字显示出来并念给你听。claude.ai 聊天里的对话收不到。

## 安装

**用启动器（推荐）**：从 [最新 release](https://github.com/dazauzai/voice-claude/releases/latest) 下载 `voice-claude.exe`（GitHub 打不开时用[加速链接](https://gh-proxy.com/https://github.com/dazauzai/voice-claude/releases/latest/download/voice-claude.exe)），放进一个新建的空文件夹双击。它把程序、Python 运行环境和语音模型（合计约 870 MB）下载到那个文件夹，逐项校验，然后拉起程序；以后双击它就是启动，顺手查更新。连不上 GitHub 时自动改走加速代理。中途断了再双击一次，下载好的部分不重下。第一次运行 Windows 会弹「已保护你的电脑」，点「更多信息」→「仍要运行」（启动器没有代码签名）。这样装的不需要 Python，`install.bat` 不适用；要修复就再双击 `voice-claude.exe`。

**手动装**：在[仓库页](https://github.com/dazauzai/voice-claude)点 Code → Download ZIP，解压（GitHub 打不开时用[加速链接](https://gh-proxy.com/https://github.com/dazauzai/voice-claude/archive/refs/heads/main.zip)），或者 `git clone https://github.com/dazauzai/voice-claude`。需要 Windows 10/11、约 1.2 GB 磁盘空间和 Python 3.11 以上。还没有 Python 就装 3.13（[官网下载](https://www.python.org/ftp/python/3.13.17/python-3.13.17-amd64.exe)，[国内镜像](https://registry.npmmirror.com/-/binary/python/3.13.17/python-3.13.17-amd64.exe)），安装时勾选 "Add python.exe to PATH"。然后双击 `install.bat`（Windows 默认隐藏扩展名，它可能显示为 "install"）。它先问一句要不要用 Claude 来回答，然后依次：

1. 创建运行环境 `.venv`；
2. 安装依赖；
3. 下载语音模型（约 640 MB：SenseVoice 识别、Silero VAD 断句、Kokoro 朗读、唤醒词；许可证见 [NOTICE.md](../NOTICE.md)）；
4. 开头选了要用 Claude、电脑上又没有官方 Claude Code 时，装一份（约 130 MB）。

下载源按实测的速度自动选：PyPI 或 GitHub 连不上、太慢时，改用清华 PyPI 镜像和 hf-mirror.com。中途失败了再双击一次，已完成的步骤会跳过，没下完的接着下。

两个选项，在程序文件夹的地址栏输入 cmd 回车后运行：`install.bat --mirror` 一律用国内镜像；`install.bat --with-claude` 补装 Claude Code。

### 接入 AI

双击 `run.bat`，点「填 API key」，任选一家，几家可以并存：

- **DeepSeek**、**Kimi（月之暗面）**：填 API key。
- **GPT（OpenAI）**：填 OpenAI API key；或用 ChatGPT 订阅——先装 OpenAI 的 Codex 命令行：从[官方发布页](https://github.com/openai/codex/releases)下载 Windows 版，把里面的 `codex.exe` 放到 `%LOCALAPPDATA%\Programs\Codex\bin\` 或 PATH 里的任意文件夹（npm 装的 `codex.cmd` 不支持），再点「用 ChatGPT 登录」（装好 Codex 才有这个按钮）。
- **Claude**：用自己登录的 Claude Code（Pro / Max 订阅，点「用 Claude 账号登录」），或填 Anthropic API key；两种都要装 Claude Code。

不用 `install.bat` 时：

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python scripts\download_models.py
```

要用 Claude 又没装官方 Claude Code，再加一句 `.venv\Scripts\pip install claude-agent-sdk`。

## 运行

双击 `run.bat`，或者：

```bash
.venv\Scripts\python -X utf8 -m voiceclaude
```

启动时会加载语音模型（约 3 秒；这时已经可以打字）并启动后台服务：一个看不见的独立进程，对话和后台任务都住在里面。窗口意外关掉时它还在，重新打开会接上。`.venv\Scripts\python -m voiceclaude.daemon --status` 看它在不在。

从嵌在别的程序里的终端（比如 IDE 的终端面板）启动时，后台服务会经 Windows 任务计划程序启动，免得那个程序关掉时它跟着停；这会留下一个名为 `voice-claude-daemon` 的计划任务。

日志：程序文件夹里的 `voice-claude.log`（窗口），`~/.voice-claude/daemon.log`（后台）。

## 配置

设置页里有的，在设置页里改最省事。全部配置在 `~/.voice-claude/config.toml`（第一次运行时从 [config.example.toml](../config.example.toml) 复制过去，每一项都有注释），改完重启程序。只能在文件里改、常用到的几项：

- `[hotkey]`：换键。可选 `right ctrl`、`left ctrl`、`pause`、`scroll lock`、`f13`–`f24`；第二个键 `send_key` 留空就不用。Shift、Caps Lock、Insert 单独按都有副作用，所以不提供。
- `[audio] barge_in`：用外放时改成 `false`。`min_level` / `level_ratio`：多响才算说话，噪音误触发就调大。
- `[claude] working_directory`：新对话默认在哪个文件夹。`effort`：Claude 的思考深度，`low` 回答最快。
- `[providers]`：各家用的模型名，和口头叫它的短名字。`[providers.deepseek] thinking = false` 关掉思考，回答更快。
- `[daemon] max_lines`：同时开几个对话，超过的先收起来，点它就接回来。
- `[desktop]`、`[desktop.apps]`：桌面控制的开关、后端，和自带桌面工具能打开的程序。
- `[replacements]`：识别常错的词，比如 `"Cloud" = "Claude"`。

API key 不在这个文件里，在 `~/.voice-claude/auth.json`（只有你能读）。总机的提示词可以用 `~/.voice-claude/manager-prompt.md` 覆盖。

## 更新

设置 → 更新和文件 → 检查更新，有新版就点更新；口头说"检查更新""更新一下"也行（动手前问你一次）。只换程序文件（几 MB），模型和你的设置不动，换之前整份备份，重启生效。依赖也有变化时它会说：退出后再双击一次 `install.bat`（用启动器装的是 `voice-claude.exe`）。

退回去：同一页的「上一个版本」→「退回」，或说"退回上一版"。备份只留最近一次更新的；要更早的版本，去 [release 页](https://github.com/dazauzai/voice-claude/releases)下载那一版的 zip，告诉它"用这个压缩包更新"和文件在哪儿。

来源按顺序试：GitHub、加速代理（`[update] proxy`，默认 gh-proxy.com 和 ghproxy.net）、Gitee 镜像（`[update] mirror = "用户名/voice-claude"`，要你自己建一个同步的镜像仓库）。拿到的包核对版本号，有校验和就比对，对不上不用。

## 隐私

- 语音识别和朗读（本机声音）都在你的电脑上，录音不保存、不上传。选了在线朗读，要念的文字发给那一家。
- 识别出来的文字、它读到的文件和网页、命令的输出，发给回答你的那一家。
- 模型看屏幕时，截图发给那一家。装了 ok-use 时看窗口不先问；不想让它看，把「看屏幕」设成禁止。
- 搜索词发给 Bing 中国、百度，或你填了 key 的博查。
- 总机为了听懂"去哪个项目"，提示词里带着项目索引：`~/.claude/projects` 里每个项目的路径、最近使用时间、别名和 `MEMORY.md` 的前几行。
- 留在本机、可以随时删的（`~/.voice-claude/` 里）：`sessions/` 对话、工具的输出、看过的图、它改过的文件的旧内容；`records/` 记录；`boards/` 白板；`clips/` 粘贴的截图；`daemon.log`、`manager/log/`、`jobs/`、`gateway.log`、`lines/`；程序文件夹里的 `voice-claude.log`、`desktop.log`。
- key 不进日志和窗口；对话里出现的像 key 的内容，存下来时会抹掉。

## 自带技能

`skills/` 是给模型读的使用手册：一份必读（`skills/README.md`，每个对话开场都带上）和按事分的技能（`skills/skills/<名字>/SKILL.md`）。每份一个套路：先把几条路和各自的代价一次说清，问你选哪条（只问这一次），然后一路做完，只在登录、填 key 这类必须你动手的地方停下，最后验证一遍再说"好了"。

Claude 的对话用 `--plugin-dir` 直接加载它们（要求 Claude Code 2.0.13 以上），名字是 `voice-claude:<名字>`；其他几家的提示词里有清单和路径，需要时自己读。技能文件只在程序文件夹里，不往 `~/.claude` 写。

有哪些：tts-online（在线朗读）、model-switch（换模型、换厂商）、settings-and-config（设置）、permissions-and-transparent（权限和通透模式）、background-jobs（后台任务）、desktop-pitfalls（操作桌面）、web-search（上网）、file-changes（文件改动和改回去）、self-modification（让它改自己）、relay-to-desktop-claude（转给别的 Claude 会话）、whiteboard（白板）、records-and-memory（记录）、attachments（附件）、china-network（国内网络）、wake-and-standby（唤醒词和守卫）、update（更新）。

## 测试

详见 [CONTRIBUTING.md](../CONTRIBUTING.md)：

- 单元测试（不需要模型、麦克风、网络或密钥，几分钟）：`.venv\Scripts\python -X utf8 -m unittest discover -s tests -t .`
- 小窗口 + 假后台（需要语音模型）：`.venv\Scripts\python -X utf8 scripts\frontend_harness.py`
- 整体自检（真的临时后台服务 + 真的模型，约 5 分钟，会花你的额度）：`.venv\Scripts\python -X utf8 scripts\selftest.py`。用合成的语音代替你说话，不碰你正在用的 voice-claude 和 `~/.voice-claude`。

## 已知限制

- 中文句子里的英文术语偶尔识别错，模型一般能按意思理解；常错的词可以加进 `[replacements]`。
- Kokoro 朗读中文夹英文时，英文单词的发音一般。
- 开口打断需要戴耳机（按键打断不需要）。
- 当焦点在以管理员身份运行的窗口上时，快捷键收不到。

## 结构

```
voiceclaude/
  窗口
    workbench.py / workbench_server.py / workbench_ui/   工作台：控制器、本机 HTTP + 事件流、页面
    app.py、ui_*.py            小窗口（Tk）
    voice_loop.py              两个窗口共用：录音、朗读、打断、排队、申请、固定说法
    settings_ops.py            两个窗口共用的设置
    app_requests.py / app_quit.py / app_attachments.py   线路递来的请求 / 退出 / 附件
    hotkey.py / audio.py / asr.py / tts.py / wake.py     按键、麦克风、识别、朗读、唤醒词
    text.py                    按句切分、听懂"可以 / 不行"和固定说法
    client.py                  连后台服务的那一小段
  后台服务（独立进程）
    daemon.py / switchboard.py 服务本体 / 线路、总机、权限门、信箱
    line.py                    一条线路 = 一个对话
    engine_native.py           DeepSeek、Kimi、OpenAI key：自己的引擎（一轮对话怎么走）
    native_api.py              问服务商：流式回答、断线重试、接着写
    native_context.py          给过模型的原文：存盘、太长时换成摘要
    native_calls.py            读懂写得不规整的工具调用，发现原地打转
    native_tools.py            自己的引擎带的工具（文件、命令、上网）
    documents.py / office*.py  读、做、改 Word、Excel、PPT
    pdf.py / ocr.ps1           读 PDF / 认出扫描件和图片里的字（Windows 自带的）
    vendor/                    pypdf，原样
    claude.py / engine_codex.py  Claude Code / Codex
    mcp_client.py              自己的引擎用来接工具服务器
    session_store.py           每个对话的记录、文件改动和改回去
    files.py / native_files.py 安全地写文件 / 命令改了哪些文件
    risk.py                    哪些命令和动作有风险
    web_search.py              搜索和读网页
    self_dev.py                让它改自己
    access.py / gateway.py     各家的接入 / LiteLLM（可选）
    projects.py / managers.py  项目索引 / 不用模型的总机
    jobs.py / records.py / board.py / personas.py / usage.py / update.py / relay.py
  给模型用的工具（MCP 服务器）
    mcp_server.py / manager_server.py / ok_use_mcp.py / desktop.py
skills/      给模型读的使用手册
docs/        整体结构、协议、桌面控制、截图
scripts/     安装、下载模型、看门狗（自我修改后重启）、测试工具
```

[整体结构](architecture.md)（英文）、[窗口和后台服务之间的协议](protocol.md)。这个项目在开发中大量使用了 Claude Code。

## 卸载

删掉程序文件夹（启动器装的：exe 所在的整个文件夹；手动装的：里面有 `.venv` 和 `models`）和 `~/.voice-claude`。开过「开机自动运行守卫」的，先在设置里关掉，或删掉「启动」文件夹（Win+R 输入 `shell:startup`）里的 `voice-claude 值守.lnk`。后台服务曾经经任务计划程序启动过的，再运行 `schtasks /delete /tn voice-claude-daemon /f`。ok-use、Codex、Claude Code 是你自己装的，各自卸载。

## 许可证

MIT（见 [LICENSE](../LICENSE)）。语音模型不在仓库里，安装时下载，各有自己的许可证；全部第三方组件和条款见 [NOTICE.md](../NOTICE.md)。
