package pairing

import (
	"bytes"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"runtime"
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
	if !strings.EqualFold(strings.TrimSpace(u.Host), "pair") {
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

func parseAPIError(raw json.RawMessage) string {
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return ""
	}
	var asStr string
	if err := json.Unmarshal(trimmed, &asStr); err == nil {
		return strings.TrimSpace(asStr)
	}
	var asObj struct {
		Code    string `json:"code"`
		Message string `json:"message"`
	}
	if err := json.Unmarshal(trimmed, &asObj); err == nil {
		msg := strings.TrimSpace(asObj.Message)
		code := strings.TrimSpace(asObj.Code)
		if code != "" && msg != "" {
			return fmt.Sprintf("[%s] %s", code, msg)
		}
		if msg != "" {
			return msg
		}
		return code
	}
	return string(trimmed)
}

func ExchangeCode(st *config.Store, code string) error {
	hostname, _ := os.Hostname()
	trimmedCode := strings.TrimSpace(code)
	payload := map[string]string{
		"pair_code":   trimmedCode,
		"code":        trimmedCode,
		"machine_id":  st.MachineID,
		"hostname":    hostname,
		"os_label":    runtime.GOOS + "/" + runtime.GOARCH,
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
		DeviceToken string          `json:"device_token"`
		UserID      string          `json:"user_id"`
		WebURL      string          `json:"web_url"`
		Error       json.RawMessage `json:"error"`
	}
	_ = json.NewDecoder(io.LimitReader(resp.Body, 64<<10)).Decode(&out)
	if resp.StatusCode != http.StatusOK || out.DeviceToken == "" {
		errMsg := parseAPIError(out.Error)
		return fmt.Errorf("pair failed (HTTP %d): %s", resp.StatusCode, errMsg)
	}

	st.DeviceToken = out.DeviceToken
	st.UserID = out.UserID
	if webURL, ok := config.NormalizeHTTPURL(out.WebURL); ok && config.IsTrustedWebURL(webURL, st.ServerURL) {
		st.WebURL = webURL
	} else if strings.TrimSpace(out.WebURL) == "" {
		st.WebURL = ""
	}
	return st.Save()
}
