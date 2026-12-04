package localhttp

import (
	"bytes"
	"context"
	"crypto/md5"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"encoding/json"
	"io"
	"math"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"svs/desktop/internal/config"
	"svs/desktop/internal/media"
)

const maxLocalImportBytes = 500 * 1024 * 1024 // 500 MB

var (
	frameSem    = make(chan struct{}, 2)
	thumbSem    = make(chan struct{}, 2)
	importSem   = make(chan struct{}, 2)
	thumbFlight struct {
		mu sync.Mutex
		m  map[string]chan struct{}
	}
)

type PairHandlerFunc func(code, serverURL string) error

type Config struct {
	Store       *media.AssetStore
	StoreFunc   func() *media.AssetStore
	TokenFunc   func() string
	OriginFunc  func() string
	OriginsFunc func() []string
	IPCSecret   string
	MachineID   string
	OnPair      PairHandlerFunc
}

// NewHandler maintains backwards compatibility for unit tests and static setups.
func NewHandler(store *media.AssetStore, localToken, allowedOrigin string, onPair ...PairHandlerFunc) http.Handler {
	var pairFn PairHandlerFunc
	if len(onPair) > 0 {
		pairFn = onPair[0]
	}
	return NewServerHandler(Config{
		Store:      store,
		TokenFunc:  func() string { return localToken },
		OriginFunc: func() string { return allowedOrigin },
		OnPair:     pairFn,
	})
}

// NewServerHandler serves local downloaded/rendered MP4 files, thumbnails, frames, and local
// single-instance pairing on `127.0.0.1:17890` with fail-closed constant-time auth,
// strict directory containment, Range (`206 Partial Content`), and allowlisted Private Network Access CORS.
func NewServerHandler(cfg Config) http.Handler {
	getStore := cfg.StoreFunc
	if getStore == nil {
		staticStore := cfg.Store
		getStore = func() *media.AssetStore { return staticStore }
	}
	getToken := cfg.TokenFunc
	if getToken == nil {
		getToken = func() string { return "" }
	}
	getOrigins := func() []string {
		var origins []string
		if cfg.OriginsFunc != nil {
			origins = append(origins, cfg.OriginsFunc()...)
		}
		if cfg.OriginFunc != nil {
			if o := strings.TrimSpace(cfg.OriginFunc()); o != "" {
				origins = append(origins, o)
			}
		}
		return origins
	}

	checkAuth := func(r *http.Request) bool {
		expected := strings.TrimSpace(getToken())
		if expected == "" {
			// Fail closed if preview token is not initialized.
			return false
		}
		tok := strings.TrimSpace(r.Header.Get("X-Local-Token"))
		if tok == "" {
			tok = strings.TrimSpace(r.URL.Query().Get("token"))
		}
		return subtle.ConstantTimeCompare([]byte(tok), []byte(expected)) == 1
	}

	mux := http.NewServeMux()
	mux.HandleFunc("/health", func(w http.ResponseWriter, r *http.Request) {
		setCORS(w, r, getOrigins()...)
		if r.Method == http.MethodOptions {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		resp := map[string]string{
			"status":  "ok",
			"service": "ShopeeVideo.exe",
			"version": config.AppVersion,
		}
		if mid := strings.TrimSpace(cfg.MachineID); mid != "" {
			resp["machine_id"] = mid
		}
		_ = json.NewEncoder(w).Encode(resp)
	})

	// Local-only IPC endpoint for single-instance shopeevideo:// handoff.
	// NEVER emits CORS or PNA headers; rejects any browser request headers and fail-closes on missing/invalid X-IPC-Secret.
	mux.HandleFunc("/pair", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			http.Error(w, "method_not_allowed", http.StatusMethodNotAllowed)
			return
		}
		if r.Header.Get("Origin") != "" ||
			r.Header.Get("Referer") != "" ||
			r.Header.Get("Sec-Fetch-Site") != "" ||
			r.Header.Get("Sec-Fetch-Mode") != "" ||
			r.Header.Get("Sec-Fetch-Dest") != "" {
			http.Error(w, "browser_origin_forbidden", http.StatusForbidden)
			return
		}
		expectedSecret := strings.TrimSpace(cfg.IPCSecret)
		if expectedSecret == "" {
			http.Error(w, "forbidden", http.StatusForbidden)
			return
		}
		got := strings.TrimSpace(r.Header.Get("X-IPC-Secret"))
		if subtle.ConstantTimeCompare([]byte(got), []byte(expectedSecret)) != 1 {
			http.Error(w, "ipc_secret_invalid", http.StatusForbidden)
			return
		}
		if cfg.OnPair == nil {
			http.Error(w, "pairing_unavailable", http.StatusServiceUnavailable)
			return
		}
		var body struct {
			Code      string `json:"code"`
			ServerURL string `json:"server_url"`
		}
		if err := json.NewDecoder(http.MaxBytesReader(w, r.Body, 8<<10)).Decode(&body); err != nil || strings.TrimSpace(body.Code) == "" {
			http.Error(w, "invalid_pair_payload", http.StatusBadRequest)
			return
		}
		if err := cfg.OnPair(strings.TrimSpace(body.Code), strings.TrimSpace(body.ServerURL)); err != nil {
			w.Header().Set("Content-Type", "application/json")
			w.WriteHeader(http.StatusBadRequest)
			_ = json.NewEncoder(w).Encode(map[string]any{"ok": false, "error": err.Error()})
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{"ok": true})
	})

	mux.HandleFunc("/media/", func(w http.ResponseWriter, r *http.Request) {
		setCORS(w, r, getOrigins()...)
		if r.Method == http.MethodOptions {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		if !checkAuth(r) {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		store := getStore()
		if store == nil {
			http.Error(w, "store_unavailable", http.StatusServiceUnavailable)
			return
		}
		assetID := strings.TrimPrefix(r.URL.Path, "/media/")
		p, ok := store.Get(assetID)
		if !ok || !store.IsInsideAllowedDir(p) {
			http.NotFound(w, r)
			return
		}
		http.ServeFile(w, r, p)
	})

	mux.HandleFunc("/thumb/", func(w http.ResponseWriter, r *http.Request) {
		setCORS(w, r, getOrigins()...)
		if r.Method == http.MethodOptions {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		if !checkAuth(r) {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		assetID := strings.TrimPrefix(r.URL.Path, "/thumb/")
		if err := media.ValidateAssetID(assetID); err != nil {
			http.NotFound(w, r)
			return
		}
		store := getStore()
		if store == nil {
			http.Error(w, "store_unavailable", http.StatusServiceUnavailable)
			return
		}
		thumbPath := filepath.Join(store.ThumbDir(), assetID+".jpg")
		if _, err := os.Stat(thumbPath); err != nil {
			srcPath, ok := store.Get(assetID)
			if !ok || !store.IsInsideAllowedDir(srcPath) {
				http.NotFound(w, r)
				return
			}
			// Singleflight deduplication per assetID + bounded FFmpeg concurrency
			thumbFlight.mu.Lock()
			if thumbFlight.m == nil {
				thumbFlight.m = make(map[string]chan struct{})
			}
			if waitCh, busy := thumbFlight.m[assetID]; busy {
				thumbFlight.mu.Unlock()
				select {
				case <-waitCh:
				case <-r.Context().Done():
					http.Error(w, "request_cancelled", http.StatusRequestTimeout)
					return
				}
			} else {
				doneCh := make(chan struct{})
				thumbFlight.m[assetID] = doneCh
				thumbFlight.mu.Unlock()

				func() {
					defer func() {
						thumbFlight.mu.Lock()
						delete(thumbFlight.m, assetID)
						thumbFlight.mu.Unlock()
						close(doneCh)
					}()
					select {
					case thumbSem <- struct{}{}:
						defer func() { <-thumbSem }()
					case <-r.Context().Done():
						return
					}
					if _, statErr := os.Stat(thumbPath); statErr == nil {
						return
					}
					tmpF, tErr := os.CreateTemp(store.ThumbDir(), assetID+"_thumb_*.jpg")
					if tErr != nil {
						return
					}
					tmpName := tmpF.Name()
					_ = tmpF.Close()
					// Detach shared thumbnail extraction from leader's r.Context() so cancelling requester A does not fail waiter B.
					tCtx, tCancel := context.WithTimeout(context.Background(), 30*time.Second)
					defer tCancel()
					if err := media.ExtractThumbnailJPEG(tCtx, srcPath, tmpName); err != nil {
						_ = os.Remove(tmpName)
						return
					}
					if err := os.Rename(tmpName, thumbPath); err != nil {
						_ = os.Remove(tmpName)
					}
				}()
			}
			if _, statErr := os.Stat(thumbPath); statErr != nil {
				http.Error(w, "thumb_failed", http.StatusInternalServerError)
				return
			}
		}
		if !store.IsInsideAllowedDir(thumbPath) {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "image/jpeg")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Cache-Control", "private, max-age=3600")
		http.ServeFile(w, r, thumbPath)
	})

	mux.HandleFunc("/frame/", func(w http.ResponseWriter, r *http.Request) {
		setCORS(w, r, getOrigins()...)
		if r.Method == http.MethodOptions {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		if !checkAuth(r) {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		assetID := strings.TrimPrefix(r.URL.Path, "/frame/")
		if err := media.ValidateAssetID(assetID); err != nil {
			http.NotFound(w, r)
			return
		}
		store := getStore()
		if store == nil {
			http.Error(w, "store_unavailable", http.StatusServiceUnavailable)
			return
		}
		srcPath, ok := store.Get(assetID)
		if !ok || !store.IsInsideAllowedDir(srcPath) {
			http.NotFound(w, r)
			return
		}
		sec := 0.5
		if tRaw := strings.TrimSpace(r.URL.Query().Get("t")); tRaw != "" {
			parsed, pErr := strconv.ParseFloat(tRaw, 64)
			if pErr != nil || math.IsNaN(parsed) || math.IsInf(parsed, 0) {
				http.Error(w, "invalid_time_param", http.StatusBadRequest)
				return
			}
			if parsed < 0 {
				sec = 0.5
			} else {
				sec = parsed
			}
		}

		select {
		case frameSem <- struct{}{}:
			defer func() { <-frameSem }()
		case <-r.Context().Done():
			http.Error(w, "request_cancelled", http.StatusRequestTimeout)
			return
		}

		tmpF, tErr := os.CreateTemp(store.ThumbDir(), assetID+"_frame_*.jpg")
		if tErr != nil {
			http.Error(w, "frame_tmp_failed", http.StatusInternalServerError)
			return
		}
		tmpJPG := tmpF.Name()
		_ = tmpF.Close()
		defer os.Remove(tmpJPG)
		if err := media.ExtractFrameJPEG(r.Context(), srcPath, sec, tmpJPG); err != nil {
			http.Error(w, "frame_failed", http.StatusInternalServerError)
			return
		}
		w.Header().Set("Content-Type", "image/jpeg")
		http.ServeFile(w, r, tmpJPG)
	})

	// Local MP4 import (0 bytes through VPS) for local-video / Excel sheet workflow.
	mux.HandleFunc("/local/import", func(w http.ResponseWriter, r *http.Request) {
		setCORS(w, r, getOrigins()...)
		if r.Method == http.MethodOptions {
			w.WriteHeader(http.StatusNoContent)
			return
		}
		if r.Method != http.MethodPost {
			http.Error(w, "method_not_allowed", http.StatusMethodNotAllowed)
			return
		}
		if !checkAuth(r) {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		store := getStore()
		if store == nil {
			http.Error(w, "store_unavailable", http.StatusServiceUnavailable)
			return
		}
		select {
		case importSem <- struct{}{}:
			defer func() { <-importSem }()
		case <-r.Context().Done():
			http.Error(w, "request_cancelled", http.StatusRequestTimeout)
			return
		}
		tmp, err := os.CreateTemp(store.MediaDir(), "import_*.part")
		if err != nil {
			http.Error(w, "create_temp_failed", http.StatusInternalServerError)
			return
		}
		tmpName := tmp.Name()
		hMD5 := md5.New()
		hSHA := sha256.New()
		n, err := io.Copy(io.MultiWriter(tmp, hMD5, hSHA), io.LimitReader(r.Body, maxLocalImportBytes+1))
		_ = tmp.Close()
		if n > maxLocalImportBytes {
			_ = os.Remove(tmpName)
			http.Error(w, "file_too_large", http.StatusRequestEntityTooLarge)
			return
		}
		if err != nil || n < 1024 {
			_ = os.Remove(tmpName)
			http.Error(w, "invalid_video_upload", http.StatusBadRequest)
			return
		}

		if !isValidVideoMagicHeader(tmpName) {
			_ = os.Remove(tmpName)
			http.Error(w, "invalid_video_file", http.StatusBadRequest)
			return
		}
		meta, probeErr := media.ProbeVideoMeta(r.Context(), tmpName)
		if probeErr != nil && media.ResolveFFprobePath() != "" {
			_ = os.Remove(tmpName)
			http.Error(w, "invalid_video_file", http.StatusBadRequest)
			return
		}

		shaHex := hex.EncodeToString(hSHA.Sum(nil))
		assetID := "local_" + shaHex[:22]
		dstPath := filepath.Join(store.MediaDir(), assetID+".mp4")
		stDst, alreadyExistedErr := os.Stat(dstPath)
		alreadyExisted := alreadyExistedErr == nil && stDst.Size() > 0
		if alreadyExisted {
			_ = os.Remove(tmpName)
		} else if err := os.Rename(tmpName, dstPath); err != nil {
			_ = os.Remove(tmpName)
			// Re-check if a concurrent duplicate upload just finished creating the same content-addressed file.
			if stAfter, statErr := os.Stat(dstPath); statErr == nil && stAfter.Size() > 0 {
				alreadyExisted = true
			} else {
				http.Error(w, "store_failed", http.StatusInternalServerError)
				return
			}
		}
		if err := store.Put(assetID, dstPath); err != nil {
			if !alreadyExisted {
				_ = os.Remove(dstPath)
			}
			http.Error(w, "store_index_failed", http.StatusInternalServerError)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"asset_id":    assetID,
			"file_size":   n,
			"sha256":      shaHex,
			"md5":         hex.EncodeToString(hMD5.Sum(nil)),
			"duration_ms": meta.DurationMS,
			"width":       meta.Width,
			"height":      meta.Height,
		})
	})

	return mux
}

// isValidVideoMagicHeader checks for valid MP4/MOV ISO BMFF container atoms or WebM/MKV EBML magic bytes.
func isValidVideoMagicHeader(path string) bool {
	f, err := os.Open(path)
	if err != nil {
		return false
	}
	defer f.Close()
	var hdr [16]byte
	n, err := io.ReadFull(f, hdr[:12])
	if err != nil || n < 12 {
		return false
	}
	// WebM / Matroska EBML header: 0x1A 0x45 0xDF 0xA3
	if bytes.Equal(hdr[0:4], []byte{0x1A, 0x45, 0xDF, 0xA3}) {
		return true
	}
	// ISO BMFF (MP4 / MOV): 4-byte box size followed by known top-level box type at offset 4..8
	boxType := string(hdr[4:8])
	switch boxType {
	case "ftyp", "moov", "mdat", "wide", "free", "skip":
		return true
	}
	return false
}

func normalizeOrigin(raw string) string {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || u.Scheme == "" || u.Host == "" {
		return ""
	}
	return strings.ToLower(u.Scheme) + "://" + strings.ToLower(u.Host)
}

func isAllowedLocalCORSOrigin(reqOrigin string, configuredOrigins ...string) bool {
	reqNorm := normalizeOrigin(reqOrigin)
	if reqNorm == "" {
		return false
	}
	for _, cfgOrigin := range configuredOrigins {
		if cfgNorm := normalizeOrigin(cfgOrigin); cfgNorm != "" && reqNorm == cfgNorm {
			return true
		}
	}
	// Allow local PC dev/QA Vite & API origins ONLY when dev mode is explicitly enabled.
	if config.IsDevMode() {
		for _, dev := range []string{
			"http://127.0.0.1:5173",
			"http://localhost:5173",
			"http://127.0.0.1:5174",
			"http://localhost:5174",
			"http://127.0.0.1:5175",
			"http://localhost:5175",
			"http://127.0.0.1:5176",
			"http://localhost:5176",
			"http://127.0.0.1:5177",
			"http://localhost:5177",
			"http://127.0.0.1:5181",
			"http://localhost:5181",
			"http://127.0.0.1:5182",
			"http://localhost:5182",
			"http://127.0.0.1:8000",
			"http://localhost:8000",
			"http://127.0.0.1:8080",
			"http://localhost:8080",
			"http://127.0.0.1:8101",
			"http://localhost:8101",
			"http://127.0.0.1:8102",
			"http://localhost:8102",
			"http://127.0.0.1:8103",
			"http://localhost:8103",
		} {
			if reqNorm == dev {
				return true
			}
		}
	}
	return false
}

func setCORS(w http.ResponseWriter, r *http.Request, configuredOrigins ...string) {
	reqOrigin := strings.TrimSpace(r.Header.Get("Origin"))
	if reqOrigin == "" {
		return
	}
	w.Header().Add("Vary", "Origin")
	if !isAllowedLocalCORSOrigin(reqOrigin, configuredOrigins...) {
		return
	}
	w.Header().Set("Access-Control-Allow-Origin", reqOrigin)
	w.Header().Set("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
	w.Header().Set("Access-Control-Allow-Headers", "X-Local-Token, Range, Content-Type")
	w.Header().Set("Access-Control-Expose-Headers", "Content-Range, Accept-Ranges, Content-Length")
	w.Header().Set("Access-Control-Allow-Private-Network", "true")
}
