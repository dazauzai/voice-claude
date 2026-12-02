# 一键启动器（voice-claude.exe）设计

日期：2026-11-05　状态：已实现（三个选择都按甲；代码在 `launcher/`，exe 由 `.github/workflows/launcher.yml` 编，自 release v0.3.1 起随 release 发布）　作者：问题解决

## 要解决什么

现在装 voice-claude 要三步：自己装 Python、`git clone` 或下 zip、双击 install.bat；国内还要会加 `--mirror`。目标是像 MAA / PCL 那样：**发布物里一个几 MB 的 `voice-claude.exe`，双击就把运行环境、依赖、语音模型、Claude Code 都装好并拉起程序；以后每次双击它就是启动，启动时顺手查更新。** 不用 PyInstaller / Nuitka 把 Python 打进 exe（Defender 误报重灾区）；启动器只做下载、校验、解包、拉起这四件事，`install.bat` / `run.bat` 保留给手动安装。

## 先定的三个选择（请用户选）

### 1. 下载什么：预装包三件套（甲）还是现场 pip（乙）

| | 甲：预装包 | 乙：现场 pip |
|---|---|---|
| 做法 | 发布时用现有的 `build_bundle.py` 把 **Python 运行环境 + 全部依赖 + Claude Code 引擎**打成一个 zip（`voice-claude-runtime-<版本>-win64.zip`，约 400 MB），挂在 release 上，Gitee 镜像同步一份。启动器下载：① 运行环境包 ② 程序包（`voice-claude-<版本>.zip`，12 MB，已有）③ 语音模型（640 MB，Hugging Face / hf-mirror，已有清单）。 | 启动器下载 python-build-standalone 的 CPython（30 MB，含 tkinter 和 pip），然后在本机跑 `pip install -r requirements.txt` 和 `pip install claude-agent-sdk`（PyPI / 清华镜像），再下模型。 |
| 装出来的东西 | 和我们发布前测过的"免安装 zip"**完全一样**，一台台机器都一致 | 每台机器现场解析依赖，版本可能漂移；pip 装 sherpa-onnx、numpy 这些有编译依赖的包偶尔会碰钉子 |
| 下载量 | 400 + 12 + 640 ≈ 1.05 GB | 30 + 约 250（pip 下的轮子）+ 640 ≈ 0.9 GB |
| 启动器复杂度 | 低：下载、校验、解包、拉起 | 中：还要驱动 pip、解析它的错误、选 PyPI 镜像 |
| 发布端 | 每版多打一个 400 MB 的包（build_bundle 已经会做，加一步上传） | 不用多打包 |
| 升级程序 | 只换 12 MB 程序包（和现在的更新机制一样）；依赖变了才重下运行环境包（清单里有 requirements 的 hash） | 只换程序包；依赖变了跑一次 pip |

**我推荐甲**：装出来的就是测过的那一套，国内三个源都能镜像（GitHub release / 加速代理 / Gitee），启动器小而笨，出错好查。乙留作"运行环境包下不下来时"的备用路，不做在第一版里。

### 2. 用什么写：Go（甲）还是 C#（乙）

| | Go | C# |
|---|---|---|
| 产物 | 单个静态 exe，约 5–8 MB，不要任何运行库 | .NET 8 NativeAOT 单文件约 10–15 MB（或要用户机上有 .NET 运行库） |
| 界面 | 用 `walk`（纯 Go 的 Win32 绑定）画一个小窗：标题、进度条、一行当前步骤、「取消」「重试」 | WinForms，窗口最顺手 |
| 构建 | GitHub Actions 上 `go build`，交叉编译零配置 | 要 Windows runner + .NET SDK，NativeAOT 配置多一点 |
| Defender / SmartScreen | 普通原生 exe，无误报记录；SmartScreen 的"未知发布者"两者一样 | 同 |
| 维护 | 项目里没人写 Go，但启动器只有几百行 | 同样是新语言 |

**我推荐 Go + walk**：一个静态 exe，CI 一行命令。C# 的优势只在界面，而启动器的界面就是一个进度条。

### 3. 装到哪里：exe 旁边（甲）还是用户目录（乙）

| | 甲：exe 旁边（便携） | 乙：`%LOCALAPPDATA%\voice-claude` |
|---|---|---|
| 像谁 | MAA、PCL：放哪儿装哪儿，整个文件夹可以搬走、删掉 | 普通安装软件 |
| 目录 | `voice-claude\`：`voice-claude.exe`、`python\`、`models\`、程序文件（`voiceclaude\`、`skills\`、`run.bat`…）、`launcher.json`、`launcher.log` | exe 放哪儿都行，东西在用户目录 |
| 好处 | 一眼看得见装了什么；和现在的仓库目录、`run.bat`、更新机制、免安装 zip **完全同一种布局**（`run.bat` 已经认 `python\pythonw.exe`） | 桌面上只有一个 exe |
| 坏处 | 放在"下载"文件夹里双击，就装在"下载"里（启动器第一次要提示"会装在这个文件夹，确定？"） | 多一套路径逻辑；用户找不到文件 |

**我推荐甲**：和现有的一切布局一致，不用改程序。用户数据（`config.toml`、`auth.json`、记录、人设、桌宠包）照旧在 `~/.voice-claude`，不受安装位置影响。

## 下载清单（manifest）

发布时由 `build_public.py` 生成 `launcher-manifest.json`，和 exe 一起挂在 release 上；启动器先取它（按源顺序试），再按它下载。每一项：名字、版本、大小、sha256、安装到哪、怎么判断已装好、一组候选 URL（按顺序试）。

```json
{
  "version": "0.3.2",
  "items": [
    {"name": "program", "version": "0.3.2", "size": 11971028, "sha256": "…", "unpack_to": ".", "strip_top": 1,
     "done": "voiceclaude/__init__.py:0.3.2",
     "urls": ["https://github.com/dazauzai/voice-claude/releases/download/v0.3.2/voice-claude-0.3.2.zip",
              "https://ghfast.top/https://github.com/…/voice-claude-0.3.2.zip",
              "https://gitee.com/<mirror>/releases/download/v0.3.2/voice-claude-0.3.2.zip"]},
    {"name": "runtime", "version": "3.12.x+deps-2026-11-05", "size": 420000000, "sha256": "…", "unpack_to": "python",
     "done": "python/.ok:3.12.x+deps-2026-11-05", "requirements_sha256": "…", "urls": ["…三个源…"]},
    {"name": "models", "size": 671000000, "unpack_to": "models", "done": "models/.ok:2026-10-23",
     "files": [{"path": "sensevoice/model.int8.onnx", "size": …, "sha256": "…"}, …],
     "hosts": ["https://huggingface.co", "https://hf-mirror.com"]}
  ]
}
```

- `program` 和 `runtime` 是整包 zip；`models` 按文件列（Hugging Face 的仓库树，现有 `download_models.py` 就是这么下的），每个文件单独校验、单独续传。
- 运行环境包的 `requirements_sha256` 是打包时 requirements.txt 的 hash：程序包升级后 hash 没变就不重下 400 MB。
- 清单本身没有签名；它只在 release 里，和 exe 同一处来源。exe 的 sha256 另附一个 `.sha256` 文件（给手动核对的人）。

## 目录布局

```
voice-claude\                 ← 用户把 exe 放在哪儿，这里就是哪儿
  voice-claude.exe            启动器（几 MB）
  launcher.json               装了什么：每项的版本、sha256、时间
  launcher.log                每次运行的日志（下载来源、速度、错误）
  python\                     运行环境包解出来的：python.exe、pythonw.exe、Lib\site-packages（依赖 + claude-agent-sdk）
  models\                     语音模型（sensevoice\、silero_vad\、kokoro\、wake\）
  voiceclaude\ skills\ scripts\ tests\ docs\ README.md run.bat install.bat …   程序包解出来的
  voice-claude.log desktop.log   程序自己的日志（和现在一样）
~\.voice-claude\              用户数据，照旧：config.toml、auth.json、records\、personas.toml、pets\、update\
```

## 一次运行做什么

1. **定位**：exe 所在目录就是根目录；第一次（没有 `launcher.json`）弹一个小窗「要把 voice-claude 装在 `C:\…\voice-claude\` 吗？约 1.1 GB」，「好」「换个文件夹」。
2. **取清单**：按源顺序试 `launcher-manifest.json`（GitHub → 加速代理 → Gitee），每个源 8 秒超时，先 HEAD 探通再下。全都不通：读上次缓存的清单，没有缓存就提示「连不上下载源：…」并给出"手动放包"的说明（把三个 zip 放到 `downloads\` 里再双击）。
3. **逐项核对**：按 `done` 标记判断装好了没——文件存在且 `launcher.json` 里记的 sha256 等于清单里的。装好的跳过；程序包版本比清单新（开发者自己的目录）也跳过。
4. **下载**：每项 `downloads\<名字>.part` 续传（HTTP Range），完成后算 sha256，对不上删掉重下（换下一个源）；同一个源失败三次退避 2 / 5 / 10 秒再换源；进度条显示"第 2/3 项 · 运行环境 · 123 / 420 MB · 6.2 MB/s · 来源 gh-proxy.com"。
5. **解包**：解到 `<unpack_to>.new\`，成功后原子换名（旧的改成 `.old` 留到下次启动再删），所以中途断电不会留下半个 `python\`。
6. **记录**：`launcher.json` 写上这项的版本和 sha256。
7. **拉起**：`python\pythonw.exe -X utf8 -m voiceclaude`（和 `run.bat` 一样），启动器退出。程序自己有问题由程序的日志说话，启动器不管。
8. **以后每次双击**：第 2–3 步在 2 秒内跑完（清单取不到就跳过，用本地的）；有新程序包就先问「有新版 0.3.3，现在更新？（12 MB）」，「更新」「先用这版」。模型和运行环境只在清单里的版本变了才重下。

失败时窗口留着，显示是哪一步、哪个源、什么错，一个「重试」按钮从那一步继续，一个「打开日志」。中断后再双击同样从断点继续（`.part` 和 `launcher.json`）。

## 国内

源的顺序和程序里 `update.py` 一样：GitHub → 加速代理（`ghfast.top`、`gh-proxy.com`，清单里可以给更多）→ Gitee 镜像；模型 Hugging Face → hf-mirror.com。启动器探测用 HEAD + 8 秒，和 `install.py` 的 `answers_in()` 一个意思。清单里的 URL 列表就是全部策略，启动器不写死任何域名（除了取清单那一步）。

## SmartScreen 和签名

第一次双击会弹「Windows 已保护你的电脑」。这是信誉问题，不买证书也能靠下载量攒；README 写清「更多信息 → 仍要运行」怎么点。等决定买证书（OV 代码签名约一两百美元一年，或 Azure Trusted Signing 每月十来美元）时，在 CI 里加一步 `signtool`，其他不变。启动器本身不改注册表、不装服务、不要管理员权限。

## 仓库和 CI

- 代码在 `launcher/`（Go module，`main.go`、`manifest.go`、`download.go`、`unpack.go`、`ui.go`，加单元测试：清单解析、done 判断、源的顺序、续传）。
- GitHub Actions：打 tag 时 `go build -ldflags "-s -w -H windowsgui"`，产 `voice-claude.exe` + `.sha256`，和 `build_public.py` 产的程序包、运行环境包、清单一起附在 release 上。
- `build_public.py` 多两件事：打运行环境包（调 `build_bundle.py` 的那部分）、写清单。
- 第一版不做：自动开机、桌面快捷方式（exe 本身就是快捷方式）、卸载器（删文件夹就是卸载）。

## 怎么验

- 一台没有 Python 的干净 Windows 虚拟机：双击 → 看到进度 → 程序起来 → 说一句话有回答。
- 拔网线中途断，再双击：从断点续。
- 把清单里 GitHub 的 URL 改成不通的：走到加速代理。
- 篡改一个包的一个字节：校验失败、换源重下、最终报错而不是装坏的。
- 已装好的目录再双击：2 秒内拉起程序。
