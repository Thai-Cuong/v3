package localhttp

import (
	"crypto/subtle"
	"encoding/json"
	"net/http"
	"strings"

	"svs/desktop/internal/config"
	"svs/desktop/internal/media"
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

type serverHandlers struct {
	cfg        Config
	getStore   func() *media.AssetStore
	getToken   func() string
	getOrigins func() []string
}

func (h *serverHandlers) checkAuth(r *http.Request) bool {
	expected := strings.TrimSpace(h.getToken())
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

	h := &serverHandlers{
		cfg:        cfg,
		getStore:   getStore,
		getToken:   getToken,
		getOrigins: getOrigins,
	}

	mux := http.NewServeMux()
	mux.HandleFunc("/health", h.handleHealth)
	mux.HandleFunc("/pair", h.handlePair)
	mux.HandleFunc("/media/", h.handleMedia)
	mux.HandleFunc("/thumb/", h.handleThumb)
	mux.HandleFunc("/frame/", h.handleFrame)
	mux.HandleFunc("/local/import", h.handleLocalImport)
	return mux
}

func (h *serverHandlers) handleHealth(w http.ResponseWriter, r *http.Request) {
	setCORS(w, r, h.getOrigins()...)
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
	if mid := strings.TrimSpace(h.cfg.MachineID); mid != "" {
		resp["machine_id"] = mid
	}
	_ = json.NewEncoder(w).Encode(resp)
}

// Local-only IPC endpoint for single-instance shopeevideo:// handoff.
// NEVER emits CORS or PNA headers; rejects any browser request headers and fail-closes on missing/invalid X-IPC-Secret.
func (h *serverHandlers) handlePair(w http.ResponseWriter, r *http.Request) {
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
	expectedSecret := strings.TrimSpace(h.cfg.IPCSecret)
	if expectedSecret == "" {
		http.Error(w, "forbidden", http.StatusForbidden)
		return
	}
	got := strings.TrimSpace(r.Header.Get("X-IPC-Secret"))
	if subtle.ConstantTimeCompare([]byte(got), []byte(expectedSecret)) != 1 {
		http.Error(w, "ipc_secret_invalid", http.StatusForbidden)
		return
	}
	if h.cfg.OnPair == nil {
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
	if err := h.cfg.OnPair(strings.TrimSpace(body.Code), strings.TrimSpace(body.ServerURL)); err != nil {
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusBadRequest)
		_ = json.NewEncoder(w).Encode(map[string]any{"ok": false, "error": err.Error()})
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{"ok": true})
}
