[中文](README.md) | **English**

# voice-claude

Put an AI to work on Windows by talking to it: look things up, change files, run commands, operate the desktop. Typing works just as well.

DeepSeek and Kimi need nothing but an API key and are reachable from mainland China; Claude and GPT work too. Speech recognition (SenseVoice) and speech output (Kokoro) run on your own CPU, and Mandarin and English can be mixed in one sentence. Before it deletes something, changes an existing file or runs a risky command it asks out loud, and only your yes runs it. The interface is in Chinese.

<img src="docs/ui/workbench.png" width="820" alt="The voice-claude workbench: conversations on the left, the current one on the right">

## What it costs

Settle this before downloading. Recognition and speech run on your own machine for free; what costs something is who answers you, and you need at least one:

| Who answers | What you need | Reachable from mainland China |
|---|---|---|
| DeepSeek, Kimi | an account on their platform, credit and an API key; billed by use; nothing else to install | **yes** |
| Claude | a Claude subscription or an Anthropic API key; both need Claude Code installed | no: anthropic.com must be reachable |
| GPT | an OpenAI API key, or a ChatGPT subscription plus Codex | no |

Online voices (DeepSeek, MiniMax, OpenAI, Fish Audio) are optional; without one it uses the local voice. About 1.2 GB of disk; the first download is about 870 MB. With no provider reachable the program installs and opens, but nobody answers.

## Five-minute start

**The easy way**: download `voice-claude.exe` from the [latest release](https://github.com/dazauzai/voice-claude/releases/latest), put it in a new folder and double-click it. It downloads the program, a Python runtime and the speech models (about 870 MB) into that folder, checks them and starts the program; later double-clicks start it and check for updates. If GitHub is out of reach it uses a relay. The first double-click shows Windows' "protected your PC" screen: click "More info" → "Run anyway" (the launcher is unsigned and earns its reputation through downloads).

**By hand**: you need Windows 10 or 11, about 1.2 GB of disk space, and Python 3.11 or newer. Without Python, install [3.13](https://www.python.org/ftp/python/3.13.17/python-3.13.17-amd64.exe) and tick "Add python.exe to PATH" when installing it.

1. On the [repository page](https://github.com/dazauzai/voice-claude) choose Code → Download ZIP and unpack it, or clone it:

   ```
   git clone https://github.com/dazauzai/voice-claude
   ```

2. Double-click `install.bat` (Windows may show it as "install"). It first asks whether you want Claude to answer (only Claude needs another 130 MB), then creates `.venv`, installs the packages and downloads the speech models (about 640 MB). It downloads from whatever is quick where you are; if it fails halfway, double-click it again and it goes on.
3. Double-click `run.bat` to open the workbench. The first time, press 填 API key (enter an API key) and paste a DeepSeek, Kimi or GPT key; for Claude sign in through your own Claude Code; for a ChatGPT plan install [Codex](https://github.com/openai/codex/releases) first. Several can be set up side by side.
4. Type, or tap right Ctrl, talk, and tap again to send. To have it work in a folder, use the folder button next to 新对话 (new conversation).

Manual install and the details of each provider are in the [manual](docs/guide.en.md#install).

## Usage

On the left are your conversations. Each has its own folder, model and context and goes on where it left off; when you change the model, what was said goes along. What it thought, every tool it used and every file it changed is listed in the conversation and opens on a click, tables and Word files with [the cells and words that are other ones now](docs/guide.en.md#which-cells-which-words); 改回文件 puts the files back. When a piece of work is done, a [delivery note](docs/guide.en.md#the-delivery-note) stands under the answer: the files it made (a click opens them), what was not done, and what you should check.

| Keys | Effect |
|---|---|
| Right Ctrl, one tap | Start recording; tap again to send. While it works or speaks, a tap interrupts it |
| Right Ctrl, two taps | Continuous conversation on / off: you talk, it answers, then listens again |
| Right Ctrl, hold 0.8 s | Emergency stop for every conversation and tool |
| Right Alt, one tap | Mute / unmute the microphone; on a request = yes |
| Right Alt, two taps | Stop this turn and send what you just said |

The words are shown while you speak; what is sent is the whole of it, recognized once more when you have finished. In continuous conversation with headphones on, just start talking to stop its voice; your words are queued. Pauses under 2 seconds don't cut you off; for pauses of any length say "切到说完了模式" and end with "说完了" to send.

Some things are a single sentence, handled by the program itself without the model (a lead-in like 好 or 帮我 is fine):

| Say | What happens |
|---|---|
| "开个新对话" | A new conversation |
| "撤回上一句" | The conversation goes back before that sentence, which lands in the box to edit |
| "停一下", "别念了" | Stops what it is doing; stops only the voice while the work goes on |
| "把文件改回去" | The files it changed last are put back, after asking |
| "放回原处", "把删掉的文件拿回来" | The files it just moved, renamed or deleted go back where they were |
| "交付单", "做了哪些文件" | Reads out what the work has come to: its files, what was not done, what to check |
| "改了哪几格", "改了哪几段" | Reads out what it just changed in a table or a Word file: B2, from 1200 to 1500 |
| "打开白板", "白板过来" | This folder's whiteboard: it draws, you draw, 让它看 lets it look |
| "看我剪贴板", "把刚复制的发给它" | Files or a screenshot in the clipboard go with your next sentence; files can also be dropped on the window or pasted with Ctrl+V |
| "转成文字" | Recordings and videos that you dropped in become [text with times](docs/guide.en.md#recordings-and-videos-as-text), on your computer and without an AI |
| "关掉朗读" / "打开朗读" | Answers are only shown, or read out |
| "思考调深一点" / "关掉深度思考" | It thinks longer before it answers from now on; or not at all, and answers at once |
| "打开通透模式" / "关闭通透模式" | Fewer questions (see below) |
| "回到总机" | To the manager, who knows your projects: say "去 Atlas" and it puts you through |
| "花了多少钱", "后台怎么样了" | What was spent and what is left on the account, the background jobs |
| "退回上一版" | Back to the program from before the last update |

Everything else can be said any way you like; the model uses its tools for it: "切到 DeepSeek" (switch provider), "换成深色" (dark theme), "字号放大两个号" (bigger text), "停顿长一点" (wait longer), "检查更新" (check for updates). Changes are remembered.

More, with the details in the [manual](docs/guide.en.md):

- [Word, Excel, PowerPoint, PDF](docs/guide.en.md#word-excel-powerpoint-pdf): reads them all, scans too; writes and edits the first three in place, puts charts into new and existing files and changes the ones there, without Office installed.
- [Meeting minutes](docs/guide.en.md#meeting-minutes): drop in the recording and get what was settled, what is to be done and what is still open, each with its time in the recording; one click makes it a Word file.
- [The web](docs/guide.en.md#the-web): searches with Bing China, then Baidu, then Parallel, without a key; when nothing is found it says why.
- [The desktop](docs/guide.en.md#desktop-control): with [ok-use](https://github.com/ok-oldking/ok-use) installed it works windows and the browser in the background, leaving your mouse and keyboard alone.
- [Background jobs](docs/guide.en.md#background-jobs): downloads, builds and other long work run on their own while you go on talking; until it is done, a computer that is plugged in does not go to sleep by itself.
- [Reading aloud](docs/guide.en.md#reading-aloud): the local voice by default; for natural prosody switch to DeepSeek (the key that answers you, about ¥0.3 per 1000 characters), MiniMax, OpenAI or Fish Audio (a public voice library, searched by name). Switching tries one sentence first; when the online voice fails, the local one reads and the window says why.
- [Whiteboard](docs/guide.en.md#whiteboard): one Excalidraw canvas per folder; mouse, touch and pen all draw.
- [Earlier conversations](docs/guide.en.md#earlier-conversations): everything said can be searched, or just ask "上周那个表格放哪了" (where did that table go); a whole conversation exports to Word.
- [Shortcuts](docs/guide.en.md#shortcuts): keep a request you make again and again; after that its name, spoken or picked with `/`, is enough.
- [Misheard words](docs/guide.en.md#misheard-words): a name, a product or a term that was heard wrongly is corrected once and written right from then on.
- [Your own skills and MCP servers](docs/guide.en.md#your-own-skills-and-mcp-servers): pick a folder, paste a configuration, or say "帮我接上高德地图的 MCP" (connect me to the MCP server of this map service), and every model can use it; before it is installed you see where it comes from, what it runs and what it may do.
- [Scheduled tasks](docs/guide.en.md#scheduled-tasks): "every morning at nine, the weather and the news", and it does it by itself, also while voice-claude is closed if you switch that on; "call me in half an hour", and it reminds you.
- [Memory](docs/guide.en.md#memory): say "from now on, reports in SimSun 12" once and every conversation does so; see, change and delete what it remembers in the settings.
- [Records](docs/guide.en.md#records): each folder keeps notes of what was done, why and how it turned out, read back next time.
- [Standby and the wake word](docs/guide.en.md#standby-and-the-wake-word): double-click `standby.bat`, say "hi chat" and a small window opens listening.
- [Personas](docs/guide.en.md#personas): a name, a voice and a speaking style; none bundled, it builds yours with you.
- [Changing itself](docs/guide.en.md#changing-itself): it edits a copy of its own code, runs the tests, and swaps it in after your yes; a version that does not start within 60 seconds is rolled back.
- [When it cannot connect](docs/guide.en.md#when-it-cannot-connect): no network, a proxy program that is not running, the provider itself, or a bad key: it looks, and tells you in one sentence what to do.
- [Updating](docs/guide.en.md#updating): if GitHub is out of reach it uses a relay or a Gitee mirror.
- [Bundled skills](docs/guide.en.md#bundled-skills): a manual the model reads; for multi-step requests it lays out the options first, then carries the chosen one through.

For a small window in a corner of the screen, run `run.bat --classic` in the program folder.

## When it asks

Reading files, the web, ordinary commands and new files it simply does. It asks before:

- changing, moving or renaming an existing file, deleting, overwriting;
- risky commands: ending programs, changing system settings, installing software, putting files on another computer, sending things out;
- taking over your mouse and keyboard;
- switching model or provider, background jobs, updating the program, messaging another Claude session.

The question is read out and shown on a card:

> 要修改 报告.md，可以吗？
> (I want to change 报告.md. OK?)

Say 可以 (yes) or 不行 (no), use the buttons, or press right Alt for yes and right Ctrl for no. A negation anywhere counts as no; without an answer it waits, and a Windows notification tells you when you are looking at something else. The gate is in the code, not in a prompt. 都允许 on a card stops the questions of that kind in this conversation. Every item can be set to allow or deny on the 权限 (permissions) page or by voice.

A command that deletes a whole drive, your user folder or the system folders, formats a drive or deletes the restore points is [not run even with a yes](docs/guide.en.md#when-it-asks). What Codex runs inside its own sandbox is not covered.

With a Claude or ChatGPT subscription, commands and files are checked by Claude Code's auto mode and Codex's sandbox instead of the first two items above.

**Transparent mode (通透模式)**: turn it on when the questions get tiresome. It then asks only before deleting something, changing or overwriting an existing file, or putting a file on another computer, with the reason first; messages to other sessions and changes to its own program are still asked too. Details in the [manual](docs/guide.en.md#when-it-asks).

## Configuration

Everything lives in `~/.voice-claude/config.toml`, created from `config.example.toml` with every option commented; API keys in `~/.voice-claude/auth.json`, readable only by your account. Changes made on the settings pages or by voice are written back.

## Privacy

- Audio stays on your computer. Recordings are not stored or uploaded. Recordings and videos become text on your computer too; only when you ask about what is said in them, or want minutes of a meeting, does the text go to the company that answers you.
- The recognized text, the files and pages it reads and what it remembers about you go to the provider you chose.
- Searches go to Bing China and Baidu, and to Parallel when those give nothing of use; after two such searches in a row, to Parallel first for half an hour. Parallel is a US company whose terms allow it to train its models on them; pick Bing 中国 or 百度 in settings → 搜索 to leave it out. With a Bocha key they go to Bocha first. Pages are opened directly from your computer.
- When the model looks at the screen, the screenshot goes to that provider. With ok-use, looking at windows is not asked about; set 看屏幕 (look at the screen) to deny if you don't want it.
- The manager's prompt includes a project index: each project's path from `~/.claude/projects`, when it was last used, its aliases and the first lines of its `MEMORY.md`.
- Conversations, the old contents of files it changed, and logs are local files you can delete: `sessions/`, `memory.json`, `words.json`, `records/`, `daemon.log`, `manager/log/` and `jobs/` in `~/.voice-claude/`; `voice-claude.log` and `desktop.log` in the program folder. API keys never appear in logs.
- Attachments travel as paths, never as copies; the model reads them itself. Only a screenshot pasted from the clipboard is written to a PNG under `~/.voice-claude/clips/`, which you can delete.

## Known limits

- English terms inside Chinese sentences are sometimes misrecognized; [correct one once](docs/guide.en.md#misheard-words) and it is remembered.
- Kokoro's English pronunciation inside Chinese sentences is so-so.
- The hotkeys don't work while an app running as administrator has focus.

## When something goes wrong

- Read the sentence on screen first: it names the step that failed and what to do.
- Logs: `voice-claude.log` in the program folder (the window) and `~/.voice-claude/daemon.log` (the background service). They contain what you said, never a key.
- Open an [issue](https://github.com/dazauzai/voice-claude/issues/new/choose) and fill in the template's three things: what you did, what it said (quote or screenshot), the last few dozen lines of the log.
- Security problems (a key that may have leaked, a way around the spoken confirmation) go through the private channel in [SECURITY.md](SECURITY.md), not a public issue.

## Uninstall

Delete the program folder (launcher install: the whole folder the exe sits in; manual install: it contains `.venv` and `models`) and `~/.voice-claude`. If you turned on 开机自动运行守卫 (standby at login) or voice-claude 关着的时候也做 (scheduled tasks while it is closed), turn them off in the settings first; if it no longer opens, delete `voice-claude 值守.lnk` and `voice-claude 定时任务.lnk` from the Startup folder (Win+R, `shell:startup`) and restart the computer before you delete the rest. If you ever started the background service from a terminal inside another app, remove the scheduled task it left with `schtasks /delete /tn voice-claude-daemon /f`.

## Documentation and contributing

- [Manual](docs/guide.en.md) ([中文, more detailed](docs/guide.md)): the window, the options, the permission table, reading aloud, the whiteboard, updating, tests
- Design notes: [architecture](docs/architecture.md), [the protocol between the window and the background service](docs/protocol.md) (in Chinese), [desktop control](docs/desktop-control.md) (in Chinese)
- [Contributing](CONTRIBUTING.md) (in Chinese, with an English summary), [third-party components and licenses](NOTICE.md) (in Chinese)

## License

MIT, see [LICENSE](LICENSE). The speech models are not in this repository; they are downloaded during install and each has its own license, see [NOTICE.md](NOTICE.md).

This is an independent project, not affiliated with or endorsed by Anthropic, OpenAI, DeepSeek or Moonshot AI. Claude and Claude Code are trademarks of Anthropic; Codex and ChatGPT are trademarks of OpenAI. You install and sign in to Claude Code and Codex yourself; voice-claude never signs in for you and never touches your tokens. This project was written with heavy use of Claude Code.
