package media

import (
	"archive/zip"
	"bytes"
	"context"
	"crypto/sha256"
	"encoding/hex"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync/atomic"
	"testing"
)

func buildMockFFmpegZip(t *testing.T) []byte {
	t.Helper()
	var buf bytes.Buffer
	zw := zip.NewWriter(&buf)
	files := map[string]string{
		"ffmpeg-7.1-essentials_build/bin/" + binaryFileName("ffmpeg"):  "mock-ffmpeg-binary",
		"ffmpeg-7.1-essentials_build/bin/" + binaryFileName("ffprobe"): "mock-ffprobe-binary",
		"ffmpeg-7.1-essentials_build/README.txt":                       "ignored-readme",
	}
	for name, content := range files {
		w, err := zw.Create(name)
		if err != nil {
			t.Fatal(err)
		}
		if _, err := w.Write([]byte(content)); err != nil {
			t.Fatal(err)
		}
	}
	if err := zw.Close(); err != nil {
		t.Fatal(err)
	}
	return buf.Bytes()
}

func TestExtractFFmpegBinariesFromZipAndResolve(t *testing.T) {
	tmp := t.TempDir()
	zipPath := filepath.Join(tmp, "mock_ffmpeg.zip")
	if err := os.WriteFile(zipPath, buildMockFFmpegZip(t), 0o600); err != nil {
		t.Fatal(err)
	}

	binDir := filepath.Join(tmp, "bin")
	if err := os.MkdirAll(binDir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := extractFFmpegBinariesFromZip(zipPath, binDir); err != nil {
		t.Fatalf("extractFFmpegBinariesFromZip failed: %v", err)
	}

	oldBinDir := ffmpegBinDir
	defer SetFFmpegBinDir(oldBinDir)
	SetFFmpegBinDir(binDir)

	ff := ResolveFFmpegPath()
	fp := ResolveFFprobePath()
	if ff != filepath.Join(binDir, binaryFileName("ffmpeg")) {
		t.Fatalf("expected managed ffmpeg path, got %q", ff)
	}
	if fp != filepath.Join(binDir, binaryFileName("ffprobe")) {
		t.Fatalf("expected managed ffprobe path, got %q", fp)
	}
	if _, err := os.Stat(filepath.Join(binDir, "README.txt")); !os.IsNotExist(err) {
		t.Fatalf("expected README.txt not to be extracted into binDir")
	}
}

func TestEnsureFFmpegInstalledChecksumAndSizeEnforcement(t *testing.T) {
	if runtime.GOOS != "windows" {
		t.Skip("auto-download mirror test runs on Windows")
	}

	zipPayload := buildMockFFmpegZip(t)
	sum := sha256.Sum256(zipPayload)
	validSHA := hex.EncodeToString(sum[:])

	var hits atomic.Int32
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		hits.Add(1)
		w.Header().Set("Content-Type", "application/zip")
		_, _ = w.Write(zipPayload)
	}))
	defer srv.Close()

	// Isolate PATH so local host ffmpeg.exe never short-circuits EnsureFFmpegInstalled.
	t.Setenv("PATH", "")

	oldSources := ffmpegDownloadSources
	oldAllow := allowInsecureFFmpegTestURL
	oldMaxBytes := maxFFmpegZipBytes
	oldBinDir := ffmpegBinDir
	defer func() {
		ffmpegDownloadSources = oldSources
		allowInsecureFFmpegTestURL = oldAllow
		maxFFmpegZipBytes = oldMaxBytes
		SetFFmpegBinDir(oldBinDir)
	}()

	allowInsecureFFmpegTestURL = true

	t.Run("a_valid_sha256_installs_successfully", func(t *testing.T) {
		hits.Store(0)
		maxFFmpegZipBytes = 512 << 20
		binDir := filepath.Join(t.TempDir(), "managed_ok")
		SetFFmpegBinDir(binDir)
		t.Setenv("SVS_FFMPEG_ZIP_URL", srv.URL+"/ffmpeg-pinned.zip")
		t.Setenv("SVS_FFMPEG_SHA256", validSHA)
		ffmpegDownloadSources = nil

		if err := EnsureFFmpegInstalled(context.Background()); err != nil {
			t.Fatalf("EnsureFFmpegInstalled failed with valid SHA-256: %v", err)
		}
		if hits.Load() != 1 {
			t.Fatalf("expected 1 download request to httptest server, got %d", hits.Load())
		}
		st := FFmpegInstallStatus()
		if !st.Ready || st.FFmpegPath != filepath.Join(binDir, binaryFileName("ffmpeg")) || st.FFprobePath != filepath.Join(binDir, binaryFileName("ffprobe")) {
			t.Fatalf("expected ready binaries in %s, got %+v", binDir, st)
		}
	})

	t.Run("b_wrong_sha256_rejected_and_not_extracted", func(t *testing.T) {
		hits.Store(0)
		maxFFmpegZipBytes = 512 << 20
		binDir := filepath.Join(t.TempDir(), "managed_bad_sha")
		SetFFmpegBinDir(binDir)
		t.Setenv("SVS_FFMPEG_ZIP_URL", srv.URL+"/ffmpeg-pinned.zip")
		t.Setenv("SVS_FFMPEG_SHA256", strings.Repeat("0", 64))
		ffmpegDownloadSources = nil

		err := EnsureFFmpegInstalled(context.Background())
		if err == nil || !strings.Contains(err.Error(), "ffmpeg_checksum_mismatch") {
			t.Fatalf("expected ffmpeg_checksum_mismatch error, got: %v", err)
		}
		if hits.Load() != 1 {
			t.Fatalf("expected 1 download attempt, got %d", hits.Load())
		}
		if _, statErr := os.Stat(filepath.Join(binDir, binaryFileName("ffmpeg"))); !os.IsNotExist(statErr) {
			t.Fatalf("ffmpeg binary MUST NOT be extracted on SHA-256 mismatch")
		}
		if _, statErr := os.Stat(filepath.Join(binDir, binaryFileName("ffprobe"))); !os.IsNotExist(statErr) {
			t.Fatalf("ffprobe binary MUST NOT be extracted on SHA-256 mismatch")
		}
		leftovers, _ := filepath.Glob(filepath.Join(binDir, "ffmpeg_download_*.zip"))
		if len(leftovers) != 0 {
			t.Fatalf("expected temp zip to be deleted after mismatch, found: %v", leftovers)
		}
	})

	t.Run("c_missing_sha256_fails_closed", func(t *testing.T) {
		hits.Store(0)
		maxFFmpegZipBytes = 512 << 20
		binDir := filepath.Join(t.TempDir(), "managed_no_sha")
		SetFFmpegBinDir(binDir)
		t.Setenv("SVS_FFMPEG_ZIP_URL", srv.URL+"/ffmpeg-pinned.zip")
		t.Setenv("SVS_FFMPEG_SHA256", "")
		ffmpegDownloadSources = nil

		err := EnsureFFmpegInstalled(context.Background())
		if err == nil || !strings.Contains(err.Error(), "ffmpeg_checksum_required") {
			t.Fatalf("expected ffmpeg_checksum_required error, got: %v", err)
		}
		if hits.Load() != 0 {
			t.Fatalf("must not even download when SHA-256 is missing, got %d hits", hits.Load())
		}
	})

	t.Run("d_download_size_overflow_rejected", func(t *testing.T) {
		hits.Store(0)
		maxFFmpegZipBytes = 64 // smaller than zipPayload
		binDir := filepath.Join(t.TempDir(), "managed_overflow")
		SetFFmpegBinDir(binDir)
		t.Setenv("SVS_FFMPEG_ZIP_URL", srv.URL+"/ffmpeg-pinned.zip")
		t.Setenv("SVS_FFMPEG_SHA256", validSHA)
		ffmpegDownloadSources = nil

		err := EnsureFFmpegInstalled(context.Background())
		if err == nil || !strings.Contains(err.Error(), "ffmpeg_download_too_large") {
			t.Fatalf("expected ffmpeg_download_too_large error, got: %v", err)
		}
		if _, statErr := os.Stat(filepath.Join(binDir, binaryFileName("ffmpeg"))); !os.IsNotExist(statErr) {
			t.Fatalf("ffmpeg binary MUST NOT be extracted on size overflow")
		}
		leftovers, _ := filepath.Glob(filepath.Join(binDir, "ffmpeg_download_*.zip"))
		if len(leftovers) != 0 {
			t.Fatalf("expected temp zip to be deleted after overflow, found: %v", leftovers)
		}
	})
}
