---
name: model-switch
description: 用户说"切到 Opus / Sonnet / Fable""换成 DeepSeek / Kimi / Gemini / GPT""用 Claude"，说"以后想深一点""别想那么久""打开深度思考"，或问"现在是什么模型""哪家能用"时用。
---

# 换模型、换厂商、调思考深浅

换型号用 `switch_model`，换厂商用 `switch_provider`。两个工具都自己口头申请，你不先问，直接调、转述结果。思考深浅也用 `switch_model`，只填 `thinking`，不用问。

| 用户说 | 你敲 |
|---|---|
| "切到 Opus / Sonnet / 飞五" | `switch_model` 用户说的词 |
| "切到 DeepSeek / Kimi / Gemini / GPT / 用 Claude" | `provider_ready` 那家 → `switch_provider` 那家 |
| "以后想深一点 / 别想那么久" | `switch_model` 只填 `thinking`：深一点 / 浅一点 |
| "打开 / 关掉深度思考" | `switch_model` 只填 `thinking`：深 / 不思考 |
| "现在是什么模型""想得多深" | `get_settings` |
| "哪家能用" | `provider_ready` 五家各一次 |

## 摊牌

只换型号：不摊牌，直接 `switch_model`。

换厂商或问哪家能用：

| 厂商 | 要什么 | 网络 | 型号 |
|---|---|---|---|
| Claude | 装了 Claude Code，并且登录过或填了 API key | 要梯子 | opus / sonnet / fable（fable 最强、慢且贵） |
| DeepSeek | API key | 国内直连 | flash / pro |
| Kimi | API key | 国内直连 | k3 / pro / fast |
| GPT | Codex 登录过 ChatGPT，或 API key | 要梯子 | sol / luna |
| Gemini 订阅（Antigravity） | 装了 Antigravity CLI 并登录 Google | 要梯子 | neon / carbon / helium / hydrogen / orchestrator-neon / orchestrator |
| Gemini（API） | API key | 要梯子 | flash / lite |

念法：「Claude 要装 Claude Code 再登录或填 key、要梯子；DeepSeek 和 Kimi 国内直连、要 key；GPT 要梯子，登录过 ChatGPT 的 Codex 就能用，否则要 key。」国内网络判断见 china-network。

思考深浅：不摊牌，直接调。只管这个对话；自己的引擎马上生效，Claude 这一轮结束后，Codex 下一句起。要不思考而它关不掉的，工具会调到浅，照它说的转述。各家能选的：

| 模型 | 能选 |
|---|---|
| DeepSeek | 不思考 / 浅 / 深 / 最深 |
| Kimi | 浅 / 深 / 最深（关不掉） |
| Claude | 浅 / 中 / 深 / 很深 / 最深 |
| GPT（ChatGPT 订阅） | 浅 / 中 / 深 / 很深 |
| GPT（API key） | 不能调 |
| Gemini 订阅（Antigravity） | 浅 / 中 / 深 / 很深（carbon 为 浅 / 中 / 深；orchestrator 不能调） |
| Gemini（API key） | 不思考 / 浅 / 中 / 深 |

## 选择

问一句：换哪家，或哪个型号。用户已说了名字就不问。

## 走完

**换型号**：【你】`switch_model`，参数用用户说的词（"飞五"也认）。工具说"只能是…"就念可选名，不自己猜。

**换厂商**
1. 【你】`provider_ready` 参数 claude / deepseek / kimi / openai / gemini / antigravity。用户说 Gemini 订阅、谷歌订阅时选 antigravity，在 AI 服务商页通过 Antigravity CLI 登录 Google。gemini 单独使用 API key。
2. 能用：【你】`switch_provider`，转述"这一轮结束后生效，对话保留"。
3. 不能用：【用户】官网注册、充值、建 key（DeepSeek platform.deepseek.com；Kimi platform.kimi.com；OpenAI platform.openai.com；Gemini aistudio.google.com/apikey）→【用户】设置 → AI 服务商，粘 key，保存 →【你】回到第 1 步。

## 停下让用户做的

标【用户】的步骤：说一句"你来做，做完说一声"，然后等。key 不进对话。

## 验证

下一轮 `get_settings`；或让用户问一句"你现在是哪个模型"，你答时报型号。换厂商后对话尽量保留但不保证一字不差，提前说一句。

## 坑

| 现象 | 做法 |
|---|---|
| 在总机上调 `switch_provider` | 换的是默认和所有项目线，不是一条，先说清 |
| 前面说过的话 | 换厂商时程序会带过去：说过的话和改过哪些文件。命令和工具的输出不带；很长的对话只带后面一段 |
| 换厂商中间用户连着下指令 | 等引擎重连完再接，告诉用户稍等 |
| DeepSeek 看不了图 | pro 只认文字，切到 flash |
| 用户嫌慢 | 先把思考调浅，DeepSeek 还能关掉；Kimi 关不掉，还慢就换 fast 型号，不用换家 |
| 用户说"这个再想想" | 只是这一个问题：想清楚再答，不调设置 |
| 用户报"型号不存在" | 型号名在 `[providers.*]` 里改，以各家文档为准，不自己猜 |
