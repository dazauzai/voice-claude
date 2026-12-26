# Architecture

How voice-claude fits together. The protocol between the two processes is in [protocol.md](protocol.md); the desktop tools and their gate in [desktop-control.md](desktop-control.md) (both in Chinese).

Three rules explain most choices below: the simplest implementation that works; the feel of the interaction comes first; whatever can do damage is asked about first, and that gate lives in code, never in a prompt.

## Processes

```
window (pythonw -m voiceclaude)             background service (pythonw -m voiceclaude.daemon)
  the workbench page, or the small window      switchboard: conversations, manager, permission gate
  microphone, VAD, speech recognition          jobs (detached background commands)
  text-to-speech, hotkeys                      control endpoint (127.0.0.1 HTTP: POST /ask, …)
  client.py ── TCP, one JSON per line ──►       │
                                                ├─ a conversation or a project: one line each
                                                │     NativeSession    DeepSeek, Kimi, OpenAI key
                                                │     claude -p        Claude
                                                │     codex app-server ChatGPT plan
                                                ├─ line "manager"  the same engines, or plain rules
                                                ├─ line "scratch"  the same engines
                                                └─ MCP tool servers, the same for every engine
                                                      mcp_server.py      settings, permissions, jobs, web, file changes
                                                      ok_use_mcp.py      ok-use behind the gate, or desktop.py
                                                      manager_server.py  the manager's: connect, new project
```

- **The window** owns audio and the screen and nothing else. It talks to the service only through `client.py` (`DaemonClient`). If the service is not running, `connect()` starts it detached; when the window lives inside a host's job object (a terminal embedded in another app), the service is started through the Task Scheduler so that it outlives the host (`daemon.py`, `scripts/run_daemon.py`).
- **The background service** (`daemon.py` + `switchboard.py`) owns every model process. One window at a time; a new one replaces the old (which gets `bye`). Quitting the window calls `shutdown`; a window that crashes leaves the service running, and the next one connects to it again.
- **Lines** (`line.py`): one line = one conversation with its own working folder and its own engine. Ids: `manager`, `scratch`, `chat-…` (made in the workbench), `p-…` (a project). `max_lines` limits how many are open; the least recently used one is closed and opens again where it stopped.
- **The manager** routes you to projects ("去 Atlas"), creates projects and reports on the background. It knows the project index (`projects.py`: built from `~/.claude/projects`, plus the aliases in `~/.voice-claude/projects.toml`). Without any AI connected it is a set of rules (`managers.py`). In the workbench it is a page of its own that you see after "回到总机"; with the small window it is where you start.
- **Jobs** (`jobs.py`): "run this in the background" starts a detached command with its output in `~/.voice-claude/jobs/<id>.log`; it reports back when it ends.

## Who answers: providers and engines

`access.py` decides per provider whether it can answer and how:

| Provider | Route | Engine |
|---|---|---|
| DeepSeek, Kimi | API key, straight to the vendor | `NativeSession` (`engine_native.py`) |
| Claude | the user's own logged-in Claude Code (`subscription`), or an Anthropic API key | Claude Code (`claude.py`) |
| GPT | the user's own Codex login with a ChatGPT plan (`codex_login`) | Codex (`engine_codex.py`) |
| GPT | OpenAI API key, straight to the vendor | `NativeSession` |

- `engine_native.py` is the loop itself: send the messages, run the tools the model asks for (files, commands, web, and the MCP servers above through `mcp_client.py`), send the results back, until it answers. Standard library only. `native_api.py` asks the vendor for one answer and brings it to its end: it waits when the vendor is busy, and takes the answer up again where the connection went or the length limit cut it. DeepSeek and Kimi are asked by Chat Completions. OpenAI is asked by its Responses API, since its present models think and use tools together only there: `native_responses.py` puts a request into that form and reads the stream back into ours. OpenAI is told not to store the conversation; so what the model thought comes sealed, is kept here with its answer and goes back in its place. An address of one's own (a relay) is asked by Chat Completions, unless it ends in `/responses` or answers that it wants that. `native_context.py` keeps what the model was given, word for word, and only ever adds to it (the vendor's cache holds what begins exactly as before); past 200,000 tokens the older part becomes a summary that the model writes, with the user's own sentences next to it. `native_calls.py` reads tool calls that are almost right, tells the model what is wrong with the others, and notices when it goes round in circles. Its built-in tools live in `native_tools.py`; the ones for Word, Excel, PowerPoint and PDF (`documents.py`, `office*.py`: zip and XML, no Office; `pdf.py`: pypdf from `vendor/`, and Windows' own recognition for scans) `move_files` and `delete_files` are offered to the other engines through `mcp_server.py`.
- `moves.py` is 整理文件, for `move_files`. The model writes rules; `planned` turns them into a list, file by file, and only reads. That list is what the user sees, and `carry_out` does it and nothing else: a place that was taken meanwhile is left alone. What was where is on the disk before the first file moves (`session_store.record_moves`), and how each file is known again: by its number on the drive, or by its size and date where a drive does not keep that. So 放回原处 also works after a power cut in the middle, on the way there or on the way back.
- `deletes.py` is 删文件, for `delete_files`: such a list too, with the recycle bin as the place everything goes to, so that the way there and the way back are the ones above. It is asked about every time (`Switchboard.gate`). `recycle.py` is the bin: a file goes into it by a rename on its own drive, beside a note of where it was, as Windows itself does it. Windows' own way is not used: where a file comes to lie is known only afterwards, so it could not be written down first; a full bin loses what has been in it longest; and where there is no bin the file is gone for good. Here such a file stays.
- `claude.py` runs `claude -p` with stream-json in both directions, `--mcp-config` for our tool servers, `--strict-mcp-config --no-chrome` (while `other_connectors` is deny, the default), `--permission-mode auto`, and a deny list for common delete commands and for opening programs from the shell. `--plugin-dir` hands it the bundled skills; the native engine is told about them in its prompt.
- `engine_codex.py` runs `codex app-server` (JSON-RPC over stdio). Codex keeps its own login in its own folder (`CODEX_HOME`, by default `~/.codex`); voice-claude only asks `codex login status` and starts `codex login` when you press the button.
- `gateway.py` runs a LiteLLM proxy on 127.0.0.1 for a provider set to `via = "litellm"`: Claude Code then drives a vendor that speaks OpenAI's format. Nothing uses it by default.

`depths.py` knows how deep each of them can think. A conversation has its own depth (`Switchboard.choose_depth`: the page, a phrase, or `switch_model` for the user; nobody is asked). The native engine reads it at every request, so it holds within a turn; Codex takes it with the next turn; Claude Code only when it starts, so it is started again after the turn, with the conversation resumed. What a model thinks arrives as `thought` events from every engine: DeepSeek's and Kimi's `reasoning_content` (in Chinese because the last words of the native engine's prompt ask for it: anywhere else in the prompt they do not hold), Codex' summaries, and Claude's, for which Claude Code has to be told `--thinking-display summarized` (asked first whether this version knows the option: an unknown one keeps it from starting). DeepSeek wants the thoughts of a turn with tool calls back, also an empty one where there was none (`native_api.thoughts_back`).

Each line has its own provider; `[providers] default` is used for new lines and the manager. Keys live only in `~/.voice-claude/auth.json` (readable by the user only) and never appear in logs or events (masked to the last four characters). voice-claude never performs a vendor login itself: the button runs the vendor's own program (`claude auth login`, `codex login`).

Before a line starts on a vendor, a 3-second TLS probe (`access.reachable`) tells "this network blocks it" apart from a slow model.

## A conversation on disk

`session_store.py` keeps `~/.voice-claude/sessions/<line>.json`: the latest 120 turns, every tool call with its output, every file change with its diff, what it thought before each step (the beginning and the end of a long one; for the page only, never handed to a model or searched); older turns move to `<line>.earlier.jsonl`, where the window can still read them. `<line>.context.jsonl` beside it is the native engine's: the same conversation as the model was given it, with every tool result and its thinking. What a file was before a change is kept beside it by its hash (files up to 20 MB). Every file of our own is written whole (`files.py`); a conversation that cannot be read is left alone, not started over. It is the same whichever engine answers, and four things read it:

- the window, to show a conversation;
- an engine that takes over after a change of provider: the native one gets the latest turns as messages (its own conversation with that vendor goes on with all details, plus what was said elsewhere meanwhile), Claude Code and Codex get them in words;
- `past.py`, which finds words in all of them, in what was said, answered and made (the window's search box; `search_chats` for the model, which is told that these are no requests of now), and writes one of them as a document;
- 改回文件 and 放回原处 (`rollback_turn`, `undo.py`), which never touch a file that somebody changed since and never write over one that has taken an old place meanwhile. The model hears of it with your next words (`Line.pending_note`). Claude Code has a way back of its own, which goes by the path: it writes what was at a path before it first changed something there. So when a sentence is taken back on its lines, the files that `move_files` has moved since are where they were for as long as it works (`undo.by_place`), and only then do they go back to their places.

What a piece of work has come to (`delivery.py`, 交付单) is worked out when its last turn has ended, in a thread of its own, since it looks at the disk. The files: the recorded changes, and what turned up in the folders that a command ran in or named while it ran, by the times of the files; on the desktop and in other places where many programs write, only what is spoken of. A file that a command has renamed or moved is found again by its number (`moves.found`). A background job belongs to the turn that started it (`Job.turn`). What was not done: calls that failed and that no later one made up for, questions answered with no or not at all, steps left on the list, files that the user named and that are not there. What to check: what the files say now (blanks, cells that came out wrong), scans, documents read in part, addresses that no tool has brought. What the model says is only held against that, and the model can read the note but not write it (`delivery_note`). The last turn of the work keeps it as `note`; it is worked out again after files were put back and when a background job of that work ends. A window asks for a file by turn and row, never by path (`Switchboard.delivered`), and `opening.py` opens no program or script, but shows where it is.

Claude Code and Codex also keep their own session ids (`lines.json` for projects, the store for workbench conversations), so their conversations resume. Project records (`records.py`) and whiteboards (`board.py`) belong to the folder, not to the conversation.

What is remembered about the user (`memory.py`) belongs to neither: a few sentences in one file, at the very end of every line's prompt. A change while conversations are open does not touch their prompts, which would make the vendor read them anew at the full price; they hear of it with your next words. The text is written by the model from what you said, so it may only inform: no permission depends on it, and an address you never wrote is refused.

The user's shortcuts (`shortcuts.py`, 常用语) are whole requests under a short name. The window puts the text in the place of the name before anything else looks at the words (`voice_loop._route`), so the service, the history and the model only ever see the text, sent as the user's own words. That is why one that a model writes is kept only after a yes to the full text, 通透模式 or not. When a name comes up inside a longer sentence, the model is told that there is one and reads it itself.

Misheard words (`words.py`, 认错的词) are put right in the window before anything else looks at the sentence (`voice_loop._utterance`), so the service and the model get it as it was meant. What was recognized goes along as `heard` and is kept beside it: a later correction is compared with that. An answer to a question counts only when it means the same without the remembered words (`voice_asks._answer`). Which characters sound alike comes from the word lists of the local voice (`sounds.py`); without them only the spellings that are in the list are put right.

What the user adds (`own.py`, 自己加的技能和 MCP 工具) belongs to all conversations and all engines. A skill is a folder that is copied to `~/.voice-claude/skills` (`own_skills.py`); its name, its description and where its SKILL.md lies go into the prompt, and the model reads the file when it needs it, with the tools it has. An MCP server is a line in `mcp.json` (`own_tools.py`; `own_config.py` makes it from whatever was copied out of a manual, and tells what in it is a key), reached through a small client of our own (`mcp_links.py`: programs over stdio, addresses over HTTP or the older SSE), because every engine is to have it and only here can its key be kept from the model and its tools be asked about. Its tools are not declared to the model one by one: two fixed tools, `own_tools` (what is there and how it is called) and `use_own_tool`, reach all of them, so that adding one leaves the prompt, and the vendor's cache of it, as they are; open conversations hear of it with your next words.

Looking and installing are two steps. `Own.look` reads a folder, a zip or a configuration, starts nothing, and keeps what it found under a number; the page or the card shows that (where it comes from, the commands, what it may do), and what is installed after the yes is what was looked at. An MCP server is connected to once before it is kept. Each file of a skill has its print in `skills.json`: one that was changed since is out of use until the user has looked at it again. An environment of its own keeps the other keys of this computer from a server that runs as a program, and it ends together with the service (`win_job.py`).

## Scheduled tasks

A task (定时任务) is a time and a sentence. `schedule.py` is the timetable: it reads the user's words for a day (每周五, 明天, 每月最后一天), computes the due times on the clock of the wall, and keeps the tasks in `tasks.json` with the last due time each has been dealt with, so a time is neither done twice nor forgotten, whatever happens to the program or to the computer's clock (one that jumps by more than a day is believed once it has stayed so for ten minutes; the time zone is asked for at every tick). `task_runs.py` does what is due, from the service's clock (`daemon.ticker`):

- a reminder needs no model: a card that stays until 知道了, spoken once;
- work for the model is an ordinary turn of a conversation of its own, so everything a conversation has (history, file changes, 改回文件, cost, the questions that wait for you) is there. Before each run the model's own memory of it is emptied (`SessionStore.start_over`; the turns before stay to be read, `known()` are those since); the note in front of the task's words gives it the last result. One task works at a time, and none begins in a conversation you are talking in.

**With voice-claude closed** nothing is done, and what was missed is made up for once when it opens (`schedule.of_use_until` says how long that makes sense), unless you have switched 关着的时候也做 on (`when_closed` in `tasks.json`). Then `alarm.py` waits: a small process without microphone, model or window, which reads `tasks.json` every five seconds and never writes it. The window leaves it behind as it closes, with the time up to which the service has dealt with what was due (`done_until`, in the answer to `shutdown` and in the `bye`: from then on nothing begins any more); a service whose window has crashed starts one, too; and an entry in the Startup folder does after a login. About twenty seconds before something is due it opens the window with `--alarm`, and ends as soon as one is open: what is due is judged by the same rules as in the service (`schedule.wanted`), but done only there. A window opened that way stays minimised and does not take the keyboard (`notify.hands_off`), and it has neither microphone nor talk key until you come to it (but it takes the wake word over from standby, when that was listening). It leaves the service to a window of yours, and it goes when it cannot start: each due time is tried once. Two windows that open in the same moment start a service each; the second one leaves (`daemon.only_one`), or everything would be done twice.

While a task is at work by itself (`Runs.alone`), nobody may be there: nothing on the desktop, no switching of conversations, no setting or changing of tasks, and 先出方案 does not wait for a yes; the permission gate asks as always, and the run waits. What went wrong before the first word is in no conversation, so the button in the sidebar counts it until the list is opened. The window's part is `voice_tasks.py`: a reminder waits for the end of your sentence only, a result also for the turn, the open question and the voice.

## Turns

A line does one turn at a time, and every turn ends with exactly one `done` before the next begins (`line.py`). The window chooses the turn's id when it sends the words (`voice_loop.Sending`: the conversation, the id, the sentences, their files), the service uses it, and every event of the turn carries it. That is what keeps an answer that was stopped apart from the next one, although some of it still arrives. Words said while a line is busy wait in the window; a sentence that could not be sent stays there with its files, to be sent again or dropped.

Another model or vendor, another depth for Claude Code, a rewind, the emergency brake: each starts the engine anew, one at a time (`Line.anew`), and a sentence said meanwhile waits until it is up. What was picked in the meantime is found afterwards by comparing what the engine was started with to what the conversation is to have (`_apply_pending`), not by a note somebody has to clear.

## The permission gate

Every request that needs your yes arrives at one place: `switchboard.gate` (one action) or `gate_batch` (a series of desktop steps). Tool servers post to the control endpoint (`POST /ask` with the action, the sentence to speak, a detail line, and plain `facts` about the action); the native engine calls it directly. The tool acts only on the gate's answer.

Before any of this, **先出方案** (`plan.py`, kept with the conversation): until the user has said yes to a plan, only what is on its list of tools that look gets through, whatever the table, 通透模式 and 都允许 say. A tool that is not on the list counts as one that changes something. The check stands in front of `gate`, `gate_batch`, `desktop_check` and every control request, and in the native engine in front of every tool call; Claude Code's own tools are held by a hook that is always there and answers only while a plan is wanted, a Codex turn gets a read-only sandbox. Neither the system prompt nor the list of tools changes with it: the model is told in a sentence that goes with the user's words, and once more when it is over (each turn keeps how it stood when it began). The plan itself is a question card (`present_plan`), and the user's words on it decide (`text.plan_answer`; `tests/data/plan_words.txt` is the specification: what each of 370 sentences comes to).

And a few commands are **never done** (`wipes.py`): those that take a whole drive, the user's folder or the system's, format a drive or delete the restore points; and the whole desktop, Documents and the like go only by `delete_files`, with its list and the bin. No yes, no `allow` and no 通透模式 changes that, so nobody is asked. `risk.py` errs toward asking, this has to be sure: what is not surely the whole of such a place is asked about as ever. `tests/data/wipes.txt` is the specification (what becomes of 1000 command lines; they are only judged, never run). It stands in `gate` and `gate_batch`, in the native engine once more in front of the shell, and in the hook that Claude Code asks before each of its own tools (which also sends a command that empties the recycle bin to `run_in_background`, where the user is asked); Codex asks only about what its sandbox does not let through, so what it runs inside (the whole folder of the conversation, by default the user's own) is not seen.

1. **Who asks at all.** Reading, searching, everyday commands, a new file in the working folder, ok-use's everyday steps: nothing is asked. `risk.py` decides from the command or the step itself whether it can do damage (`shell_dangers`, `launch_dangers`, `classify`): it reads the whole line, through `cd`, aliases, pipes and nested shells, and asks when it cannot tell. `tests/data/commands.txt` is the specification: 500 command lines and what happens to each. `native_files.py` refuses a few things whatever the settings say: files with keys in them, voice-claude's own data, the running program's protected core.
2. **The permissions table** (`[permissions]`, names in `config.PERMISSION_LABELS`): `deny` refuses without asking, `allow` passes without asking, `ask` asks.
3. **通透模式** (`[permissions] transparent`): every `ask` passes, except deleting, changing or overwriting an existing file, putting something into the Startup folder or onto another computer, starting another Claude or typing into its window, and the three in `config.ALWAYS_ASK` (messages to the user's other Claude sessions, applying a self-modification, a task that will work by itself). The question says the reason first. Turning it on is always asked.
4. **都允许** (`allowed.py`, kept with the conversation): the user has allowed this kind of step before: changes in one folder, tidying one folder (`move_files`), one command word for word, one harmless kind of desktop step. Never offered for a deletion or for anything that leaves the computer.
5. **Asking**: the service sends an `ask` event; the window shows a card, speaks the question and listens for 可以 / 不行 (or right Alt / right Ctrl, the buttons, the typed word). A step of a conversation's own work waits for its answer as long as that takes, and through a restart of the window; so does `ask_user`, the model's question with options. What the user has just asked for themself (going back, shutting down, 通透模式) counts as refused after a minute. What a refusal says besides no goes to the model.

One thing is one question: the native engine's prompt tells the model to call the tool and leave the asking to the gate (`prompts.GATE_ASKS`). Where `native_shell` is `allow` the gate does not ask, so the model is told to ask before something that cannot be undone.

Changing a permission, switching models and switching providers by voice go through the same gate; picked in the window they do not. Lines that are not in front may not touch the desktop.

What the gate does not cover: Claude Code's and Codex's own shell and file tools (Claude Code's auto mode and Codex's sandbox check those), and a model determined to get around it, which could for example drive the mouse from its shell. See desktop-control.md, "管不到的".

## The window

Two windows share everything but the face:

- `voice_loop.py` (`VoiceLoop`): the state machine `idle` → `recording` (tap) or `listening` (continuous conversation) → `busy` → back, `approving` while a question has the voice; the audio pipeline, the queue, the fixed phrases, and the service's events. What it wants shown goes into a queue that the window empties on its own thread.
- `voice_asks.py`: the questions that wait for the user, any number of them, one at a time with the voice. `voice_tasks.py`: reminders and what the scheduled tasks came to. What is heard last is what the next 好的 is for, so these never run into each other, and a question after which something else was read out is asked again (`Speaker.say` tells how each sentence goes: it begins, is over, or is cut). `notify.py`: Windows notifications while the window is out of sight.
- `settings_ops.py` (what each setting does), `app_requests.py` (the service's `request` paths, one method each), `app_quit.py` (quitting, standby on quit), `app_attachments.py`.

**The workbench** (`workbench.py`, the default) is a page in Edge WebView2 (`workbench_ui/`, plain HTML, CSS and JavaScript, no build step). `workbench_server.py` serves it on 127.0.0.1 with a token of its own: JSON requests, and one stream of server-sent events. The page's CSP lets only its own script run, and everything the models write is put in as text or through its own small Markdown renderer. Typing works before the speech models are loaded, and without them. `webwindow.py` starts WebView2 for this page and for the whiteboard.

**The small window** (`app.py`, Tk; `--classic`, and what the wake word opens) is one class in several files: `ui_settings_page.py`, `ui_access.py`, `ui_transcript.py`, `ui_widgets.py`, `ui_theme.py`. Widgets are drawn with Pillow so that they stay crisp at any DPI.

Both:

- Audio (`audio.py`): the microphone feeds Silero VAD (`Endpointer`) for "you have finished"; SenseVoice (`asr.py`) turns the utterance into text; replies are split into sentences as they stream (`text.SentenceSplitter`) and read out (`tts.py`: Kokoro on this machine, or an online engine) while the rest is still being written. With headphones, talking over it first lowers its voice, then stops it; the line keeps working and your words are queued.
- Hotkeys (`hotkey.py`) are polled with `GetAsyncKeyState`; no keyboard hook is installed.
- Fixed phrases (`text.fixed_phrase`: back to the manager, new conversation, put the files back, …) are handled without a model.
- The status colour answers one question, "can it hear me now?" (green = the microphone is open; amber = it waits for your decision). UI text names the function, its state and the action, nothing more.

**Standby** (`standby.py`, `wake.py`): a small process of its own that listens only for the wake word and opens the small window; a window opened that way goes back to standby after `[wake] idle_minutes`. A workbench stays until you close it, also the one that the alarm has opened while standby was listening.

## Changing its own program

`self_dev.py`: a git worktree of the program under `~/.voice-claude/self-dev/`, where the model may edit without asking. `verify()` compiles, imports and tests exactly that tree; `apply()`, after your yes, takes only the verified tree and only as a fast-forward; `scripts/watchdog.py` restarts the program and puts the old commit back when the new one does not come up within 60 s. The permission rules, the key store, the watchdog and the tests that guard them (`PROTECTED_PATHS`) are never applied this way. It needs an install made with git.

## Files

- `~/.voice-claude/`: `config.toml` (the user's settings, created from `config.example.toml`), `auth.json` (keys), `daemon.json` (port and token of the running service), `daemon.log`, `standby.log`, `alarm.log`, `sessions/` (conversations and the old contents of changed files), `memory.json` (what is remembered about you), `words.json` (misheard words and what they are), `records/` (project records), `boards/` (whiteboards), `lines.json`, `projects.toml`, `personas/`, `jobs/`, `clips/` (pasted pictures), `usage.json`, `self-dev/`, `manager/` (the manager's working folder and log), `scratch/`, `manager-prompt.md` (optional: your own prompt for the manager).
- The program's folder: `voice-claude.log` (the window's log), `models/` (downloaded speech models), `.venv/`.

## Tests

`python -X utf8 -m unittest discover -s tests -t .` runs everything that needs no models, microphone, keys or model service. `voiceclaude/testing.py` makes that safe by construction: under a unit-test runner (or with `VOICECLAUDE_TESTING=1`) no real Claude Code, Codex, gateway or service may start, and `~/.voice-claude` is replaced by a temporary folder. `tests/test_page_markdown.py` runs the page's Markdown renderer in Node and is skipped without it. `scripts/selftest.py` drives a real temporary service with synthetic speech; see CONTRIBUTING.md before running it.
