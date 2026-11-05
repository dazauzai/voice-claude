# voice-claude 启动器

一个几 MB 的 `voice-claude.exe`：双击后按 release 里的 `launcher-manifest.json` 下载程序文件、Python 运行环境（含全部依赖和 Claude Code 引擎）和语音模型到 exe 所在的文件夹，校验 sha256，解包，然后拉起 voice-claude；以后每次双击就是启动，顺手查更新。设计见 `docs/launcher-design.md`。

构建（Windows，Go 1.22+）：

```
go install github.com/akavel/rsrc@latest
rsrc -manifest launcher.manifest -o rsrc.syso
go build -ldflags "-s -w -H windowsgui" -o voice-claude.exe .
```

测试：`go test ./...`。不带窗口跑：`voice-claude.exe --console [--manifest 本地清单.json] [--no-launch] [--root 文件夹]`。
