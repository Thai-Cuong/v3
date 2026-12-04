package media

import (
	"bytes"
	"context"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestVideoMagicSSOT_AllFormatsAndSkipBox(t *testing.T) {
	cases := []struct {
		name  string
		bytes []byte
		want  bool
	}{
		{
			name:  "standard_mp4_ftyp",
			bytes: []byte{0x00, 0x00, 0x00, 0x18, 'f', 't', 'y', 'p', 'i', 's', 'o', 'm', 0x00, 0x00, 0x02, 0x00},
			want:  true,
		},
		{
			name:  "mp4_leading_skip_box",
			bytes: []byte{0x00, 0x00, 0x00, 0x08, 's', 'k', 'i', 'p', 'f', 't', 'y', 'p', 'm', 'p', '4', '2'},
			want:  true,
		},
		{
			name:  "mov_wide_box",
			bytes: []byte{0x00, 0x00, 0x00, 0x08, 'w', 'i', 'd', 'e', 0x00, 0x00, 0x00, 0x10},
			want:  true,
		},
		{
			name:  "mov_moov_box",
			bytes: []byte{0x00, 0x00, 0x01, 0x00, 'm', 'o', 'o', 'v', 0x00, 0x00, 0x00, 0x6C},
			want:  true,
		},
		{
			name:  "webm_ebml_header",
			bytes: []byte{0x1A, 0x45, 0xDF, 0xA3, 0x9F, 0x42, 0x86, 0x81, 0x01, 0x42, 0xF7, 0x81},
			want:  true,
		},
		{
			name:  "fake_text_renamed_mp4",
			bytes: []byte("<html><body>not a real video file at all</body></html>"),
			want:  false,
		},
		{
			name:  "truncated_header_under_12_bytes",
			bytes: []byte{0x00, 0x00, 0x00, 0x18, 'f', 't', 'y', 'p'},
			want:  false,
		},
		{
			name:  "empty_file",
			bytes: nil,
			want:  false,
		},
	}

	dir := t.TempDir()
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			if got := IsValidVideoMagicBytes(tc.bytes); got != tc.want {
				t.Fatalf("IsValidVideoMagicBytes(%s) = %v, want %v", tc.name, got, tc.want)
			}
			p := filepath.Join(dir, tc.name+".mp4")
			if err := os.WriteFile(p, tc.bytes, 0o600); err != nil {
				t.Fatalf("write file: %v", err)
			}
			if got := IsValidVideoMagicHeader(p); got != tc.want {
				t.Fatalf("IsValidVideoMagicHeader(%s) = %v, want %v", tc.name, got, tc.want)
			}
		})
	}
}

func TestDownloaderRejectsFakeNonVideoAndAcceptsSkipBoxMagic(t *testing.T) {
	store, err := OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("OpenAssetStoreAt: %v", err)
	}

	fakePayload := bytes.Repeat([]byte("FAKE_TEXT_DISGUISED_AS_MP4_DATA_"), 64)
	skipPayload := append([]byte{0x00, 0x00, 0x00, 0x08, 's', 'k', 'i', 'p', 'f', 't', 'y', 'p', 'i', 's', 'o', 'm'}, make([]byte, 2048)...)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "video/mp4")
		switch r.URL.Path {
		case "/fake.mp4":
			_, _ = w.Write(fakePayload)
		case "/skip.mp4":
			_, _ = w.Write(skipPayload)
		default:
			http.NotFound(w, r)
		}
	}))
	defer srv.Close()

	// 1) Fake non-video body >= 1024B with video/mp4 Content-Type MUST be rejected at magic check.
	_, err = downloadMP4WithClient(context.Background(), store, "fake_vid_1", srv.URL+"/fake.mp4", "", srv.Client(), true)
	if err == nil || !strings.Contains(err.Error(), "valid video container header") {
		t.Fatalf("expected downloader to reject fake text with magic header error, got: %v", err)
	}
	if _, _, exists := store.Exists("fake_vid_1"); exists {
		t.Fatalf("rejected fake download must not be registered in AssetStore")
	}
	if entries, rerr := os.ReadDir(store.MediaDir()); rerr == nil {
		for _, e := range entries {
			if strings.HasSuffix(e.Name(), ".part") || strings.HasSuffix(e.Name(), ".mp4") {
				t.Fatalf("rejected fake download left stray file in MediaDir: %s", e.Name())
			}
		}
	}

	// 2) MP4 starting with ISO BMFF "skip" box MUST pass the magic-byte gate (never fail with container header error).
	_, skipErr := downloadMP4WithClient(context.Background(), store, "skip_vid_1", srv.URL+"/skip.mp4", "", srv.Client(), true)
	if skipErr != nil && strings.Contains(skipErr.Error(), "valid video container header") {
		t.Fatalf("downloader must accept MP4 leading 'skip' box at magic check, got: %v", skipErr)
	}
}
