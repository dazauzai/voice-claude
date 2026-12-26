---
name: china-network
description: 用户在中国大陆，要接一家在线服务（模型、语音）之前先判断走不走得通；或提到"连不上""要不要梯子""国内能不能用"，或安装、下载模型失败时用。
---

# 国内网络

接在线服务前先过这一份："国内要梯子"说在前面，比注册到一半发现打不开省得多。

| 用户说 | 你敲 |
|---|---|
| "连不上 / 是不是断网了 / 查一下网络 / 代理是不是没开" | `check_network`，把它说的那一句告诉用户 |
| "接 OpenAI / 换成 GPT / 用 Claude key"（在国内） | 先问"能打开 openai.com 吗"，能再转 tts-online / model-switch |
| "接 MiniMax / DeepSeek / Kimi" | 直接转 tts-online / model-switch |
| "安装卡住 / 模型下不动" | 让用户关掉那个窗口再双击一次（见走完），从断掉的地方接着来 |

## 摊牌

| 服务 | 国内 | 备注 |
|---|---|---|
| MiniMax（语音、模型） | 直连 | 实名才能充值 |
| DeepSeek（模型、语音） | 直连 | 一个 key 两样都能用 |
| Kimi（模型） | 直连 | 海外账号换 base_url |
| OpenAI（语音、GPT、Codex 登录） | 要梯子 | 要能付美元的卡 |
| Anthropic 直连（Claude 登录、API key） | 要梯子 | |
| 上网搜索（Bing 中国、百度、博查） | 直连 | 博查要 key。前两家常常不给程序结果，这时「自动」会再问国外的 Parallel，连不上就跳过 |
| Fish Audio（语音） | 直连 | |
| GitHub、Hugging Face（模型下载） | 时好时坏 | 安装脚本自动换镜像 |
| 本机识别和朗读 | 离线 | |

## 选择

没梯子、不绑外卡：只给直连那几家，海外的说"暂不支持"。有梯子：都列，让他选。用户问要不要梯子，只答哪些服务需要。

## 走完

- 选定一家：【你】转到 tts-online 或 model-switch。
- 安装或模型下载慢、失败：【用户】程序文件夹里有 `python` 文件夹的，再双击 `voice-claude.exe`（它自己换下载源）；没有的，再双击 `install.bat`。还是慢：在程序文件夹的地址栏输入 cmd 回车，运行 `install.bat --mirror`（一律用清华 PyPI 和 hf-mirror.com）。
- Python 下不动：【用户】用 README 里的 npmmirror 镜像下载。

## 停下让用户做的

标【用户】的步骤，以及开关梯子、改 Windows 的代理设置、注册、实名、付款：说一句"你来做，做完说一声"，然后等。

## 验证

让用户在浏览器打开那家的官网（网址在 tts-online / model-switch 走完里），打得开再往下。不确定处境时直接问"你现在能打开 openai.com 吗"。接好以后 `check_network`：说"连得上……API key 能用"才算通。安装类：install.bat 跑完没有红字。

## 坑

| 现象 | 做法 |
|---|---|
| 梯子开着，国内服务反而慢或被风控 | 接 MiniMax、DeepSeek 时让用户先关掉试 |
| 说"代理开着，可是代理软件没开" | 代理软件退出时没有收好 Windows 的代理设置，什么都连不上。让用户打开代理软件，或者到 Windows 设置 → 网络和 Internet → 代理，关掉「使用代理服务器」；不用命令替他改 |
| 用户说某家"应该能连" | 没实测过就让他先打开官网看，不替他猜 |
