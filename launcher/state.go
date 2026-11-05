// launcher.json next to the exe: what is installed (name -> version, sha256, when), plus the last manifest that
// worked, so a machine that is offline today still knows what it has.
package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"time"
)

type Installed struct {
	Version string `json:"version"`
	Sha256  string `json:"sha256,omitempty"`
	At      string `json:"at"`
}

type State struct {
	Installed map[string]Installed `json:"installed"`
	Confirmed bool                 `json:"confirmed"` // the user said yes to installing in this folder
	path      string
}

func LoadState(root string) *State {
	st := &State{Installed: map[string]Installed{}, path: filepath.Join(root, "launcher.json")}
	data, err := os.ReadFile(st.path)
	if err == nil {
		_ = json.Unmarshal(data, st)
		if st.Installed == nil {
			st.Installed = map[string]Installed{}
		}
	}
	return st
}

func (st *State) Mark(it *Item) error {
	st.Installed[it.Name] = Installed{Version: it.Version, Sha256: it.Sha256, At: time.Now().Format(time.RFC3339)}
	return st.Save()
}

func (st *State) Save() error {
	data, err := json.MarshalIndent(st, "", " ")
	if err != nil {
		return err
	}
	tmp := st.path + ".tmp"
	if err := os.WriteFile(tmp, data, 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, st.path)
}

// The cached manifest: the last one fetched, used when none can be fetched now.
func manifestCachePath(root string) string { return filepath.Join(root, "launcher-manifest.json") }
