package tunnel

import "testing"

func TestW55AllowedSuffixesIncludesIbytedtos(t *testing.T) {
	for _, allowed := range []string{
		"p16-va.ibytedtos.com:443",
		"p19-sign.ibytedtos.com:443",
		"p16-va.ibytedtos.com:80",
	} {
		host, port, ok := isAllowedTarget(allowed)
		if !ok || host == "" || port == "" {
			t.Fatalf("expected %q to be allowed in http_proxy allowlist", allowed)
		}
	}

	for _, blocked := range []string{
		"p16-va.ibytedtos.com:8443",
		"evil-ibytedtos.com:443",
		"ibytedtos.com.evil.com:443",
		"127.0.0.1:443",
	} {
		if _, _, ok := isAllowedTarget(blocked); ok {
			t.Fatalf("expected %q to be blocked by http_proxy allowlist", blocked)
		}
	}
}
