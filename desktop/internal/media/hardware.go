package media

import (
	"context"
	"fmt"
	"os/exec"
	"runtime"
	"strings"
	"sync"
	"time"
)

type HardwareRecommendation struct {
	HWAccel             string `json:"hw_accel"`
	Preset              string `json:"preset"`
	Threads             int    `json:"threads"`
	MixConcurrency      int    `json:"mix_concurrency"`
	DownloadConcurrency int    `json:"download_concurrency"`
	Reason              string `json:"reason"`
}

type HardwareProfile struct {
	OS                string                 `json:"os"`
	Arch              string                 `json:"arch"`
	CPUModel          string                 `json:"cpu_model"`
	CPUCores          int                    `json:"cpu_cores"`
	RAMGB             float64                `json:"ram_gb"`
	GPUName           string                 `json:"gpu_name"`
	GPUVendor         string                 `json:"gpu_vendor"`
	GPUs              []string               `json:"gpus"`
	FFmpegOK          bool                   `json:"ffmpeg_ok"`
	AvailableEncoders []string               `json:"available_encoders"`
	Recommended       HardwareRecommendation `json:"recommended"`
}

type hostHardwareInfo struct {
	CPUModel string
	RAMGB    float64
	GPUs     []string
}

var (
	hwCacheMu   sync.Mutex
	hwCacheProf *HardwareProfile
	hwCacheAt   time.Time
)

const hwCacheTTL = 10 * time.Minute

func invalidateHardwareCache() {
	hwCacheMu.Lock()
	defer hwCacheMu.Unlock()
	hwCacheProf = nil
	hwCacheAt = time.Time{}
}

func classifyGPUVendor(name string) string {
	low := strings.ToLower(strings.TrimSpace(name))
	switch {
	case strings.Contains(low, "nvidia") || strings.Contains(low, "geforce") || strings.Contains(low, "rtx") || strings.Contains(low, "gtx") || strings.Contains(low, "quadro") || strings.Contains(low, "tesla"):
		return "nvidia"
	case strings.Contains(low, "amd") || strings.Contains(low, "radeon") || strings.Contains(low, "firepro"):
		return "amd"
	case strings.Contains(low, "intel") || strings.Contains(low, "uhd") || strings.Contains(low, "iris") || strings.Contains(low, "arc"):
		return "intel"
	default:
		return "unknown"
	}
}

func pickPrimaryGPU(gpus []string) (string, string) {
	cleaned := make([]string, 0, len(gpus))
	for _, g := range gpus {
		t := strings.TrimSpace(g)
		if t != "" {
			cleaned = append(cleaned, t)
		}
	}
	if len(cleaned) == 0 {
		return "", "unknown"
	}
	// Prefer discrete NVIDIA > discrete AMD > Intel > other.
	rank := func(vendor string) int {
		switch vendor {
		case "nvidia":
			return 3
		case "amd":
			return 2
		case "intel":
			return 1
		default:
			return 0
		}
	}
	bestName := cleaned[0]
	bestVendor := classifyGPUVendor(bestName)
	bestRank := rank(bestVendor)
	for _, g := range cleaned[1:] {
		v := classifyGPUVendor(g)
		if r := rank(v); r > bestRank {
			bestName = g
			bestVendor = v
			bestRank = r
		}
	}
	return bestName, bestVendor
}

func clampIntRange(v, lo, hi int) int {
	if v < lo {
		return lo
	}
	if v > hi {
		return hi
	}
	return v
}

func hasEncoder(encoders []string, target string) bool {
	for _, e := range encoders {
		if e == target {
			return true
		}
	}
	return false
}

// ComputeHardwareRecommendation produces tuned FFmpeg & concurrency defaults for a machine.
func ComputeHardwareRecommendation(cpuCores int, ramGB float64, gpuName string, availableEncoders []string) HardwareRecommendation {
	if cpuCores <= 0 {
		cpuCores = 4
	}
	dlConc := 3
	if ramGB >= 14 && cpuCores >= 8 {
		dlConc = 4
	} else if cpuCores <= 4 && ramGB > 0 && ramGB < 8 {
		dlConc = 2
	}

	if hasEncoder(availableEncoders, "h264_nvenc") {
		mixConc := 2
		if cpuCores >= 6 && (ramGB == 0 || ramGB >= 12) {
			mixConc = 3
		}
		threads := clampIntRange(cpuCores/4, 2, 4)
		gpuLabel := strings.TrimSpace(gpuName)
		if gpuLabel == "" {
			gpuLabel = "NVIDIA"
		}
		return HardwareRecommendation{
			HWAccel:             "nvenc",
			Preset:              "veryfast",
			Threads:             threads,
			MixConcurrency:      mixConc,
			DownloadConcurrency: dlConc,
			Reason:              fmt.Sprintf("Phát hiện VGA %s hỗ trợ NVENC — ưu tiên card rời giúp Mix nhanh gấp 3–5 lần và giảm tải CPU.", gpuLabel),
		}
	}

	if hasEncoder(availableEncoders, "h264_qsv") {
		threads := clampIntRange(cpuCores/3, 2, 4)
		return HardwareRecommendation{
			HWAccel:             "qsv",
			Preset:              "veryfast",
			Threads:             threads,
			MixConcurrency:      2,
			DownloadConcurrency: dlConc,
			Reason:              "Phát hiện tăng tốc phần cứng Intel Quick Sync (QSV) — xuất video mượt và tiết kiệm CPU.",
		}
	}

	if hasEncoder(availableEncoders, "h264_amf") {
		threads := clampIntRange(cpuCores/3, 2, 4)
		gpuLabel := strings.TrimSpace(gpuName)
		if gpuLabel == "" {
			gpuLabel = "AMD Radeon"
		}
		return HardwareRecommendation{
			HWAccel:             "amf",
			Preset:              "veryfast",
			Threads:             threads,
			MixConcurrency:      2,
			DownloadConcurrency: dlConc,
			Reason:              fmt.Sprintf("Phát hiện VGA %s hỗ trợ AMD AMF — ưu tiên xuất video bằng GPU để tăng tốc Mix.", gpuLabel),
		}
	}

	// CPU-only fallback recommendations based on logical thread count & RAM.
	if cpuCores >= 12 {
		return HardwareRecommendation{
			HWAccel:             "cpu",
			Preset:              "veryfast",
			Threads:             4,
			MixConcurrency:      2,
			DownloadConcurrency: dlConc,
			Reason:              fmt.Sprintf("CPU %d luồng mạnh (không có bộ mã hóa VGA khả dụng) — nên chạy 2 video Mix song song, 4 luồng/video.", cpuCores),
		}
	}
	if cpuCores >= 6 {
		return HardwareRecommendation{
			HWAccel:             "cpu",
			Preset:              "veryfast",
			Threads:             3,
			MixConcurrency:      2,
			DownloadConcurrency: dlConc,
			Reason:              fmt.Sprintf("CPU %d luồng tầm trung — tối ưu 2 video Mix cùng lúc với 3 luồng/video để giữ máy mượt.", cpuCores),
		}
	}
	return HardwareRecommendation{
		HWAccel:             "cpu",
		Preset:              "superfast",
		Threads:             2,
		MixConcurrency:      1,
		DownloadConcurrency: 2,
		Reason:              fmt.Sprintf("CPU %d luồng — khuyến nghị Mix từng video một ở chế độ Siêu nhanh để tránh lag máy.", cpuCores),
	}
}

// probeVerifiedEncoders checks `ffmpeg -encoders` and smoke-tests each GPU H.264 encoder
// with a tiny 1-frame null encode so missing/broken drivers never false-positive.
func probeVerifiedEncoders(ctx context.Context, ffmpegBin string) []string {
	if strings.TrimSpace(ffmpegBin) == "" {
		return []string{}
	}
	listCtx, cancel := context.WithTimeout(ctx, 4*time.Second)
	defer cancel()
	cmd := exec.CommandContext(listCtx, ffmpegBin, "-hide_banner", "-encoders")
	applyHiddenProcess(cmd)
	out, err := cmd.CombinedOutput()
	if err != nil {
		return []string{}
	}
	text := string(out)
	verified := make([]string, 0, 4)

	gpuCandidates := []string{"h264_nvenc", "h264_qsv", "h264_amf"}
	for _, enc := range gpuCandidates {
		if !strings.Contains(text, enc) {
			continue
		}
		if smokeTestFFmpegEncoder(ctx, ffmpegBin, enc) {
			verified = append(verified, enc)
		}
	}
	if strings.Contains(text, "libx264") {
		verified = append(verified, "libx264")
	}
	return verified
}

func smokeTestFFmpegEncoder(ctx context.Context, ffmpegBin, encoder string) bool {
	testCtx, cancel := context.WithTimeout(ctx, 4*time.Second)
	defer cancel()
	cmd := exec.CommandContext(
		testCtx,
		ffmpegBin,
		"-v", "error",
		"-f", "lavfi",
		"-i", "color=c=black:s=256x256:d=0.1",
		"-frames:v", "1",
		"-pix_fmt", "yuv420p",
		"-c:v", encoder,
		"-f", "null",
		"-",
	)
	applyHiddenProcess(cmd)
	return cmd.Run() == nil
}

// DetectHardwareProfile inspects CPU, RAM, GPU, and verified FFmpeg H.264 encoders.
// Results are cached for 10 minutes unless refresh is true.
func DetectHardwareProfile(ctx context.Context, refresh bool) HardwareProfile {
	hwCacheMu.Lock()
	if !refresh && hwCacheProf != nil && time.Since(hwCacheAt) < hwCacheTTL {
		cp := *hwCacheProf
		cp.GPUs = append([]string(nil), hwCacheProf.GPUs...)
		cp.AvailableEncoders = append([]string(nil), hwCacheProf.AvailableEncoders...)
		hwCacheMu.Unlock()
		return cp
	}
	hwCacheMu.Unlock()

	host := detectHostHardware(ctx)
	cores := runtime.NumCPU()
	gpuName, gpuVendor := pickPrimaryGPU(host.GPUs)
	ffPath := ResolveFFmpegPath()
	ffOK := ffPath != ""
	encoders := probeVerifiedEncoders(ctx, ffPath)
	if encoders == nil {
		encoders = []string{}
	}
	gpus := host.GPUs
	if gpus == nil {
		gpus = []string{}
	}

	prof := HardwareProfile{
		OS:                runtime.GOOS,
		Arch:              runtime.GOARCH,
		CPUModel:          strings.TrimSpace(host.CPUModel),
		CPUCores:          cores,
		RAMGB:             host.RAMGB,
		GPUName:           gpuName,
		GPUVendor:         gpuVendor,
		GPUs:              gpus,
		FFmpegOK:          ffOK,
		AvailableEncoders: encoders,
		Recommended:       ComputeHardwareRecommendation(cores, host.RAMGB, gpuName, encoders),
	}

	hwCacheMu.Lock()
	cp := prof
	cp.GPUs = append([]string(nil), prof.GPUs...)
	cp.AvailableEncoders = append([]string(nil), prof.AvailableEncoders...)
	hwCacheProf = &cp
	hwCacheAt = time.Now()
	hwCacheMu.Unlock()
	return prof
}

// ResolvePreferredH264Encoder picks a verified H.264 encoder based on user's hw_accel setting.
// Always falls back safely to "libx264" if requested GPU encoder is unavailable.
func ResolvePreferredH264Encoder(ctx context.Context, requestedHWAccel string) string {
	mode := strings.ToLower(strings.TrimSpace(requestedHWAccel))
	if mode == "cpu" {
		return "libx264"
	}
	prof := DetectHardwareProfile(ctx, false)
	switch mode {
	case "nvenc":
		if hasEncoder(prof.AvailableEncoders, "h264_nvenc") {
			return "h264_nvenc"
		}
		return "libx264"
	case "qsv":
		if hasEncoder(prof.AvailableEncoders, "h264_qsv") {
			return "h264_qsv"
		}
		return "libx264"
	case "amf":
		if hasEncoder(prof.AvailableEncoders, "h264_amf") {
			return "h264_amf"
		}
		return "libx264"
	default:
		// "auto" or empty: prefer NVIDIA NVENC -> Intel QSV -> AMD AMF -> CPU libx264.
		for _, cand := range []string{"h264_nvenc", "h264_qsv", "h264_amf"} {
			if hasEncoder(prof.AvailableEncoders, cand) {
				return cand
			}
		}
		return "libx264"
	}
}
