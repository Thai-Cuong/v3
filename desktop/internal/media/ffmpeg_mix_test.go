package media

import (
	"context"
	"crypto/md5"
	"encoding/binary"
	"encoding/hex"
	"math"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
)

func TestMutateMP4FreeBoxChangesMD5AndAppendsValidAtom(t *testing.T) {
	dir := t.TempDir()
	src := filepath.Join(dir, "in.mp4")
	dst := filepath.Join(dir, "out.mp4")

	orig := []byte{0x00, 0x00, 0x00, 0x10, 'f', 't', 'y', 'p', 'i', 's', 'o', 'm', 0, 0, 0, 0}
	if err := os.WriteFile(src, orig, 0o600); err != nil {
		t.Fatal(err)
	}
	origSum := md5.Sum(orig)
	origMD5 := hex.EncodeToString(origSum[:])

	newMD5, newSize, err := MutateMP4FreeBox(src, dst)
	if err != nil {
		t.Fatalf("MutateMP4FreeBox failed: %v", err)
	}
	if newMD5 == origMD5 {
		t.Fatal("expected mutated MP4 to have a different MD5")
	}
	if newSize < int64(len(orig)+24) || newSize > int64(len(orig)+40) {
		t.Fatalf("unexpected mutated size: %d", newSize)
	}

	raw, _ := os.ReadFile(dst)
	atom := raw[len(orig):]
	declaredLen := binary.BigEndian.Uint32(atom[0:4])
	if int(declaredLen) != len(atom) || string(atom[4:8]) != "free" {
		t.Fatalf("invalid ISO BMFF free box: len=%d actual=%d tag=%q", declaredLen, len(atom), string(atom[4:8]))
	}
}

func TestValidateAssetIDBlocksPathTraversal(t *testing.T) {
	bad := []string{"", "../evil", "..\\..\\startup\\x", "a/b", "a\\b", "vid.mp4"}
	for _, id := range bad {
		if err := ValidateAssetID(id); err == nil {
			t.Errorf("expected invalid asset_id %q to be rejected", id)
		}
	}
	if err := ValidateAssetID("vid_7710445934311771412-mix1"); err != nil {
		t.Errorf("expected valid asset_id to pass, got %v", err)
	}
}

func TestBuildMixFFmpegArgsFullV1Parity(t *testing.T) {
	acTrue := true
	args, tmpTxt, err := BuildMixFFmpegArgs("in.mp4", "out.mp4", VideoMeta{
		Width: 1080, Height: 1920, DurationMS: 12000, HasAudio: true,
	}, MixOptions{
		AndroidClean: &acTrue,
		FlipH:        true,
		Speed:        1.05,
		CropZoom:     3.5,
		Start:        0.4,
		TrimEnd:      0.5,
		Width:        1080,
		Height:       1920,
		FPS:          30,
		Fit:          "cover",
		Brightness:   0.02,
		Contrast:     1.06,
		Saturation:   1.08,
		Sharpen:      0.35,
		AudioPitch:   1.03,
		Volume:       1.2,
		Text:         "Deal hot Shopee",
		TextPosition: "bottom_safe",
		CRF:          23,
	})
	if tmpTxt != "" {
		defer os.Remove(tmpTxt)
	}
	if err != nil {
		t.Fatalf("BuildMixFFmpegArgs error: %v", err)
	}
	joined := strings.Join(args, " ")
	for _, must := range []string{
		"-ss 0.400",
		"-t 11.100",
		"setsar=1",
		"crop=trunc(iw*",
		"force_original_aspect_ratio=increase,crop=1080:1920",
		"hflip",
		"drawtext=",
		"aresample=44100,asetrate=45423,aresample=44100",
		"volume=1.200",
		"filter_units=remove_types=6",
		"-fflags +bitexact",
	} {
		if !strings.Contains(joined, must) {
			t.Errorf("expected ffmpeg args to contain %q, got:\n%s", must, joined)
		}
	}

	// Verify silent video / mute uses -an and omits -af
	acFalse := false
	args2, _, _ := BuildMixFFmpegArgs("in.mp4", "out.mp4", VideoMeta{
		Width: 720, Height: 1280, DurationMS: 2000, HasAudio: false,
	}, MixOptions{
		AndroidClean: &acFalse,
		Start:        1.5,
		TrimEnd:      1.5, // triggers short-video guard
		AudioPitch:   1.05,
	})
	j2 := strings.Join(args2, " ")
	if !strings.Contains(j2, "-an") || strings.Contains(j2, "-af ") {
		t.Errorf("expected -an and no -af for silent video, got: %s", j2)
	}
	if strings.Contains(j2, "+bitexact") {
		t.Errorf("expected android_clean=false to omit +bitexact, got: %s", j2)
	}
}

func TestEscapeFFmpegFilterPathWithApostrophe(t *testing.T) {
	got := escapeFFmpegFilterPath(`C:\Users\O'Brien\temp\svs_drawtext.txt`)
	want := `C\:/Users/O'\\\''Brien/temp/svs_drawtext.txt`
	if got != want {
		t.Fatalf("escapeFFmpegFilterPath mismatch:\ngot:  %s\nwant: %s", got, want)
	}

	// If ffmpeg is available on host, prove libavfilter actually parses the apostrophe path!
	if ff := ResolveFFmpegPath(); ff != "" {
		dir := filepath.Join(t.TempDir(), "user's_temp")
		if err := os.MkdirAll(dir, 0o700); err != nil {
			t.Fatal(err)
		}
		txtPath := filepath.Join(dir, "hello's.txt")
		if err := os.WriteFile(txtPath, []byte("Shopee Video Test"), 0o600); err != nil {
			t.Fatal(err)
		}
		dt := "drawtext=textfile='" + escapeFFmpegFilterPath(txtPath) + "':expansion=none:fontsize=20:fontcolor=white:x=10:y=10"
		if fontPath := findVietnameseFont(); fontPath != "" {
			dt += ":fontfile='" + escapeFFmpegFilterPath(fontPath) + "'"
		}
		cmd := exec.Command(ff, "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=160x160:d=0.1", "-vf", dt, "-frames:v", "1", "-f", "null", "-")
		applyHiddenProcess(cmd)
		if out, err := cmd.CombinedOutput(); err != nil {
			t.Fatalf("ffmpeg failed to parse drawtext path with apostrophe: %v\n%s", err, string(out))
		}
	}
}

func TestProbeVideoMetaDoesNotAutoInstallAndRejectsInvalid(t *testing.T) {
	oldBinDir := ffmpegBinDir
	SetFFmpegBinDir(filepath.Join(t.TempDir(), "empty_bin"))
	defer SetFFmpegBinDir(oldBinDir)
	t.Setenv("PATH", "")

	_, err := ProbeVideoMeta(context.Background(), filepath.Join(t.TempDir(), "missing.mp4"))
	if err == nil || !strings.Contains(err.Error(), "ffprobe unavailable") {
		t.Fatalf("expected ffprobe unavailable without triggering download, got: %v", err)
	}
}

func TestExtractFrameJPEGRejectsNaNAndInf(t *testing.T) {
	if err := ExtractFrameJPEG(context.Background(), "dummy.mp4", math.NaN(), "out.jpg"); err == nil {
		t.Fatal("expected error for NaN sec")
	}
	if err := ExtractFrameJPEG(context.Background(), "dummy.mp4", math.Inf(1), "out.jpg"); err == nil {
		t.Fatal("expected error for +Inf sec")
	}
	if err := ExtractFrameJPEG(context.Background(), "dummy.mp4", math.Inf(-1), "out.jpg"); err == nil {
		t.Fatal("expected error for -Inf sec")
	}
}

func TestBuildMixFFmpegArgsGPUAndThreads(t *testing.T) {
	meta := VideoMeta{Width: 1080, Height: 1920, DurationMS: 10000, HasAudio: true}

	nvArgs, _, err := BuildMixFFmpegArgs("in.mp4", "out.mp4", meta, MixOptions{
		HWAccel: "nvenc",
		Preset:  "veryfast",
		CRF:     22,
		Threads: 4,
	})
	if err != nil {
		t.Fatalf("nvenc args error: %v", err)
	}
	nvJoined := strings.Join(nvArgs, " ")
	for _, must := range []string{"-threads 4", "-c:v h264_nvenc", "-preset p3", "-rc vbr", "-cq 22", "-bf 0", "filter_units=remove_types=6"} {
		if !strings.Contains(nvJoined, must) {
			t.Errorf("nvenc args missing %q:\n%s", must, nvJoined)
		}
	}

	qsvArgs, _, _ := BuildMixFFmpegArgs("in.mp4", "out.mp4", meta, MixOptions{HWAccel: "qsv", Preset: "superfast", CRF: 24})
	qsvJoined := strings.Join(qsvArgs, " ")
	for _, must := range []string{"-c:v h264_qsv", "-preset veryfast", "-global_quality 24"} {
		if !strings.Contains(qsvJoined, must) {
			t.Errorf("qsv args missing %q:\n%s", must, qsvJoined)
		}
	}

	amfArgs, _, _ := BuildMixFFmpegArgs("in.mp4", "out.mp4", meta, MixOptions{HWAccel: "amf", Preset: "medium", CRF: 23})
	amfJoined := strings.Join(amfArgs, " ")
	for _, must := range []string{"-c:v h264_amf", "-quality balanced", "-rc cqp", "-qp_i 23", "-qp_p 23"} {
		if !strings.Contains(amfJoined, must) {
			t.Errorf("amf args missing %q:\n%s", must, amfJoined)
		}
	}

	cpuArgs, _, _ := BuildMixFFmpegArgs("in.mp4", "out.mp4", meta, MixOptions{HWAccel: "cpu", Preset: "faster", Threads: 20})
	cpuJoined := strings.Join(cpuArgs, " ")
	if !strings.Contains(cpuJoined, "-threads 16") || !strings.Contains(cpuJoined, "-c:v libx264") {
		t.Errorf("expected clamped -threads 16 and libx264, got:\n%s", cpuJoined)
	}
}
