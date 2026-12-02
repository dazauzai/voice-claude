// Downloads: several sources tried in order (a quick HEAD first, so a blocked host costs seconds, not minutes),
// resumed from a .part file with a Range request, three tries per source with a short back-off, and the sha256 (or
// at least the size) checked before anything is used. Progress goes to a callback, never to stdout.
package main

import (
	"context"
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const (
	probeTimeout = 15 * time.Second
	userAgent    = "voice-claude-launcher"
)

var backoff = []time.Duration{2 * time.Second, 5 * time.Second, 10 * time.Second}

type Progress struct {
	Item   string // the item's label
	Source string // host in use
	Done   int64
	Total  int64
	Note   string // one line: what is happening
}

type Reporter func(Progress)

type Downloader struct {
	Client *http.Client
	Report Reporter
	Sleep  func(time.Duration) // tests replace it
}

// A client that gives up quickly on a host that never answers (dial, TLS, the response headers) but never cuts a
// slow transfer of a large file.
func NewDownloader(report Reporter) *Downloader {
	transport := &http.Transport{
		Proxy:                 http.ProxyFromEnvironment,
		DialContext:           (&net.Dialer{Timeout: 10 * time.Second}).DialContext,
		TLSHandshakeTimeout:   10 * time.Second,
		ResponseHeaderTimeout: 30 * time.Second,
	}
	return &Downloader{Client: &http.Client{Transport: transport}, Report: report, Sleep: time.Sleep}
}

func hostOf(u string) string {
	p, err := url.Parse(u)
	if err != nil {
		return u
	}
	return p.Host
}

// Reachable: the host answers something (any status) within probeTimeout.
func (d *Downloader) Reachable(ctx context.Context, u string) bool {
	ctx, cancel := context.WithTimeout(ctx, probeTimeout)
	defer cancel()
	req, err := http.NewRequestWithContext(ctx, http.MethodHead, u, nil)
	if err != nil {
		return false
	}
	req.Header.Set("User-Agent", userAgent)
	resp, err := d.Client.Do(req)
	if err != nil {
		return false
	}
	resp.Body.Close()
	return true
}

// FetchAny: the first of `urls` that works, into dest (through dest.part, resumed), checked against size (when > 0)
// and sha (when given). Every source's reason is in the error when all fail.
func (d *Downloader) FetchAny(ctx context.Context, label string, urls []string, dest string, size int64, sha string) error {
	return d.fetchChecked(ctx, label, urls, dest, size, sha)
}

var errChecksum = errors.New("校验和对不上")

func (d *Downloader) fetchOne(ctx context.Context, label, u, dest string, size int64, sha string) error {
	part := dest + ".part"
	if err := os.MkdirAll(filepath.Dir(dest), 0o755); err != nil {
		return err
	}
	var have int64
	if fi, err := os.Stat(part); err == nil {
		have = fi.Size()
	}
	if size > 0 && have > size {
		os.Remove(part)
		have = 0
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
	if err != nil {
		return err
	}
	req.Header.Set("User-Agent", userAgent)
	if have > 0 {
		req.Header.Set("Range", "bytes="+strconv.FormatInt(have, 10)+"-")
	}
	resp, err := d.Client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	flags := os.O_CREATE | os.O_WRONLY | os.O_APPEND
	switch resp.StatusCode {
	case http.StatusPartialContent:
	case http.StatusOK:
		have = 0
		flags = os.O_CREATE | os.O_WRONLY | os.O_TRUNC
	default:
		return fmt.Errorf("HTTP %d", resp.StatusCode)
	}
	total := size
	if total == 0 && resp.ContentLength > 0 {
		total = have + resp.ContentLength
	}
	f, err := os.OpenFile(part, flags, 0o644)
	if err != nil {
		return err
	}
	buf := make([]byte, 256<<10)
	done := have
	lastReport := time.Now()
	for {
		n, rerr := resp.Body.Read(buf)
		if n > 0 {
			if _, werr := f.Write(buf[:n]); werr != nil {
				f.Close()
				return werr
			}
			done += int64(n)
			if time.Since(lastReport) > 150*time.Millisecond {
				d.Report(Progress{Item: label, Source: hostOf(u), Done: done, Total: total})
				lastReport = time.Now()
			}
		}
		if rerr == io.EOF {
			break
		}
		if rerr != nil {
			f.Close()
			return rerr
		}
	}
	f.Close()
	d.Report(Progress{Item: label, Source: hostOf(u), Done: done, Total: total, Note: "核对中…"})
	if size > 0 && done != size {
		return fmt.Errorf("大小不对：应为 %d 字节，收到 %d", size, done)
	}
	if sha != "" {
		got, err := fileSha256(part)
		if err != nil {
			return err
		}
		if !strings.EqualFold(got, sha) {
			return errChecksum
		}
	}
	os.Remove(dest)
	return os.Rename(part, dest)
}

func fileSha256(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

// FetchFiles: every file of a KindFiles item from the first host that works (probed once per host), each to its
// own place under root; files already there with the right size are skipped.
func (d *Downloader) FetchFiles(ctx context.Context, root string, it *Item) error {
	var hosts []string
	for _, h := range it.Hosts {
		if d.Reachable(ctx, h) {
			hosts = append(hosts, h)
		}
	}
	if len(hosts) == 0 {
		return fmt.Errorf("%s 下载失败：%s 都连不上", it.Label, strings.Join(it.Hosts, "、"))
	}
	var total, done int64
	for _, f := range it.Files {
		total += f.Size
	}
	for i, f := range it.Files {
		dest := filepath.Join(root, filepath.FromSlash(f.To))
		if fi, err := os.Stat(dest); err == nil && (f.Size == 0 || fi.Size() == f.Size) {
			done += f.Size
			continue
		}
		var urls []string
		for _, h := range hosts {
			urls = append(urls, strings.TrimRight(h, "/")+"/"+f.Repo+"/resolve/main/"+f.Path)
		}
		label := fmt.Sprintf("%s（%d/%d）", it.Label, i+1, len(it.Files))
		sub := &Downloader{Client: d.Client, Sleep: d.Sleep, Report: func(p Progress) {
			d.Report(Progress{Item: it.Label, Source: p.Source, Done: done + p.Done, Total: total, Note: label})
		}}
		// hosts were probed already: skip the per-url probe by giving the sub-downloader a reachable set
		if err := sub.fetchChecked(ctx, label, urls, dest, f.Size, f.Sha256); err != nil {
			return err
		}
		done += f.Size
	}
	return nil
}

func (d *Downloader) fetchChecked(ctx context.Context, label string, urls []string, dest string, size int64, sha string) error {
	var reasons []string
	for _, u := range urls {
		var last error
		for try := 0; try < 3; try++ {
			if try > 0 {
				d.Sleep(backoff[try-1])
			}
			last = d.fetchOne(ctx, label, u, dest, size, sha)
			if last == nil {
				return nil
			}
			if ctx.Err() != nil {
				return last
			}
			if errors.Is(last, errChecksum) {
				os.Remove(dest + ".part")
			}
		}
		reasons = append(reasons, hostOf(u)+"："+last.Error())
	}
	return fmt.Errorf("%s 下载失败：%s", label, strings.Join(reasons, "；"))
}

// FetchManifest: the first source that answers; the bytes are also cached next to the exe.
func (d *Downloader) FetchManifest(ctx context.Context, urls []string, root string) (*Manifest, error) {
	var reasons []string
	for i, u := range urls {
		if d.Report != nil {
			d.Report(Progress{Source: hostOf(u), Note: fmt.Sprintf("正在找下载源（%d/%d：%s）…", i+1, len(urls), hostOf(u))})
		}
		if !d.Reachable(ctx, u) {
			reasons = append(reasons, hostOf(u)+"：连不上")
			continue
		}
		req, err := http.NewRequestWithContext(ctx, http.MethodGet, u, nil)
		if err != nil {
			continue
		}
		req.Header.Set("User-Agent", userAgent)
		resp, err := d.Client.Do(req)
		if err != nil {
			reasons = append(reasons, hostOf(u)+"："+err.Error())
			continue
		}
		data, err := io.ReadAll(io.LimitReader(resp.Body, 4<<20))
		resp.Body.Close()
		if err != nil || resp.StatusCode != 200 {
			reasons = append(reasons, fmt.Sprintf("%s：HTTP %d", hostOf(u), resp.StatusCode))
			continue
		}
		m, err := ParseManifest(data)
		if err != nil {
			reasons = append(reasons, hostOf(u)+"："+err.Error())
			continue
		}
		m.Manifest = u
		_ = os.WriteFile(manifestCachePath(root), data, 0o644)
		return m, nil
	}
	if data, err := os.ReadFile(manifestCachePath(root)); err == nil {
		if m, err := ParseManifest(data); err == nil {
			m.Manifest = "cache"
			return m, nil
		}
	}
	return nil, fmt.Errorf("连不上下载源（%s）", strings.Join(reasons, "；"))
}
