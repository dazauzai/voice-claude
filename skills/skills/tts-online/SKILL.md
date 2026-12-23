---
name: tts-online
description: 用户要"有语气""好听一点"的声音，或提到在线语音、MiniMax、OpenAI 语音、TTS 时用。只是在本机声音里换一个（"换个男声"）不用这份，直接 set_voice。
---

# 接在线语音

本机 Kokoro 不要网、不要钱，但语气平。带韵律的声音要接 MiniMax 或 OpenAI；本机随时可退回。

| 用户说 | 你敲 |
|---|---|
| "用 OpenAI 的声音""换成在线的" | `tts_ready` openai → `set_tts_engine` openai |
| "用 MiniMax" | `tts_ready` minimax → `set_tts_engine` minimax |
| "用 Fish Audio""要某个角色/别人训好的声音" | `tts_ready` fish → `set_tts_engine` fish → `set_voice` 角色名（按名搜音色库）或 reference_id |
| "换回本机""不要在线了" | `set_tts_engine` kokoro |
| "key 存好了" | `tts_ready` 那家，再 `set_tts_engine` |
| "换个女声 / 男声 / 有哪些声音" | `set_voice` 女声 / 男声 / 声音 id；`list_voices` 列当前引擎的 |

## 摊牌

一次说清，不一步一问：

| 路线 | 网络 | 门槛 | 要拿到的 |
|---|---|---|---|
| MiniMax | 国内直连 | 实名认证后才能充值；按量即可 | API key + GroupId |
| OpenAI | 要梯子 | 绑能付美元的卡，最低 5 美元 | API key |
| Fish Audio | 直连可达 | 注册；默认走免费模型，要更好的再充 API 额度；公开音色库里别人训好的声音都能用，动漫角色多 | API key |

念法：「三条路。MiniMax 国内直连，要实名认证才能充值；OpenAI 要梯子、要能付美元的卡；Fish Audio 能用别人训好的角色声音，注册就行，有免费模型。都不想要就留本机声音。」

走不通就直接说：没梯子或不绑外卡 → OpenAI 不行；不实名 → MiniMax 不行；都不行 → 留本机，说"暂不支持"。

## 选择

问一句：MiniMax、OpenAI，还是先不换。只问这一次。

## 走完

**MiniMax**
1. 【用户】登录 platform.minimax.cn，实名，充值。
2. 【用户】新建 API key（起名 voice-claude）；设置 → 空间管理，复制 Default 空间的 GroupId。
3. 【用户】voice-claude 设置 → 朗读，粘 key 和 GroupId，保存。
4. 【你】`tts_ready` 参数 `minimax` 确认，再 `set_tts_engine` 参数 `minimax`。

**OpenAI**
1. 【用户】登录 platform.openai.com，Billing 充值。
2. 【用户】API keys 建一把（起名 voice-claude，Restricted，只勾 Audio），当场复制。
3. 【用户】voice-claude 设置 → AI 服务商 → GPT，粘进 API key 框，保存。
4. 【你】`tts_ready` 参数 `openai` 确认，再 `set_tts_engine` 参数 `openai`。

**Fish Audio**
1. 【用户】登录 fish.audio，建一把 API key，当场复制。
2. 【用户】voice-claude 设置 → 朗读，粘进 Fish Audio 的 key 框，保存。
3. 【你】`tts_ready` 参数 `fish` 确认，再 `set_tts_engine` 参数 `fish`。
4. 【你】`set_voice` 填角色或音色名（按名搜音色库取第一个）或 reference_id；`list_voices` 列最近用过的。

**退回本机**：`set_tts_engine` 参数 `kokoro`。

网页可以用 open_path 替用户打开到对的页面。

## 停下让用户做的

走完里标【用户】的每一步：说"你来做这步，做完说一声"，然后等。key 不进对话，auth.json 不读。

## 验证

`set_tts_engine` 成功后说一句话让用户听：有语气、有停顿就成了。嫌声音不对：`set_voice` 女声 / 男声，或 `list_voices` 让他挑，下一句就换，不用重启。`tts_ready` 说没有，或返回带"key 没填"：第 3 步没存上，请用户再存，重做第 4 步。

## 坑

| 现象 | 做法 |
|---|---|
| 想改 `[tts] engine` 或 `openai_voice` 配置文件 | 不要，改文件要重启。用 `set_tts_engine` / `set_voice`，即时生效 |
| MiniMax 报 1008 | 余额为零，请用户充值 |
| MiniMax 报 1002 RPM | 每分钟请求数超限（免费 10、充值 20）；程序会退避重试和合并短句，仍频繁就等一会儿 |
| `tts_ready` 说"只有三种引擎" | 正在跑的程序是旧版，让用户重启 |
| Fish 按名搜不到音色 | 换英文/日文名再搜，或让用户在 fish.audio 音色库复制 reference_id |
| Fish 报 402 Insufficient API credit | 付费模型要在 fish.audio/app/developers/billing 单独充 API 额度（和网站积分分开）；没充就用免费模型 s2.1-pro-free，程序默认走它 |
| OpenAI 建 key 时提示"之后看不到" | 让用户当场复制，错过只能作废重建 |
| 粘 key、点保存要你来做 | 做不了，voice-claude 自己的窗口桌面工具碰不了，请用户点 |
| 桌面上点不动、按键被拒 | 按 desktop-pitfalls 处理 |
