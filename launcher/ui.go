// The window: one line for the step, a progress bar, one line of detail, and 重试 / 打开日志 / 取消. The first run in
// a folder asks before installing there. The work runs on its own goroutine and talks to the window through
// Synchronize; the window never blocks.
package main

import (
	"context"
	"fmt"
	"log"
	"os/exec"
	"path/filepath"
	"sync"
	"time"

	"github.com/lxn/walk"
	. "github.com/lxn/walk/declarative" //nolint:revive
	"github.com/lxn/win"
)

type window struct {
	mw     *walk.MainWindow
	step   *walk.Label
	bar    *walk.ProgressBar
	detail *walk.Label
	retry  *walk.PushButton
	cancel *walk.PushButton
	mu     sync.Mutex
	last   time.Time
}

func (w *window) set(step, detail string, done, total int64) {
	w.mw.Synchronize(func() {
		if step != "" {
			w.step.SetText(step)
		}
		w.detail.SetText(detail)
		if total > 0 {
			w.bar.SetMarqueeMode(false)
			w.bar.SetRange(0, 1000)
			w.bar.SetValue(int(done * 1000 / total))
		} else {
			w.bar.SetMarqueeMode(true)
		}
	})
}

func runWindow(root string, lg *log.Logger, manifestPath string, noLaunch bool) int {
	w := &window{}
	var exit int
	spec := MainWindow{
		AssignTo: &w.mw, Title: "voice-claude", MinSize: Size{Width: 460, Height: 170}, Size: Size{Width: 460, Height: 170},
		Layout: VBox{Margins: Margins{Left: 16, Top: 12, Right: 16, Bottom: 12}},
		Children: []Widget{
			Label{AssignTo: &w.step, Text: "正在准备…"},
			ProgressBar{AssignTo: &w.bar, MarqueeMode: true},
			Label{AssignTo: &w.detail, Text: ""},
			Composite{Layout: HBox{MarginsZero: true}, Children: []Widget{
				HSpacer{},
				PushButton{AssignTo: &w.retry, Text: "重试", Visible: false},
				PushButton{Text: "打开日志", OnClicked: func() {
					_ = exec.Command("notepad.exe", filepath.Join(root, "launcher.log")).Start()
				}},
				PushButton{AssignTo: &w.cancel, Text: "取消", OnClicked: func() { w.mw.Close() }},
			}},
		},
	}
	if err := spec.Create(); err != nil {
		lg.Printf("window: %v", err)
		return runConsole(root, lg, manifestPath, noLaunch)
	}
	ctx, cancel := context.WithCancel(context.Background())
	w.mw.Closing().Attach(func(canceled *bool, reason walk.CloseReason) { cancel() })

	var start func()
	start = func() {
		w.mw.Synchronize(func() { w.retry.SetVisible(false) })
		go func() {
			report := func(p Progress) {
				w.mu.Lock()
				if time.Since(w.last) < 100*time.Millisecond && p.Note == "" {
					w.mu.Unlock()
					return
				}
				w.last = time.Now()
				w.mu.Unlock()
				detail := p.Note
				if p.Total > 0 {
					detail = fmt.Sprintf("%d / %d MB", p.Done>>20, p.Total>>20)
					if p.Source != "" {
						detail += "  来源 " + p.Source
					}
					if p.Note != "" {
						detail += "  " + p.Note
					}
				}
				w.set(p.Item, detail, p.Done, p.Total)
			}
			r, err := prepare(ctx, root, lg, manifestPath, report)
			if err == nil {
				todo := r.Plan()
				if len(todo) > 0 && !r.State.Confirmed {
					ok := make(chan bool)
					w.mw.Synchronize(func() {
						q := fmt.Sprintf("要把 voice-claude 装在这个文件夹吗？\n%s\n\n要下载约 %d MB。", root, r.Total(todo)>>20)
						ok <- walk.MsgBox(w.mw, "voice-claude", q, walk.MsgBoxYesNo|walk.MsgBoxIconQuestion) == win.IDYES
					})
					if !<-ok {
						w.mw.Synchronize(func() { w.mw.Close() })
						return
					}
					r.State.Confirmed = true
					_ = r.State.Save()
				}
				if len(todo) > 0 {
					w.set("正在安装…", "", 0, 0)
					err = r.Do(ctx, todo)
				}
			}
			if err != nil {
				lg.Printf("error: %v", err)
				w.mw.Synchronize(func() {
					w.step.SetText("没装成")
					w.detail.SetText(err.Error())
					w.bar.SetMarqueeMode(false)
					w.retry.SetVisible(true)
				})
				exit = 1
				return
			}
			if noLaunch {
				w.mw.Synchronize(func() { w.mw.Close() })
				return
			}
			w.set("正在启动 voice-claude…", "", 0, 0)
			if err := Launch(root); err != nil {
				lg.Printf("error: %v", err)
				w.mw.Synchronize(func() {
					w.step.SetText("没起来")
					w.detail.SetText(err.Error())
					w.retry.SetVisible(true)
				})
				exit = 1
				return
			}
			w.mw.Synchronize(func() { w.mw.Close() })
		}()
	}
	w.retry.Clicked().Attach(start)
	start()
	w.mw.Run()
	return exit
}
