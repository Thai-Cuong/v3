package uploader

import (
	"bytes"
	"context"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"io"
	"mime/multipart"
	"net"
	"net/http"
	"net/textproto"
	"net/url"
	"os"
	"strings"
	"time"

	"github.com/google/uuid"

	"svs/desktop/internal/netguard"
)

// CoverUploadOpts passes optional proxy & bound device identity for UploadCoverImage
// so cover uploads match the exact egress IP and Android device profile of the account.
type CoverUploadOpts struct {
	EgressMode  string
	ProxyURL    string
	DeviceID    string
	DeviceModel string
	SDK         string
}

func okHttpFormBoundary() string {
	var b [8]byte
	if _, err := rand.Read(b[:]); err != nil {
		return "----OkHttpFormBoundary" + strings.ReplaceAll(uuid.NewString(), "-", "")[:16]
	}
	return "----OkHttpFormBoundary" + hex.EncodeToString(b[:])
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
	if netguard.IsNonStandardNumericIP(host) {
		return nil, fmt.Errorf("unsafe proxy ip")
	}
	if ip := net.ParseIP(host); ip != nil && netguard.IsBlockedIP(ip) {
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
