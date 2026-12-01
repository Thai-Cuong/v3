package pairing

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"testing"

	"svs/desktop/internal/config"
)

func TestExchangeCodePersistsWebURL(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/api/v3/desktop/pair/exchange" {
			http.NotFound(w, r)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"device_token": "tok-abc-123",
			"user_id":      "user-xyz",
			"machine_id":   "m-1",
			"web_url":      "http://127.0.0.1:5174/",
		})
	}))
	defer srv.Close()

	cfgPath := filepath.Join(t.TempDir(), "config.json")
	st, err := config.LoadFrom(cfgPath)
	if err != nil {
		t.Fatal(err)
	}
	st.ServerURL = srv.URL
	if err := ExchangeCode(st, "ABCD1234"); err != nil {
		t.Fatalf("ExchangeCode failed: %v", err)
	}
	if st.WebURL != "http://127.0.0.1:5174" {
		t.Fatalf("expected st.WebURL http://127.0.0.1:5174, got %q", st.WebURL)
	}
	if st.DeviceToken != "tok-abc-123" || st.UserID != "user-xyz" {
		t.Fatalf("unexpected token/userID: %q / %q", st.DeviceToken, st.UserID)
	}

	reloaded, err := config.LoadFrom(cfgPath)
	if err != nil {
		t.Fatal(err)
	}
	if reloaded.WebURL != "http://127.0.0.1:5174" {
		t.Fatalf("expected persisted WebURL http://127.0.0.1:5174, got %q", reloaded.WebURL)
	}
}
