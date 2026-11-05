// The download manifest (launcher-manifest.json, made by the release script and attached to the release): what a
// working voice-claude is made of, where each piece can be fetched from (several sources, in order) and how to tell
// it is already there. The launcher knows no URL of its own except the manifest's.
package main

import (
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"strings"
)

// Item kinds.
const (
	KindZip   = "zip"     // one zip: program files (unpack_to "."), the runtime (unpack_to "python")
	KindTarBz = "tar.bz2" // one tar.bz2 with a top folder (the wake-word model)
	KindFiles = "files"   // many files, each from the first host that works (the speech models on Hugging Face)
)

type File struct {
	Repo   string `json:"repo"` // Hugging Face repository, e.g. csukuangfj/vad
	Path   string `json:"path"` // path inside the repository
	To     string `json:"to"`   // where it goes, relative to the root, e.g. models/silero_vad.onnx
	Size   int64  `json:"size"`
	Sha256 string `json:"sha256,omitempty"`
}

type Item struct {
	Name     string   `json:"name"`
	Kind     string   `json:"kind"`
	Version  string   `json:"version"`
	Size     int64    `json:"size,omitempty"`
	Sha256   string   `json:"sha256,omitempty"`
	UnpackTo string   `json:"unpack_to,omitempty"`
	StripTop int      `json:"strip_top,omitempty"`
	URLs     []string `json:"urls,omitempty"`
	Hosts    []string `json:"hosts,omitempty"` // KindFiles: tried in order for every file
	Files    []File   `json:"files,omitempty"`
	Label    string   `json:"label"` // what the window calls it: 程序、运行环境、语音模型、唤醒词模型
}

type Manifest struct {
	Version  string `json:"version"`
	Manifest string `json:"-"` // where it came from (a URL or "cache")
	Items    []Item `json:"items"`
}

func ParseManifest(data []byte) (*Manifest, error) {
	var m Manifest
	if err := json.Unmarshal(data, &m); err != nil {
		return nil, fmt.Errorf("清单读不懂：%w", err)
	}
	if m.Version == "" || len(m.Items) == 0 {
		return nil, errors.New("清单里没有版本或没有内容")
	}
	for i := range m.Items {
		it := &m.Items[i]
		if it.Name == "" || it.Version == "" {
			return nil, fmt.Errorf("清单第 %d 项缺名字或版本", i+1)
		}
		switch it.Kind {
		case KindZip, KindTarBz:
			if len(it.URLs) == 0 || it.Sha256 == "" {
				return nil, fmt.Errorf("「%s」缺下载地址或校验和", it.Name)
			}
		case KindFiles:
			if len(it.Hosts) == 0 || len(it.Files) == 0 {
				return nil, fmt.Errorf("「%s」缺来源或文件清单", it.Name)
			}
		default:
			return nil, fmt.Errorf("「%s」的类型不认识：%q", it.Name, it.Kind)
		}
		if it.Label == "" {
			it.Label = it.Name
		}
		if strings.Contains(it.UnpackTo, "..") || filepath.IsAbs(it.UnpackTo) {
			return nil, fmt.Errorf("「%s」要解到一个不正常的地方：%s", it.Name, it.UnpackTo)
		}
		for _, f := range it.Files {
			if strings.Contains(f.To, "..") || filepath.IsAbs(f.To) || f.To == "" {
				return nil, fmt.Errorf("「%s」里的文件路径不正常：%s", it.Name, f.To)
			}
		}
	}
	return &m, nil
}

// Done: the item is installed at this version. The state file says what was installed; the files must still be
// there (a deleted python\ is not installed, whatever the state says).
func (it *Item) Done(root string, st *State) bool {
	rec, ok := st.Installed[it.Name]
	if !ok || rec.Version != it.Version {
		return false
	}
	switch it.Kind {
	case KindFiles:
		for _, f := range it.Files {
			fi, err := os.Stat(filepath.Join(root, filepath.FromSlash(f.To)))
			if err != nil || (f.Size > 0 && fi.Size() != f.Size) {
				return false
			}
		}
		return true
	default:
		if rec.Sha256 != it.Sha256 {
			return false
		}
		probe := it.UnpackTo
		if probe == "" || probe == "." {
			probe = filepath.Join("voiceclaude", "__init__.py")
		}
		_, err := os.Stat(filepath.Join(root, filepath.FromSlash(probe)))
		return err == nil
	}
}

// Newer: the program files on disk carry a version newer than the manifest's (a developer's checkout): leave them.
func ProgramVersionOnDisk(root string) string {
	data, err := os.ReadFile(filepath.Join(root, "voiceclaude", "__init__.py"))
	if err != nil {
		return ""
	}
	for _, line := range strings.Split(string(data), "\n") {
		line = strings.TrimSpace(line)
		if strings.HasPrefix(line, "__version__") {
			if i := strings.Index(line, "\""); i >= 0 {
				rest := line[i+1:]
				if j := strings.Index(rest, "\""); j >= 0 {
					return rest[:j]
				}
			}
		}
	}
	return ""
}

// VersionLess: "0.3.1" < "0.3.2"; anything unparseable sorts first.
func VersionLess(a, b string) bool {
	pa, pb := versionParts(a), versionParts(b)
	for i := 0; i < 3; i++ {
		if pa[i] != pb[i] {
			return pa[i] < pb[i]
		}
	}
	return false
}

func versionParts(v string) [3]int {
	var out [3]int
	n := 0
	cur, in := 0, false
	for _, c := range v {
		if c >= '0' && c <= '9' {
			cur = cur*10 + int(c-'0')
			in = true
		} else if in {
			if n < 3 {
				out[n] = cur
			}
			n++
			cur, in = 0, false
		}
	}
	if in && n < 3 {
		out[n] = cur
	}
	return out
}
