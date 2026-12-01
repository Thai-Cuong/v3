//go:build !windows

package media

import "os/exec"

func applyHiddenProcess(cmd *exec.Cmd) {}
