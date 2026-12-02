# voice-claude manual

The short version is the [README](../README.en.md).

Talk instead of type: work with Claude Code by voice, on Windows. Mandarin and English can be mixed in one sentence; speech recognition and text-to-speech run entirely on your own machine. DeepSeek, Kimi and GPT (API key or ChatGPT plan) work too.

中文说明见 [guide.md](guide.md)。

An independent open-source project, not affiliated with or endorsed by Anthropic or OpenAI. Claude and Claude Code are trademarks of Anthropic; Codex and ChatGPT are trademarks of OpenAI.

## What it does

- **Hands-free conversation.** Tap the right Ctrl key twice and just talk. It hears when you have finished, answers out loud while the reply is still being written, then listens again. Tap once to say one thing; tap once while it speaks to stop it; with headphones on, simply start talking to stop its voice (its work continues, your words are queued).
- **A receptionist ("the manager").** The program opens on a manager line. Say a project name ("take me to the Atlas project") and it asks "connect you to Atlas?", then hands you over to that project's own Claude Code conversation, with its own directory and memory. Say "back to the manager" to switch. Projects are found automatically from Claude Code's own records; aliases can be added by voice.
- **A separate background service.** Lines and long-running jobs live in their own process, so a window that crashes or is restarted reconnects to them. Quitting (the window's × or 退出 voice-claude) stops it.
- **Background jobs.** "Run this in the background" starts a detached command with its output in a log file; it reports back when it finishes.
- **Desktop control with a hard gate.** It can look at the screen, click, type, press keys, scroll and open programs, but **every action is first asked out loud** ("I want to open Notepad, OK?"). Only your "yes" (spoken, or right Alt) runs it. The gate is in the tool code, not in a prompt. Typing announces the window it will land in.
- **Transparent mode (通透模式)**, for when the questions get too many: everything set to "ask" just runs, except deleting something and overwriting an existing file, which are still asked. The check looks at the action itself (keys, typed text, commands, file changes); for a click it can only use the model's name for the target. It recognises the common delete and overwrite actions, not every one, and it covers voice-claude's own tools only: Claude Code's own shell and file edits are checked by its auto mode instead.
- **A permissions table** you can query and change by voice ("set screenshots to no-ask"; changing it is itself confirmed out loud).
- **Three levels of interruption.** Talking only silences the voice; a single tap of right Ctrl stops the current turn; holding right Ctrl for 0.8 s is the emergency brake for every line and tool.
- **Access.** Use your own logged-in Claude Code (subscription) or an Anthropic API key stored only on your machine. DeepSeek and Kimi (Moonshot) keys work through their Anthropic-compatible endpoints, with Claude Code as the engine. GPT works with your ChatGPT plan through the official Codex CLI (Codex is then the engine), or with an OpenAI API key through a local LiteLLM translation layer. Without any access the program still starts: a rules-only manager reports on background jobs and switches providers; connecting you to projects needs access.

## Install

**With the launcher (recommended)**: download `voice-claude.exe` from the [latest release](https://github.com/dazauzai/voice-claude/releases/latest), put it in a new empty folder and double-click it. It downloads the program, a Python runtime, the speech models and the wake-word model (about 870 MB in all) into that folder, checks and unpacks each, then starts the program; later double-clicks start it and check for updates. When GitHub is out of reach it switches to relays (ghfast, gh-proxy, jsDelivr, hf-mirror). The first run shows Windows' "protected your PC" screen: click "More info" → "Run anyway" (the launcher is not code-signed). If it stops halfway, double-click again; finished downloads are kept. A folder installed this way has no `.venv`, so `install.bat` does not apply; to repair it, double-click `voice-claude.exe` again. No Python install needed.

**By hand**: Windows 10/11, Python 3.11 or newer (tick "Add python.exe to PATH" when installing it), and about 1.2 GB of disk space (LiteLLM adds about 550 MB).

Then double-click `install.bat` (Windows hides extensions, so it may show as "install", type "Windows Batch File"). It creates `.venv`, installs the packages, installs the Claude Code engine when the official Claude Code is not there (`claude-agent-sdk`, about 130 MB, a bundled copy of Claude Code that also runs DeepSeek and Kimi), downloads the speech models (about 640 MB: SenseVoice, Silero VAD, Kokoro; licenses in [NOTICE.md](../NOTICE.md)), and asks whether to add LiteLLM (about 550 MB; needed only for an OpenAI API key, not for the ChatGPT plan; later: `install.bat --with-gpt`). It picks download sources that answer: PyPI or the Tsinghua mirror, GitHub or hf-mirror.com (`--mirror` forces the mirrors). Run it again after a failure; finished steps are skipped.

Then double-click `run.bat`. The first start opens the AI 服务商 (AI service) page. Pick one:

- **Claude**: sign in with your own Claude Code (Pro / Max, the 登录… button), or enter an Anthropic API key.
- **DeepSeek**, **Kimi (Moonshot)**: enter an API key.
- **GPT (OpenAI)**: install the Codex CLI: download the Windows build from the [official releases](https://github.com/openai/codex/releases) and put its `codex.exe` in `%LOCALAPPDATA%\Programs\Codex\bin\` or any folder on PATH (the npm `codex.cmd` wrapper is not supported); then press GPT's 登录… to use your ChatGPT plan. voice-claude never touches the tokens. Or enter an OpenAI API key (needs LiteLLM).

They coexist; say "切到 DeepSeek" to switch.

Manual install without `install.bat`:

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\pip install claude-agent-sdk
.venv\Scripts\python scripts\download_models.py
```

## Run

Double-click `run.bat`, or:

```bash
.venv\Scripts\python -X utf8 -m voiceclaude
```

The first start loads the models (about 3 seconds) and starts the background service; you will hear "I am the manager, which project?". Each project's conversation continues where it left off. Your settings live in `~/.voice-claude/config.toml` (created from `config.example.toml` on first run); API keys in `~/.voice-claude/auth.json`.

Useful commands: `.venv\Scripts\python -m voiceclaude.daemon --status` shows whether the background service is running. Started from a terminal embedded in another app, the service is launched through the Windows Task Scheduler so it survives that app; this leaves a scheduled task named `voice-claude-daemon` (it only runs when called).

## The window

![Listening](ui/preview-small-listening.png) ![Waiting for your answer](ui/preview-small-request.png)

The window is meant to sit small and on top in a corner, read at a glance. Top to bottom:

- **Status bar**: a state orb and one line of large text. The colour of the whole bar answers a single question: **green = the microphone is open and it can hear you** (recording, listening, and during a conversation while it thinks or speaks, since you can talk over it); **dark amber = it is waiting for your decision**; grey = busy or idle; pink = broken. The orb's shape differs too: bars moving with your voice mean listening (with a frame: recording, tap again to send), a breathing blue disc means speaking, a spinner means thinking, a white square with a question mark means it is waiting for you. Mute is a badge on the orb, with " · 已静音" after the words; "通透" shows while transparent mode is on. The chip at the right names the current line; its badge counts unheard messages (amber when another line is waiting for you) and opens the lines-and-jobs panel.
- **Transcript card**: **你** (you), whoever answers (Claude, DeepSeek, GPT…) and **通知** (notice); tool calls ("· Bash …") and remarks step back as small grey lines. Scrolling up to read an old answer is not interrupted; a "↓ 回到最新" (back to latest) button appears instead.
- **Request card**: when it wants something approved, a yellow card docks above the buttons (visible even while you scroll or have the settings page open); the thin bar on top is the time left, the corner says "N 秒后算不行" (counts as no in N seconds). Answer by saying 可以 / 不行, or by key: right Alt (or the 可以 button) = yes, right Ctrl (or the 不行 button) = no. Once answered it moves into the transcript as a white card with your answer written on it ("你说：可以"). A background line's request is titled "后台的 Atlas 申请 · 点击" and the status bar says "Atlas 在等你".
- **Three buttons**: talk once / send / interrupt / drop the queue · N / no, start / end conversation, mute / unmute / yes; settings at the right. Buttons and keys do the same things.
- **Hint row**: one line of shortcuts that changes with the state; "隐藏" at its end hides it (`[ui] show_hints`, switchable again in settings).

![Speaking](ui/preview-small-speaking.png) ![Large window](ui/preview-large.png)

Wider than 640 logical pixels, the window gains a permanent left column with the lines and background jobs, and the text column is capped at 38 Chinese characters and centred.

The settings page (设置 or Ctrl+,, [screenshot](ui/preview-settings.png), [lower half](ui/preview-settings-bottom.png)) lives in the same white card: entries to the AI 服务商 (AI service) and 权限 (permissions) sub-pages at the top, then microphone, speaker, font size, always on top, the hint row, the config file, and "退出 voice-claude" at the bottom.

- The permissions page ([screenshot](ui/preview-permissions.png)) starts with the transparent-mode switch; below it, each permission is 询问 / 允许 / 禁止 (ask / allow / deny). Choosing a new value sends the sentence to the line as if you had said it, so it is still confirmed out loud.
- The AI service page ([screenshot](ui/preview-access.png); also "打开 AI 服务商" by voice) picks who answers, holds each vendor's key, and signs in through Claude Code or Codex; it opens by itself when nothing can answer.
- Quitting: the window's ×, "退出 voice-claude" and the line menu's quit row ([screenshot](ui/preview-menu.png)) all stop the background service and close the window, asking first when a line is answering or a job is running.

Keys inside the window: Esc closes the panel or a page, End goes back to the latest entry, PageUp / PageDown scroll, Ctrl+= / Ctrl+− change the font size, Ctrl+, opens settings, Ctrl+L the line panel, Ctrl+T toggles always-on-top. Font sizes 8–40 work; every part grows with the font.

## Keys

| Action | Effect |
|---|---|
| Right Ctrl, one tap | Start recording; tap again to send. While it works or speaks: stop it (if your own words are still queued, the first tap only drops the queue). On a request: no |
| Right Ctrl, two taps | Start / stop continuous conversation |
| Right Ctrl, hold 0.8 s | Emergency stop: every line and tool |
| Right Alt, one tap | Mute / unmute the microphone. On a request: yes |
| Right Alt, two taps | Send the queued words now, interrupting the current turn |
| Just talk (headphones) | Lowers, then stops its voice; its work continues; your words are queued |

Pauses shorter than 2 seconds do not cut you off (`[audio] silence_seconds`, or say "停顿长一点 / 短一点"). To think while you talk, with pauses of any length, say "切到说完了模式" (`[audio] end_by = "phrase"`): a pause no longer sends; the message goes when you end with "说完了" (or "好了", "发吧"). "切回停顿模式" switches back. Settings changed this way are remembered.

You can also type: the box at the bottom of the window, Enter to send, Shift+Enter for a new line. Typed text goes the same way as speech: it waits in the queue while a line is answering, fixed phrases work, and typing 可以 / 不行 answers a request card.

Standby and the wake word: double-click `standby.bat` to enter standby: only the microphone and the wake word run (default "hi chat", set in config.toml's `[wake]`; a Chinese wake word needs pypinyin), about 1 % of one CPU core. On the wake word you hear a tone and a few seconds later the window opens and listens; after 5 idle minutes (`idle_minutes`) it closes itself and standby listens again. Saying the wake word while the window is open and idle starts listening too. The settings page's 唤醒词 group has 开机自动进入值守 (a shortcut in Windows' Startup folder) and 现在进入值守. The wake word is recognised locally; nothing is sent before it is heard, and Windows shows the microphone as in use the whole time. The wake-word model is only on GitHub; install.bat skips it when GitHub cannot be reached and installs everything else. On quit, if standby is listening, it asks whether to keep it or stop it; tick 「记住，以后不再问」 to stop being asked (settings → 唤醒词 → 退出时, or `[ui] standby_on_quit`).

Sending to another Claude session in the desktop app: say "跟论文写作辅助说：……" (the name of a session in the Claude desktop app's Code tab). The line asks you once, "我想发给「论文写作辅助」：……，可以吗？", and on yes sends your words unchanged; that session's answer appears in the transcript under its name and is read out. The permissions page's 发给其他 Claude 会话 switch can be set to allow or deny; transparent mode does not skip this question. Only Code-tab sessions can be reached, not claude.ai chats.

Usage: a small line under each reply shows that turn's input and output tokens (and, on Claude lines, the cost at list price). The settings page's 用量 group shows today's and this run's totals and, with a Claude subscription, how much of the 5-hour and weekly quota is used and when it resets; saying "用量怎么样" reads it out. You are told when a quota is about to run out.

Rewind: say or type "撤回上一句" on its own (repeatable; a sentence like "把那个提交撤回" still goes to the model), or right-click one of your sentences in the transcript → 从这里重来. The conversation goes back to just before it and the sentence goes into the box; if the dropped turns changed files, it asks whether to change them back (Codex lines can rewind only the conversation).

Fixed phrases the program understands locally (in Chinese): "撤回上一句" undo the last sentence, "回到总机" back to the manager, "接杂项" scratch line, "进入后台模式" background mode, "后台怎么样了" how is the background doing, "关掉后台服务" shut down the background service, "撤销排队" drop the queued words, "打开 AI 服务商" open the AI service page, "打开通透模式" / "关闭通透模式" transparent mode on / off, "结束对话" end the conversation. Say them on their own (a lead-in such as 好, 能不能 or 帮我 is fine); inside a longer sentence they go to the model as ordinary words.

## Configuration

Everything is in `~/.voice-claude/config.toml`; see the comments in [config.example.toml](../config.example.toml). The main knobs: the hotkey, microphone and speaker (part of a device name), the pause that ends an utterance, barge-in on/off (off for loudspeakers), the Claude model and effort (the manager has its own, used on Claude), who answers (`[providers]`: Claude, DeepSeek, Kimi or GPT, with their model names; keys go in on the AI service page), the desktop allow-list of programs, the permissions table and transparent mode (`[permissions] transparent`), and word replacements for frequent mis-recognitions. The manager's prompt can be overridden with `~/.voice-claude/manager-prompt.md`.

## Tests

- Unit tests (no models, microphone, model service or keys; this is what CI runs): `.venv\Scripts\python -X utf8 -m unittest discover -s tests`
- Front-end harness with a fake background service: `.venv\Scripts\python -X utf8 scripts\frontend_harness.py`
- Full self-test with a real temporary background service and a real model (about 5 minutes, uses your quota; it starts real processes and may speak, so run it while nobody else is using the computer): `.venv\Scripts\python -X utf8 scripts\selftest.py`

See [CONTRIBUTING.md](../CONTRIBUTING.md) for the testing rules (never inject keystrokes, never touch the copy of voice-claude you are using).

## Privacy

- Audio is processed on your CPU and is never stored or uploaded.
- The recognised text goes to the provider you chose (through Claude Code or Codex), as when you use them in a terminal.
- Screenshots: when the model looks at the screen, an image of the whole screen (shrunk to 1280 px wide) goes to that provider. With 看屏幕 set to allow, or in transparent mode, that is no longer asked first.
- To understand "take me to …", the manager's prompt carries a project index: every project's path from `~/.claude/projects`, its last-active time, aliases and the first lines of its `MEMORY.md`. It goes to whichever provider the manager uses.
- Logs hold what you said, the answers and the text to be typed; they are local files you can delete at any time: `voice-claude.log` and `desktop.log` in the program folder; `daemon.log`, `manager/log/`, `jobs/`, `gateway.log` and `lines/*/codex-stderr.log` in `~/.voice-claude/`. Keys never appear in logs or in the window.

## Reading aloud

The local Kokoro voice is the default, no network needed (`[tts] voice` picks the voice, `speed` the rate). The 引擎 (engine) box under settings → 朗读 switches to one of three online engines with natural prosody; saying "用 MiniMax 的声音" or "换回本机声音" does the same:

- **MiniMax**: a key and a GroupId (both on the MiniMax platform's account page).
- **OpenAI**: the GPT API key from the AI 服务商 page.
- **Fish Audio**: a key; its free model by default (`[tts] fish_model = "s2.1-pro-free"`, no API credit needed); once you add API credit (separate from the site's points, on fish.audio's developer page) set `"s2.1-pro"`; a paid model without credit drops to the free one and says so. The voice comes from its public voice library. Put a 32-character voice id, or a name (a character, an author) to search for the most-used match, in 「Fish 音色 id 或名字」; saying "换成某某的声音" does the same, and "有哪些声音" lists the voices used on this machine.

Switching to an online engine first tries one sentence; if it cannot read (no balance, bad key, no network) nothing changes and you are told why. When a sentence fails later, the local voice reads it, the window says why, the rest of that turn stays local and the engine is tried again next turn. A burst that trips a rate limit waits and retries, and queued short sentences go as one request. Configuration under `[tts]`: `engine` (kokoro / minimax / openai / fish), `minimax_voice`, `openai_voice`, `fish_voice`; keys live in `~/.voice-claude/auth.json`.

## Whiteboard

Say "打开白板" (or settings → 白板 → 打开) and the current project's board opens in its own window: an unbounded canvas ([Excalidraw](https://github.com/excalidraw/excalidraw)), one per project, stored under `~/.voice-claude/boards/`. The line can put text, a picture it made (SVG / PNG) or a simple shape on it, and the window scrolls there. You draw with Excalidraw's own tools (mouse, pen, touch). 「让它看」 at the bottom right hands the current view, with every text on it, to the line; the line can also ask to look by itself. Pages work like slides: a row of tabs above the canvas, 「＋」 for a new page, a double-click on the current tab deletes it (with a backup); lines use `board_page_list / board_page_new / board_page_switch / board_page_delete`, and `board_show` goes to the current page unless `page=` says otherwise, so the window and the line always look at the same page. The view follows what a line puts there (`focus=false` on `board_show` leaves it), and `board_focus(id | "all" | "latest")`, `board_pan(dx, dy)` and `board_zoom("in" | "out" | number)` let the line move it itself. When the board is brought to the front, the main window and the pet stop being topmost until you click back. Clearing the board is asked first and keeps a backup. "白板过来" brings the board window to the front. Its title ends in "— voice-claude", so desktop control treats it as its own window and never clicks it.

## Desktop pet

Settings → 显示 → 桌宠. She is voice-claude's body on the desktop, four things with one job each:

- **Her face** says what the line is doing: calm (idle), bright eyes (listening to you), head tilted (thinking), mouth moving (speaking), a questioning face (waiting for your answer), an earnest one (waiting for your permission), eyes closed in a smile (done), a dark face (something went wrong).
- **Where she stands** says where the work is: home while you use the computer (drag her anywhere; that is home now, and it is remembered); beside the spot a beat before each click while the line drives the desktop, with clicks passing through her; by the request card when it needs you; home again when the turn is done.
- **Her bubble** says the words: the sentence being heard right now, the question and how to answer it, the reason something failed, the receipt of a command.
- **The dot by her head** says whether it needs you: amber for your words, red for your permission or an error.

**Another look (pet packs)**: a pack is the body `pet.png`, seven faces `pet/<face>.png` and `pet/clips.json`, the same shape as the bundled one, under `~/.voice-claude/pets/<name>/`; the program ships only its own. Say "做一个某某的桌宠" and the line first tells you the cost (image generation on your own Codex login, about a minute a picture: seven with a reference picture, eight without) and that the character is for your personal use, then runs `pet_pack_create` as a background job (asked out loud; `job_status` for progress); when it is done, "换成某某的桌宠" (`pet_switch`) swaps it in at once, as does settings → 显示 → 桌宠包; `pet_pack_list` lists them, `pet_pack_delete` removes one (asked first). A reference picture should be a standing, front-facing figure on a plain background; chibi proportions give the best faces. The script is `scripts/mascot/make_pet_pack.py` and can be run by hand.

She turns see-through under your mouse; a click is a pat. Commands: "桌宠过来" (come to the mouse), "桌宠回家" (go home), "收起桌宠" (put her away), "桌宠出来" (bring her out). A line can ask the `pet` tool where she is and what she is doing (`status`) or put a sentence in her bubble (`say`). When a tool has been silent for two minutes she goes back to "thinking" and says so. Her place and switch are kept in `~/.voice-claude/pet.json`; the design is in [docs/pet-design.md](pet-design.md) (in Chinese).

## Attachments

Three ways to show it a file or a picture; all of them pass the path and copy nothing (the model reads it with Read, images included):

- **Drop on the window**: drag files from Explorer onto the main window. Their names appear in a row above the text box; × removes one. The next thing you say or type goes out with the paths after it. At most 8 at a time; folders are not taken.
- **Paste**: Ctrl+V in the window. Files in the clipboard are attached; a screenshot (after Win+Shift+S, say) is first written to `~/.voice-claude/clips/clip-<time>.png`, the one case that touches the disk; text pastes into the box as usual.
- **By voice**: "看我剪贴板", "把刚复制的发给它". The window handles it and says back "附上了一张图：xxx".

The line also has a `clipboard` tool: tell it "look at what I copied" and it reads your clipboard: files as paths, a screenshot saved to a PNG as a path, text as text.

The transcript shows file names only (附件：a.png、b.md), never the whole path.

## Personas

A persona is a name, a reading engine and voice, a speaking style and a speed, kept in your own `~/.voice-claude/personas.toml`; the program ships no character (a voice from a public library is fine for personal use, not ours to bundle). Say "建一个人设" and the line walks you through it: a name, the voice tried out (`set_voice`; Fish Audio searches its library by name), a few sentences of style, `persona_create`. "换成某某人设" is `persona_switch`: engine, voice and speed change (one sentence is tried first), that line speaks in character from the next sentence, and every other line carries the style from its next start; "删掉某某人设" is asked out loud first. Settings → 人设 shows who it is now and switches. `get_settings` names the persona.

## Updating

Settings → 高级 → 检查更新, then 「更新到 X」 when there is a newer version; saying "检查更新" / "更新一下" works too (it asks once before changing anything). Only the program files change (a few MB): `.venv`, the models and your settings stay, the old files are backed up to `~/.voice-claude/update/backup-<old version>/` first, and a restart makes it take effect; when the requirements changed it tells you to run install.bat first.

Going back: Settings → 高级 → 「退回上一版」 (greyed out until the first update), or say "退回上一版" / "撤销更新"; a line can call `update(mode="undo")`. It puts the backup from before the last update back, again program files only, restart to take effect. Only the last update's backup is kept; for an older version download its zip from the [releases page](https://github.com/dazauzai/voice-claude/releases) and say "用这个压缩包更新" (`update(mode="from_zip", path=…)`).

Sources are tried in order and the first that answers wins: the version from GitHub, jsDelivr or a Gitee mirror; the zip from GitHub, a GitHub relay (`[update] proxy`, by default ghfast.top and gh-proxy.com, editable or empty) or the Gitee mirror (`[update] mirror = "user/voice-claude"`, a mirror repository you create on Gitee yourself, synced from GitHub). Every zip is checked for the version number, and against the release checksum when there is one. Failing all of that, give it a GitHub zip someone downloaded and tell it where the file is.

## Licenses

voice-claude is MIT licensed ([LICENSE](../LICENSE)). Speech models and other third-party components are not in the repository and have their own licenses and terms; see [NOTICE.md](../NOTICE.md). Claude Code is Anthropic's software and Codex is OpenAI's, both installed and logged in by you; voice-claude never logs in on your behalf and never touches the tokens.

This project was written with heavy use of Claude Code.

## Uninstall

Delete the program folder (launcher install: the whole folder the exe sits in; manual install: it holds `.venv` and `models`) and `~/.voice-claude`. If you turned on 开机自动进入值守 (standby at login), turn it off under Settings → 唤醒词 first, or delete `voice-claude 值守.lnk` from the Startup folder (Win+R, `shell:startup`). If the background service was ever started through the Task Scheduler, also run `schtasks /delete /tn voice-claude-daemon /f`.

## Documentation

`architecture.md` (how the pieces fit), `protocol.md` (the protocol between the window and the background service), `desktop-control.md` (desktop control and its gate).
