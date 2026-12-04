//go:build windows

package media

import (
	"context"
	"encoding/json"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

type memoryStatusEx struct {
	dwLength                uint32
	dwMemoryLoad            uint32
	ullTotalPhys            uint64
	ullAvailPhys            uint64
	ullTotalPageFile        uint64
	ullAvailPageFile        uint64
	ullTotalVirtual         uint64
	ullAvailVirtual         uint64
	ullAvailExtendedVirtual uint64
}

func readWindowsTotalRAMGB() float64 {
	kernel32 := syscall.NewLazyDLL("kernel32.dll")
	proc := kernel32.NewProc("GlobalMemoryStatusEx")
	var ms memoryStatusEx
	ms.dwLength = uint32(unsafe.Sizeof(ms))
	r1, _, _ := proc.Call(uintptr(unsafe.Pointer(&ms)))
	if r1 == 0 || ms.ullTotalPhys == 0 {
		return 0
	}
	gb := float64(ms.ullTotalPhys) / (1024.0 * 1024.0 * 1024.0)
	return math.Round(gb*10) / 10
}

func detectHostHardware(ctx context.Context) hostHardwareInfo {
	info := hostHardwareInfo{
		RAMGB: readWindowsTotalRAMGB(),
	}

	psCtx, cancel := context.WithTimeout(ctx, 6*time.Second)
	defer cancel()
	script := `$cpu = (Get-CimInstance Win32_Processor | Select-Object -First 1 -ExpandProperty Name); ` +
		`$gpus = @(Get-CimInstance Win32_VideoController | ForEach-Object { $_.Name } | Where-Object { $_ -and $_.Trim() -ne '' }); ` +
		`@{ cpu = $cpu; gpus = $gpus } | ConvertTo-Json -Compress`
	sysRoot := strings.TrimSpace(os.Getenv("SystemRoot"))
	if sysRoot == "" {
		sysRoot = `C:\Windows`
	}
	psBin := filepath.Join(sysRoot, "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
	cmd := exec.CommandContext(psCtx, psBin, "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script)
	applyHiddenProcess(cmd)
	out, err := cmd.Output()
	if err != nil {
		return info
	}
	trimmed := strings.TrimSpace(string(out))
	if trimmed == "" {
		return info
	}
	var parsed struct {
		CPU  string `json:"cpu"`
		GPUs any    `json:"gpus"`
	}
	if err := json.Unmarshal([]byte(trimmed), &parsed); err != nil {
		return info
	}
	info.CPUModel = strings.TrimSpace(parsed.CPU)
	switch g := parsed.GPUs.(type) {
	case string:
		if s := strings.TrimSpace(g); s != "" {
			info.GPUs = []string{s}
		}
	case []any:
		for _, item := range g {
			if s, ok := item.(string); ok {
				s = strings.TrimSpace(s)
				if s != "" {
					info.GPUs = append(info.GPUs, s)
				}
			}
		}
	}
	return info
}
