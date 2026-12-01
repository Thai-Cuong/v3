package pairing

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"svs/desktop/internal/config"
)

// ParseDeepLink extracts the pair code (and optional server URL) from
// `shopeevideo://pair?code=ABCDEF12&server=https://...`.
func ParseDeepLink(raw string) (code string, serverURL string, ok bool) {
	s := strings.TrimSpace(raw)
	if !strings.HasPrefix(strings.ToLower(s), "shopeevideo://") {
		return "", "", false
	}
	u, err := url.Parse(s)
	if err != nil {
		return "", "", false
	}
	code = strings.TrimSpace(u.Query().Get("code"))
	if len(code) < 4 || len(code) > 32 {
		return "", "", false
	}
	for _, r := range code {
		if !((r >= '0' && r <= '9') || (r >= 'a' && r <= 'z') || (r >= 'A' && r <= 'Z') || r == '-' || r == '_') {
			return "", "", false
		}
	}
	serverURL = strings.TrimRight(strings.TrimSpace(u.Query().Get("server")), "/")
	if serverURL != "" {
		su, err := url.Parse(serverURL)
		if err != nil || (su.Scheme != "http" && su.Scheme != "https") || su.Host == "" {
			serverURL = ""
		}
	}
	return code, serverURL, true
}

func ExchangeCode(st *config.Store, code string) error {
	hostname, _ := os.Hostname()
	payload := map[string]string{
		"code":        strings.TrimSpace(code),
		"machine_id":  st.MachineID,
		"hostname":    hostname,
		"app_version": config.AppVersion,
	}
	body, err := json.Marshal(payload)
	if err != nil {
		return err
	}
	endpoint := strings.TrimRight(st.ServerURL, "/") + "/api/v3/desktop/pair/exchange"
	client := &http.Client{Timeout: 15 * time.Second}
	resp, err := client.Post(endpoint, "application/json", bytes.NewReader(body))
	if err != nil {
		return fmt.Errorf("connect server failed: %w", err)
	}
	defer resp.Body.Close()

	var out struct {
		DeviceToken string `json:"device_token"`
		UserID      string `json:"user_id"`
		WebURL      string `json:"web_url"`
		Error       string `json:"error"`
	}
	_ = json.NewDecoder(io.LimitReader(resp.Body, 64<<10)).Decode(&out)
	if resp.StatusCode != http.StatusOK || out.DeviceToken == "" {
		return fmt.Errorf("pair failed (HTTP %d): %s", resp.StatusCode, out.Error)
	}

	st.DeviceToken = out.DeviceToken
	st.UserID = out.UserID
	if webURL, ok := config.NormalizeHTTPURL(out.WebURL); ok {
		st.WebURL = webURL
	} else if strings.TrimSpace(out.WebURL) == "" {
		st.WebURL = ""
	}
	return st.Save()
}
