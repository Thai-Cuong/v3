package localhttp

import (
	"bytes"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"sync"
	"testing"

	"svs/desktop/internal/config"
	"svs/desktop/internal/media"
)

func TestLocalPreviewAuthRangePNAAndPair(t *testing.T) {
	store, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	tmp := filepath.Join(store.MediaDir(), "unit_test_preview.mp4")
	_ = os.WriteFile(tmp, []byte("0123456789abcdef"), 0o600)
	_ = store.Put("vid_test_1", tmp)

	oldDev := config.AllowLocalDevOrigins
	config.AllowLocalDevOrigins = false
	defer func() { config.AllowLocalDevOrigins = oldDev }()
	t.Setenv("SVS_DEV_MODE", "")

	pairedCode := ""
	h := NewServerHandler(Config{
		Store:      store,
		TokenFunc:  func() string { return "secret_local_tok" },
		OriginFunc: func() string { return "https://shopeevideo.duckdns.org/" },
		IPCSecret:  "boot_ipc_secret_xyz",
		OnPair: func(code, serverURL string) error {
			pairedCode = code
			return nil
		},
	})

	// Missing token -> 401
	rec1 := httptest.NewRecorder()
	h.ServeHTTP(rec1, httptest.NewRequest(http.MethodGet, "/media/vid_test_1", nil))
	if rec1.Code != http.StatusUnauthorized {
		t.Fatalf("expected 401 without token, got %d", rec1.Code)
	}

	// Untrusted origin must NOT receive CORS or PNA headers
	reqEvil := httptest.NewRequest(http.MethodGet, "/health", nil)
	reqEvil.Header.Set("Origin", "https://evil.example.com")
	recEvil := httptest.NewRecorder()
	h.ServeHTTP(recEvil, reqEvil)
	if recEvil.Header().Get("Access-Control-Allow-Origin") != "" || recEvil.Header().Get("Access-Control-Allow-Private-Network") != "" {
		t.Fatalf("untrusted origin must not get CORS/PNA headers")
	}
	if config.AppVersion != "3.0.0" || !bytes.Contains(recEvil.Body.Bytes(), []byte(`"version":"`+config.AppVersion+`"`)) {
		t.Fatalf("expected /health version %q, got body %q", config.AppVersion, recEvil.Body.String())
	}

	// Production mode MUST NOT allow localhost:5174 dev origin by default
	reqDevProd := httptest.NewRequest(http.MethodGet, "/health", nil)
	reqDevProd.Header.Set("Origin", "http://127.0.0.1:5174")
	recDevProd := httptest.NewRecorder()
	h.ServeHTTP(recDevProd, reqDevProd)
	if recDevProd.Header().Get("Access-Control-Allow-Origin") != "" {
		t.Fatalf("prod mode MUST NOT allow http://127.0.0.1:5174 by default, got %q", recDevProd.Header().Get("Access-Control-Allow-Origin"))
	}

	// Configured prod origin -> 206 + CORS + PNA
	reqProd := httptest.NewRequest(http.MethodGet, "/media/vid_test_1?token=secret_local_tok", nil)
	reqProd.Header.Set("Range", "bytes=0-3")
	reqProd.Header.Set("Origin", "https://shopeevideo.duckdns.org")
	recProd := httptest.NewRecorder()
	h.ServeHTTP(recProd, reqProd)
	if recProd.Code != http.StatusPartialContent || recProd.Body.String() != "0123" {
		t.Fatalf("expected 206 with '0123', got %d %q", recProd.Code, recProd.Body.String())
	}
	if recProd.Header().Get("Access-Control-Allow-Origin") != "https://shopeevideo.duckdns.org" {
		t.Fatalf("expected CORS allow prod origin, got %q", recProd.Header().Get("Access-Control-Allow-Origin"))
	}
	if recProd.Header().Get("Access-Control-Allow-Private-Network") != "true" {
		t.Fatalf("expected Private Network Access header")
	}

	// Explicit dev mode -> allows V2 and V3 dev/QA Vite & API origins
	t.Setenv("SVS_DEV_MODE", "true")
	for _, devOrigin := range []string{
		"http://127.0.0.1:5174",
		"http://127.0.0.1:5176",
		"http://localhost:5176",
		"http://127.0.0.1:5177",
		"http://127.0.0.1:5181",
		"http://127.0.0.1:5182",
		"http://localhost:5182",
		"http://127.0.0.1:8000",
		"http://127.0.0.1:8101",
		"http://127.0.0.1:8102",
		"http://127.0.0.1:8103",
	} {
		req2 := httptest.NewRequest(http.MethodGet, "/media/vid_test_1?token=secret_local_tok", nil)
		req2.Header.Set("Range", "bytes=0-3")
		req2.Header.Set("Origin", devOrigin)
		rec2 := httptest.NewRecorder()
		h.ServeHTTP(rec2, req2)
		if rec2.Code != http.StatusPartialContent || rec2.Header().Get("Access-Control-Allow-Origin") != devOrigin {
			t.Fatalf("expected dev mode CORS allow %q, got code=%d origin=%q", devOrigin, rec2.Code, rec2.Header().Get("Access-Control-Allow-Origin"))
		}
	}

	// /pair without IPC secret -> 403
	reqBadPair := httptest.NewRequest(http.MethodPost, "/pair", bytes.NewBufferString(`{"code":"123456"}`))
	recBadPair := httptest.NewRecorder()
	h.ServeHTTP(recBadPair, reqBadPair)
	if recBadPair.Code != http.StatusForbidden {
		t.Fatalf("expected 403 without IPC secret, got %d", recBadPair.Code)
	}

	// /pair when cfg.IPCSecret == "" MUST fail-closed (403)
	hEmptySecret := NewServerHandler(Config{
		Store:     store,
		TokenFunc: func() string { return "tok" },
		IPCSecret: "",
		OnPair: func(code, serverURL string) error {
			t.Fatal("OnPair MUST NOT be called when IPCSecret is empty")
			return nil
		},
	})
	recFailClosed := httptest.NewRecorder()
	hEmptySecret.ServeHTTP(recFailClosed, httptest.NewRequest(http.MethodPost, "/pair", bytes.NewBufferString(`{"code":"123456"}`)))
	if recFailClosed.Code != http.StatusForbidden {
		t.Fatalf("expected 403 fail-closed when cfg.IPCSecret is empty, got %d", recFailClosed.Code)
	}

	// /pair with browser Origin header -> 403 + zero CORS/PNA
	reqBrowserPair := httptest.NewRequest(http.MethodPost, "/pair", bytes.NewBufferString(`{"code":"123456"}`))
	reqBrowserPair.Header.Set("Origin", "https://shopeevideo.duckdns.org")
	reqBrowserPair.Header.Set("X-IPC-Secret", "boot_ipc_secret_xyz")
	recBrowserPair := httptest.NewRecorder()
	h.ServeHTTP(recBrowserPair, reqBrowserPair)
	if recBrowserPair.Code != http.StatusForbidden || recBrowserPair.Header().Get("Access-Control-Allow-Origin") != "" {
		t.Fatalf("expected browser /pair blocked with 403 and no CORS, got %d", recBrowserPair.Code)
	}

	// Single-instance /pair handoff with valid IPC secret -> 200
	req3 := httptest.NewRequest(http.MethodPost, "/pair", bytes.NewBufferString(`{"code":"123456","server_url":"http://127.0.0.1:8080"}`))
	req3.Header.Set("X-IPC-Secret", "boot_ipc_secret_xyz")
	rec3 := httptest.NewRecorder()
	h.ServeHTTP(rec3, req3)
	if rec3.Code != http.StatusOK || pairedCode != "123456" {
		t.Fatalf("expected pair handoff OK with code 123456, got %d code=%q", rec3.Code, pairedCode)
	}
}

func TestLocalImportRejectsInvalidVideoBlobAndFrameRejectsNaNInf(t *testing.T) {
	store, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	dummyVid := filepath.Join(store.MediaDir(), "vid_frame_1.mp4")
	_ = os.WriteFile(dummyVid, []byte("0123456789abcdef"), 0o600)
	_ = store.Put("vid_frame_1", dummyVid)

	h := NewServerHandler(Config{
		Store:      store,
		TokenFunc:  func() string { return "tok123" },
		OriginFunc: func() string { return "https://shopeevideo.duckdns.org" },
		IPCSecret:  "ipc123",
	})

	// Non-video blob (2KB plain text) -> 400 invalid_video_file
	garbage := bytes.Repeat([]byte("NOT_A_VIDEO_FILE_AT_ALL_"), 100)
	req := httptest.NewRequest(http.MethodPost, "/local/import", bytes.NewReader(garbage))
	req.Header.Set("X-Local-Token", "tok123")
	rec := httptest.NewRecorder()
	h.ServeHTTP(rec, req)
	if rec.Code != http.StatusBadRequest || !bytes.Contains(rec.Body.Bytes(), []byte("invalid_video_file")) {
		t.Fatalf("expected 400 invalid_video_file for garbage blob, got %d %q", rec.Code, rec.Body.String())
	}

	// /frame/ with NaN and Inf -> 400 invalid_time_param
	for _, badT := range []string{"NaN", "Inf", "-Inf", "+Inf", "abc"} {
		fReq := httptest.NewRequest(http.MethodGet, "/frame/vid_frame_1?token=tok123&t="+badT, nil)
		fRec := httptest.NewRecorder()
		h.ServeHTTP(fRec, fReq)
		if fRec.Code != http.StatusBadRequest {
			t.Fatalf("expected 400 for /frame/?t=%s, got %d %q", badT, fRec.Code, fRec.Body.String())
		}
	}
}

func TestLocalHTTPStoreFuncSwitchesDynamically(t *testing.T) {
	storeA, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	fileA := filepath.Join(storeA.MediaDir(), "asset_a.mp4")
	if err := os.WriteFile(fileA, []byte("PAYLOAD_FROM_STORE_A"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := storeA.Put("asset_a", fileA); err != nil {
		t.Fatal(err)
	}

	storeB, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	fileB := filepath.Join(storeB.MediaDir(), "asset_b.mp4")
	if err := os.WriteFile(fileB, []byte("PAYLOAD_FROM_STORE_B"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := storeB.Put("asset_b", fileB); err != nil {
		t.Fatal(err)
	}

	var mu sync.RWMutex
	active := storeA
	h := NewServerHandler(Config{
		StoreFunc: func() *media.AssetStore {
			mu.RLock()
			defer mu.RUnlock()
			return active
		},
		TokenFunc:  func() string { return "tok_dyn" },
		OriginFunc: func() string { return "https://shopeevideo.duckdns.org" },
	})

	// Before switch: asset_a -> 200, asset_b -> 404
	recA1 := httptest.NewRecorder()
	h.ServeHTTP(recA1, httptest.NewRequest(http.MethodGet, "/media/asset_a?token=tok_dyn", nil))
	if recA1.Code != http.StatusOK || recA1.Body.String() != "PAYLOAD_FROM_STORE_A" {
		t.Fatalf("expected 200 PAYLOAD_FROM_STORE_A before switch, got %d %q", recA1.Code, recA1.Body.String())
	}
	recB1 := httptest.NewRecorder()
	h.ServeHTTP(recB1, httptest.NewRequest(http.MethodGet, "/media/asset_b?token=tok_dyn", nil))
	if recB1.Code != http.StatusNotFound {
		t.Fatalf("expected 404 for asset_b before switch, got %d", recB1.Code)
	}

	// Switch dynamically to storeB
	mu.Lock()
	active = storeB
	mu.Unlock()

	// After switch: asset_b -> 200, asset_a -> 404
	recB2 := httptest.NewRecorder()
	h.ServeHTTP(recB2, httptest.NewRequest(http.MethodGet, "/media/asset_b?token=tok_dyn", nil))
	if recB2.Code != http.StatusOK || recB2.Body.String() != "PAYLOAD_FROM_STORE_B" {
		t.Fatalf("expected 200 PAYLOAD_FROM_STORE_B after switch, got %d %q", recB2.Code, recB2.Body.String())
	}
	recA2 := httptest.NewRecorder()
	h.ServeHTTP(recA2, httptest.NewRequest(http.MethodGet, "/media/asset_a?token=tok_dyn", nil))
	if recA2.Code != http.StatusNotFound {
		t.Fatalf("expected 404 for asset_a after switch, got %d", recA2.Code)
	}
}
