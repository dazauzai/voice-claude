---
name: settings-and-config
description: 用户要改 voice-claude 自己的设置（颜色、字号、麦克风、扬声器、声音、语速、要不要念、要不要弹通知、干活时电脑睡不睡、停顿、搜索引擎、快捷键、开机值守、桌面控制开关），或问"配置文件在哪""改了要不要重启""key 存在哪""怎么占这么多内存"时用。
---

# 设置和配置

活配置：`~/.voice-claude/config.toml`（仓库里的 config.example.toml 只是样板，注释就是说明书）。密钥在同目录 `auth.json`，设置页写入，你不读。

| 用户说 | 你敲 |
|---|---|
| "字大一点 / 小一点" | `get_settings` 看当前 → `set_font_size` ±2 |
| "换成深色 / 太亮了 / 跟着系统" | `set_theme` dark / light / auto |
| "别念了，我看就行 / 还是念给我听" | `set_read_aloud` false / true |
| "别弹通知了 / 打开通知" | `set_notify` false / true |
| "干活时别让电脑睡着 / 让电脑照常睡" | `set_keep_awake` true / false |
| "换麦克风 / 扬声器" | `list_devices` → `set_microphone` / `set_speaker` 名字的一部分 |
| "换个声音 / 女声 / 说快点" | `list_voices` → `set_voice`（本机认名字编号，在线认 id 或"女声 / 男声"）；`set_speed` 当前 ±0.2 |
| "打开设置 / 打开权限那一页" | `open_settings`，page 给页名（access、memory、permissions、usage……） |
| "回到总机 / 去杂项线" | `switch_line` manager / scratch |
| "进入后台模式 / 后台怎么样了" | `background` on / status |
| "今天用了多少 / 花了多少钱 / 余额还有多少" | `usage_status` |
| "查一下网络 / 怎么连不上" | `check_network` |
| "开个新对话" | `new_chat`，要在某个文件夹里开就给 folder |
| "搜索换成百度" | `set_search` baidu / bing_cn / parallel / bocha / auto |
| "别那么快打断我 / 停顿长一点" | `set_silence_seconds` 当前 +0.5 |
| "切到说完了模式 / 停顿模式" | `set_end_by` phrase / pause |
| "边说边出字 / 说完再出字" | `set_live_text` true / false |
| "现在的设置是什么" | `get_settings` |
| "改快捷键 / 默认的工作文件夹" | 改 config.toml 那一个键，让用户重启 |

## 摊牌

先说属于哪一类：

| 要改的 | 工具 | 生效 |
|---|---|---|
| 字号 | `set_font_size` | 立刻 |
| 麦克风 / 扬声器 | `set_microphone` / `set_speaker`（先 `list_devices`） | 立刻 |
| 朗读的声音（本机或在线）/ 语速 / 引擎 | `set_voice`（先 `list_voices`）/ `set_speed` / `set_tts_engine` | 立刻 |
| 颜色、要不要念、看不到窗口时弹不弹通知、干活时电脑睡不睡 | `set_theme` / `set_read_aloud` / `set_notify` / `set_keep_awake` | 立刻 |
| 切线路、新对话、后台模式、用量、查网络、打开设置页 | `switch_line` / `new_chat` / `background` / `usage_status` / `check_network` / `open_settings` | 立刻 |
| 搜索引擎 | `set_search`（博查的 key 用户在设置页填） | 立刻 |
| 停顿几秒算说完 / 断句方式 / 说话时当场出不出字 | `set_silence_seconds` / `set_end_by` / `set_live_text` | 立刻 |
| 模型、厂商、权限、通透模式 | 见 model-switch、permissions-and-transparent | 立刻或下一轮 |
| 记不记用户的习惯和情况 | 见 records-and-memory | 立刻 |
| 唤醒词、开机值守 | 见 wake-and-standby | 立刻 |
| 语音听错、写错的词 | 见 misheard-words | 立刻 |
| 快捷键、灵敏度、耳机打断、后台服务、总机、默认工作文件夹、桌面开关 | 改配置文件 | 重启后 |
| API key、GroupId | 用户在设置页填 | 立刻 |

`get_settings` 看当前值。

## 选择

能口头改的直接改，不问。要重启的：说"我改文件，你重启才生效"，问现在改还是等会儿。

## 走完

- 口头改：【你】调工具，转述返回。
- 改文件：【你】读 `~/.voice-claude/config.toml`，只改那一个键，保留注释；【用户】关掉程序再双击 run.bat。
- 用户问某个键什么意思：【你】读 config.example.toml 那段注释念给他。
- API key、GroupId：【用户】在设置页填。

## 停下让用户做的

标【用户】的步骤：说一句"你来做，做完说一声"，然后等。你打不开也关不了程序。

## 验证

口头改的：`get_settings` 回读。改文件的：用户重启后再 `get_settings`。

## 坑

| 现象 | 做法 |
|---|---|
| 要改 `[tts] engine` 或在线声音 | 不走文件，用 `set_tts_engine` / `set_voice`，见 tts-online |
| "怎么占这么多内存""第一次说话怎么要等一下" | 听写和朗读的两个模型第一次用到时才装，合计约 700 MB，装上就留着，退出才放掉。想少占：`set_read_aloud` false，或 `set_tts_engine` 换成在线的，重启后朗读那个就不装了 |
| 设备名记不全 | 写一部分即可（"USB MIC"），按包含匹配 |
| "电脑一直别睡"，没在干活也不睡 | `set_keep_awake` 只管干活的时候；请用户在 Windows 设置的「系统 → 电源」里改 |
| "电脑怎么一直不睡" | `get_settings` 里写着现在为了什么没睡（你正在答的这一轮也算）。列着后台任务就问要不要停；只有这一轮，就是别的程序，或一直开着的麦克风 |
| 扬声器是开机后才插的 | `set_speaker` 会重启音频再接，正在说的话会断，先说一声 |
| 用户想把快捷键换成 Shift / Caps Lock / Alt / Insert | 不行，原因在配置文件注释里，念给他 |
