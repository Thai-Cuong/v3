package tunnel

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"strings"
	"time"
)

type ipCheckEndpoint struct {
	URL    string
	Format string // "ipwho", "ipify", "text"
}

var defaultIPCheckEndpoints = []ipCheckEndpoint{
	{URL: "https://ipwho.is/", Format: "ipwho"},
	{URL: "https://api4.ipify.org?format=json", Format: "ipify"},
	{URL: "https://api.ipify.org?format=json", Format: "ipify"},
	{URL: "https://icanhazip.com/", Format: "text"},
}

type pcIPResult struct {
	IP        string
	ISP       string
	Country   string
	LatencyMS int64
}

func executeCheckIP(ctx context.Context) (pcIPResult, error) {
	return executeCheckIPWithEndpoints(ctx, defaultIPCheckEndpoints, &http.Client{Timeout: 8 * time.Second})
}

func executeCheckIPWithEndpoints(ctx context.Context, endpoints []ipCheckEndpoint, client *http.Client) (pcIPResult, error) {
	if client == nil {
		client = &http.Client{Timeout: 8 * time.Second}
	}
	var lastErr error
	for _, ep := range endpoints {
		t0 := time.Now()
		reqCtx, cancel := context.WithTimeout(ctx, 8*time.Second)
		req, err := http.NewRequestWithContext(reqCtx, http.MethodGet, ep.URL, nil)
		if err != nil {
			cancel()
			lastErr = err
			continue
		}
		req.Header.Set("Accept", "application/json, text/plain")
		req.Header.Set("User-Agent", "ShopeeVideoStudio/3.0")

		resp, err := client.Do(req)
		if err != nil {
			cancel()
			lastErr = err
			continue
		}
		raw, readErr := io.ReadAll(io.LimitReader(resp.Body, 64*1024))
		_ = resp.Body.Close()
		cancel()
		elapsed := time.Since(t0).Milliseconds()

		if readErr != nil {
			lastErr = readErr
			continue
		}
		if resp.StatusCode != http.StatusOK {
			lastErr = fmt.Errorf("ip_check_http_%d", resp.StatusCode)
			continue
		}

		res, parseErr := parseIPCheckBody(ep.Format, raw)
		if parseErr != nil {
			lastErr = parseErr
			continue
		}
		res.LatencyMS = elapsed
		return res, nil
	}
	if lastErr == nil {
		lastErr = fmt.Errorf("ip_check_failed")
	}
	return pcIPResult{}, lastErr
}

func parseIPCheckBody(format string, raw []byte) (pcIPResult, error) {
	switch format {
	case "ipwho":
		var payload struct {
			Success     *bool  `json:"success"`
			IP          string `json:"ip"`
			CountryCode string `json:"country_code"`
			Country     string `json:"country"`
			ISP         string `json:"isp"`
			Connection  struct {
				ISP string `json:"isp"`
			} `json:"connection"`
		}
		if err := json.Unmarshal(raw, &payload); err != nil {
			return pcIPResult{}, err
		}
		if payload.Success != nil && !*payload.Success {
			return pcIPResult{}, fmt.Errorf("ipwho_unsuccessful")
		}
		ipStr := strings.TrimSpace(payload.IP)
		if net.ParseIP(ipStr) == nil {
			return pcIPResult{}, fmt.Errorf("invalid_ip")
		}
		isp := strings.TrimSpace(payload.Connection.ISP)
		if isp == "" {
			isp = strings.TrimSpace(payload.ISP)
		}
		country := strings.TrimSpace(payload.CountryCode)
		if country == "" {
			country = strings.TrimSpace(payload.Country)
		}
		return pcIPResult{IP: ipStr, ISP: isp, Country: country}, nil

	case "ipify":
		var payload struct {
			IP string `json:"ip"`
		}
		if err := json.Unmarshal(raw, &payload); err != nil {
			return pcIPResult{}, err
		}
		ipStr := strings.TrimSpace(payload.IP)
		if net.ParseIP(ipStr) == nil {
			return pcIPResult{}, fmt.Errorf("invalid_ip")
		}
		return pcIPResult{IP: ipStr}, nil

	default:
		ipStr := strings.TrimSpace(string(raw))
		if net.ParseIP(ipStr) == nil {
			return pcIPResult{}, fmt.Errorf("invalid_ip")
		}
		return pcIPResult{IP: ipStr}, nil
	}
}
