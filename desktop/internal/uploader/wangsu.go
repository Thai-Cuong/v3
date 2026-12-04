package uploader

import (
	"context"
	"fmt"
	"io"
	"mime/multipart"
	"net/http"
	"os"
	"time"
)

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
