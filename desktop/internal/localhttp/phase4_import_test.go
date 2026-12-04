package localhttp

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"testing"

	"svs/desktop/internal/media"
)

func TestLocalImportMagicSSOT_SkipBoxAndRejectNonVideo(t *testing.T) {
	store, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("OpenAssetStoreAt: %v", err)
	}
	h := NewServerHandler(Config{
		Store:      store,
		TokenFunc:  func() string { return "tok-r42" },
		OriginFunc: func() string { return "https://shopeevideo.duckdns.org" },
		IPCSecret:  "ipc-r42",
	})

	// 1. Fake text renamed .mp4 (>=1024B) -> 400 invalid_video_file
	fakeText := bytes.Repeat([]byte("FAKE_TEXT_RENAMED_TO_MP4_"), 64)
	req := httptest.NewRequest(http.MethodPost, "/local/import", bytes.NewReader(fakeText))
	req.Header.Set("X-Local-Token", "tok-r42")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest || !bytes.Contains(rec.Body.Bytes(), []byte("invalid_video_file")) {
		t.Fatalf("expected 400 invalid_video_file for fake text .mp4, got %d %q", rec.Code, rec.Body.String())
	}

	// 2. Truncated header (<12B) -> 400 invalid_video_upload
	trunc := []byte{0x00, 0x00, 0x00, 0x18, 'f', 't', 'y', 'p'}
	req2 := httptest.NewRequest(http.MethodPost, "/local/import", bytes.NewReader(trunc))
	req2.Header.Set("X-Local-Token", "tok-r42")
	rec2 := httptest.NewRecorder()
	h.ServeHTTP(rec2, req2)
	if rec2.Code != http.StatusBadRequest || !bytes.Contains(rec2.Body.Bytes(), []byte("invalid_video_upload")) {
		t.Fatalf("expected 400 invalid_video_upload for truncated header, got %d %q", rec2.Code, rec2.Body.String())
	}

	// 3. Real POST /local/import with leading ISO BMFF "skip" box:
	//    when ffmpeg is available on PATH, prepend a valid 8-byte "skip" box to a real MP4 and assert 200 OK;
	//    otherwise send a >=1024B "skip" MP4 header (ffprobe unavailable -> 200 OK).
	var skipBody []byte
	if ffOK, ffPath, _ := media.CheckFFmpegTools(); ffOK {
		realMP4 := filepath.Join(t.TempDir(), "tiny.mp4")
		cmd := exec.Command(ffPath, "-y", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=0.2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-movflags", "+faststart", realMP4)
		if out, err := cmd.CombinedOutput(); err == nil {
			if raw, rerr := os.ReadFile(realMP4); rerr == nil && len(raw) >= 1024 {
				skipBox := []byte{0x00, 0x00, 0x00, 0x08, 's', 'k', 'i', 'p'}
				skipBody = append(skipBox, raw...)
			}
		} else {
			t.Logf("ffmpeg sample generation skipped: %v (%s)", err, string(out))
		}
	}
	if len(skipBody) == 0 && media.ResolveFFprobePath() == "" {
		skipBody = append([]byte{0x00, 0x00, 0x00, 0x08, 's', 'k', 'i', 'p', 'f', 't', 'y', 'p', 'i', 's', 'o', 'm'}, make([]byte, 2048)...)
	}
	if len(skipBody) > 0 {
		req3 := httptest.NewRequest(http.MethodPost, "/local/import", bytes.NewReader(skipBody))
		req3.Header.Set("X-Local-Token", "tok-r42")
		rec3 := httptest.NewRecorder()
		h.ServeHTTP(rec3, req3)
		if rec3.Code != http.StatusOK {
			t.Fatalf("expected 200 OK for valid MP4 starting with 'skip' box, got %d %q", rec3.Code, rec3.Body.String())
		}
	}
}
