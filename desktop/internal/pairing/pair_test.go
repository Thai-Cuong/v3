package pairing

import (
	"encoding/json"
	"net/http"
	"net/http/httptest"
	"path/filepath"
	"strings"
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

func TestExchangeCodeSendsPairCodeAndParsesV3ErrorEnvelope(t *testing.T) {
	var seen map[string]string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		_ = json.NewDecoder(r.Body).Decode(&seen)
		w.Header().Set("Content-Type", "application/json")
		w.WriteHeader(http.StatusTooManyRequests)
		_ = json.NewEncoder(w).Encode(map[string]any{
			"error": map[string]any{
				"code":    "DEVICE_LIMIT_REACHED",
				"message": "Gói Dùng thử chỉ cho phép tối đa 1 máy tính kết nối.",
			},
		})
	}))
	defer srv.Close()

	cfgPath := filepath.Join(t.TempDir(), "config.json")
	st, err := config.LoadFrom(cfgPath)
	if err != nil {
		t.Fatal(err)
	}
	st.ServerURL = srv.URL

	err = ExchangeCode(st, "PAIR9999")
	if err == nil {
		t.Fatal("expected error on HTTP 429")
	}
	if seen["pair_code"] != "PAIR9999" || seen["code"] != "PAIR9999" {
		t.Fatalf("expected both pair_code and code in payload, got %+v", seen)
	}
	if seen["os_label"] == "" {
		t.Fatalf("expected non-empty os_label in payload, got %+v", seen)
	}
	if config.AppVersion != "3.0.0" || seen["app_version"] != config.AppVersion {
		t.Fatalf("expected app_version=3.0.0 (%q), got %+v", config.AppVersion, seen)
	}
	if !strings.Contains(err.Error(), "DEVICE_LIMIT_REACHED") || !strings.Contains(err.Error(), "tối đa 1 máy tính") {
		t.Fatalf("expected V3 error code & message in error string, got %q", err.Error())
	}
}
