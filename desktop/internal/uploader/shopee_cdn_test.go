package uploader

import (
	"context"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestUploadCDNRejectsNonShopeeOrLocalhostInProductionMode(t *testing.T) {
	dir := t.TempDir()
	mp4 := filepath.Join(dir, "sample.mp4")
	_ = os.WriteFile(mp4, []byte("mp4-bytes"), 0o600)

	allowInsecureLocalhostForTests = false
	for _, bad := range []string{
		"http://127.0.0.1:9999/upload",
		"https://169.254.169.254/latest/meta-data",
		"https://evil.example.com/upload",
		"http://down-ws-global.vod.susercontent.com/vid.mp4",
	} {
		if err := UploadS3SigV4(context.Background(), bad, "AK", "SK", "us-east-1", mp4, 1048576); err == nil {
			t.Errorf("expected UploadS3SigV4 to reject %q", bad)
		}
		if err := UploadWangsuFallback(context.Background(), bad, "tok", "vid", mp4); err == nil {
			t.Errorf("expected UploadWangsuFallback to reject %q", bad)
		}
	}
}

func TestUploadS3SingleMultipartWangsuAndCoverArray(t *testing.T) {
	allowInsecureLocalhostForTests = true
	defer func() { allowInsecureLocalhostForTests = false }()

	dir := t.TempDir()
	smallMP4 := filepath.Join(dir, "small.mp4")
	largeMP4 := filepath.Join(dir, "large.mp4")
	jpg := filepath.Join(dir, "cover.jpg")
	_ = os.WriteFile(smallMP4, []byte("small-mp4-data"), 0o600)
	_ = os.WriteFile(largeMP4, []byte(strings.Repeat("A", 2500)), 0o600)
	_ = os.WriteFile(jpg, []byte("fake-jpg-binary"), 0o600)

	partCount := 0
	completed := false
	s3Srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if !strings.HasPrefix(r.Header.Get("Authorization"), "AWS4-HMAC-SHA256 Credential=AKIA_TEST/") {
			t.Errorf("missing SigV4 header")
		}
		if r.Method == http.MethodPost && r.URL.RawQuery == "uploads=" {
			_, _ = w.Write([]byte(`<InitiateMultipartUploadResult><UploadId>up_123</UploadId></InitiateMultipartUploadResult>`))
			return
		}
		if r.Method == http.MethodPut && strings.Contains(r.URL.RawQuery, "partNumber=") {
			partCount++
			w.Header().Set("ETag", `"etag_part"`)
			w.WriteHeader(http.StatusOK)
			return
		}
		if r.Method == http.MethodPost && strings.Contains(r.URL.RawQuery, "uploadId=up_123") {
			completed = true
			w.WriteHeader(http.StatusOK)
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer s3Srv.Close()

	// 1. Single PUT
	if err := UploadS3SigV4(context.Background(), s3Srv.URL+"/mms/vid1.mp4", "AKIA_TEST", "SECRET_TEST", "us-east-1", smallMP4, 1024); err != nil {
		t.Fatalf("single PUT failed: %v", err)
	}
	// 2. Multipart PUT (2500 bytes with 1000-byte slice -> 3 parts)
	if err := UploadS3SigV4(context.Background(), s3Srv.URL+"/mms/vid2.mp4", "AKIA_TEST", "SECRET_TEST", "us-east-1", largeMP4, 1000); err != nil {
		t.Fatalf("multipart PUT failed: %v", err)
	}
	if partCount != 3 || !completed {
		t.Fatalf("expected 3 multipart parts + complete, got parts=%d completed=%v", partCount, completed)
	}

	// 3. Wangsu fallback
	wsSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Header.Get("User-Agent") != "WCS-Android-SDK-1.6.8" {
			t.Errorf("unexpected Wangsu UA: %q", r.Header.Get("User-Agent"))
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer wsSrv.Close()
	if err := UploadWangsuFallback(context.Background(), wsSrv.URL+"/file/upload", "ws_tok", "vid2", smallMP4); err != nil {
		t.Fatalf("UploadWangsuFallback failed: %v", err)
	}

	// 4. Cover upload with real Shopee array response format `data: [{"file_id": "..."}]`,
	//    OkHttp boundary, required headers, and transient HTTP 502 retry.
	covAttempts := 0
	covSrv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		covAttempts++
		if !strings.Contains(r.Header.Get("Content-Type"), "boundary=----OkHttpFormBoundary") {
			t.Errorf("expected OkHttpFormBoundary, got %q", r.Header.Get("Content-Type"))
		}
		if r.Header.Get("X-API-SOURCE") != "rn" || r.Header.Get("x-shopee-language") != "vi" {
			t.Errorf("missing required mobile headers: X-API-SOURCE=%q x-shopee-language=%q", r.Header.Get("X-API-SOURCE"), r.Header.Get("x-shopee-language"))
		}
		if covAttempts == 1 {
			w.WriteHeader(http.StatusBadGateway)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"code":0,"data":[{"file_id":"cov_arr_999"}]}`))
	}))
	defer covSrv.Close()
	covURL, err := UploadCoverImage(context.Background(), covSrv.URL, "SPC_ST=test", jpg)
	if err != nil || !strings.HasSuffix(covURL, "/cov_arr_999") || covAttempts != 2 {
		t.Fatalf("UploadCoverImage retry/array parse failed: url=%q attempts=%d err=%v", covURL, covAttempts, err)
	}
}

func TestResolveUploadProxyModes(t *testing.T) {
	// 1. Non-proxy / pc_tunnel accounts must go 100% direct over home PC network (proxy == nil)
	if pu, err := resolveUploadProxy("pc_tunnel", ""); err != nil || pu != nil {
		t.Fatalf("pc_tunnel should return nil proxy, got pu=%v err=%v", pu, err)
	}
	if pu, err := resolveUploadProxy("pc_tunnel", "http://1.2.3.4:8080"); err != nil || pu != nil {
		t.Fatalf("explicit pc_tunnel should ignore proxy and go direct, got pu=%v err=%v", pu, err)
	}
	if pu, err := resolveUploadProxy("", ""); err != nil || pu != nil {
		t.Fatalf("empty egress mode + empty proxy should go direct, got pu=%v err=%v", pu, err)
	}

	// 2. Proxy mode with missing proxy_url must fail strictly (never silently leak PC IP)
	if _, err := resolveUploadProxy("proxy", ""); err == nil {
		t.Fatalf("expected error for egress_mode=proxy with empty proxy_url")
	}

	// 3. Proxy mode with private IP must be blocked
	if _, err := resolveUploadProxy("proxy", "http://127.0.0.1:8888"); err == nil {
		t.Fatalf("expected error for private proxy IP")
	}

	// 4. Valid public proxy URL must parse cleanly
	pu, err := resolveUploadProxy("proxy", "http://user:pass@1.2.3.4:8080")
	if err != nil || pu == nil || pu.Hostname() != "1.2.3.4" {
		t.Fatalf("expected valid public proxy URL, got pu=%v err=%v", pu, err)
	}
}

func TestUploadS3SigV4PerPartRetry(t *testing.T) {
	allowInsecureLocalhostForTests = true
	defer func() { allowInsecureLocalhostForTests = false }()

	partAttempts := map[string]int{}
	aborted := false
	completed := false

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.Method {
		case http.MethodPost:
			if strings.Contains(r.URL.RawQuery, "uploads") {
				w.Header().Set("Content-Type", "application/xml")
				_, _ = w.Write([]byte(`<InitiateMultipartUploadResult><UploadId>retry_uid_1</UploadId></InitiateMultipartUploadResult>`))
				return
			}
			completed = true
			w.WriteHeader(http.StatusOK)
		case http.MethodPut:
			pn := r.URL.Query().Get("partNumber")
			partAttempts[pn]++
			if pn == "2" && partAttempts[pn] == 1 {
				w.WriteHeader(http.StatusBadGateway)
				_, _ = w.Write([]byte("transient proxy 502"))
				return
			}
			w.Header().Set("ETag", `"etag_`+pn+`"`)
			w.WriteHeader(http.StatusOK)
		case http.MethodDelete:
			aborted = true
			w.WriteHeader(http.StatusNoContent)
		}
	}))
	defer srv.Close()

	dir := t.TempDir()
	mp4 := filepath.Join(dir, "retry_test.mp4")
	if err := os.WriteFile(mp4, make([]byte, 2500), 0o600); err != nil {
		t.Fatal(err)
	}

	if err := UploadS3SigV4WithOpts(context.Background(), srv.URL+"/retry.mp4", "AK", "SK", "us-east-1", mp4, 1000, CDNUploadOpts{EgressMode: "pc_tunnel"}); err != nil {
		t.Fatalf("expected per-part retry to succeed, got err=%v", err)
	}
	if aborted {
		t.Fatalf("unexpected AbortMultipartUpload on transient part 2 error")
	}
	if !completed {
		t.Fatalf("expected CompleteMultipartUpload to be called")
	}
	if partAttempts["2"] != 2 || partAttempts["1"] != 1 || partAttempts["3"] != 1 {
		t.Fatalf("unexpected part attempts: %+v", partAttempts)
	}
}

func TestUploaderBlocksSpecialIPv6AndOctalHexProxyURLs(t *testing.T) {
	for _, raw := range []string{
		"::ffff:127.0.0.1",
		"2001::1",
		"2002:7f00:0001::1",
		"64:ff9b:1::1",
		"fec0::1",
		"fc00::1",
	} {
		if !isBlockedUploadIP(net.ParseIP(raw)) {
			t.Errorf("expected uploader to block IP %q", raw)
		}
	}
	for _, badProxy := range []string{
		"http://0177.0.0.1:8080",
		"http://127.1:8080",
		"http://0x7f.0.0.1:8080",
		"http://2130706433:8080",
		"http://[::ffff:127.0.0.1]:8080",
		"http://[2001::1]:8080",
		"http://[2002:7f00:1::1]:8080",
		"http://[64:ff9b:1::1]:8080",
		"http://[fec0::1]:8080",
		"http://[fc00::1]:8080",
	} {
		if _, err := validateProxyURL(badProxy); err == nil {
			t.Errorf("expected uploader validateProxyURL(%q) to reject SSRF", badProxy)
		}
	}
}

func TestUploadS3MultipartWeakETagProducesValidXML(t *testing.T) {
	allowInsecureLocalhostForTests = true
	defer func() { allowInsecureLocalhostForTests = false }()

	var capturedCompleteXML string
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch {
		case r.Method == http.MethodPost && r.URL.RawQuery == "uploads=":
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`<InitiateMultipartUploadResult><UploadId>uid-weak-1</UploadId></InitiateMultipartUploadResult>`))
		case r.Method == http.MethodPut && strings.Contains(r.URL.RawQuery, "partNumber="):
			w.Header().Set("ETag", `W/"etag-weak-123"`)
			w.WriteHeader(http.StatusOK)
		case r.Method == http.MethodPost && strings.Contains(r.URL.RawQuery, "uploadId="):
			buf := make([]byte, 4096)
			n, _ := r.Body.Read(buf)
			capturedCompleteXML = string(buf[:n])
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write([]byte(`<CompleteMultipartUploadResult/>`))
		default:
			w.WriteHeader(http.StatusBadRequest)
		}
	}))
	defer srv.Close()

	dir := t.TempDir()
	mp4 := filepath.Join(dir, "weak_etag.mp4")
	// Size > chunkBytes (1024) forces multipart upload path
	if err := os.WriteFile(mp4, make([]byte, 2048), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := UploadS3SigV4(context.Background(), srv.URL+"/obj.mp4", "AK", "SK", "us-east-1", mp4, 1024); err != nil {
		t.Fatalf("UploadS3SigV4 failed: %v", err)
	}
	if !strings.Contains(capturedCompleteXML, `<ETag>"etag-weak-123"</ETag>`) {
		t.Fatalf("expected clean ETag XML, got: %s", capturedCompleteXML)
	}
	if strings.Contains(capturedCompleteXML, "W/") || strings.Contains(capturedCompleteXML, "&#34;") {
		t.Fatalf("weak ETag prefix or mangled quotes leaked into XML: %s", capturedCompleteXML)
	}
}
