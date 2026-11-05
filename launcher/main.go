// voice-claude.exe: the one-click launcher (docs/launcher-design.md). Put it in a folder and double-click: it
// fetches the manifest, installs what is missing (the program files, the Python runtime with every package, the
// speech models) into that folder, and starts voice-claude. Every later double-click checks in a couple of
// seconds and starts it; a newer program is offered first. --console runs without the window (CI, tests).
package main

import (
	"context"
	"flag"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"time"
)

func rootDir() string {
	exe, err := os.Executable()
	if err != nil {
		wd, _ := os.Getwd()
		return wd
	}
	if real, err := filepath.EvalSymlinks(exe); err == nil {
		exe = real
	}
	return filepath.Dir(exe)
}

func openLog(root string) (*log.Logger, *os.File) {
	f, err := os.OpenFile(filepath.Join(root, "launcher.log"), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		return log.New(os.Stderr, "", log.LstdFlags), nil
	}
	return log.New(f, "", log.LstdFlags), f
}

func main() {
	console := flag.Bool("console", false, "no window: progress on stdout (CI, tests)")
	manifestPath := flag.String("manifest", "", "use this manifest file instead of fetching one (tests)")
	noLaunch := flag.Bool("no-launch", false, "install only, do not start voice-claude")
	root := flag.String("root", "", "install here instead of beside the exe")
	flag.Parse()
	if *root == "" {
		*root = rootDir()
	}
	lg, lf := openLog(*root)
	if lf != nil {
		defer lf.Close()
	}
	lg.Printf("---- voice-claude launcher, root %s", *root)
	if *console {
		os.Exit(runConsole(*root, lg, *manifestPath, *noLaunch))
	}
	os.Exit(runWindow(*root, lg, *manifestPath, *noLaunch))
}

func prepare(ctx context.Context, root string, lg *log.Logger, manifestPath string, report Reporter) (*Run, error) {
	r := &Run{Root: root, Log: lg.Printf, Report: report, State: LoadState(root)}
	r.Fetch = NewDownloader(report)
	var m *Manifest
	var err error
	if manifestPath != "" {
		data, rerr := os.ReadFile(manifestPath)
		if rerr != nil {
			return nil, rerr
		}
		m, err = ParseManifest(data)
		if m != nil {
			m.Manifest = manifestPath
		}
	} else {
		report(Progress{Note: "正在找下载源…"})
		m, err = r.Fetch.FetchManifest(ctx, ManifestURLs, root)
	}
	if err != nil {
		return r, err
	}
	r.Manifest = m
	lg.Printf("manifest %s from %s", m.Version, m.Manifest)
	return r, nil
}

func runConsole(root string, lg *log.Logger, manifestPath string, noLaunch bool) int {
	report := func(p Progress) {
		if p.Total > 0 {
			fmt.Printf("\r  %s  %d / %d MB  %s %s      ", p.Item, p.Done>>20, p.Total>>20, p.Source, p.Note)
		} else if p.Note != "" {
			fmt.Printf("\n%s\n", p.Note)
		}
	}
	ctx := context.Background()
	r, err := prepare(ctx, root, lg, manifestPath, report)
	if err != nil {
		fmt.Println(err)
		lg.Printf("error: %v", err)
		return 2
	}
	todo := r.Plan()
	if len(todo) == 0 {
		fmt.Println("都装好了。")
	} else {
		fmt.Printf("要装 %d 项，约 %d MB\n", len(todo), r.Total(todo)>>20)
		t0 := time.Now()
		if err := r.Do(ctx, todo); err != nil {
			fmt.Println("\n" + err.Error())
			lg.Printf("error: %v", err)
			return 1
		}
		fmt.Printf("\n装好了（%s）。\n", time.Since(t0).Round(time.Second))
	}
	if noLaunch {
		return 0
	}
	if err := Launch(root); err != nil {
		fmt.Println(err)
		lg.Printf("error: %v", err)
		return 1
	}
	fmt.Println("voice-claude 启动了。")
	return 0
}
