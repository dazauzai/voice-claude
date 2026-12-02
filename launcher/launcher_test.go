package main

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"log"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

func TestManifestParsesAndRefusesBadOnes(t *testing.T) {
	good := `{"version":"0.3.2","items":[
	 {"name":"program","kind":"zip","version":"0.3.2","size":10,"sha256":"ab","unpack_to":".","strip_top":1,"urls":["http://x/p.zip"],"label":"程序"},
	 {"name":"models","kind":"files","version":"2026-10-23","hosts":["http://h"],"files":[{"repo":"r","path":"a","to":"models/a","size":1}]}]}`
	m, err := ParseManifest([]byte(good))
	if err != nil {
		t.Fatal(err)
	}
	if m.Items[1].Label != "models" {
		t.Errorf("a missing label is the name, got %q", m.Items[1].Label)
	}
	for _, bad := range []string{
		`{"version":"","items":[]}`,
		`{"version":"1","items":[{"name":"p","kind":"zip","version":"1","urls":["u"]}]}`,
		`{"version":"1","items":[{"name":"p","kind":"zip","version":"1","sha256":"a","urls":["u"],"unpack_to":"../x"}]}`,
		`{"version":"1","items":[{"name":"m","kind":"files","version":"1","hosts":["h"],"files":[{"to":"../a"}]}]}`,
		`{"version":"1","items":[{"name":"m","kind":"rar","version":"1"}]}`,
	} {
		if _, err := ParseManifest([]byte(bad)); err == nil {
			t.Errorf("accepted %s", bad)
		}
	}
}

func TestVersions(t *testing.T) {
	if !VersionLess("0.3.1", "0.3.2") || VersionLess("0.3.2", "0.3.1") || VersionLess("0.3.1", "0.3.1") || !VersionLess("0.9", "0.10.0") {
		t.Error("version order")
	}
	dir := t.TempDir()
	os.MkdirAll(filepath.Join(dir, "voiceclaude"), 0o755)
	os.WriteFile(filepath.Join(dir, "voiceclaude", "__init__.py"), []byte("\"\"\"doc\"\"\"\n\n__version__ = \"0.3.5\"\n"), 0o644)
	if v := ProgramVersionOnDisk(dir); v != "0.3.5" {
		t.Errorf("got %q", v)
	}
}

func TestDoneAndPlan(t *testing.T) {
	dir := t.TempDir()
	m, _ := ParseManifest([]byte(`{"version":"0.3.2","items":[
	 {"name":"program","kind":"zip","version":"0.3.2","sha256":"ab","unpack_to":".","urls":["u"]},
	 {"name":"runtime","kind":"zip","version":"r1","sha256":"cd","unpack_to":"python","urls":["u"]},
	 {"name":"models","kind":"files","version":"m1","hosts":["h"],"files":[{"repo":"r","path":"a","to":"models/a","size":3}]}]}`))
	st := LoadState(dir)
	r := &Run{Root: dir, Log: func(string, ...any) {}, Manifest: m, State: st}
	if n := len(r.Plan()); n != 3 {
		t.Fatalf("nothing installed: %d to do", n)
	}
	// recorded but not on disk: still to do
	st.Mark(&m.Items[1])
	if n := len(r.Plan()); n != 3 {
		t.Fatalf("recorded without files: %d to do", n)
	}
	os.MkdirAll(filepath.Join(dir, "python"), 0o755)
	os.MkdirAll(filepath.Join(dir, "models"), 0o755)
	os.WriteFile(filepath.Join(dir, "models", "a"), []byte("abc"), 0o644)
	st.Mark(&m.Items[2])
	if n := len(r.Plan()); n != 1 || r.Plan()[0].Name != "program" {
		t.Fatalf("runtime and models there: %v", r.Plan())
	}
	// a newer program on disk is left alone
	os.MkdirAll(filepath.Join(dir, "voiceclaude"), 0o755)
	os.WriteFile(filepath.Join(dir, "voiceclaude", "__init__.py"), []byte("__version__ = \"0.4.0\"\n"), 0o644)
	if n := len(r.Plan()); n != 0 {
		t.Fatalf("newer program on disk: %d to do", n)
	}
	// the state survives a reload
	st2 := LoadState(dir)
	if st2.Installed["runtime"].Version != "r1" {
		t.Error("state not kept")
	}
}

func rangeServer(t *testing.T, body []byte, cut int) (*httptest.Server, *int) {
	hits := 0
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		if req.Method == http.MethodHead {
			w.WriteHeader(200)
			return
		}
		hits++
		start := 0
		if rg := req.Header.Get("Range"); strings.HasPrefix(rg, "bytes=") {
			n := 0
			for _, c := range strings.TrimSuffix(strings.TrimPrefix(rg, "bytes="), "-") {
				n = n*10 + int(c-'0')
			}
			start = n
			w.WriteHeader(206)
		}
		data := body[start:]
		if cut > 0 && hits == 1 && len(data) > cut {
			data = data[:cut] // the first answer stops short: a dropped connection
		}
		w.Write(data)
	}))
	return s, &hits
}

func TestDownloadResumesAndChecks(t *testing.T) {
	body := bytes.Repeat([]byte("voice-claude "), 4000)
	sum := sha256.Sum256(body)
	sha := hex.EncodeToString(sum[:])
	s, hits := rangeServer(t, body, 1000)
	defer s.Close()
	d := NewDownloader(func(Progress) {})
	d.Sleep = func(time.Duration) {}
	dest := filepath.Join(t.TempDir(), "f.zip")
	if err := d.FetchAny(context.Background(), "x", []string{s.URL + "/f"}, dest, int64(len(body)), sha); err != nil {
		t.Fatal(err)
	}
	got, _ := os.ReadFile(dest)
	if !bytes.Equal(got, body) {
		t.Error("content differs")
	}
	if *hits < 2 {
		t.Errorf("expected a resume, %d hits", *hits)
	}
	// a wrong checksum is refused, every source named
	dest2 := filepath.Join(t.TempDir(), "g.zip")
	err := d.FetchAny(context.Background(), "y", []string{"http://127.0.0.1:1/none", s.URL + "/f"}, dest2, int64(len(body)), "0000")
	if err == nil || !strings.Contains(err.Error(), "校验和对不上") || !strings.Contains(err.Error(), "127.0.0.1:1") {
		t.Errorf("got %v", err)
	}
	if _, err := os.Stat(dest2); err == nil {
		t.Error("a bad file was kept")
	}
}

func makeZip(t *testing.T, path string, files map[string]string) {
	var buf bytes.Buffer
	zw := zip.NewWriter(&buf)
	for name, content := range files {
		w, _ := zw.Create(name)
		w.Write([]byte(content))
	}
	zw.Close()
	os.WriteFile(path, buf.Bytes(), 0o644)
}

func TestUnpackStripsTheTopFolderAndSwapsFolders(t *testing.T) {
	dir := t.TempDir()
	z := filepath.Join(dir, "p.zip")
	makeZip(t, z, map[string]string{"voice-claude-0.3.2/voiceclaude/__init__.py": "v", "voice-claude-0.3.2/README.md": "r"})
	it := &Item{Kind: KindZip, UnpackTo: ".", StripTop: 1}
	if err := Install(dir, it, z); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(filepath.Join(dir, "README.md")); string(b) != "r" {
		t.Error("program files not at the root")
	}
	rt := filepath.Join(dir, "r.zip")
	makeZip(t, rt, map[string]string{"python/python.exe": "new"})
	os.MkdirAll(filepath.Join(dir, "python"), 0o755)
	os.WriteFile(filepath.Join(dir, "python", "python.exe"), []byte("old"), 0o644)
	it2 := &Item{Kind: KindZip, UnpackTo: "python", StripTop: 1}
	if err := Install(dir, it2, rt); err != nil {
		t.Fatal(err)
	}
	if b, _ := os.ReadFile(filepath.Join(dir, "python", "python.exe")); string(b) != "new" {
		t.Error("runtime not swapped")
	}
	if _, err := os.Stat(filepath.Join(dir, "python.old")); err == nil {
		t.Error("the old folder was left behind")
	}
	bad := filepath.Join(dir, "bad.zip")
	makeZip(t, bad, map[string]string{"../evil.txt": "x"})
	if err := Install(dir, &Item{Kind: KindZip, UnpackTo: "."}, bad); err == nil {
		t.Error("a path outside the root was accepted")
	}
}

func TestDiskSpaceIsCheckedBeforeTheFirstByte(t *testing.T) {
	todo := []*Item{{Name: "program", Kind: KindZip, Size: 10 << 20}, {Name: "models", Kind: KindFiles, Size: 600 << 20}}
	if got := NeededBytes(todo); got != 2*(10<<20)+600<<20+64<<20 {
		t.Fatalf("needed = %d", got)
	}
	if err := CheckDiskSpace(t.TempDir(), todo); err != nil {
		t.Fatalf("a 700 MB plan on this disk: %v", err)
	}
	huge := []*Item{{Name: "x", Kind: KindFiles, Size: 1 << 50}}
	err := CheckDiskSpace(t.TempDir(), huge)
	if err == nil || !strings.Contains(err.Error(), "磁盘空间不够") {
		t.Fatalf("a petabyte should not fit: %v", err)
	}
}

func TestConsoleRunAgainstALocalManifest(t *testing.T) {
	// a whole run: a manifest on a local server, a program zip and a runtime zip, no launch
	dir := t.TempDir()
	prog := filepath.Join(dir, "src-p.zip")
	makeZip(t, prog, map[string]string{"top/voiceclaude/__init__.py": "__version__ = \"0.3.2\"\n"})
	rt := filepath.Join(dir, "src-r.zip")
	makeZip(t, rt, map[string]string{"python/pythonw.exe": "x"})
	pb, _ := os.ReadFile(prog)
	rb, _ := os.ReadFile(rt)
	ps, rs := sha256.Sum256(pb), sha256.Sum256(rb)
	s := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, req *http.Request) {
		switch req.URL.Path {
		case "/p.zip":
			w.Write(pb)
		case "/r.zip":
			w.Write(rb)
		default:
			w.WriteHeader(404)
		}
	}))
	defer s.Close()
	manifest := `{"version":"0.3.2","items":[
	 {"name":"program","kind":"zip","version":"0.3.2","size":` + itoa(len(pb)) + `,"sha256":"` + hex.EncodeToString(ps[:]) + `","unpack_to":".","strip_top":1,"urls":["` + s.URL + `/p.zip"],"label":"程序"},
	 {"name":"runtime","kind":"zip","version":"r1","size":` + itoa(len(rb)) + `,"sha256":"` + hex.EncodeToString(rs[:]) + `","unpack_to":"python","strip_top":1,"urls":["` + s.URL + `/r.zip"],"label":"运行环境"}]}`
	mp := filepath.Join(dir, "m.json")
	os.WriteFile(mp, []byte(manifest), 0o644)
	root := filepath.Join(dir, "install")
	os.MkdirAll(root, 0o755)
	lg := newTestLogger()
	if code := runConsole(root, lg, mp, true); code != 0 {
		t.Fatalf("exit %d", code)
	}
	if _, err := os.Stat(filepath.Join(root, "python", "pythonw.exe")); err != nil {
		t.Error("runtime missing")
	}
	if ProgramVersionOnDisk(root) != "0.3.2" {
		t.Error("program missing")
	}
	// a second run has nothing to do
	if code := runConsole(root, lg, mp, true); code != 0 {
		t.Fatalf("second run exit %d", code)
	}
	if _, err := os.Stat(filepath.Join(root, "downloads")); err == nil {
		if entries, _ := os.ReadDir(filepath.Join(root, "downloads")); len(entries) != 0 {
			t.Error("archives left in downloads/")
		}
	}
}

func itoa(n int) string { return strconv.Itoa(n) }

func newTestLogger() *log.Logger { return log.New(io.Discard, "", 0) }
