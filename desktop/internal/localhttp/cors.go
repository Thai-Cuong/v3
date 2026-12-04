package localhttp

import (
	"net/http"
	"net/url"
	"strings"

	"svs/desktop/internal/config"
)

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
