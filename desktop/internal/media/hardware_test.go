package media

import (
	"context"
	"strings"
	"testing"
)

func TestComputeHardwareRecommendationProfiles(t *testing.T) {
	nv := ComputeHardwareRecommendation(12, 16, "NVIDIA GeForce RTX 4060", []string{"h264_nvenc", "libx264"})
	if nv.HWAccel != "nvenc" || nv.MixConcurrency != 3 || nv.Preset != "veryfast" {
		t.Fatalf("unexpected NVIDIA recommendation: %+v", nv)
	}
	if !strings.Contains(nv.Reason, "NVENC") {
		t.Fatalf("expected NVENC explanation, got %q", nv.Reason)
	}

	qsv := ComputeHardwareRecommendation(8, 16, "Intel(R) UHD Graphics 770", []string{"h264_qsv", "libx264"})
	if qsv.HWAccel != "qsv" || qsv.MixConcurrency != 2 {
		t.Fatalf("unexpected QSV recommendation: %+v", qsv)
	}

	amf := ComputeHardwareRecommendation(8, 16, "AMD Radeon RX 6600", []string{"h264_amf", "libx264"})
	if amf.HWAccel != "amf" || amf.MixConcurrency != 2 {
		t.Fatalf("unexpected AMF recommendation: %+v", amf)
	}

	cpuStrong := ComputeHardwareRecommendation(16, 32, "", []string{"libx264"})
	if cpuStrong.HWAccel != "cpu" || cpuStrong.Threads != 4 || cpuStrong.MixConcurrency != 2 {
		t.Fatalf("unexpected strong CPU recommendation: %+v", cpuStrong)
	}

	cpuLight := ComputeHardwareRecommendation(4, 8, "", []string{"libx264"})
	if cpuLight.HWAccel != "cpu" || cpuLight.Preset != "superfast" || cpuLight.MixConcurrency != 1 || cpuLight.Threads != 2 {
		t.Fatalf("unexpected light CPU recommendation: %+v", cpuLight)
	}
}

func TestPickPrimaryGPUPrefersDiscreteVendor(t *testing.T) {
	name, vendor := pickPrimaryGPU([]string{"Intel(R) UHD Graphics", "NVIDIA GeForce RTX 3060"})
	if vendor != "nvidia" || !strings.Contains(name, "RTX 3060") {
		t.Fatalf("expected NVIDIA discrete GPU to win, got name=%q vendor=%q", name, vendor)
	}
}

func TestDetectHardwareProfileSmoke(t *testing.T) {
	invalidateHardwareCache()
	prof := DetectHardwareProfile(context.Background(), true)
	if prof.CPUCores <= 0 {
		t.Fatalf("expected positive CPUCores, got %d", prof.CPUCores)
	}
	if prof.Recommended.HWAccel == "" || prof.Recommended.Preset == "" || prof.Recommended.MixConcurrency < 1 {
		t.Fatalf("expected complete recommendation, got %+v", prof.Recommended)
	}
}
