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
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"

	"svs/desktop/internal/netguard"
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

func isBlockedIP(ip net.IP) bool {
	return netguard.IsBlockedIP(ip)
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
	if netguard.IsNonStandardNumericIP(host) {
		return fmt.Errorf("private IP blocked")
	}
	if ip := net.ParseIP(host); ip != nil && netguard.IsBlockedIP(ip) {
		return fmt.Errorf("private IP blocked")
	}
	return nil
}

func newSafeDownloadClient(timeout time.Duration) *http.Client {
	tr := &http.Transport{
		DialContext:         netguard.SafeDialContext,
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
	client := newSafeDownloadClient(4 * time.Minute)
	defer client.CloseIdleConnections()
	return downloadMP4WithClient(ctx, store, assetID, cdnURL, ttChainToken, client, false)
}

func downloadMP4WithClient(ctx context.Context, store *AssetStore, assetID, cdnURL, ttChainToken string, client *http.Client, skipURLValidation bool) (*DownloadResult, error) {
	if err := ValidateAssetID(assetID); err != nil {
		return nil, err
	}
	var parsedURL *url.URL
	var err error
	if skipURLValidation {
		parsedURL, err = url.Parse(strings.TrimSpace(cdnURL))
	} else {
		parsedURL, err = validateDownloadURL(cdnURL)
	}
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
