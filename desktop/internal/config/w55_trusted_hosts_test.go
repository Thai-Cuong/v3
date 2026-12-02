package config

import "testing"

func TestW55TrustedServerHostsLdflagsAndEnvOverrides(t *testing.T) {
	oldAllow := AllowLocalDevOrigins
	AllowLocalDevOrigins = false
	defer func() { AllowLocalDevOrigins = oldAllow }()
	t.Setenv("SVS_DEV_MODE", "")

	oldOverride := TrustedServerHostsOverride
	defer func() { TrustedServerHostsOverride = oldOverride }()

	// Simulate build-time -ldflags "-X svs/desktop/internal/config.TrustedServerHostsOverride=..."
	TrustedServerHostsOverride = "studio.oracle-prod.example.com, https://api.oracle-prod.example.com"
	t.Setenv("SVS_TRUSTED_SERVER_HOSTS", "selfhost.example.org, http://insecure.example.com, *.wildcard.com, 192.168.1.50, localhost, bad host/path")

	// Valid HTTPS hosts from ldflags and env MUST be trusted
	for _, goodURL := range []string{
		"https://shopeevideo.duckdns.org",
		"https://studio.oracle-prod.example.com",
		"https://api.oracle-prod.example.com",
		"https://selfhost.example.org",
	} {
		if !IsTrustedServerURL(goodURL, DefaultServerURL) {
			t.Fatalf("expected %q to be trusted", goodURL)
		}
	}

	// HTTP, untrusted hosts, wildcards, LAN IPs, and loopback MUST remain blocked in prod mode
	for _, badURL := range []string{
		"http://studio.oracle-prod.example.com",
		"http://selfhost.example.org",
		"http://insecure.example.com",
		"https://insecure.example.com",
		"https://sub.wildcard.com",
		"https://192.168.1.50",
		"https://localhost",
		"http://127.0.0.1:8000",
		"https://phishing.example.com",
	} {
		if IsTrustedServerURL(badURL, DefaultServerURL) {
			t.Fatalf("expected %q to be REJECTED in prod mode", badURL)
		}
	}
}
