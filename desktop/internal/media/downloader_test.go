package media

import (
	"context"
	"net"
	"net/http"
	"net/url"
	"strings"
	"testing"
)

func TestValidateDownloadURLDomainAllowlistAndTikTokCookieScope(t *testing.T) {
	allowed := []string{
		"https://v16-webapp-prime.tiktokcdn.com/video/tos/useast2a/123.mp4",
		"https://v19.tiktokcdn-us.com/abc.mp4",
		"https://v16.tiktokcdn-eu.com/abc.mp4",
		"https://api16-normal-c-useast1a.tiktokv.com/aweme/v1/play/?video_id=1",
		"https://www.tiktok.com/video.mp4",
		"https://v16.byteoversea.com/video.mp4",
		"https://p16-sign-sg.ibytedtos.com/video.mp4",
		"https://p16.ibyteimg.com/video.mp4",
		"https://v16.muscdn.com/video.mp4",
		"https://down-tx-vn.vod.susercontent.com/api/v4/111.mp4",
		"https://sv.shopee.vn/video/111.mp4",
	}
	for _, raw := range allowed {
		if _, err := validateDownloadURL(raw); err != nil {
			t.Fatalf("expected allowed CDN URL %q to pass, got error: %v", raw, err)
		}
	}

	blocked := []string{
		"https://evil.example.com/video.mp4",
		"https://tiktokcdn.com.evil.com/video.mp4",
		"https://notshopee.vn/video.mp4",
		"http://127.0.0.1:8080/video.mp4",
		"http://169.254.169.254/latest/meta-data",
		"http://192.168.1.10/video.mp4",
		"file:///C:/Windows/win.ini",
	}
	for _, raw := range blocked {
		if _, err := validateDownloadURL(raw); err == nil {
			t.Fatalf("SECURITY BREACH: expected disallowed URL %q to be rejected", raw)
		}
	}

	// Verify tt_chain_token cookie is ONLY sent to TikTok/ByteDance hosts, NEVER to Shopee or other domains.
	if !isTikTokCookieHost("v16-webapp-prime.tiktokcdn.com") {
		t.Fatal("expected tiktokcdn.com subdomain to allow tt_chain_token")
	}
	if !isTikTokCookieHost("v16.byteoversea.com") {
		t.Fatal("expected byteoversea.com subdomain to allow tt_chain_token")
	}
	if isTikTokCookieHost("down-tx-vn.vod.susercontent.com") {
		t.Fatal("tt_chain_token must NOT be sent to susercontent.com")
	}
	if isTikTokCookieHost("sv.shopee.vn") {
		t.Fatal("tt_chain_token must NOT be sent to shopee.vn")
	}

	// Verify DownloadMP4 rejects disallowed domain immediately before touching network.
	store, err := OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("OpenAssetStoreAt: %v", err)
	}
	if _, err := DownloadMP4(context.Background(), store, "test_asset_1", "https://evil.example.com/video.mp4", "secret_chain"); err == nil || !strings.Contains(err.Error(), "not allowed") {
		t.Fatalf("expected DownloadMP4 to reject evil.example.com, got: %v", err)
	}

	// Verify CheckRedirect strips Cookie header when redirecting from TikTok CDN to Shopee CDN.
	client := newSafeDownloadClient(0)
	targetU, _ := url.Parse("https://down-tx-vn.vod.susercontent.com/video.mp4")
	redirReq := &http.Request{URL: targetU, Header: http.Header{"Cookie": []string{"tt_chain_token=secret"}}}
	if err := client.CheckRedirect(redirReq, []*http.Request{{}}); err != nil {
		t.Fatalf("expected redirect to allowed Shopee CDN to pass, got: %v", err)
	}
	if gotCookie := redirReq.Header.Get("Cookie"); gotCookie != "" {
		t.Fatalf("expected Cookie header to be stripped on redirect to non-TikTok host, got %q", gotCookie)
	}
}

func TestSSRFBlockedCIDRsAndOctalHexIPs(t *testing.T) {
	blockedIPs := []string{
		"127.0.0.1",
		"10.0.0.1",
		"169.254.169.254",
		"100.64.0.1",
		"::1",
		"::ffff:127.0.0.1",
		"::ffff:169.254.169.254",
		"2001::1",             // Teredo 2001::/32
		"2002:7f00:0001::1",   // 6to4 2002::/16
		"64:ff9b:1::1",        // NAT64 local-use 64:ff9b:1::/48
		"fec0::1",             // Deprecated site-local fec0::/10
		"fc00::1",             // ULA fc00::/7
		"fd12:3456:789a::1",   // ULA fc00::/7
	}
	for _, raw := range blockedIPs {
		ip := net.ParseIP(raw)
		if ip == nil {
			t.Fatalf("failed to parse test IP %q", raw)
		}
		if !isBlockedIP(ip) {
			t.Errorf("SECURITY BREACH: expected IP %q to be blocked", raw)
		}
	}
	if isBlockedIP(net.ParseIP("1.1.1.1")) {
		t.Errorf("public IPv4 1.1.1.1 should not be blocked")
	}
	if isBlockedIP(net.ParseIP("2606:4700:4700::1111")) {
		t.Errorf("public IPv6 2606:4700:4700::1111 should not be blocked")
	}

	blockedURLs := []string{
		"http://0177.0.0.1/video.mp4",
		"http://127.1/video.mp4",
		"http://127.0.1/video.mp4",
		"http://0x7f.0.0.1/video.mp4",
		"http://0x7f000001/video.mp4",
		"http://2130706433/video.mp4",
		"http://[::ffff:127.0.0.1]/video.mp4",
		"http://[2001::1]/video.mp4",
		"http://[2002:7f00:1::1]/video.mp4",
		"http://[64:ff9b:1::1]/video.mp4",
		"http://[fec0::1]/video.mp4",
		"http://[fc00::1]/video.mp4",
	}
	for _, raw := range blockedURLs {
		if err := validatePublicURL(raw); err == nil {
			t.Errorf("SECURITY BREACH: expected validatePublicURL(%q) to fail", raw)
		}
	}
}
