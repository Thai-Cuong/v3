package media

import (
	"context"
	"crypto/md5"
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"time"
)

const maxDownloadBytes = 500 * 1024 * 1024 // 500 MB

var (
	tiktokCookieDomains = []string{
		"tiktokcdn.com",
		"tiktokcdn-us.com",
		"tiktokcdn-eu.com",
		"tiktokv.com",
		"tiktok.com",
		"byteoversea.com",
		"ibytedtos.com",
		"ibyteimg.com",
		"muscdn.com",
	}
	allowedDownloadDomains = append(append([]string(nil), tiktokCookieDomains...),
		"susercontent.com",
		"shopee.vn",
	)
)

func hostMatchesAnyDomain(host string, domains []string) bool {
	h := strings.TrimSuffix(strings.ToLower(strings.TrimSpace(host)), ".")
	if h == "" {
		return false
	}
	for _, d := range domains {
		if h == d || strings.HasSuffix(h, "."+d) {
			return true
		}
	}
	return false
}

func isTikTokCookieHost(host string) bool {
	return hostMatchesAnyDomain(host, tiktokCookieDomains)
}

func validateDownloadURL(raw string) (*url.URL, error) {
	if err := validatePublicURL(raw); err != nil {
		return nil, err
	}
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil {
		return nil, fmt.Errorf("invalid download URL")
	}
	if !hostMatchesAnyDomain(u.Hostname(), allowedDownloadDomains) {
		return nil, fmt.Errorf("download domain not allowed: %s", u.Hostname())
	}
	return u, nil
}

var specialBlockedPrefixes []netip.Prefix

func init() {
	for _, cidr := range []string{
		"0.0.0.0/8",       // RFC 1122 "this network"
		"10.0.0.0/8",      // RFC 1918
		"100.64.0.0/10",   // RFC 6598 CGNAT
		"127.0.0.0/8",     // Loopback
		"169.254.0.0/16",  // Link-local / Cloud IMDS
		"172.16.0.0/12",   // RFC 1918
		"192.0.0.0/24",    // IETF protocol assignments
		"192.0.2.0/24",    // TEST-NET-1
		"192.168.0.0/16",  // RFC 1918
		"198.18.0.0/15",   // Benchmarking
		"198.51.100.0/24", // TEST-NET-2
		"203.0.113.0/24",  // TEST-NET-3
		"224.0.0.0/4",     // Multicast
		"240.0.0.0/4",     // Reserved / Broadcast
		"::/128",          // Unspecified
		"::1/128",         // Loopback
		"64:ff9b::/96",    // NAT64
		"64:ff9b:1::/48",  // NAT64 local-use
		"100::/64",        // Discard
		"2001::/32",       // Teredo
		"2001:db8::/32",   // Documentation
		"2002::/16",       // 6to4
		"fc00::/7",        // Unique local IPv6 (ULA)
		"fe80::/10",       // Link-local IPv6
		"fec0::/10",       // Deprecated site-local IPv6
		"ff00::/8",        // Multicast IPv6
	} {
		if p, err := netip.ParsePrefix(cidr); err == nil {
			specialBlockedPrefixes = append(specialBlockedPrefixes, p)
		}
	}
}

func isNumericIPLabel(s string) bool {
	if s == "" || strings.Contains(s, "_") || strings.HasPrefix(s, "+") || strings.HasPrefix(s, "-") {
		return false
	}
	_, err := strconv.ParseUint(s, 0, 64)
	return err == nil
}

func isNonStandardNumericIP(host string) bool {
	h := strings.TrimSpace(strings.TrimRight(strings.ToLower(host), "."))
	if h == "" || strings.Contains(h, ":") {
		return false
	}
	if isNumericIPLabel(h) {
		return true
	}
	parts := strings.Split(h, ".")
	if len(parts) < 2 || len(parts) > 4 {
		return false
	}
	for _, p := range parts {
		if !isNumericIPLabel(p) {
			return false
		}
	}
	if len(parts) != 4 {
		return true
	}
	for _, p := range parts {
		if len(p) > 1 && p[0] == '0' {
			return true
		}
		if _, err := strconv.ParseUint(p, 10, 8); err != nil {
			return true
		}
	}
	return false
}

func isBlockedIP(ip net.IP) bool {
	if ip == nil {
		return true
	}
	addr, ok := netip.AddrFromSlice(ip)
	if !ok {
		return true
	}
	addr = addr.Unmap()
	if addr.IsLoopback() || addr.IsPrivate() || addr.IsLinkLocalUnicast() || addr.IsLinkLocalMulticast() || addr.IsUnspecified() || addr.IsMulticast() {
		return true
	}
	for _, p := range specialBlockedPrefixes {
		if p.Contains(addr) {
			return true
		}
	}
	return false
}

func validatePublicURL(raw string) error {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || (u.Scheme != "http" && u.Scheme != "https") || u.Hostname() == "" || u.User != nil {
		return fmt.Errorf("invalid download URL")
	}
	if port := u.Port(); port != "" && port != "80" && port != "443" {
		return fmt.Errorf("download port not allowed: %s", port)
	}
	host := strings.TrimRight(strings.ToLower(u.Hostname()), ".")
	if host == "localhost" ||
		strings.HasSuffix(host, ".local") ||
		strings.HasSuffix(host, ".internal") ||
		strings.HasSuffix(host, ".localhost") ||
		strings.HasSuffix(host, ".localdomain") {
		return fmt.Errorf("private host blocked")
	}
	if isNonStandardNumericIP(host) {
		return fmt.Errorf("private IP blocked")
	}
	if ip := net.ParseIP(host); ip != nil && isBlockedIP(ip) {
		return fmt.Errorf("private IP blocked")
	}
	return nil
}

func newSafeDownloadClient(timeout time.Duration) *http.Client {
	d := &net.Dialer{Timeout: 15 * time.Second, KeepAlive: 30 * time.Second}
	tr := &http.Transport{
		DialContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
			host, port, err := net.SplitHostPort(addr)
			if err != nil {
				return nil, err
			}
			host = strings.TrimSuffix(strings.ToLower(host), ".")
			ips, err := net.DefaultResolver.LookupIPAddr(ctx, host)
			if err != nil || len(ips) == 0 {
				return nil, fmt.Errorf("dns lookup failed for %s: %w", host, err)
			}
			var v4s, v6s []net.IP
			for _, ipa := range ips {
				if isBlockedIP(ipa.IP) {
					return nil, fmt.Errorf("private_ip_blocked")
				}
				if ipa.IP.To4() != nil {
					v4s = append(v4s, ipa.IP)
				} else {
					v6s = append(v6s, ipa.IP)
				}
			}
			ordered := append(v4s, v6s...)
			var lastErr error
			for _, ip := range ordered {
				conn, derr := d.DialContext(ctx, network, net.JoinHostPort(ip.String(), port))
				if derr == nil {
					return conn, nil
				}
				lastErr = derr
			}
			if lastErr == nil {
				lastErr = fmt.Errorf("dial failed")
			}
			return nil, lastErr
		},
		TLSHandshakeTimeout: 15 * time.Second,
		IdleConnTimeout:     30 * time.Second,
	}
	return &http.Client{
		Timeout:   timeout,
		Transport: tr,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			if len(via) >= 10 {
				return fmt.Errorf("too many redirects")
			}
			u, err := validateDownloadURL(req.URL.String())
			if err != nil {
				return err
			}
			if !isTikTokCookieHost(u.Hostname()) {
				req.Header.Del("Cookie")
			}
			return nil
		},
	}
}

type DownloadResult struct {
	AssetID    string    `json:"asset_id"`
	LocalPath  string    `json:"local_path"`
	FileSize   int64     `json:"file_size"`
	MD5Hex     string    `json:"md5"`
	SHA256Hex  string    `json:"sha256"`
	Width      int       `json:"width"`
	Height     int       `json:"height"`
	DurationMS int64     `json:"duration_ms"`
	Meta       VideoMeta `json:"meta"`
}

// DownloadMP4 streams a TikTok CDN MP4 directly to the user's PC disk (0 bytes through VPS),
// computes MD5 + SHA256, validates container integrity via ffprobe, and registers in AssetStore.
func DownloadMP4(ctx context.Context, store *AssetStore, assetID, cdnURL, ttChainToken string) (*DownloadResult, error) {
	if err := ValidateAssetID(assetID); err != nil {
		return nil, err
	}
	parsedURL, err := validateDownloadURL(cdnURL)
	if err != nil {
		return nil, err
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, parsedURL.String(), nil)
	if err != nil {
		return nil, err
	}
	req.Header.Set("User-Agent", "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
	req.Header.Set("Referer", "https://www.tiktok.com/")
	if ttChainToken != "" && isTikTokCookieHost(parsedURL.Hostname()) {
		req.Header.Set("Cookie", "tt_chain_token="+ttChainToken)
	}

	client := newSafeDownloadClient(4 * time.Minute)
	defer client.CloseIdleConnections()
	resp, err := client.Do(req)
	if err != nil {
		return nil, fmt.Errorf("download mp4: %w", err)
	}
	defer resp.Body.Close()
	if resp.StatusCode == http.StatusUnauthorized || resp.StatusCode == http.StatusForbidden || resp.StatusCode == http.StatusNotFound || resp.StatusCode == http.StatusGone {
		return nil, fmt.Errorf("cdn_expired HTTP %d", resp.StatusCode)
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return nil, fmt.Errorf("download mp4 HTTP %d", resp.StatusCode)
	}
	ct := strings.ToLower(resp.Header.Get("Content-Type"))
	if strings.Contains(ct, "text/html") || strings.Contains(ct, "application/json") || strings.Contains(ct, "text/xml") || strings.Contains(ct, "text/plain") {
		return nil, fmt.Errorf("cdn_expired unexpected content-type %s", ct)
	}

	outPath := filepath.Join(store.MediaDir(), assetID+".mp4")
	f, err := os.CreateTemp(store.MediaDir(), assetID+"_*.part")
	if err != nil {
		return nil, err
	}
	tmpPath := f.Name()
	hMD5 := md5.New()
	hSHA := sha256.New()
	n, err := io.Copy(io.MultiWriter(f, hMD5, hSHA), io.LimitReader(resp.Body, maxDownloadBytes+1))
	closeErr := f.Close()
	if err != nil || closeErr != nil {
		_ = os.Remove(tmpPath)
		if err != nil {
			return nil, err
		}
		return nil, closeErr
	}
	if n > maxDownloadBytes {
		_ = os.Remove(tmpPath)
		return nil, fmt.Errorf("downloaded file exceeds 500MB limit")
	}
	if n < 1024 {
		_ = os.Remove(tmpPath)
		return nil, fmt.Errorf("downloaded file too small (%d bytes)", n)
	}
	if !IsValidVideoMagicHeader(tmpPath) {
		_ = os.Remove(tmpPath)
		return nil, fmt.Errorf("downloaded file does not have a valid video container header")
	}

	// Validate MP4 integrity via ffprobe when ffprobe is available on PATH.
	meta, probeErr := ProbeVideoMeta(ctx, tmpPath)
	if probeErr != nil {
		if _, _, fpOK := CheckFFmpegTools(); fpOK {
			_ = os.Remove(tmpPath)
			return nil, fmt.Errorf("downloaded file is not a valid MP4 video: %w", probeErr)
		}
	}

	if err := os.Rename(tmpPath, outPath); err != nil {
		_ = os.Remove(tmpPath)
		return nil, err
	}
	_ = store.Put(assetID, outPath)

	meta.FileSize = n
	meta.MD5 = hex.EncodeToString(hMD5.Sum(nil))
	meta.SHA256 = hex.EncodeToString(hSHA.Sum(nil))

	return &DownloadResult{
		AssetID:    assetID,
		LocalPath:  outPath,
		FileSize:   n,
		MD5Hex:     meta.MD5,
		SHA256Hex:  meta.SHA256,
		Width:      meta.Width,
		Height:     meta.Height,
		DurationMS: meta.DurationMS,
		Meta:       meta,
	}, nil
}

// IsValidVideoMagicHeader checks for valid MP4/MOV ISO BMFF container atoms or WebM/MKV EBML magic bytes.
func IsValidVideoMagicHeader(path string) bool {
	f, err := os.Open(path)
	if err != nil {
		return false
	}
	defer f.Close()
	var hdr [16]byte
	n, err := io.ReadFull(f, hdr[:12])
	if err != nil || n < 12 {
		return false
	}
	box := string(hdr[4:8])
	if box == "ftyp" || box == "moov" || box == "mdat" || box == "wide" || box == "free" {
		return true
	}
	if hdr[0] == 0x1A && hdr[1] == 0x45 && hdr[2] == 0xDF && hdr[3] == 0xA3 {
		return true
	}
	return false
}
