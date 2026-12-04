package uploader

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"encoding/xml"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"strings"
	"time"

	"svs/desktop/internal/netguard"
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

func isBlockedUploadIP(ip net.IP) bool {
	return netguard.IsBlockedIP(ip)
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
	tr := &http.Transport{
		ForceAttemptHTTP2:   false,
		DialContext:         netguard.SafeDialContext,
		TLSHandshakeTimeout: 15 * time.Second,
		IdleConnTimeout:     30 * time.Second,
		DialTLSContext: func(ctx context.Context, network, addr string) (net.Conn, error) {
			var rawConn net.Conn
			var err error
			if proxyURL != nil {
				rawConn, err = netguard.DialProxyConnect(ctx, netguard.SafeDialContext, proxyURL, addr)
			} else {
				rawConn, err = netguard.SafeDialContext(ctx, network, addr)
			}
			if err != nil {
				return nil, err
			}
			return netguard.HandshakeOkHttp4Android13(ctx, rawConn, addr)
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
