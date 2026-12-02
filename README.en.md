[中文](README.md) | **English**

# voice-claude

Talk to Claude Code on Windows instead of typing.

Mandarin and English can be mixed in one sentence. Speech recognition (SenseVoice) and speech output (Kokoro) run on your own CPU; besides Claude it works with DeepSeek, Kimi and GPT. Anything that touches your computer is asked out loud first, and only your "yes" runs it.

<img src="docs/ui/preview-small-speaking.png" width="315" alt="voice-claude reading an answer aloud">

## What it costs

Settle this before downloading. Recognition and speech run on your own machine for free; what costs something is who answers you, and you need at least one:

| Who answers | What you need | Reachable from mainland China |
|---|---|---|
| Claude | a Claude subscription (sign in to your own Claude Code) or an Anthropic API key | no: anthropic.com must be reachable |
| DeepSeek, Kimi | an account on their platform, credit, and an API key; billed by use | yes |
| GPT | a ChatGPT subscription (plus Codex) or an OpenAI API key (needs a card that pays in USD) | no |

Online voices (MiniMax, OpenAI, Fish Audio) are optional; without one it uses the local voice. About 1.2 GB of disk; the first download is about 870 MB. With no provider reachable the program installs and opens, but nobody answers.

## Five-minute start

**The easy way**: download `voice-claude.exe` from the [latest release](https://github.com/dazauzai/voice-claude/releases/latest), put it in a new folder and double-click it. It downloads the program, a Python runtime and the speech models (about 870 MB) into that folder, checks them and starts the program; later double-clicks start it and check for updates. GitHub out of reach falls back to a relay. The first double-click shows Windows' "protected your PC" screen: click "More info" → "Run anyway" (the launcher is unsigned and earns its reputation through downloads).

**By hand**: you need Windows 10 or 11, Python 3.11 or newer, and about 1.2 GB of disk space. Get Python from [python.org](https://www.python.org/downloads/windows/) and tick "Add python.exe to PATH" when installing it.

1. Download or clone the repository:

   ```
   git clone https://github.com/dazauzai/voice-claude
   ```

2. Double-click `install.bat` (Windows may show it as "install"). It creates `.venv`, installs the packages and downloads the speech models (about 640 MB); if Claude Code is not installed it adds a bundled copy. In China use `install.bat --mirror`; if it fails halfway, run it again.
3. Double-click `run.bat`. The first start opens the AI 服务商 (AI service) page, where you pick who answers: Claude through your own Claude Code (登录…, sign in) or an Anthropic API key; DeepSeek and Kimi with an API key; GPT with a ChatGPT plan (install [Codex](https://github.com/openai/codex/releases) first) or an OpenAI API key. Several can be set up and switched by voice.
4. When you hear "我是总机，要去哪个项目？" ("I'm the manager, which project?"), tap right Ctrl, talk, tap again to send. Say a project's name and the manager puts you through to it; with no project yet, say "新建一个叫 X 的项目" (new project called X) and it asks which folder.

Manual install and the details of each provider are in the [manual](docs/guide.en.md#install).

## Usage

| Action | Effect |
|---|---|
| Right Ctrl, one tap | Start recording; tap again to send. While it works or speaks, a tap interrupts it |
| Right Ctrl, two taps | Continuous conversation on / off: you talk, it answers out loud, then listens again |
| Right Ctrl, hold 0.8 s | Emergency stop for every line and tool |
| Right Alt, one tap | Mute / unmute the microphone; on a request = yes |
| Right Alt, two taps | Stop this turn and send what you just said |

In continuous conversation with headphones on, just start talking to stop its voice; your words are queued. Pauses under 2 seconds don't cut you off; for pauses of any length say "切到说完了模式" and end with "说完了" to send. When you can't talk, type in the box at the bottom and press Enter.

Some things are a single sentence, handled by the window itself without the model (a lead-in like 好 or 帮我 is fine):

| Say | What happens |
|---|---|
| "去 Atlas", "回到总机" | Switch lines (connecting to a project is confirmed first) |
| "切到 DeepSeek", "把模型切换成 sonnet" | Switch provider or model, asked first |
| "撤回上一句" | The conversation goes back before that sentence; it lands in the box to edit |
| "打开白板", "白板过来" | This project's whiteboard: it draws, you draw, 「让它看」 lets it look |
| "看我剪贴板", "把刚复制的发给它" | Files or a screenshot in the clipboard go with your next sentence; files can also be dropped on the window or pasted with Ctrl+V |
| "桌宠过来 / 回家 / 收起 / 出来" | The desktop pet: her face says what it is doing, her place says where the work is |
| "用 MiniMax 的声音", "换成某某的声音" | Switch the reading engine or the voice |
| "检查更新", "更新一下", "退回上一版" | Update the program files only (a few MB), or go back to the backup from before the last update; restart to apply |
| "用量怎么样", "后台怎么样了" | Today's usage, the background jobs |
| "打开通透模式" / "关闭通透模式" | Fewer questions (see below) |
| "停顿长一点", "把字号放大两个号" | Change a setting by voice; it is remembered |

More, with the details in the [manual](docs/guide.en.md):

- [Reading aloud](docs/guide.en.md#reading-aloud): the local voice by default; for natural prosody switch to MiniMax, OpenAI or Fish Audio (a public voice library, searched by name). Switching tries one sentence first; when the online voice fails, the local one reads and the window says why.
- [Whiteboard](docs/guide.en.md#whiteboard): one Excalidraw canvas per project; mouse, touch and pen all draw.
- [Desktop pet](docs/guide.en.md#desktop-pet): face, place, bubble and a small dot, one job each; clicks pass through her while it drives the desktop. For another look, say "做一个某某的桌宠" and the line makes a pet pack on your own image-generation credit.
- [Standby and the wake word](docs/guide.en.md#keys): double-click `standby.bat`, say "hi chat" and the window opens listening.
- [Personas](docs/guide.en.md#personas): a name, a voice and a speaking style; "换成某某人设" switches; none bundled, the line builds yours with you.
- [Updating](docs/guide.en.md#updating): GitHub out of reach falls back to a relay or a Gitee mirror.
- Records: each project keeps notes of what was done, why and how it turned out, read back when the project is opened again.
- Bundled skills: a manual the model reads; for multi-step requests it lays out the options first, then carries the chosen one through.

## Approvals and desktop control

It asks out loud before doing anything on your computer, and a yellow request card appears above the buttons. If it's going to type, it says which window the text goes into:

> 我想打开记事本，然后在记事本里输入文字 hello，可以吗？
> (I'd like to open Notepad and type "hello" in it. OK?)

Only a yes runs it: say 可以 (yes) or 不行 (no), or press right Alt for yes and right Ctrl for no. A negation anywhere counts as no; no answer within 60 seconds is a no. The gate is in the tool code, not in a prompt. Each action can be set to ask, allow or deny on the 权限 (permissions) page or by voice. Move the mouse to the top-left corner of the screen to stop mouse and keyboard actions at once.

**Transparent mode (通透模式)**: when the questions get tiresome, turn it on by voice or on the 权限 page. Anything set to ask then just runs, except deleting something or overwriting an existing file, which are still asked with the reason given first. It covers voice-claude's own tools only; Claude Code's own shell commands and file edits are checked by Claude Code's auto mode. Details in the [manual](docs/guide.en.md#what-it-does).

## Configuration

Everything lives in `~/.voice-claude/config.toml`, created from `config.example.toml` with every option commented; API keys in `~/.voice-claude/auth.json`, readable only by your account. Changes made on the settings page or by voice are written back.

## Privacy

- Audio stays on your computer. Recordings are not stored or uploaded.
- The recognized text goes to the provider you chose.
- When the model looks at the screen, a screenshot of the whole screen goes to that provider. You're asked first, unless 看屏幕 (look at the screen) is set to allow or transparent mode is on.
- The manager's prompt includes a project index: each project's path from `~/.claude/projects`, when it was last used, its aliases and the first lines of its `MEMORY.md`.
- Logs contain what you said. They are local files you can delete: `voice-claude.log` and `desktop.log` in the program folder; `daemon.log`, `manager/log/` and `jobs/` in `~/.voice-claude/`. API keys never appear in logs.
- Attachments travel as paths, never as copies; the model reads them itself. Only a screenshot pasted from the clipboard is written to a PNG under `~/.voice-claude/clips/`, which you can delete.

## Known limits

- English terms inside Chinese sentences are sometimes misrecognized. Add a replacement under `[replacements]` in the config.
- Kokoro's English pronunciation inside Chinese sentences is so-so.
- The hotkeys don't work while an app running as administrator has focus.

## When something goes wrong

- Read the sentence on screen first: it names the step that failed and what to do.
- Logs: `voice-claude.log` in the program folder (the window) and `~/.voice-claude/daemon.log` (the background service). They contain what you said, never a key.
- Open an [issue](https://github.com/dazauzai/voice-claude/issues/new/choose) and fill in the template's three things: what you did, what it said (quote or screenshot), the last few dozen lines of the log.
- Security problems (a key that may have leaked, a way around the spoken confirmation) go through the private channel in [SECURITY.md](SECURITY.md), not a public issue.

## Uninstall

Delete the program folder (launcher install: the whole folder the exe sits in; manual install: it contains `.venv` and `models`) and `~/.voice-claude`. If you turned on 开机自动进入值守 (standby at login), turn it off in Settings first, or delete `voice-claude 值守.lnk` from the Startup folder (Win+R, `shell:startup`). If you ever started the background service from a terminal inside another app, remove the scheduled task it left with `schtasks /delete /tn voice-claude-daemon /f`.

## Documentation and contributing

- [Manual](docs/guide.en.md) ([中文](docs/guide.md)): the window, every config option, the permission table, reading aloud, the whiteboard, the pet, updating, tests
- Design notes: [architecture](docs/architecture.md), [the protocol between the window and the background service](docs/protocol.md) (in Chinese), [desktop control](docs/desktop-control.md) (in Chinese)
- [Contributing](CONTRIBUTING.md) (in Chinese, with an English summary), [third-party components and licenses](NOTICE.md) (in Chinese)

## License

MIT, see [LICENSE](LICENSE). The speech models are not in this repository; they are downloaded during install and each has its own license, see [NOTICE.md](NOTICE.md).

This is an independent project, not affiliated with or endorsed by Anthropic or OpenAI. Claude and Claude Code are trademarks of Anthropic; Codex and ChatGPT are trademarks of OpenAI. You install and sign in to Claude Code and Codex yourself; voice-claude never signs in for you and never touches your tokens. This project was written with heavy use of Claude Code.
