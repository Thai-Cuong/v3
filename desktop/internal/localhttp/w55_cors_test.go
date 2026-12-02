package localhttp

import (
	"net/http"
	"net/http/httptest"
	"testing"

	"svs/desktop/internal/config"
	"svs/desktop/internal/media"
)

func TestW55CORSAllowsBothServerURLAndEffectiveWebURL(t *testing.T) {
	store, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}

	oldDev := config.AllowLocalDevOrigins
	config.AllowLocalDevOrigins = false
	defer func() { config.AllowLocalDevOrigins = oldDev }()
	t.Setenv("SVS_DEV_MODE", "")

	st := &config.Store{
		ServerURL: "https://api.studio.example.com",
		WebURL:    "https://web.studio.example.com/",
	}

	h := NewServerHandler(Config{
		Store:     store,
		TokenFunc: func() string { return "tok_w55" },
		OriginsFunc: func() []string {
			return []string{st.ServerURL, st.EffectiveWebURL()}
		},
	})

	// Both ServerURL and EffectiveWebURL MUST be allowed in prod mode
	for _, allowed := range []string{"https://api.studio.example.com", "https://web.studio.example.com"} {
		req := httptest.NewRequest(http.MethodGet, "/health", nil)
		req.Header.Set("Origin", allowed)
		rec := httptest.NewRecorder()
		h.ServeHTTP(rec, req)
		if got := rec.Header().Get("Access-Control-Allow-Origin"); got != allowed {
			t.Fatalf("expected CORS allow %q, got %q", allowed, got)
		}
		if rec.Header().Get("Access-Control-Allow-Private-Network") != "true" {
			t.Fatalf("expected Private Network Access header for %q", allowed)
		}
	}

	// Untrusted origin MUST remain blocked
	reqEvil := httptest.NewRequest(http.MethodGet, "/health", nil)
	reqEvil.Header.Set("Origin", "https://attacker.example.com")
	recEvil := httptest.NewRecorder()
	h.ServeHTTP(recEvil, reqEvil)
	if got := recEvil.Header().Get("Access-Control-Allow-Origin"); got != "" {
		t.Fatalf("untrusted origin must be blocked, got %q", got)
	}
}
