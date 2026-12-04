//go:build !windows

package media

import (
	"context"
	"math"
	"os"
	"strconv"
	"strings"
)

func detectHostHardware(_ context.Context) hostHardwareInfo {
	var info hostHardwareInfo
	if raw, err := os.ReadFile("/proc/cpuinfo"); err == nil {
		for _, line := range strings.Split(string(raw), "\n") {
			if strings.HasPrefix(line, "model name") {
				if parts := strings.SplitN(line, ":", 2); len(parts) == 2 {
					info.CPUModel = strings.TrimSpace(parts[1])
					break
				}
			}
		}
	}
	if raw, err := os.ReadFile("/proc/meminfo"); err == nil {
		for _, line := range strings.Split(string(raw), "\n") {
			if strings.HasPrefix(line, "MemTotal:") {
				fields := strings.Fields(line)
				if len(fields) >= 2 {
					if kb, err := strconv.ParseFloat(fields[1], 64); err == nil && kb > 0 {
						info.RAMGB = math.Round((kb/(1024.0*1024.0))*10) / 10
					}
				}
				break
			}
		}
	}
	return info
}
