package config

import (
	"encoding/json"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestStoreDPAPIRoundTripAndNoPlaintextOnDisk(t *testing.T) {
	if runtime.GOOS != "windows" {
		t.Skip("DPAPI encryption test runs on Windows")
	}
	cfgPath := filepath.Join(t.TempDir(), "config.json")
	st, err := LoadFrom(cfgPath)
	if err != nil {
		t.Fatalf("LoadFrom failed: %v", err)
	}
	const secretToken = "svs_dev_tok_super_secret_9988776655"
	st.DeviceToken = secretToken
	st.UserID = "user-123"
	if err := st.Save(); err != nil {
		t.Fatalf("Save failed: %v", err)
	}

	rawBytes, err := os.ReadFile(cfgPath)
	if err != nil {
		t.Fatalf("ReadFile failed: %v", err)
	}
	rawStr := string(rawBytes)
	if strings.Contains(rawStr, secretToken) {
		t.Fatalf("config.json on disk MUST NOT contain plaintext DeviceToken! got:\n%s", rawStr)
	}
	if !strings.Contains(rawStr, `"device_token_enc": "dpapi:`) {
		t.Fatalf("expected device_token_enc with dpapi: prefix, got:\n%s", rawStr)
	}
	if strings.Contains(rawStr, `"device_token":`) {
		t.Fatalf("expected legacy plaintext device_token field to be omitted, got:\n%s", rawStr)
	}

	reloaded, err := LoadFrom(cfgPath)
	if err != nil {
		t.Fatalf("reload LoadFrom failed: %v", err)
	}
	if reloaded.DeviceToken != secretToken {
		t.Fatalf("expected decrypted token %q, got %q", secretToken, reloaded.DeviceToken)
	}
	if reloaded.UserID != "user-123" {
		t.Fatalf("expected user-123, got %q", reloaded.UserID)
	}
}

func TestStoreMigratesLegacyPlaintextTokenOnLoad(t *testing.T) {
	if runtime.GOOS != "windows" {
		t.Skip("DPAPI migration test runs on Windows")
	}
	cfgPath := filepath.Join(t.TempDir(), "config.json")
	const legacyToken = "legacy_plaintext_token_abc123xyz"
	legacyJSON, _ := json.MarshalIndent(map[string]string{
		"server_url":   DefaultServerURL,
		"machine_id":   "machine-legacy-1",
		"device_token": legacyToken,
		"user_id":      "uid-legacy",
	}, "", "  ")
	if err := os.WriteFile(cfgPath, legacyJSON, 0o600); err != nil {
		t.Fatal(err)
	}

	st, err := LoadFrom(cfgPath)
	if err != nil {
		t.Fatalf("LoadFrom failed: %v", err)
	}
	if st.DeviceToken != legacyToken {
		t.Fatalf("expected migrated token %q, got %q", legacyToken, st.DeviceToken)
	}

	// File on disk must already be migrated to device_token_enc and stripped of plaintext device_token.
	afterBytes, err := os.ReadFile(cfgPath)
	if err != nil {
		t.Fatal(err)
	}
	afterStr := string(afterBytes)
	if strings.Contains(afterStr, legacyToken) {
		t.Fatalf("plaintext token still present after migration:\n%s", afterStr)
	}
	if !strings.Contains(afterStr, `"device_token_enc": "dpapi:`) {
		t.Fatalf("expected dpapi encrypted field after migration:\n%s", afterStr)
	}

	// Second load must still decrypt properly.
	st2, err := LoadFrom(cfgPath)
	if err != nil {
		t.Fatalf("second LoadFrom failed: %v", err)
	}
	if st2.DeviceToken != legacyToken {
		t.Fatalf("expected %q after second load, got %q", legacyToken, st2.DeviceToken)
	}
}

func TestStoreBackupsCorruptConfigAndRecovers(t *testing.T) {
	dir := t.TempDir()
	cfgPath := filepath.Join(dir, "config.json")
	corruptContent := `{"server_url": "https://broken`
	if err := os.WriteFile(cfgPath, []byte(corruptContent), 0o600); err != nil {
		t.Fatal(err)
	}

	st, err := LoadFrom(cfgPath)
	if err != nil {
		t.Fatalf("expected corrupt config to recover cleanly, got error: %v", err)
	}
	if st.MachineID == "" || st.ServerURL != DefaultServerURL {
		t.Fatalf("expected fresh initialized store, got %+v", st)
	}

	matches, err := filepath.Glob(filepath.Join(dir, "config.json.corrupt.*"))
	if err != nil || len(matches) != 1 {
		t.Fatalf("expected 1 corrupt backup file, got matches=%v err=%v", matches, err)
	}
	backupRaw, err := os.ReadFile(matches[0])
	if err != nil || string(backupRaw) != corruptContent {
		t.Fatalf("expected backup content %q, got %q (err=%v)", corruptContent, string(backupRaw), err)
	}
}

func TestIsTrustedServerURLProdVsDevMode(t *testing.T) {
	// Prod mode by default (AllowLocalDevOrigins=false, SVS_DEV_MODE unset)
	oldAllow := AllowLocalDevOrigins
	AllowLocalDevOrigins = false
	defer func() { AllowLocalDevOrigins = oldAllow }()
	t.Setenv("SVS_DEV_MODE", "")

	if IsTrustedServerURL("http://127.0.0.1:8080", DefaultServerURL) {
		t.Fatal("prod mode MUST NOT trust http://127.0.0.1:8080")
	}
	if IsTrustedServerURL("http://localhost:5174", DefaultServerURL) {
		t.Fatal("prod mode MUST NOT trust http://localhost:5174")
	}
	if !IsTrustedServerURL("https://shopeevideo.duckdns.org", DefaultServerURL) {
		t.Fatal("prod mode must trust known HTTPS host")
	}
	if IsTrustedServerURL("https://evil.example.com", DefaultServerURL) {
		t.Fatal("prod mode must reject untrusted HTTPS host")
	}

	// Explicit dev mode via SVS_DEV_MODE=true
	t.Setenv("SVS_DEV_MODE", "true")
	if !IsTrustedServerURL("http://127.0.0.1:8080", DefaultServerURL) {
		t.Fatal("dev mode should trust http://127.0.0.1:8080")
	}
	if !IsTrustedServerURL("http://localhost:5174", DefaultServerURL) {
		t.Fatal("dev mode should trust http://localhost:5174")
	}
}

func TestStoreDataDirPersistenceAndEffectiveDataDir(t *testing.T) {
	cfgPath := filepath.Join(t.TempDir(), "config.json")
	st, err := LoadFrom(cfgPath)
	if err != nil {
		t.Fatalf("LoadFrom failed: %v", err)
	}
	if got, want := st.EffectiveDataDir(), DefaultDataDir(); got != want {
		t.Fatalf("expected default EffectiveDataDir %q, got %q", want, got)
	}

	customDir := filepath.Join(t.TempDir(), "CustomData", "subdir", "..")
	st.DataDir = customDir
	if err := st.Save(); err != nil {
		t.Fatalf("Save failed: %v", err)
	}

	reloaded, err := LoadFrom(cfgPath)
	if err != nil {
		t.Fatalf("reload failed: %v", err)
	}
	wantClean := filepath.Clean(customDir)
	if reloaded.EffectiveDataDir() != wantClean {
		t.Fatalf("expected cleaned EffectiveDataDir %q, got %q", wantClean, reloaded.EffectiveDataDir())
	}
	if reloaded.DataDir != customDir {
		t.Fatalf("expected persisted DataDir %q, got %q", customDir, reloaded.DataDir)
	}

	// Clearing DataDir should omit data_dir on disk and fall back to DefaultDataDir.
	reloaded.DataDir = ""
	if err := reloaded.Save(); err != nil {
		t.Fatalf("Save cleared DataDir failed: %v", err)
	}
	raw, err := os.ReadFile(cfgPath)
	if err != nil {
		t.Fatal(err)
	}
	if strings.Contains(string(raw), `"data_dir"`) {
		t.Fatalf("expected empty data_dir to be omitted, got:\n%s", string(raw))
	}
	if reloaded.EffectiveDataDir() != DefaultDataDir() {
		t.Fatalf("expected fallback to DefaultDataDir %q, got %q", DefaultDataDir(), reloaded.EffectiveDataDir())
	}
}

func TestStoreEffectiveWebURLAndPersistence(t *testing.T) {
	cases := []struct {
		name      string
		serverURL string
		webURL    string
		want      string
	}{
		{
			name:      "local_127_8080_maps_to_vite_5174",
			serverURL: "http://127.0.0.1:8080",
			want:      "http://127.0.0.1:5174",
		},
		{
			name:      "local_localhost_8080_maps_to_vite_5174",
			serverURL: "http://localhost:8080/",
			want:      "http://127.0.0.1:5174",
		},
		{
			name:      "local_v3_8000_maps_to_vite_5176",
			serverURL: "http://127.0.0.1:8000",
			want:      "http://127.0.0.1:5176",
		},
		{
			name:      "local_v3_8101_maps_to_vite_5181",
			serverURL: "http://127.0.0.1:8101",
			want:      "http://127.0.0.1:5181",
		},
		{
			name:      "local_v3_8102_maps_to_vite_5182",
			serverURL: "http://127.0.0.1:8102",
			want:      "http://127.0.0.1:5182",
		},
		{
			name:      "prod_https_uses_server_url_when_web_url_empty",
			serverURL: "https://shopeevideo.duckdns.org/",
			want:      "https://shopeevideo.duckdns.org",
		},
		{
			name:      "explicit_web_url_overrides_server_url",
			serverURL: "http://127.0.0.1:8080",
			webURL:    "http://127.0.0.1:5175/",
			want:      "http://127.0.0.1:5175",
		},
		{
			name:      "invalid_web_url_ignored_falls_back",
			serverURL: "http://127.0.0.1:8080",
			webURL:    "javascript:alert(1)",
			want:      "http://127.0.0.1:5174",
		},
	}
	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			st := &Store{ServerURL: tc.serverURL, WebURL: tc.webURL}
			if got := st.EffectiveWebURL(); got != tc.want {
				t.Fatalf("EffectiveWebURL() = %q, want %q", got, tc.want)
			}
		})
	}

	cfgPath := filepath.Join(t.TempDir(), "config.json")
	st, err := LoadFrom(cfgPath)
	if err != nil {
		t.Fatal(err)
	}
	st.ServerURL = "http://127.0.0.1:8080"
	st.WebURL = "http://127.0.0.1:5174/"
	if err := st.Save(); err != nil {
		t.Fatal(err)
	}
	reloaded, err := LoadFrom(cfgPath)
	if err != nil {
		t.Fatal(err)
	}
	if reloaded.WebURL != "http://127.0.0.1:5174" {
		t.Fatalf("expected persisted WebURL http://127.0.0.1:5174, got %q", reloaded.WebURL)
	}
	if reloaded.EffectiveWebURL() != "http://127.0.0.1:5174" {
		t.Fatalf("expected EffectiveWebURL http://127.0.0.1:5174, got %q", reloaded.EffectiveWebURL())
	}
}

func TestTrustedServerHostsIncludesCustomDefaultAndExistingCustomPort(t *testing.T) {
	oldAllow := AllowLocalDevOrigins
	oldDefault := DefaultServerURL
	AllowLocalDevOrigins = false
	DefaultServerURL = "https://custom-svs.example.com"
	defer func() {
		AllowLocalDevOrigins = oldAllow
		DefaultServerURL = oldDefault
	}()
	t.Setenv("SVS_DEV_MODE", "")

	if !IsTrustedServerURL("https://custom-svs.example.com", "https://shopeevideo.duckdns.org") {
		t.Fatal("expected IsTrustedServerURL to trust build-time DefaultServerURL even when existing config differs")
	}
	if !IsTrustedServerURL("https://ops.example.com:8443", "https://ops.example.com:8443") {
		t.Fatal("expected IsTrustedServerURL to trust custom HTTPS port matching existingServerURL")
	}
	if IsTrustedServerURL("https://shopeevideo.duckdns.org:8443", "https://shopeevideo.duckdns.org") {
		t.Fatal("expected IsTrustedServerURL to reject non-443 port when not matching existingServerURL")
	}
}
