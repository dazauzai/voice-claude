// The run: manifest → what is missing → download, check, unpack, record → launch. One function, driven by the
// window (ui.go) or the console (--console); it reports through the Reporter and returns the first error.
package main

import (
	"context"
	"fmt"
	"os"
	"path/filepath"
	"time"
)

// Where the manifest lives. The release's own copy first; the same file through a relay and the Gitee mirror next.
// Everything else the launcher downloads is listed inside the manifest.
var ManifestURLs = []string{
	"https://github.com/dazauzai/voice-claude/releases/latest/download/launcher-manifest.json",
	"https://gh-proxy.com/https://github.com/dazauzai/voice-claude/releases/latest/download/launcher-manifest.json",
	"https://ghproxy.net/https://github.com/dazauzai/voice-claude/releases/latest/download/launcher-manifest.json",
	"https://cdn.jsdelivr.net/gh/dazauzai/voice-claude@main/launcher/launcher-manifest.json",
}

type Logger func(format string, args ...any)

type Run struct {
	Root     string
	Log      Logger
	Report   Reporter
	Fetch    *Downloader
	Manifest *Manifest
	State    *State
}

// Plan: the items not installed at the manifest's version, in the manifest's order; the program item is left alone
// when the files on disk are newer (a developer's folder).
func (r *Run) Plan() []*Item {
	var todo []*Item
	disk := ProgramVersionOnDisk(r.Root)
	for i := range r.Manifest.Items {
		it := &r.Manifest.Items[i]
		if it.Done(r.Root, r.State) {
			continue
		}
		if it.Name == "program" && disk != "" && VersionLess(it.Version, disk) {
			r.Log("程序文件 %s 比清单的 %s 新：不动", disk, it.Version)
			continue
		}
		todo = append(todo, it)
	}
	return todo
}

func (r *Run) Total(items []*Item) int64 {
	var n int64
	for _, it := range items {
		if it.Kind == KindFiles {
			for _, f := range it.Files {
				n += f.Size
			}
		} else {
			n += it.Size
		}
	}
	return n
}

// Do: install every item in `todo`. Each item is complete and recorded before the next starts, so a stop leaves
// nothing half-installed except a .part file, which the next run resumes.
func (r *Run) Do(ctx context.Context, todo []*Item) error {
	downloads := filepath.Join(r.Root, "downloads")
	if err := CheckDiskSpace(r.Root, todo); err != nil {
		return err
	}
	for _, it := range todo {
		start := time.Now()
		r.Log("开始：%s %s", it.Label, it.Version)
		switch it.Kind {
		case KindFiles:
			if err := r.Fetch.FetchFiles(ctx, r.Root, it); err != nil {
				return err
			}
		default:
			archive := filepath.Join(downloads, it.Name+"-"+it.Version+archiveExt(it.Kind))
			if _, err := os.Stat(archive); err != nil {
				if err := r.Fetch.FetchAny(ctx, it.Label, it.URLs, archive, it.Size, it.Sha256); err != nil {
					return err
				}
			} else {
				r.Log("%s 已下载，直接解包", it.Label)
			}
			r.Report(Progress{Item: it.Label, Note: "解包中…", Done: it.Size, Total: it.Size})
			if err := Install(r.Root, it, archive); err != nil {
				return fmt.Errorf("%s 解包失败：%w", it.Label, err)
			}
			os.Remove(archive)
		}
		if err := r.State.Mark(it); err != nil {
			return fmt.Errorf("记不下安装状态：%w", err)
		}
		r.Log("完成：%s（%s）", it.Label, time.Since(start).Round(time.Second))
	}
	return nil
}

func archiveExt(kind string) string {
	if kind == KindTarBz {
		return ".tar.bz2"
	}
	return ".zip"
}
