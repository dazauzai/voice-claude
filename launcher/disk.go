// Enough room before the first byte: a zip is unpacked next to itself, so an item needs about twice its size while
// it installs; the models are files that stay as they are. Said in the user's units, before a download that would
// fail at 90 % with an English system error.
package main

import (
	"fmt"
	"os"
	"path/filepath"
	"syscall"
	"unsafe"
)

// NeededBytes: what the plan will take on disk at its peak.
func NeededBytes(todo []*Item) int64 {
	var n int64
	for _, it := range todo {
		if it.Kind == KindFiles {
			n += it.Size
		} else {
			n += 2 * it.Size
		}
	}
	return n + 64<<20 // state, logs, the manifest cache
}

// FreeBytes: the free space on the volume that holds dir (created first when it does not exist yet).
func FreeBytes(dir string) (int64, error) {
	if err := os.MkdirAll(dir, 0o755); err != nil {
		return 0, err
	}
	abs, err := filepath.Abs(dir)
	if err != nil {
		return 0, err
	}
	k32 := syscall.MustLoadDLL("kernel32.dll")
	proc := k32.MustFindProc("GetDiskFreeSpaceExW")
	p, err := syscall.UTF16PtrFromString(abs)
	if err != nil {
		return 0, err
	}
	var freeToCaller, total, free uint64
	ret, _, callErr := proc.Call(uintptr(unsafe.Pointer(p)), uintptr(unsafe.Pointer(&freeToCaller)),
		uintptr(unsafe.Pointer(&total)), uintptr(unsafe.Pointer(&free)))
	if ret == 0 {
		return 0, callErr
	}
	return int64(freeToCaller), nil
}

func gb(n int64) string { return fmt.Sprintf("%.1f GB", float64(n)/(1<<30)) }

// CheckDiskSpace: nil when the plan fits, else one sentence with both numbers. A volume that cannot be asked is not
// an error: the download then finds out the old way.
func CheckDiskSpace(root string, todo []*Item) error {
	need := NeededBytes(todo)
	free, err := FreeBytes(root)
	if err != nil || free <= 0 {
		return nil
	}
	if free < need {
		return fmt.Errorf("磁盘空间不够：这个盘还剩 %s，安装需要约 %s。清出空间，或把 voice-claude.exe 放到别的盘再双击", gb(free), gb(need))
	}
	return nil
}
