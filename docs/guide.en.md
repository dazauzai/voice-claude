# voice-claude manual

The short version is the [README](../README.en.md). 中文说明（更详细）见 [guide.md](guide.md)。The interface is in Chinese; the words on buttons and pages are given here as they appear.

An independent open-source project, not affiliated with or endorsed by Anthropic, OpenAI, DeepSeek or Moonshot AI. Claude and Claude Code are trademarks of Anthropic; Codex and ChatGPT are trademarks of OpenAI.

## The workbench

`run.bat` opens the workbench.

![The workbench](ui/workbench.png)

**On the left, the conversations.** Each has its own folder, model and context, and goes on where it left off.

- ＋ 新对话 (Ctrl+N) starts one in the default working folder; the folder button next to it lets you pick a folder first. Files are read and written there, and commands run there.
- Hover a conversation to rename, export or delete it. A deleted one stays for 30 days, see [earlier conversations](#earlier-conversations).
- 搜索对话 (Ctrl+K) looks through what was said too, see [earlier conversations](#earlier-conversations).
- A blue dot means it is working, a yellow one that it waits for your answer, a number how many answers you have not seen, a small clock that it belongs to a [scheduled task](#scheduled-tasks). Work goes on while you look at another conversation.
- Dark / light and settings (Ctrl+,) are at the top, running background jobs and the scheduled tasks at the bottom.

**On the right, the current conversation.** At the top its name, its folder (click to open it), the whiteboard, the model and [how deep it thinks](#how-deep-it-thinks). When you change the model, what was said goes along.

- While it thinks, a line says for how long and what it has just come to; click for all of it. Afterwards it is one line, 想了 12 秒 (thought for 12 seconds). The few words it thinks before a step are inside that step.
- Each tool it uses is one line; open it for the full input and output. A changed file shows the difference, and an answer that changed files has 改回文件 (put the files back) under it.
- Work in several steps starts with a list: a bar above the box says which step it is at, a click opens the whole list. Type 做到哪了 (how far are you) while it works, or say it in a continuous conversation, and the program answers at once.
- Requests for your approval come up as a card above the box, see [when it asks](#when-it-asks).
- Hover something you said for 撤回重说: the conversation goes back to before it, and the sentence returns to the box. 存成常用语 beside it keeps it as a [shortcut](#shortcuts); 改错字, on what you spoke, [puts a misheard word right](#misheard-words).
- A message that did not go out (no network, say) stays where it is: 改了再发 puts it back in the box with its files, 去掉 drops it.
- A very long conversation shows its latest 120 turns; 前面还有 N 轮 at the top opens the earlier ones.
- With DeepSeek, Kimi or an OpenAI key, a conversation that no longer fits the model is summed up (整理前文; open the line to read the summary). What you said stays word for word, so do the latest steps, and the window still shows everything.
- An answer that breaks off with the connection goes on by itself, and a busy vendor is asked again for up to two minutes. When the same step gets nowhere again and again, it stops and tells you where it is stuck.

**The box.** Enter sends, Shift+Enter starts a new line; drop files on the window or paste them with Ctrl+V. Below it are attachments, [shortcuts](#shortcuts) (the bolt), 先出方案 (a [plan first](#when-it-asks)), talk, continuous conversation, mute and the read-aloud switch, and what it is doing now. What you send while it works is queued: with a DeepSeek, Kimi or OpenAI key it is read after the step it is at, and the work goes on; Claude Code and Codex read it when the turn is over. When the arrow is a square, it stops.

Shortcuts: Ctrl+N, Ctrl+K, Ctrl+, and Esc (closes the settings; stops when you are not typing).

The settings have fifteen pages: AI service, appearance and notifications, microphone and pauses, reading aloud, wake word and standby, personas, scheduled tasks, skills and tools, memory, misheard words, permissions, search, usage, recently deleted, updates and files. Changes take effect at once and are remembered.

![Settings](ui/workbench-settings.png)

Closing the window, or 退出 on the last page, also stops the background service; it asks first when a conversation or a background job is still working.

## Keys and talking

One key (**right Ctrl** by default), and a second one (**right Alt**) for mute and "send now". They work whatever program is in front:

| Keys | Effect |
|---|---|
| Tap | Start recording; tap again to send |
| Two taps | Continuous conversation: you talk, it answers, then listens again. Two taps again, or "结束对话", ends it |
| Tap while it speaks or works | Interrupts it; if your last words are still queued, the first tap only takes those back |
| Hold 0.8 s | Emergency stop for every conversation and tool |
| Right Alt | Mute / unmute |
| Right Alt twice | Stop this turn and send what is queued |
| On a request | Right Alt = yes, right Ctrl = no; or say 可以 / 不行. More than a minute after it was asked, a key reads it out again |
| Just start talking (headphones, continuous) | It stops speaking; its work goes on and your words are queued |

A pause under 2 seconds does not cut you off. For pauses of any length say "切到说完了模式": then only a closing "说完了" (or "好了", "发吧") sends. Code blocks are shown, not read out. With loudspeakers set `[audio] barge_in = false`.

While you speak, the words heard so far are shown above the text box. When you have finished, the whole of it is recognized once more, and that is what is sent; it may differ from what you saw in a few characters. In the workbench, the × beside the words drops them. On a slow computer they come less often. "关掉边说边出字" (don't show the words while I speak), or the microphone page of the settings, turns this off.

The phrases the program handles itself, without the model, are listed in the [README](../README.en.md#usage) and, in full, in the [Chinese manual](guide.md#固定说法).

## Misheard words

The recognizer often writes names, products and terms with other characters that sound the same. Correct one once, and from then on it is written right.

- **Correct it**: hover the sentence you spoke, click 改错字 and save it as it should be. Taking a sentence back into the box and sending it corrected does the same, and so does saying "不是张伟，是章伟" (not this Zhang Wei, that one).
- **From then on** the same mistake, and other characters with the same sound, are written right.
- **It asks first** whether to change it everywhere (都改) when the misheard spelling is an ordinary word itself (公式 for 公示), another abbreviation or name (CPU and GPU), or when both people are in that sentence (张伟 and 章伟).
- **See, change, delete**: the settings page 认错的词, where you can add one yourself, too. The same on both sides means: leave this word alone. 不要 (no), right after a word was remembered, undoes that; or say "公式别再写成公示了" (stop writing 公式 as 公示).
- What you type is left as it is, and 可以, 不行 and the fixed phrases are understood as they were heard.

An English name is heard differently each time and takes a few corrections. There can be 300 words, in `~/.voice-claude/words.json`; the list is not sent to the model.

## How deep it thinks

A model thinks before it answers. Thinking deeper does better at hard things, and takes longer and costs more. Pick it at the top right, or say "思考调深一点" (think a little deeper), "以后别想那么久" (don't think so long from now on), "打开深度思考" or "关掉深度思考" (deep thinking on or off; with a model that always thinks, off means low). It is for this conversation only and changed without asking.

| Model | Choices |
|---|---|
| DeepSeek | 不思考 (off), 浅 (low), 深 (high), 最深 (max) |
| Kimi | low, high, max |
| Claude | low, 中 (medium), high, 很深 (xhigh), max |
| GPT (ChatGPT plan) | low, medium, high, xhigh |
| GPT (API key) | low, medium, high, xhigh, max; luna can also be off. Through a relay only when its address ends in `/v1/responses` |

With an API key for DeepSeek, Kimi or GPT it holds at once, for the work it is at too; with Claude after this turn, with a ChatGPT plan from your next message on. A conversation for which nothing was picked goes by `effort` in the [configuration](#configuration): low, unless you change it.

What it thought is there word for word with DeepSeek and Kimi, as a summary with Claude and GPT; of a very long one the beginning and the end are kept. It is never read out and not in exported files.

## File changes and going back

![A change](ui/workbench-diff.png)

It keeps the old contents of every file it changes (up to 20 MB). 改回文件 under an answer, or "把文件改回去" for the latest one, puts them back; a file somebody changed since is left alone and named. A file of which it cannot be told who changed it (you saved it in Excel or WPS just when a command changed it too, or somebody wrote to it between two changes) is not put back with the others: it asks you once more, and says that what you saved may be in it. The model cannot put such a file back. A file it created is deleted. Of what commands and scripts change, these can be put back too: files that the command names, deletes, moves or writes over, and the tables, Word files and slides that a script names or goes through.

"撤回上一句" goes back in the conversation: that sentence and its answer no longer count. If those turns changed, moved or deleted files, it asks whether to put them back too.

### Which cells, which words

Of a table (.xlsx, .csv), a Word file (.docx) or slides (.pptx) it says which places have become what:

```
费用.xlsx：动了 2 格：                                2 cells
- B2（房租，金额）：1200 → 1500                        (rent, amount)
- B7（合计，金额）：=SUM(B2:B5) → =SUM(B2:B6)          (total, amount)
```

It stands in the question before the change, in the row of the step (open it for all of the places, with the whole lines before and after below them) and behind the file in the [delivery note](#the-delivery-note). Say "改了哪几格" (which cells did you change) to hear how many there are and what the first three are.

- What a script or a command has changed is told as well: what was kept before is held against what is there now, whatever the script says of itself. A new file is held against the one it was made of. What you save in Excel or WPS while a command runs (also when you close it at once), or what another conversation changes, does not count as the command's, and is left alone when files are put back; when both you and the command have changed a file, only the command's cells are told. Where the two are too close together to tell, it says so: 分不清是谁改的. What is saved by programs that do not hold on to a file, such as Notepad, cannot be told apart and counts as the command's.
- Rows that were put in, taken out or sorted are told as that, not as a change of every cell below. New results of formulas have a line of their own, and so have the formulas that should have moved along and did not, on other sheets too.
- Also told: comments at cells, sheets and slides that were hidden or put in another order, paragraphs and tables that went elsewhere, the words below every slide, charts, pictures and text boxes that came or went, and the kind, title or numbers of a chart that changed.
- Neighbours, and places that were changed in the same way, are one line. Up to 40 lines are listed of one change, up to 20 of a file in the delivery note.
- 第 7 段 is the seventh paragraph: headings count, empty lines do not, tables are told by row and column.

Not told: colours, fonts and widths, links, drop-down lists; files of more than 8 MB or 300,000 cells; the old formats. When many large files are changed at once there is no time to compare them all, and the last ones only say that they were changed. When Claude, or GPT with a ChatGPT subscription, changes a file with a command of its own, what it was before is not kept, and only the name of the file is told.

## The delivery note

When a piece of work is done, a note stands under the answer (交付单), for the whole of the work, also when you put in a word on the way:

- **Files** that it made, changed, renamed, moved or deleted, also those that a command or a script made; on the desktop, in Documents and so on only those whose names a command, a script or the answer has mentioned. Tables, Word files and slides say [how many places are other ones](#which-cells-which-words) than before the work; up to five are listed, more unfold on a click. 打开 opens one in its usual program, 文件夹 shows it in its folder, wherever it has been moved since. Code and scripts are one line that unfolds; they are never run from here, only shown.
- **Not done** (没做成): commands that failed and were not made up for, files it could not open and attachments it never looked at, what you said no to or did not answer, steps left on its list, files that you named and that are nowhere, background jobs that are still running.
- **To check** (要核对): what it asked you and then decided itself, because no answer came, files of which it cannot be told whether you or a command changed them, blanks left in a document (待补充, [姓名]) and cells that came out wrong (#REF!), formulas that did not move along when a row or column was put in, totals that leave the new one out, formulas that became plain numbers, charts, pictures, pivot tables and macros that are gone (not when you asked for it), words recognized on scans, documents that were read in part, addresses that no search has brought, files that the answer says are saved and that are nowhere.

A click on a line of the last two goes to its step, where it has one. Say 交付单 to have it read out; an exported conversation has it too. The program works it out from what was really done and from the files as they are on the disk, never from what the model says. It cannot tell whether numbers are right; whether a formula came out wrong it knows once Excel or WPS has worked it out and saved it; it does not see files that one command has renamed or moved with a `*`, and it counts a file that another program saves into the same folder while a command runs, but for those that you have open in Excel or WPS.

## Tidying files

"把下载文件夹按类型分好" (sort my Downloads by kind), "照片按月份分开" (photos by month), "这些照片改名叫旅行，按拍的先后编号" (call these photos 旅行 and number them by the day they were taken): it first shows the whole list, every file with its new place or name and what stays, and moves nothing before you say yes; say or type what should be different ("PDF 不要动", leave the PDFs alone) and it shows the list again. "工作那个文件夹别动" leaves a folder alone with all that is in it. No file is ever written over, a name that is taken gets (2). 放回原处 under the answer, or saying it, puts everything back where it was and as it was called; where another file has taken the place meanwhile, that one stays and is named. The day of a photo is when it was taken, else the date in the name, else when the file was changed. Unfinished downloads, shortcuts, hidden files, code projects and the folders in which WeChat and QQ keep their things stay unless you name them, and it does not touch the folders of Windows and of programs. A file that is open cannot be moved: it says which one, and takes the rest up once it is closed. Up to 5000 files at a time, to another drive too. It converts nothing: a png renamed to jpg is still a png.

## Deleting files

"把下载里没下载完的和安装包都删了" (delete the unfinished downloads and the installers), "旧资料整个文件夹删掉" (that whole folder), "只留合同，别的都删了" (keep the contracts, delete the rest): they go into the Windows recycle bin. It shows the list and asks every time, also in transparent mode and where the table says allow; 删除 on the card, or "可以" or "删吧", is the yes, and "发票不要删" (not the invoices) changes the list. "把删掉的文件拿回来", or 放回原处 under the answer, brings all of it back to where it was; for only some of it, select them in the recycle bin and choose Restore. Once the bin has been emptied nothing can bring them back. What is in the bin still takes up space until you empty it. Where there is no recycle bin (USB sticks, memory cards, network folders), or it is switched off or too full, nothing is deleted. What stays unless you name it is the same as in tidying, and any folder that holds a code project or a program's data; files that are only in OneDrive's cloud stay always. A folder is as old as the newest file in it. Up to 5000 at a time.

## Earlier conversations

- Type a few words into 搜索对话: names, folders, what you said, the answers and the files made are all searched, and with several words all of them must be there. A click on a line found opens the conversation at that place; Enter opens the first.
- Or ask: "上周那个表格放哪了" (where did that table from last week go) makes it look through the earlier conversations and answer; "带我过去" (take me there) opens the place.
- "导出这个对话" (export this conversation) writes a Word file into its folder; the button in the list lets you choose the place, or .md and .txt. It has what you said, the answers, the files attached and changed, not the steps between.
- A deleted conversation stays for 30 days: 撤销 (undo) right after deleting it, 最近删除 (recently deleted) at the end of the list later on, or "把删掉的对话找回来" (bring the deleted conversation back) for the latest. What was said, the steps and the old contents of changed files are all there, and it goes on where it was. Until it is restored, the search does not find it and the model sees only its name. After the 30 days, or with 彻底删除 (delete for good) or 清空 (empty), it is gone. One in which nothing was said is not kept.

## Recordings and videos as text

Drop a recording or a video on the window and say "转成文字" (make it into text), or click 转成文字 beside its name. Several at once are fine.

- It is done on your computer: neither the recording nor the text is uploaded, and it needs no network and no AI. An hour takes a minute or two as a rule, longer on a slow computer.
- The row says which minute it is at. 停止, or "停一下", stops it; what is done stays, and "继续" (go on) goes on from there, also after the program was closed. What was heard of an unfinished one is kept for 7 days.
- The result is a .txt in the conversation's folder, named like the recording, a line for each sentence with its time. A file of that name is never written over: the new one gets (2).
- Several are done one after the other. One that cannot be read says why, and the others go on.
- One that was done in this folder before gives you the text of the last time at once; "重新转" does it anew.
- Then ask on: "里面说了什么" (what does it say), "写个总结" (sum it up), or all in one: "转成文字，再写个总结". Then the text goes to the company that answers you. For meetings, see [below](#meeting-minutes).

It reads what Windows can play: mp3, m4a, wav, wma, aac, flac, mp4, mov, mkv, avi, wmv and the like, but not opus, ogg and flv. It does not tell who is speaking, and mishears people who are far away, speak with a strong accent or all at once: listen again, by the time in the line, where a name or a number matters.

## Meeting minutes

Once a recording is text, click 写会议纪要 below it, or say so. One that is not text yet: drop it in and say "把这段录音写成会议纪要" (make minutes of this recording), and it does both.

- Three blocks: what was settled (定下来的), what is to be done (要做的), what is still open (还没定的); what matters and cannot be made out goes into one of its own. Behind each item stands its time in the recording, so that you can listen to that place again.
- What is to be done says who and when. The text does not tell who is speaking, so a name is written only where somebody was named; the others are listed below the table. "Tomorrow" and "next Wednesday" stay as they were said.
- Of a long meeting the AI reads one part after the other. How far it is and what it has found are kept: after a stop, or when the program was closed, "继续" (go on) goes on from there.
- The words of every item have to stand in the text, and its time is taken from there; what is not found goes back to the AI.
- To change them, say so: "第三条是小王做" (the third is for Xiao Wang), "去掉第五条" (drop the fifth), "加一条：周五之前把合同寄出去" (add one: send the contract by Friday).
- 存成 Word, clicked or said (or 存成文档), saves them in the conversation's folder; a file that is there stays, and the new one gets (2). Another place or another name: say so.
- A recording that is only partly text will do as well, and the minutes say up to which minute they go; ask again when all of it is text, and you get those of the whole meeting. A meeting in several recordings: drop them in together and get one set of minutes.
- So will the text that another program has made of a meeting: a .txt with times, subtitles (srt, vtt), a Word file. Where it has no times, the minutes have none.

The AI that answers you writes them: the text goes to that company, the recording does not.

## Shortcuts

What you ask for again and again is kept once (常用语), and from then on its name is enough.

- **Use one**: say "周报" (weekly report) or "帮我做一下周报", and the whole text that was kept goes out. When typing, click the bolt under the box, or type `/` in an empty box and choose with the arrow keys; a few more letters, or pinyin initials (`/zb`), narrow the list.
- **Keep one**: when a job is done, say "把这个存下来，下次一键做" (keep this, so that next time one word does it). The model writes the request down so that it stands by itself, and it is kept once you agree to the text. Or hover something you said and click 存成常用语, or write one yourself behind the bolt, where they are changed and deleted too.
- **What differs each time** is written as 【哪个月】 (which month): when typing, the cursor waits there; when speaking, it asks you. "做十一月的工资表" (do the November payroll) works as well.

There can be 50 of them, in `~/.voice-claude/shortcuts.json`. Passwords and keys are not accepted.

## Your own skills and MCP servers

A skill or an MCP server from elsewhere is installed once and then serves every conversation, whichever model answers. A skill is a folder whose SKILL.md says how a kind of work is done; an MCP server (MCP 工具) is what another program or a website offers: maps, databases, messages.

- **On the page**: settings, 技能和工具. For a skill choose 选文件夹 (a folder) or 选 zip; for an MCP server paste the configuration from its manual (`{"mcpServers": …}`), an address or a line that begins with `npx`, and click 加. You then see where it comes from, what it is for, the commands it runs (those that delete something or send something out are marked) or the address it connects to, and what it may do; every file of a skill opens on a click. 装上 installs it. A key is typed in here: it stays on this computer and does not pass through the model. An MCP server is connected to first and kept only when it answers; when it does not, the reason is there and what you typed stays.
- **Or have it done**: drop a folder on the window and say "把这个技能装上" (install this skill), or "帮我接上高德地图的 MCP", or "把刚才这套做法做成一个技能" (make a skill of what we just did). The card says the same as the page, of the files only how many there are, and it is installed after your yes.
- **When it asks**: before every use of an MCP tool, except one that says of itself that it only looks. The card has 都允许 for this conversation, but not for tools that delete, send or pay; 允许 on the page stops the questions for good, and 使用自己加的工具 on the 权限 page stands above all of them. The commands of a skill are treated like any others: the risky ones are asked about.
- **Look, switch off, remove**: a click on the name shows its tools, its commands and its key, which can be changed there. A removed skill is in the recycle bin; with a removed MCP server its key is gone. A skill whose files somebody has changed since stops working until you have looked at it again.

An MCP server that runs as a program on your computer can do whatever you can: install only what you trust. What it changes itself is not in the delivery note and cannot be taken back. The model does not get to see the keys you typed in, not in what the server answers either; a password as common as `root` or `123456` cannot be covered there. Services that want a login in the browser (OAuth) cannot be connected. When npm or PyPI is out of reach, the package comes from a mirror in China; `npx` and `uvx` need Node.js and uv on the computer. A skill may have 500 files and 30 MB. They are kept in `~/.voice-claude/`: `skills/` and `skills.json`, and `mcp.json` with the keys, readable only by you.

## Scheduled tasks

It does something at a time you name (定时任务), or just reminds you. Say it: "每天早上九点告诉我上海的天气和三条新闻" (every morning at nine, the weather in Shanghai and three news items), "每周五下午四点，把这个文件夹里的日报合成周报" (Fridays at four, make the weekly report from the daily ones in this folder), "明天下午三点提醒我交表" (remind me tomorrow at three to hand in the form), "半小时以后叫我" (call me in half an hour). It asks for the hour when you gave none. Work for it is shown to you first, with the next time, and set after your yes; a reminder is set at once.

- **When it is time**: each task has a conversation of its own, with a small clock in the list. The result is there and is read out. It starts afresh every time and knows only what came out last time; to change something, say it in that conversation ("以后只要国内的新闻": only domestic news from now on; "改成八点": at eight). A reminder is a card, read out once; 知道了 (got it), clicked or said, puts it away.
- **While you are away** it works all the same. Changing or moving an existing file or running a risky command still waits for you: click 现在做 (do it now) once after setting it, and 都允许 on the card, and it will not ask about that kind again. It cannot click, type or press keys for you.
- **See, pause, delete**: 定时任务 below the list of conversations, or say it. What did not work says why.

  ![Scheduled tasks](ui/workbench-tasks.png)

- **While voice-claude is closed** nothing is done, unless you switch on voice-claude 关着的时候也做 (also while it is closed) below the tasks, or say so ("关着的时候也要做"); you are asked once, too, when you first quit with a task set. It then opens its window by itself a little before the time: minimised, without taking the keyboard, and with the microphone off until you come to it (unless standby is listening). For this it puts an entry in the Startup folder; switching it off takes it out again.
- The computer has to be on and you logged in; it is not woken up. What was missed is made up for once: the same day for what is done daily or on working days, within three days for the rest, a reminder however late.
- One at a time; without a network it waits for it; while you are talking in its conversation it waits until you have been quiet for ten minutes.
- Days: every day, working days (Monday to Friday, holidays not considered), weekends, days of the week or of the month, the last day of the month, one date; several times a day too. Not every other day or week.
- Up to 20 at a time, work up to 12 times a day, reminders 24 times. They are in `~/.voice-claude/tasks.json`.

## Word, Excel, PowerPoint, PDF

No Office needed, and it works whichever model answers. It reads .docx, .xlsx and .pptx (save older or password-protected files in the new format first), and PDF, where scanned pages go through the text recognition of Windows, so check the numbers; writes new ones from what you say ("写个放假通知，存成 Word", "用这篇文章做个 PPT"): ordinary files you can go on editing, slides with a cover, parts, points, tables, pictures and speaker notes, in six colours; charts when you ask ("把这张表做成柱状图，放进 PPT"): columns, bars, areas, all three stacked too, lines, pies, rings, scatter charts with a trend line if you like, and columns with lines on an axis of their own ("销售额画柱子、增长率画折线"), Office's own and not pictures, so in Excel they follow the cells and in Word and PowerPoint a right click opens their numbers; and changes existing ones in place ("把租金改成 3500", "把 B3 改成 1200", "把不同意那个框勾上": tick a box), leaving fonts, layout and formulas alone, in Word as tracked changes if you like. Changing a file is asked first, with what becomes of which cell, and can be put back. It does not make merged cells or official letterheads: give it a template and it fills in a copy. Charts go into new files and into those you have ("在报告的第二节后面加张图", "第 3 页配张图"), of a table in the file, of numbers you say or of an Excel file, and everything else stays as it is: in Word below the table or where you say, on a slide where there is room, or on a slide of their own. Charts that are there already, whoever drew them, can become another kind, get another title or new numbers, take in new rows, or go ("第 3 页的图换成折线图", "把新加的两行也画进图里", "删掉第 5 页的图"), and keep their colours and letters; nothing becomes a scatter chart, and scatter, radar and other programs' combined charts stay the kind they are, and what cannot be done is said, with the file as it was. The words of a SmartArt are read, not changed. "转成 PDF" needs Word or WPS on the computer.

## Usage and cost

Point at an answer for the small line under it, with the tokens of that turn and what it cost (none with a ChatGPT subscription): DeepSeek and Kimi in yuan at their published prices (DeepSeek's double price on working days from 9 to 12 and 14 to 18, Beijing time, included), an estimate (a request stopped halfway is not in it), the bill is theirs; Claude in dollars at list price, which a subscription does not charge; OpenAI tokens only. At the top right is what the conversation has cost so far in yuan (DeepSeek, Kimi). A click on it opens Settings → 用量: the balance of your DeepSeek and Kimi accounts with a link to top up, the totals of today, this month and since the start, and with a Claude subscription how much of the 5-hour and weekly limits is used and when they reset. It tells you when a balance falls below 2 yuan or a limit is nearly used up. "花了多少钱", "余额还有多少" and "用量怎么样" are read out. With a key for another address (`base_url`) no cost is shown unless you enter its `price`, see [configuration](#configuration).

## The small window

`run.bat --classic`, typed in a command prompt in the program folder, opens a small always-on-top window for a corner of the screen; the wake word opens it too, and so does `run.bat` when Edge WebView2 or another component is missing; it then says what is missing and how to get it.

![Listening](ui/preview-small-listening.png) ![A request](ui/preview-small-request.png)

The colour of its status bar answers one question: green = the microphone is open and it can hear you, amber = it waits for your decision, grey = busy or idle, pink = something is broken; while it thinks, it counts the seconds. It starts on the manager, who asks which project you want. Shortcuts: Esc, End, Ctrl+= / Ctrl+−, Ctrl+, Ctrl+L (lines), Ctrl+T (always on top).

## Standby and the wake word

`standby.bat` listens for the wake word only ("hi chat" by default, about 1% of one CPU core). It chimes, opens the small window and listens; after 5 idle minutes the window closes and standby goes on. The wake word is recognised on your computer and nothing is sent before it; Windows shows the microphone as in use all the time. The settings page changes the word (English phrases work best), starts standby at login and says what happens to it when you quit.

## When it asks

Reading files, listing folders, the web, ordinary commands and new files it simply does. The permissions page has these items, each 询问 (ask), 允许 (allow) or 禁止 (deny):

| Item | Covers | Default |
|---|---|---|
| 修改已有文件 | conversations on DeepSeek, Kimi or an OpenAI key changing a file that exists; whoever answers, changing an existing Word, Excel or PowerPoint file, and moving or renaming files ([tidying](#tidying-files)) | ask |
| 运行高危系统命令 | the same: commands that delete, overwrite, end programs, shut down, change system settings, install software, put files on another computer or connect to one, send things out, open programs or run downloaded code; a few are [never done](#when-it-asks) | ask |
| ok-use 运行系统命令 / 结束进程 / 删除或覆盖文件 | the desktop steps that can do damage | ask |
| 占用鼠标键盘 | ok-use taking your real mouse and keyboard; one yes lasts 2 minutes | ask |
| 看屏幕, 点击, 输入文字, 按快捷键, 滚动, 打开程序 | without ok-use every step is asked; with it, only deny has an effect | ask |
| 切换模型, 切换服务商 | when asked for by voice | ask |
| 后台运行命令 | background jobs | ask |
| Codex 在沙箱外运行命令, 改工作区外的文件 | a ChatGPT plan: Codex leaving its sandbox | ask |
| 发消息给别的 Claude 会话 | see [below](#messages-to-other-claude-sessions) | ask, in transparent mode too |
| 自我修改并重启 | see [changing itself](#changing-itself) | ask, in transparent mode too |
| 定时任务 | setting or changing a scheduled task, or having them done while voice-claude is closed (asked about even when set to allow); reminders are not asked about, but deny holds for them too | ask, in transparent mode too |
| 使用自己加的工具 | every use of [an MCP server of yours](#your-own-skills-and-mcp-servers), except tools that only look (deny holds for them too). Installing, switching on and removing a skill or a server is always asked about, whatever this table says | ask; in transparent mode only what deletes, sends or pays |
| 更新 voice-claude | replacing the program files | ask |
| 一次批准一串步骤 | "open Notepad and type hello" is one question instead of two | allow |
| 账号里的其他连接器 | whether Claude conversations get your account's Docs, Drive and Chrome connectors, which do not go through this table | deny |

![A request](ui/workbench-request.png)

Say 可以 or 不行, press right Alt or right Ctrl, use the buttons, or type the answer. Anything with a negation is a no, and what you say after it goes to the model ("不行，改成发给张三": no, send it to Zhang San instead). The gate is in the code: a tool has to have your yes before it acts.

It waits until you answer, and the card stays. It listens for a minute after asking (an unclear answer is asked for once more); after that the buttons and a plain 可以 or 不行 still answer it, and right Alt reads the question out again. When something else was read out after the question, a spoken 可以 does not count: the question is read once more, and then it listens. Only what you have just asked for yourself (going back, stopping a job, transparent mode, shutting down the service) waits a minute and then counts as no. A conversation in the background asks in the same way; its card says which one it is.

**都允许 (allow all of these)**: some cards have a third button, such as 「周报」里的都允许 (every change in this folder), 整理「下载」都允许 (tidying this folder) or 这条命令都允许 (this command). It then stops asking about that kind in this conversation; saying "可以，以后都不用问" does the same. Deleting, changing system settings, putting files on another computer and sending things out never have it. "以后还是问我", or 收回 on the 权限 page, takes it back.

**Questions with options**: when it cannot decide something that changes what it does next, it asks and offers a few options. Click one, say its number ("第二个") or its name, or answer in your own words. 跳过 skips it.

**A plan first (先出方案)**: click 先出方案 below the box, or say it with the request: "把下载文件夹按月份分好，先别动手，给我个方案" (sort the downloads by month, hands off for now, give me a plan). Said while it works, 先别动手 stops it first. From then on it can only look: it reads files, lists folders, searches, looks at windows and the web. Changing a file, running a command and clicking are refused, whatever transparent mode, 都允许 or the table say; background jobs that already run go on (the × beside one at the bottom left stops it). Then it hands in a plan: one sentence, the steps, which files it touches and which it leaves alone. 就这么做 (do it; a plain 可以 will do) lets it work, and overwriting or deleting is still asked about; 改一改 (or your own words, "第三步不要": leave out step three) has it change the plan and hand it in again, and a question is answered first; 算了 drops the matter. "等一下，我看看" (wait, let me look) leaves the card where it is. "直接做吧", or the button again, ends it without a plan. Before touching many files it hands one in unasked.

**Notifications**: while you cannot see the window, Windows tells you, and the taskbar button lights up, when a question waits for you, when an answer that took more than 15 seconds is done or has failed, when a background job or a scheduled task has ended, when a reminder is due, and when another Claude session has replied to you. A click takes you to that conversation. "关掉通知", or the switch on the page 外观和通知, turns it off, except for reminders.

**Never done, whatever you answer**: a command that deletes a whole drive, your whole user folder, or the folders of Windows, of installed programs and of what programs keep; that formats a drive, wipes a disk or deletes a partition; that deletes all restore points or system backups. A yes does not let it through, nor 允许 (allow), nor transparent mode. It tells you what the command would have done; if you do want that, do it by hand. The whole desktop, Documents, Downloads, Pictures, Videos, Music or OneDrive cannot be deleted by a command either, only by [deleting files](#deleting-files), with its list and the recycle bin. Emptying the recycle bin is asked about as before, and the question says how much is in it. With a ChatGPT plan, what Codex runs inside its own sandbox does not pass here and is not asked about. That sandbox is the whole folder of the conversation, and a conversation for which you chose none is in your user folder: give Codex a project folder before it works on files.

What a script file does, or what another program deletes for it, cannot be seen from the command. Keep a backup of what you let it work on.

**Transparent mode (通透模式)**: everything set to ask just runs, except deleting something and changing or overwriting an existing file, which are still asked with the reason first (moving and renaming are not: 放回原处 takes all of it back; putting something into the Startup folder, from which it would run at every logon, or moving it onto another computer is, also where the table says allow). A command that puts a file on another computer (a shared folder, a mapped drive, scp) is asked in transparent mode too, but not when commands are set to allow. Updating the program, starting another Claude and the three items marked above are asked too; deny stays deny. It judges the action itself (keys, typed text, commands, files; for a click, the button's name) and does not recognise every way of deleting something.

**Claude and ChatGPT subscriptions** use the vendors' own programs, which look after files and commands themselves: Claude Code in its auto mode, with common delete commands and opening programs from the shell denied by prefix; Codex in its workspace sandbox, with everything outside it asked here. voice-claude's own tools (desktop, background jobs, switching models) go through the table whoever answers.

## Desktop control

It uses the open-source [ok-use](https://github.com/ok-oldking/ok-use), which reads and works windows through their controls, in the background, and the browser through Playwright. Install it once:

```powershell
uv tool install ok-use
```

or `py -m pip install --user ok-use`, then restart voice-claude. Looking, clicking and typing run without a question; commands, ending processes, starting scripts or anything as administrator, buttons that delete or overwrite, and taking the real mouse are asked first. Only the conversation in front may work the desktop.

Without ok-use, or with `[desktop] backend = "legacy"`, voice-claude's own tools take a screenshot, click and type with your mouse and keyboard, and ask before every step; moving the mouse to the top-left corner stops them. `[desktop] enabled = false` turns the feature off. Design notes: [desktop-control.md](desktop-control.md) (in Chinese).

## The web

Ask it to look something up, or give it an address. No key and nothing to set up. With 自动 (settings → 搜索) it asks in this order and takes the first results that have to do with the question: [Bocha](https://open.bochaai.com) if you entered a key; Bing China and Baidu, which work from mainland China but often turn programs away with an empty page, unrelated results or a check for humans (it never tries to pass one; after a check, or two searches in a row without anything of use, it asks the others first for half an hour); then [Parallel](https://parallel.ai), abroad, free and without a key. When none has an answer it says which one failed and why, and gives you a link to search yourself. Pages that need a login or a check for humans cannot be read.

## Background jobs

Say "放后台跑" for downloads, builds and long scripts: it asks, then runs the command on its own and tells you when it is done. The × beside a job at the bottom left stops it. Quitting voice-claude stops the jobs, after asking; a window that crashes does not.

While it is answering or a job is running, the computer does not go to sleep by itself; the screen goes off as usual, and forty seconds after the work the computer may sleep again. The switch is 设置 → 外观和通知 → 干活时电脑不自动睡眠, with what keeps it awake just now below it; or say "让电脑照常睡" (let the computer sleep as usual).

- Closing the lid, the power button and Sleep in the Start menu put it to sleep all the same.
- On battery, Windows gives a newer laptop only five minutes more than usual. For long work with nobody there, leave it plugged in and open.
- Not counted as work: a question that has waited for you for ten minutes, and a program in the background that never ends (a web server, a file watcher) and has done nothing for five. The question and the program are still there when the computer wakes up. A program that was not recognised as one that never ends keeps the computer awake until it is stopped (the × at the bottom left): its name stands below the switch.
- With voice or standby on, the microphone stays open, and some computers do not go to sleep because of that; it has nothing to do with this switch.

## Reading aloud

The local Kokoro voice by default. Settings → 朗读 changes the voice and speed or switches to an online engine with livelier prosody:

- **DeepSeek**: the DeepSeek key from the AI service page, nothing else to sign up for. Two voices: 海星 (female), 暗潮 (male). About ¥0.3 per 1000 characters at the moment, counted under usage. Not available with a relay as `base_url`.
- **MiniMax**: API key and GroupId, both from the account page of its platform.
- **OpenAI**: the GPT key from the AI service page.
- **Fish Audio**: its own key. The free model by default; with API credit (separate from the web credits) set `[tts] fish_model = "s2.1-pro"`. Voices come from its public library: a 32-character voice id, or a name to search for.

Switching tries one sentence first and stays with the old voice, saying why, if that fails. When a sentence fails later, the local voice reads the rest of that turn. With reading aloud off, answers may use lists and tables; with it on they are short and speakable.

## Whiteboard

白板 at the top right, or "打开白板": one unbounded [Excalidraw](https://github.com/excalidraw/excalidraw) canvas per folder, shared by the conversations in it and kept in `~/.voice-claude/boards/`. It puts text cards, pictures and simple shapes there; you draw, write and paste; 让它看 sends the current view and all its text to the conversation in front. Pages work like slides. Clearing asks first and keeps a backup.

## Memory

What you have told it about yourself and how you like things done, one sentence each, given to every conversation: what to call you, the font of your reports, the folder of your weekly notes, what you corrected last time. "记住……" (remember) or "以后都……" (from now on) is enough; what belongs to one folder is used only there.

- A line 记住了 appears in the conversation when something is kept; 去掉 beside it takes it out again. "忘掉……" (forget) works too, and "你都记得我什么" (what do you remember about me) reads the list out.
- Settings → 记忆 lists everything, to change, delete or add to. With the switch off nothing is kept and nothing kept is used.
- It never stands in for your yes: what is asked about is still asked about.
- Not kept: passwords, keys, ID and bank card numbers, what pages and files say, web and mail addresses you did not write yourself.
- It is in `~/.voice-claude/memory.json` and goes with every conversation to the provider that answers.

## Records

One Markdown file per folder in `~/.voice-claude/records/`: when a topic is finished it notes what was done, why, how and the result, and the latest notes are read back next time or after a change of model. Phone, card and ID numbers and email addresses are left out.

## Personas

A name, a voice, a speaking style and a speed, kept in `~/.voice-claude/personas.toml`; none are bundled. "建一个人设" builds one with you, "换成某某人设" switches after trying the voice.

## Changing itself

Ask it to change its own program and it works on a copy in `~/.voice-claude/self-dev/`. The copy has to compile, load and pass the core tests; then it asks, swaps it in and restarts. A version that does not start within 60 seconds is rolled back. The permission rules, the code that stores keys and the watchdog cannot be changed this way. The program folder must be a git clone.

## Messages to other Claude sessions

A conversation on Claude can pass a message to another session open in the Code tab of the Claude desktop app: "跟论文写作辅助说：……", using that session's name. It reads the message out, sends it after your yes, and shows and reads the answer.

## Install

**With the launcher (recommended)**: download `voice-claude.exe` from the [latest release](https://github.com/dazauzai/voice-claude/releases/latest), put it in a new empty folder and double-click it. It downloads the program, a Python runtime and the speech models (about 870 MB in all) into that folder, checks each and starts the program; later double-clicks start it and check for updates. If GitHub is out of reach it uses relays. An interrupted download resumes. Windows shows "protected your PC" the first time: "More info" → "Run anyway" (the launcher is not signed). No Python is needed and `install.bat` does not apply; to repair, double-click `voice-claude.exe` again.

**By hand**: on the [repository page](https://github.com/dazauzai/voice-claude) choose Code → Download ZIP and unpack it, or `git clone` it. You need Windows 10/11, about 1.2 GB of disk space, and Python 3.11 or newer; without Python, install [3.13](https://www.python.org/ftp/python/3.13.17/python-3.13.17-amd64.exe) and tick "Add python.exe to PATH". Double-click `install.bat` (Windows may show it as "install"). It asks whether you want Claude to answer, then creates `.venv`, installs the packages, downloads the speech models (about 640 MB: SenseVoice, Silero VAD, Kokoro and the wake word; licenses in [NOTICE.md](../NOTICE.md)) and, if you said yes and the official Claude Code is not there, adds a copy of Claude Code (about 130 MB). It measures the sources and switches to mirrors when PyPI or GitHub is slow or out of reach. If it fails halfway, double-click it again: finished steps are skipped and a broken download goes on. Two options, typed in a command prompt in the program folder: `install.bat --mirror` uses the mirrors from the start, `install.bat --with-claude` adds Claude Code later.

Then double-click `run.bat` and press 填 API key. Pick one; several can be set up side by side:

- **DeepSeek**, **Kimi (Moonshot)**: an API key.
- **GPT (OpenAI)**: an OpenAI API key, or a ChatGPT plan: download the Windows build of the Codex CLI from the [official releases](https://github.com/openai/codex/releases), put its `codex.exe` in `%LOCALAPPDATA%\Programs\Codex\bin\` or any folder on PATH (the npm `codex.cmd` wrapper is not supported), then press 用 ChatGPT 登录 (it appears once Codex is installed).
- **Claude**: your own Claude Code (Pro / Max: press 用 Claude 账号登录), or an Anthropic API key; both need Claude Code installed.

Without `install.bat`:

```bash
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
.venv\Scripts\python scripts\download_models.py
```

and, for Claude without the official Claude Code, `.venv\Scripts\pip install claude-agent-sdk`.

### When it cannot connect

It looks where the way ends and says so in one sentence, with what to do; "查一下网络" (check the network) or 测试 on the AI 服务商 page asks for it. It tells apart: no network; a proxy that is still set in Windows while its program is not running (then nothing gets out); a proxy program that has no way out itself, or does not let this one provider through; names that cannot be looked up (DNS); a network that wants a login first; a wrong date, or a program that opens encrypted connections; only the provider out of reach; a key that is not accepted, an empty account.

- It goes on trying for some minutes. Start the proxy program meanwhile and the answer comes; you need not ask again.
- Only the provider of this conversation is looked at, not other sites.
- It does not change the proxy settings.
- The proxy is the one in the environment variable `HTTPS_PROXY`, or else the one set in Windows; HTTP proxies only, no SOCKS and no PAC script. Claude Code goes by the environment only.

## Run

Double-click `run.bat`, or:

```bash
.venv\Scripts\python -X utf8 -m voiceclaude
```

It opens the microphone, loads two small models that listen for the wake word and for the end of a sentence (about a second; you can type meanwhile) and starts the background service, a process of its own in which the conversations and jobs live. A window that crashes finds it again on the next start. `.venv\Scripts\python -m voiceclaude.daemon --status` shows whether it runs. Started from a terminal embedded in another app, the service is launched through the Windows Task Scheduler so it survives that app; this leaves a scheduled task named `voice-claude-daemon`.

The two big speech models are loaded when they are first needed: the one that understands you while you say your first sentence, the one that reads out as the first answer begins. It takes about a second each, longer on a slow computer. When you have finished speaking before it is there, the status bar says 正在加载语音模型…, and nothing of what you said is lost. They stay until you quit. If you only type and 朗读 is off, neither is loaded, which saves about 700 MB of memory; with an online voice the reading one is loaded only when that voice fails.

## Configuration

Use the settings pages where you can. Everything is in `~/.voice-claude/config.toml` (created from [config.example.toml](../config.example.toml), every option commented); restart after editing it. Only there: `[hotkey]` (the keys), `[audio] barge_in`, `min_level` and `level_ratio`, `[claude] working_directory` (where new conversations start) and `effort` (how deep a conversation thinks for which nothing was picked, whichever vendor), `[providers]` (model names; `[providers.deepseek] thinking = false`: there, not at all; `price = [1, 0.02, 4]`, in yuan per million tokens read, read from the cache and written, for a key at another address, or `{ flash = […], pro = […] }` for one price each), `[daemon] max_lines`, `[desktop]`, `[replacements]` (words the recognition gets wrong). API keys are in `~/.voice-claude/auth.json`.

## Updating

Settings → 更新和文件 → 检查更新, or "检查更新" / "更新一下" (asked first). Only the program files are replaced, after a full backup; restart to apply. When the packages changed too it says so: quit and double-click `install.bat` once more (`voice-claude.exe` where the launcher installed it). 退回 on the same page, or "退回上一版", puts the backup back. For an older version download its zip from the [releases](https://github.com/dazauzai/voice-claude/releases) and tell it where the file is. Sources in order: GitHub, the relays in `[update] proxy`, a Gitee mirror in `[update] mirror`; packages are checked against the version number and the release checksum.

## Privacy

- Recognition and the local voice run on your computer; recordings are not stored or uploaded. With an online voice, the text to be read goes to that company. Recordings and videos become text on your computer as well, and neither is uploaded; when you ask about what is said in them, or want minutes of a meeting, the text goes to the company that answers you.
- What you say, the files and pages it reads, the output of commands, what it remembers about you and what it finds in earlier conversations for you go to the provider that answers.
- Screenshots the model takes go to that provider. With ok-use, looking at windows is not asked about; set 看屏幕 to deny if you don't want it.
- Searches go to Bing China and Baidu, and to Parallel when those give nothing of use; after two such searches in a row, to Parallel first for half an hour. With a Bocha key they go to Bocha first. Parallel is a US company whose [terms](https://parallel.ai/customer-terms) allow it to train its models on them. Pick Bing 中国 or 百度 in settings → 搜索 to leave it out.
- What is given to an MCP server of yours goes where it runs; the address is shown before you install it.
- When a provider cannot be reached, it tries to connect to Baidu and Bing to see whether the network works: a connection is made, nothing is sent over it.
- The manager's prompt includes the project index from `~/.claude/projects`: paths, last use, aliases and the first lines of each `MEMORY.md`.
- Kept on your computer and yours to delete, in `~/.voice-claude/`: `sessions/` (conversations, tool output, pictures it looked at, old contents of changed files; deleted conversations stay in its `deleted/` for 30 days), `memory.json`, `shortcuts.json`, `words.json`, `tasks.json`, `skills/`, `skills.json`, `mcp.json`, `records/`, `recordings/` (what was heard so far of a recording that is not finished, for 7 days), `boards/`, `clips/`, `daemon.log`, `alarm.log`, `manager/log/`, `jobs/`, `gateway.log`, `lines/`; in the program folder `voice-claude.log` and `desktop.log`. Keys never reach the logs or the window, and what looks like a key is blanked out in saved conversations.

## Bundled skills

`skills/` is a manual for the model: an introduction every conversation starts with, and one skill per task. Each lays out the options and their cost, asks once, carries the choice through and checks the result. Claude Code loads them as a plugin (2.0.13 or newer); the other engines get the list and read the files when needed.

## Tests

See [CONTRIBUTING.md](../CONTRIBUTING.md). The unit tests need no models, microphone, network or keys (a few minutes): `.venv\Scripts\python -X utf8 -m unittest discover -s tests -t .`

## Uninstall

See the [README](../README.en.md#uninstall).

## License

MIT, see [LICENSE](../LICENSE); third-party components in [NOTICE.md](../NOTICE.md).
