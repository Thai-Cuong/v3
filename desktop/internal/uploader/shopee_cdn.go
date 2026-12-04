package uploader

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"encoding/xml"
	"fmt"
	"io"
	"mime/multipart"
	"net"
	"net/http"
	"net/netip"
	"net/textproto"
	"net/url"
	"os"
	"strconv"
	"strings"
	"time"

	"github.com/google/uuid"
)

// allowInsecureLocalhostForTests is strictly false in production binaries; unit tests in
// shopee_cdn_test.go toggle it for local httptest.Server verification.
var allowInsecureLocalhostForTests = false

var allowedCDNHostSuffixes = []string{
	".susercontent.com",
	".shopee.vn",
	".shopeemobile.com",
	".wscloudcdn.com",
	".wangsu.com",
	".wscdns.com",
	".ourwebpic.com",
}

var blockedUploadPrefixes []netip.Prefix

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
			blockedUploadPrefixes = append(blockedUploadPrefixes, p)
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

func isBlockedUploadIP(ip net.IP) bool {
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
	for _, p := range blockedUploadPrefixes {
		if p.Contains(addr) {
			return true
		}
	}
	return false
}

func validateCDNURL(raw string) (*url.URL, error) {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || u.Hostname() == "" || u.User != nil {
		return nil, fmt.Errorf("invalid upload URL")
	}
	if allowInsecureLocalhostForTests && (u.Hostname() == "127.0.0.1" || u.Hostname() == "localhost") {
		return u, nil
	}
	if !strings.EqualFold(u.Scheme, "https") {
		return nil, fmt.Errorf("CDN upload URL must use https")
	}
	if port := u.Port(); port != "" && port != "443" {
		return nil, fmt.Errorf("CDN upload port %q not allowed", port)
	}
	host := strings.TrimSuffix(strings.ToLower(u.Hostname()), ".")
	allowed := false
	for _, sfx := range allowedCDNHostSuffixes {
		if strings.HasSuffix(host, sfx) && len(host) > len(sfx) {
			allowed = true
			break
		}
	}
	if !allowed {
		return nil, fmt.Errorf("CDN upload host %q not in Shopee allowlist", host)
	}
	return u, nil
}

func newSafeCDNClient(timeout time.Duration) *http.Client {
	return newSafeCDNClientWithProxy(timeout, nil)
}

func newSafeCDNClientWithProxy(timeout time.Duration, proxyURL *url.URL) *http.Client {
	if allowInsecureLocalhostForTests {
		return &http.Client{
			Timeout: timeout,
			Transport: &http.Transport{
				IdleConnTimeout: 30 * time.Second,
			},
		}
	}
	d := &net.Dialer{Timeout: 15 * time.Second, KeepAlive: 30 * time.Second}
	safeDial := func(ctx context.Context, network, addr string) (net.Conn, error) {
		host, port, err := net.SplitHostPort(addr)
		if err != nil {
			return nil, err
		}
		ips, err := net.DefaultResolver.LookupIPAddr(ctx, strings.TrimSuffix(strings.ToLower(host), "."))
		if err != nil || len(ips) == 0 {
			return nil, fmt.Errorf("dns lookup failed: %w", err)
		}
		var v4s, v6s []net.IP
		for _, ipa := range ips {
			if isBlockedUploadIP(ipa.IP) {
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
	}
	tr := &http.Transport{
		ForceAttemptHTTP2:   false,
		DialContext:         safeDial,
		TLSHandshakeTimeout: 15 * time.Second,
		IdleConnTimeout:     30 * time.Second,
		DialTLSContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
			var rawConn net.Conn
			var err error
			if proxyURL != nil {
				rawConn, err = dialProxyConnect(ctx, safeDial, proxyURL, addr)
			} else {
				rawConn, err = safeDial(ctx, network, addr)
			}
			if err != nil {
				return nil, err
			}
			return handshakeOkHttp4Android13(ctx, rawConn, addr)
		},
	}
	return &http.Client{
		Timeout:   timeout,
		Transport: tr,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			if len(via) >= 5 {
				return fmt.Errorf("too many redirects")
			}
			_, err := validateCDNURL(req.URL.String())
			return err
		},
	}
}

// awsQueryEscape implements strict RFC 3986 percent-encoding required by AWS SigV4
// (spaces as %20 instead of +, unreserved chars A-Za-z0-9-_.~ left unescaped).
func awsQueryEscape(s string) string {
	var b strings.Builder
	b.Grow(len(s))
	const hexDigits = "0123456789ABCDEF"
	for i := 0; i < len(s); i++ {
		c := s[i]
		if (c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' || c == '~' {
			b.WriteByte(c)
		} else {
			b.WriteByte('%')
			b.WriteByte(hexDigits[c>>4])
			b.WriteByte(hexDigits[c&0x0F])
		}
	}
	return b.String()
}

// CDNUploadOpts configures egress routing (home PC direct vs dedicated account proxy)
// for S3/Wangsu MP4 uploads so proxy accounts never leak the PC's home IP while
// non-proxy accounts (`pc_tunnel` or empty proxy) go 100% directly over home PC network.
type CDNUploadOpts struct {
	EgressMode string
	ProxyURL   string
}

func resolveUploadProxy(egressMode, rawProxyURL string) (*url.URL, error) {
	mode := strings.ToLower(strings.TrimSpace(egressMode))
	raw := strings.TrimSpace(rawProxyURL)
	if mode == "pc_tunnel" {
		return nil, nil
	}
	if mode == "proxy" {
		if raw == "" {
			return nil, fmt.Errorf("tài khoản cấu hình Proxy riêng nhưng chưa nhập proxy_url")
		}
		return validateProxyURL(raw)
	}
	if raw == "" {
		return nil, nil
	}
	return validateProxyURL(raw)
}

func okHttpFormBoundary() string {
	var b [8]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "----OkHttpFormBoundary" + strings.ReplaceAll(uuid.NewString(), "-", "")[:16]
	}
	return "----OkHttpFormBoundary" + hex.EncodeToString(b[:])
}

// UploadS3SigV4 uploads an MP4 file directly from the user's PC to Shopee USS S3.
// Automatically uses single PUT when <= sliceSize and streaming S3 Multipart Upload
// chunk-by-chunk (without loading the whole MP4 into RAM) when > sliceSize.
func UploadS3SigV4(ctx context.Context, endpointURL, accessKey, secretKey, region string, filePath string, sliceSize ...int64) error {
	var sz int64
	if len(sliceSize) > 0 {
		sz = sliceSize[0]
	}
	return UploadS3SigV4WithOpts(ctx, endpointURL, accessKey, secretKey, region, filePath, sz)
}

// UploadS3SigV4WithOpts uploads an MP4 file to Shopee USS S3 honoring the account's
// egress mode (`pc_tunnel` -> 100% home PC network; `proxy` -> strict account proxy).
func UploadS3SigV4WithOpts(ctx context.Context, endpointURL, accessKey, secretKey, region string, filePath string, sliceSize int64, opts ...CDNUploadOpts) error {
	if region == "" {
		region = "us-east-1"
	}
	var chunkBytes int64 = 1048576
	if sliceSize > 0 {
		chunkBytes = sliceSize
	}
	if !allowInsecureLocalhostForTests {
		if chunkBytes < 1<<20 {
			chunkBytes = 1 << 20
		} else if chunkBytes > 64<<20 {
			chunkBytes = 64 << 20
		}
	} else if chunkBytes > 64<<20 {
		chunkBytes = 64 << 20
	}

	fi, err := os.Stat(filePath)
	if err != nil {
		return err
	}
	u, err := validateCDNURL(endpointURL)
	if err != nil {
		return err
	}
	var opt CDNUploadOpts
	if len(opts) > 0 {
		opt = opts[0]
	}
	proxyURL, err := resolveUploadProxy(opt.EgressMode, opt.ProxyURL)
	if err != nil {
		return fmt.Errorf("s3 upload proxy error: %w", err)
	}
	client := newSafeCDNClientWithProxy(5*time.Minute, proxyURL)
	defer client.CloseIdleConnections()

	s3Req := func(reqCtx context.Context, method, rawQuery string, body []byte, contentType string) (*http.Response, error) {
		now := time.Now().UTC()
		amzDate := now.Format("20060102T150405Z")
		dateStamp := now.Format("20060102")
		payloadHash := sha256Hex(body)

		canonHeaders := fmt.Sprintf("host:%s\nx-amz-content-sha256:%s\nx-amz-date:%s\n", u.Host, payloadHash, amzDate)
		signedHeaders := "host;x-amz-content-sha256;x-amz-date"
		canonReq := fmt.Sprintf("%s\n%s\n%s\n%s\n%s\n%s", method, u.EscapedPath(), rawQuery, canonHeaders, signedHeaders, payloadHash)

		scope := fmt.Sprintf("%s/%s/s3/aws4_request", dateStamp, region)
		sts := fmt.Sprintf("AWS4-HMAC-SHA256\n%s\n%s\n%s", amzDate, scope, sha256Hex([]byte(canonReq)))
		sig := hex.EncodeToString(hmacSHA256(deriveSigningKey(secretKey, dateStamp, region, "s3"), []byte(sts)))
		auth := fmt.Sprintf("AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s", accessKey, scope, signedHeaders, sig)

		target := endpointURL
		if rawQuery != "" {
			target += "?" + rawQuery
		}
		req, err := http.NewRequestWithContext(reqCtx, method, target, bytes.NewReader(body))
		if err != nil {
			return nil, err
		}
		if contentType != "" {
			req.Header.Set("Content-Type", contentType)
		}
		req.Header.Set("x-amz-date", amzDate)
		req.Header.Set("x-amz-content-sha256", payloadHash)
		req.Header.Set("Authorization", auth)
		return client.Do(req)
	}

	isRetryableS3Status := func(code int) bool {
		return code >= 500 || code == http.StatusRequestTimeout || code == http.StatusTooManyRequests
	}
	s3RetryDelay := func(attempt int) time.Duration {
		if allowInsecureLocalhostForTests {
			return 10 * time.Millisecond
		}
		return time.Duration(attempt) * 800 * time.Millisecond
	}
	sleepCtx := func(d time.Duration) error {
		t := time.NewTimer(d)
		defer t.Stop()
		select {
		case <-ctx.Done():
			return ctx.Err()
		case <-t.C:
			return nil
		}
	}
	doS3WithRetry := func(maxAttempts int, method, rawQuery string, body []byte, contentType string, readLimit int64) (statusCode int, etag string, respBody []byte, err error) {
		if maxAttempts < 1 {
			maxAttempts = 1
		}
		for attempt := 1; attempt <= maxAttempts; attempt++ {
			resp, reqErr := s3Req(ctx, method, rawQuery, body, contentType)
			if reqErr != nil {
				err = reqErr
				if attempt < maxAttempts && ctx.Err() == nil {
					if sErr := sleepCtx(s3RetryDelay(attempt)); sErr != nil {
						return 0, "", nil, sErr
					}
					continue
				}
				return 0, "", nil, err
			}
			statusCode = resp.StatusCode
			rawETag := strings.TrimSpace(resp.Header.Get("ETag"))
			if strings.HasPrefix(rawETag, "W/") || strings.HasPrefix(rawETag, "w/") {
				rawETag = strings.TrimSpace(rawETag[2:])
			}
			etag = strings.Trim(rawETag, `"`)
			respBody, _ = io.ReadAll(io.LimitReader(resp.Body, readLimit))
			resp.Body.Close()
			if statusCode < 300 {
				return statusCode, etag, respBody, nil
			}
			if isRetryableS3Status(statusCode) && attempt < maxAttempts && ctx.Err() == nil {
				if sErr := sleepCtx(s3RetryDelay(attempt)); sErr != nil {
					return statusCode, etag, respBody, sErr
				}
				continue
			}
			return statusCode, etag, respBody, nil
		}
		return statusCode, etag, respBody, err
	}

	if fi.Size() <= chunkBytes {
		data, err := os.ReadFile(filePath)
		if err != nil {
			return err
		}
		code, _, body, err := doS3WithRetry(3, http.MethodPut, "", data, "video/mp4", 512)
		if err != nil {
			return err
		}
		if code >= 300 {
			return fmt.Errorf("s3 single PUT HTTP %d: %s", code, string(body))
		}
		return nil
	}

	// S3 Multipart Upload (streamed chunk-by-chunk from disk, with per-part retry & AbortMultipartUpload cleanup on error).
	initCode, _, initBody, err := doS3WithRetry(2, http.MethodPost, "uploads=", nil, "video/mp4", 16<<10)
	if err != nil {
		return err
	}
	if initCode >= 300 {
		return fmt.Errorf("s3 init multipart HTTP %d: %s", initCode, string(initBody))
	}
	var initXML struct {
		UploadID string `xml:"UploadId"`
	}
	if err := xml.Unmarshal(initBody, &initXML); err != nil || strings.TrimSpace(initXML.UploadID) == "" {
		return fmt.Errorf("s3 init multipart missing UploadId: %s", string(initBody))
	}
	uploadID := strings.TrimSpace(initXML.UploadID)
	escapedUID := awsQueryEscape(uploadID)

	abortUpload := func() {
		aCtx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
		defer cancel()
		if aResp, err := s3Req(aCtx, http.MethodDelete, "uploadId="+escapedUID, nil, ""); err == nil {
			aResp.Body.Close()
		}
	}

	f, err := os.Open(filePath)
	if err != nil {
		abortUpload()
		return err
	}
	defer f.Close()

	var partsXML strings.Builder
	partsXML.WriteString("<CompleteMultipartUpload>")
	buf := make([]byte, chunkBytes)
	for partNum := 1; ; partNum++ {
		n, rErr := io.ReadFull(f, buf)
		if rErr == io.EOF {
			break
		}
		if rErr != nil && rErr != io.ErrUnexpectedEOF {
			abortUpload()
			return rErr
		}
		qs := fmt.Sprintf("partNumber=%d&uploadId=%s", partNum, escapedUID)
		pCode, etag, pBody, err := doS3WithRetry(3, http.MethodPut, qs, buf[:n], "", 512)
		if err != nil {
			abortUpload()
			return fmt.Errorf("s3 part %d failed after retries: %w", partNum, err)
		}
		if pCode >= 300 {
			abortUpload()
			return fmt.Errorf("s3 part %d HTTP %d: %s", partNum, pCode, string(pBody))
		}
		cleanETag := strings.TrimSpace(etag)
		if strings.HasPrefix(cleanETag, "W/") || strings.HasPrefix(cleanETag, "w/") {
			cleanETag = strings.TrimSpace(cleanETag[2:])
		}
		cleanETag = strings.TrimSpace(strings.Trim(cleanETag, `"`))
		if cleanETag == "" {
			abortUpload()
			return fmt.Errorf("s3 part %d missing ETag header", partNum)
		}
		var escapedETag bytes.Buffer
		if err := xml.EscapeText(&escapedETag, []byte(cleanETag)); err != nil {
			abortUpload()
			return fmt.Errorf("s3 part %d invalid ETag: %w", partNum, err)
		}
		fmt.Fprintf(&partsXML, `<Part><PartNumber>%d</PartNumber><ETag>"%s"</ETag></Part>`, partNum, escapedETag.String())
		if rErr == io.ErrUnexpectedEOF {
			break
		}
	}
	partsXML.WriteString("</CompleteMultipartUpload>")

	compCode, _, compBody, err := doS3WithRetry(2, http.MethodPost, "uploadId="+escapedUID, []byte(partsXML.String()), "application/xml", 512)
	if err != nil {
		abortUpload()
		return err
	}
	if compCode >= 300 {
		abortUpload()
		return fmt.Errorf("s3 complete multipart HTTP %d: %s", compCode, string(compBody))
	}
	return nil
}

// UploadWangsuFallback streams an MP4 to Shopee's Wangsu fallback CDN (`up-ws-vn.vod.susercontent.com/file/upload`).
func UploadWangsuFallback(ctx context.Context, uploadURL, authToken, vid, filePath string, opts ...CDNUploadOpts) error {
	if _, err := validateCDNURL(uploadURL); err != nil {
		return err
	}
	var opt CDNUploadOpts
	if len(opts) > 0 {
		opt = opts[0]
	}
	proxyURL, err := resolveUploadProxy(opt.EgressMode, opt.ProxyURL)
	if err != nil {
		return fmt.Errorf("wangsu upload proxy error: %w", err)
	}
	f, err := os.Open(filePath)
	if err != nil {
		return err
	}
	defer f.Close()

	pr, pw := io.Pipe()
	defer pr.Close() // Always unblock writer goroutine if request fails or exits early.
	mw := multipart.NewWriter(pw)
	doneCh := make(chan struct{})
	go func() {
		defer close(doneCh)
		if err := mw.WriteField("token", authToken); err != nil {
			_ = pw.CloseWithError(err)
			return
		}
		if err := mw.WriteField("key", vid+".mp4"); err != nil {
			_ = pw.CloseWithError(err)
			return
		}
		part, err := mw.CreateFormFile("file", vid+".mp4")
		if err != nil {
			_ = pw.CloseWithError(err)
			return
		}
		if _, err := io.Copy(part, f); err != nil {
			_ = pw.CloseWithError(err)
			return
		}
		if err := mw.Close(); err != nil {
			_ = pw.CloseWithError(err)
			return
		}
		_ = pw.Close()
	}()

	req, err := http.NewRequestWithContext(ctx, http.MethodPost, uploadURL, pr)
	if err != nil {
		_ = pr.Close()
		<-doneCh
		return err
	}
	req.Header.Set("Content-Type", mw.FormDataContentType())
	req.Header.Set("User-Agent", "WCS-Android-SDK-1.6.8")
	req.Header.Set("Accept", "application/json, text/plain, */*")

	client := newSafeCDNClientWithProxy(5*time.Minute, proxyURL)
	defer client.CloseIdleConnections()
	resp, err := client.Do(req)
	if err != nil {
		_ = pr.Close()
		<-doneCh
		return err
	}
	defer resp.Body.Close()
	// Always close pipe reader before awaiting doneCh so early HTTP 4xx/5xx responses never deadlock the writer goroutine.
	_ = pr.Close()
	<-doneCh
	if resp.StatusCode >= 300 {
		b, _ := io.ReadAll(io.LimitReader(resp.Body, 512))
		return fmt.Errorf("wangsu upload HTTP %d: %s", resp.StatusCode, string(b))
	}
	return nil
}

// CoverUploadOpts passes optional proxy & bound device identity for UploadCoverImage
// so cover uploads match the exact egress IP and Android device profile of the account.
type CoverUploadOpts struct {
	EgressMode  string
	ProxyURL    string
	DeviceID    string
	DeviceModel string
	SDK         string
}

func filterMobileCookieAndCSRF(raw string) (string, string) {
	allowed := []string{"SPC_U", "SPC_ST", "SPC_F", "SPC_CLIENTID", "SPC_EC", "csrftoken"}
	picked := make(map[string]string, len(allowed))
	for _, part := range strings.Split(raw, ";") {
		k, v, ok := strings.Cut(strings.TrimSpace(part), "=")
		if !ok {
			continue
		}
		k = strings.TrimSpace(k)
		v = strings.TrimSpace(v)
		if v == "" {
			continue
		}
		for _, a := range allowed {
			if k == a {
				picked[k] = v
				break
			}
		}
	}
	parts := make([]string, 0, len(allowed))
	for _, k := range allowed {
		if v := picked[k]; v != "" {
			parts = append(parts, k+"="+v)
		}
	}
	wl := strings.Join(parts, "; ")
	if wl == "" {
		wl = strings.TrimSpace(raw)
	}
	return wl, picked["csrftoken"]
}

func validateProxyURL(raw string) (*url.URL, error) {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || u.Hostname() == "" {
		return nil, fmt.Errorf("invalid proxy_url")
	}
	sch := strings.ToLower(u.Scheme)
	if sch != "http" && sch != "https" {
		return nil, fmt.Errorf("proxy_url must use http/https")
	}
	host := strings.ToLower(strings.TrimRight(u.Hostname(), "."))
	if host == "localhost" ||
		strings.HasSuffix(host, ".local") ||
		strings.HasSuffix(host, ".internal") ||
		strings.HasSuffix(host, ".localhost") ||
		strings.HasSuffix(host, ".localdomain") {
		return nil, fmt.Errorf("unsafe proxy host")
	}
	if isNonStandardNumericIP(host) {
		return nil, fmt.Errorf("unsafe proxy ip")
	}
	if ip := net.ParseIP(host); ip != nil && isBlockedUploadIP(ip) {
		return nil, fmt.Errorf("unsafe proxy ip")
	}
	return u, nil
}

// UploadCoverImage uploads a JPEG cover directly to `https://sv.shopee.vn/api/v2/biz/file/image`
// matching `07_upload_cover_image.py` headers, Content-Type: image/jpeg, OkHttp4 TLS, and proxy routing.
func UploadCoverImage(ctx context.Context, uploadURL, cookie, jpgPath string, opts ...CoverUploadOpts) (string, error) {
	if uploadURL == "" {
		uploadURL = "https://sv.shopee.vn/api/v2/biz/file/image"
	}
	if _, err := validateCDNURL(uploadURL); err != nil {
		return "", err
	}
	f, err := os.Open(jpgPath)
	if err != nil {
		return "", err
	}
	defer f.Close()

	var opt CoverUploadOpts
	if len(opts) > 0 {
		opt = opts[0]
	}
	devID := strings.TrimSpace(opt.DeviceID)
	if devID == "" {
		devID = "95352996d50ca3be"
	}
	devModel := strings.TrimSpace(opt.DeviceModel)
	if devModel == "" {
		devModel = "SM-S908U1"
	}
	sdk := strings.TrimSpace(opt.SDK)
	if sdk == "" {
		sdk = "34"
	}

	var buf bytes.Buffer
	mw := multipart.NewWriter(&buf)
	_ = mw.SetBoundary(okHttpFormBoundary())
	hdr := make(textproto.MIMEHeader)
	hdr.Set("Content-Disposition", `form-data; name="file"; filename="cover.jpg"`)
	hdr.Set("Content-Type", "image/jpeg")
	part, err := mw.CreatePart(hdr)
	if err != nil {
		return "", err
	}
	if _, err := io.Copy(part, f); err != nil {
		return "", err
	}
	_ = mw.Close()
	bodyBytes := buf.Bytes()
	contentType := mw.FormDataContentType()

	proxyURL, pErr := resolveUploadProxy(opt.EgressMode, opt.ProxyURL)
	if pErr != nil {
		return "", fmt.Errorf("cover upload proxy error: %w", pErr)
	}

	wlCookie, csrf := filterMobileCookieAndCSRF(cookie)
	client := newSafeCDNClientWithProxy(60*time.Second, proxyURL)
	defer client.CloseIdleConnections()

	var lastErr error
	for attempt := 0; attempt < 2; attempt++ {
		if attempt > 0 {
			select {
			case <-ctx.Done():
				return "", ctx.Err()
			case <-time.After(800 * time.Millisecond):
			}
		}
		req, err := http.NewRequestWithContext(ctx, http.MethodPost, uploadURL, bytes.NewReader(bodyBytes))
		if err != nil {
			return "", err
		}
		req.Header["Content-Type"] = []string{contentType}
		req.Header["User-Agent"] = []string{fmt.Sprintf("okhttp/3.12.4 app_type=1 platform=native_android os_ver=%s appver=38527", sdk)}
		req.Header["Accept"] = []string{"application/json"}
		req.Header["X-API-SOURCE"] = []string{"rn"}
		req.Header["x-sap-type"] = []string{"Set-Cookie"}
		if csrf != "" {
			req.Header["X-CSRFToken"] = []string{csrf}
		}
		req.Header["client-info"] = []string{fmt.Sprintf("device_id=%s;device_model=%s;os=0;os_version=%s;client_version=38527", devID, devModel, sdk)}
		req.Header["Client-Request-Id"] = []string{uuid.NewString() + ".10"}
		req.Header["language"] = []string{"vi"}
		req.Header["x-shopee-language"] = []string{"vi"}
		req.Header["x-shopee-client-timezone"] = []string{"Asia/Ho_Chi_Minh"}
		if wlCookie != "" {
			req.Header["Cookie"] = []string{wlCookie}
		}

		resp, err := client.Do(req)
		if err != nil {
			lastErr = err
			continue
		}
		var raw struct {
			Code int             `json:"code"`
			Data json.RawMessage `json:"data"`
		}
		decErr := json.NewDecoder(io.LimitReader(resp.Body, 1<<20)).Decode(&raw)
		statusCode := resp.StatusCode
		resp.Body.Close()

		if statusCode >= 500 {
			lastErr = fmt.Errorf("cover upload HTTP %d", statusCode)
			continue
		}
		if decErr != nil || statusCode != 200 || raw.Code != 0 {
			return "", fmt.Errorf("cover upload HTTP %d code=%d", statusCode, raw.Code)
		}

		type coverItem struct {
			FileID string `json:"file_id"`
			URL    string `json:"url"`
		}
		var arr []coverItem
		if err := json.Unmarshal(raw.Data, &arr); err == nil && len(arr) > 0 {
			if arr[0].URL != "" {
				return arr[0].URL, nil
			}
			if arr[0].FileID != "" {
				return "https://down-vn.img.susercontent.com/file/" + arr[0].FileID, nil
			}
		}
		var obj coverItem
		if err := json.Unmarshal(raw.Data, &obj); err == nil {
			if obj.URL != "" {
				return obj.URL, nil
			}
			if obj.FileID != "" {
				return "https://down-vn.img.susercontent.com/file/" + obj.FileID, nil
			}
		}
		return "", fmt.Errorf("cover upload returned empty file_id")
	}
	return "", lastErr
}

func sha256Hex(b []byte) string {
	s := sha256.Sum256(b)
	return hex.EncodeToString(s[:])
}

func hmacSHA256(key, data []byte) []byte {
	h := hmac.New(sha256.New, key)
	h.Write(data)
	return h.Sum(nil)
}

func deriveSigningKey(secret, dateStamp, region, service string) []byte {
	kDate := hmacSHA256([]byte("AWS4"+secret), []byte(dateStamp))
	kRegion := hmacSHA256(kDate, []byte(region))
	kService := hmacSHA256(kRegion, []byte(service))
	return hmacSHA256(kService, []byte("aws4_request"))
}
