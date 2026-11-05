// Starting voice-claude: the runtime's pythonw.exe, the module, no console; the same as run.bat.
package main

import (
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
)

func pythonw(root string) string { return filepath.Join(root, "python", "pythonw.exe") }

func Launch(root string) error {
	exe := pythonw(root)
	if _, err := os.Stat(exe); err != nil {
		return fmt.Errorf("运行环境不在：%s", exe)
	}
	cmd := exec.Command(exe, "-X", "utf8", "-m", "voiceclaude")
	cmd.Dir = root
	cmd.Env = append(os.Environ(), "PYTHONUTF8=1")
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("voice-claude 没起来：%w", err)
	}
	return cmd.Process.Release()
}
