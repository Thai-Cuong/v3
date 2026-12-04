package tunnel

import (
	"bytes"
	"compress/gzip"
	"compress/zlib"
	"context"
	"encoding/base64"
	"encoding/json"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"

	"github.com/andybalholm/brotli"
	fhttp2 "github.com/bogdanfinn/fhttp/http2"
	"github.com/gorilla/websocket"

	"svs/desktop/internal/config"
	"svs/desktop/internal/media"
)

func TestJSONRPCMultiplexingAndCheckAssets(t *testing.T) {
	store, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("NewAssetStore: %v", err)
	}
	samplePath := filepath.Join(store.MediaDir(), "vid_exists.mp4")
	sampleBytes := []byte("0123456789abcdef-sample-mp4-bytes")
	if err := os.WriteFile(samplePath, sampleBytes, 0o600); err != nil {
		t.Fatalf("write sample asset: %v", err)
	}
	if err := store.Put("vid_exists", samplePath); err != nil {
		t.Fatalf("store.Put: %v", err)
	}

	var gotAuth, gotPreviewTok, gotPreviewAddr, gotAppVersion string
	upgrader := websocket.Upgrader{CheckOrigin: func(*http.Request) bool { return true }}
	resultsCh := make(chan map[string]rpcResponse, 1)
	errCh := make(chan error, 1)

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/ws/desktop" {
			http.NotFound(w, r)
			return
		}
		gotAuth = r.Header.Get("Authorization")
		gotPreviewTok = r.Header.Get("X-Preview-Token")
		gotPreviewAddr = r.Header.Get("X-Preview-Addr")
		gotAppVersion = r.Header.Get("X-App-Version")

		conn, err := upgrader.Upgrade(w, r, nil)
		if err != nil {
			errCh <- err
			return
		}
		defer conn.Close()

		reqs := []rpcRequest{
			{
				ProtocolVersion: 2,
				ID:              "rpc_1",
				Action:          "check_assets",
				Payload:         map[string]any{"asset_ids": []any{"vid_exists", "vid_missing"}},
			},
			{
				ProtocolVersion: 2,
				ID:              "rpc_2",
				MessageID:       "msg_stats_1",
				Action:          "disk_stats",
				Payload:         map[string]any{},
			},
			{
				ProtocolVersion: 2,
				ID:              "rpc_3",
				Action:          "no_such_action",
				Payload:         map[string]any{},
			},
			{
				ProtocolVersion: 99,
				ID:              "rpc_4",
				Action:          "disk_stats",
				Payload:         map[string]any{},
			},
		}
		for _, req := range reqs {
			if err := conn.WriteJSON(req); err != nil {
				errCh <- err
				return
			}
		}

		got := make(map[string]rpcResponse, len(reqs))
		_ = conn.SetReadDeadline(time.Now().Add(5 * time.Second))
		for len(got) < len(reqs) {
			var resp rpcResponse
			if err := conn.ReadJSON(&resp); err != nil {
				errCh <- err
				return
			}
			got[resp.ID] = resp
		}

		// Send duplicate message_id to verify taskJournal idempotency
		dupReq := rpcRequest{
			ProtocolVersion: 2,
			ID:              "rpc_5",
			MessageID:       "msg_stats_1",
			Action:          "disk_stats",
			Payload:         map[string]any{},
		}
		if err := conn.WriteJSON(dupReq); err != nil {
			errCh <- err
			return
		}
		var dupResp rpcResponse
		if err := conn.ReadJSON(&dupResp); err != nil {
			errCh <- err
			return
		}
		got[dupResp.ID] = dupResp

		resultsCh <- got
		_ = conn.WriteControl(websocket.CloseMessage, websocket.FormatCloseMessage(websocket.CloseNormalClosure, "done"), time.Now().Add(time.Second))
	}))
	defer srv.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()

	wsURL, err := buildDesktopWSURL(srv.URL)
	if err != nil {
		t.Fatalf("buildDesktopWSURL: %v", err)
	}
	journal, err := openTaskJournal(store.RootDir())
	if err != nil {
		t.Fatalf("openTaskJournal: %v", err)
	}

	var active sync.WaitGroup
	doneClient := make(chan error, 1)
	go func() {
		doneClient <- connectOnce(ctx, wsURL, RunConfig{
			ServerURL:    srv.URL,
			DeviceToken:  "dtok_123",
			PreviewToken: "ptok_456",
			PreviewAddr:  "http://127.0.0.1:17890",
		}, store, journal, &active)
	}()

	select {
	case err := <-errCh:
		t.Fatalf("ws server error: %v", err)
	case got := <-resultsCh:
		if gotAuth != "Bearer dtok_123" {
			t.Fatalf("unexpected Authorization header: %q", gotAuth)
		}
		if gotPreviewTok != "ptok_456" || gotPreviewAddr != "http://127.0.0.1:17890" {
			t.Fatalf("unexpected preview headers: tok=%q addr=%q", gotPreviewTok, gotPreviewAddr)
		}
		if config.AppVersion != "3.0.0" || gotAppVersion != config.AppVersion {
			t.Fatalf("unexpected X-App-Version header: %q (want %q)", gotAppVersion, config.AppVersion)
		}

		r1 := got["rpc_1"]
		if !r1.OK {
			t.Fatalf("check_assets failed: %+v", r1)
		}
		assetsMap, _ := r1.Data["assets"].(map[string]any)
		if int64(assetsMap["vid_exists"].(float64)) != int64(len(sampleBytes)) {
			t.Fatalf("expected vid_exists=%d, got %+v", len(sampleBytes), assetsMap)
		}
		if _, hasMissing := assetsMap["vid_missing"]; hasMissing {
			t.Fatalf("vid_missing must not be reported in assets: %+v", assetsMap)
		}

		if !got["rpc_2"].OK {
			t.Fatalf("disk_stats failed: %+v", got["rpc_2"])
		}
		if got["rpc_3"].OK || !strings.Contains(got["rpc_3"].Error, "unknown_action") {
			t.Fatalf("expected unknown_action error, got %+v", got["rpc_3"])
		}
		if got["rpc_4"].OK || got["rpc_4"].Error != "unsupported_protocol_version" {
			t.Fatalf("expected unsupported_protocol_version, got %+v", got["rpc_4"])
		}
		if !got["rpc_5"].OK || got["rpc_5"].Error != "duplicate_command" {
			t.Fatalf("expected duplicate_command from taskJournal, got %+v", got["rpc_5"])
		}
	case <-ctx.Done():
		t.Fatal("timed out waiting for JSON-RPC responses")
	}

	cancel()
	<-doneClient
	active.Wait()
}

func TestHTTPProxyH1AndH2Settings(t *testing.T) {
	// Verify OkHttp4 H2 transport SETTINGS directly
	h2rt := newOkHttp4H2Transport(func(ctx context.Context, addr string) (net.Conn, error) {
		return (&net.Dialer{}).DialContext(ctx, "tcp", addr)
	})
	if h2rt.tr.Settings[fhttp2.SettingInitialWindowSize] != 16777216 {
		t.Fatalf("expected SettingInitialWindowSize=16777216, got %d", h2rt.tr.Settings[fhttp2.SettingInitialWindowSize])
	}
	if h2rt.tr.ConnectionFlow != 16777216 {
		t.Fatalf("expected ConnectionFlow=16777216, got %d", h2rt.tr.ConnectionFlow)
	}
	wantPseudo := []string{":method", ":path", ":scheme", ":authority"}
	if len(h2rt.tr.PseudoHeaderOrder) != len(wantPseudo) {
		t.Fatalf("unexpected PseudoHeaderOrder: %v", h2rt.tr.PseudoHeaderOrder)
	}
	for i, p := range wantPseudo {
		if h2rt.tr.PseudoHeaderOrder[i] != p {
			t.Fatalf("PseudoHeaderOrder[%d]=%q, want %q", i, h2rt.tr.PseudoHeaderOrder[i], p)
		}
	}

	// Start TLS server supporting both HTTP/1.1 and HTTP/2
	ts := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"proto":        r.Proto,
			"proto_major":  r.ProtoMajor,
			"x_sap_type":   r.Header.Get("x-sap-type"),
			"x_sap_ri":     r.Header.Get("x-sap-ri"),
			"hex_sig":      r.Header.Get("a1b2c3d4"),
			"user_agent":   r.Header.Get("User-Agent"),
		})
	}))
	ts.EnableHTTP2 = true
	ts.StartTLS()
	defer ts.Close()

	localDial := func(ctx context.Context, addr string) (net.Conn, error) {
		return (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "tcp", ts.Listener.Addr().String())
	}

	// Test okhttp4_h1
	respH1, err := executeHTTPProxyWithOpts(context.Background(), httpProxyRequest{
		Method: "GET",
		URL:    "https://sv.shopee.vn/api/v2/user/detail",
		Headers: [][]string{
			{"User-Agent", "okhttp/3.12.4 app_type=1"},
			{"x-sap-type", "Set-Cookie"},
			{"x-sap-ri", "ri_12345"},
			{"a1b2c3d4", "sig_val"},
		},
		TLSProfile: "okhttp4_h1",
	}, proxyExecOpts{dialFn: localDial, insecureTLS: true, skipTargetOK: true})
	if err != nil {
		t.Fatalf("okhttp4_h1 failed: %v", err)
	}
	if respH1.StatusCode != 200 {
		t.Fatalf("expected 200, got %d", respH1.StatusCode)
	}
	rawH1, _ := base64.StdEncoding.DecodeString(respH1.BodyB64)
	var bodyH1 map[string]any
	if err := json.Unmarshal(rawH1, &bodyH1); err != nil {
		t.Fatalf("decode H1 json: %v", err)
	}
	if int(bodyH1["proto_major"].(float64)) != 1 {
		t.Fatalf("expected H1 proto_major=1, got %v", bodyH1["proto_major"])
	}
	if bodyH1["x_sap_type"] != "Set-Cookie" || bodyH1["x_sap_ri"] != "ri_12345" || bodyH1["hex_sig"] != "sig_val" {
		t.Fatalf("header mismatch on H1: %+v", bodyH1)
	}

	// Test okhttp4_h2
	respH2, err := executeHTTPProxyWithOpts(context.Background(), httpProxyRequest{
		Method: "GET",
		URL:    "https://sv.shopee.vn/api/v4/search/search_items",
		Headers: [][]string{
			{"User-Agent", "okhttp/4.12.0"},
			{"X-API-SOURCE", "rn"},
			{"x-sap-ri", "ri_h2"},
		},
		TLSProfile: "okhttp4_h2",
	}, proxyExecOpts{dialFn: localDial, insecureTLS: true, skipTargetOK: true})
	if err != nil {
		t.Fatalf("okhttp4_h2 failed: %v", err)
	}
	if respH2.StatusCode != 200 {
		t.Fatalf("expected 200 on H2, got %d", respH2.StatusCode)
	}
	rawH2, _ := base64.StdEncoding.DecodeString(respH2.BodyB64)
	var bodyH2 map[string]any
	if err := json.Unmarshal(rawH2, &bodyH2); err != nil {
		t.Fatalf("decode H2 json: %v", err)
	}
	if int(bodyH2["proto_major"].(float64)) != 2 {
		t.Fatalf("expected H2 proto_major=2, got %v", bodyH2["proto_major"])
	}
}

func TestHTTPProxy302NoRedirectDefault(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path == "/aweme/v1/play/" {
			w.Header().Set("Location", "https://v16-webapp.tiktok.com/video/sample_20mb.mp4")
			w.WriteHeader(http.StatusFound)
			_, _ = w.Write([]byte("redirecting"))
			return
		}
		if r.URL.Path == "/bad-redirect" {
			w.Header().Set("Location", "http://127.0.0.1:8080/internal-secret")
			w.WriteHeader(http.StatusFound)
			return
		}
		w.WriteHeader(http.StatusOK)
	}))
	defer srv.Close()

	localDial := func(ctx context.Context, addr string) (net.Conn, error) {
		return (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "tcp", srv.Listener.Addr().String())
	}

	// Default follow_redirects=false must return 302 with Location intact
	resp, err := executeHTTPProxyWithOpts(context.Background(), httpProxyRequest{
		Method:     "GET",
		URL:        "http://api16-normal-c-useast1a.tiktokv.com/aweme/v1/play/",
		TLSProfile: "standard",
	}, proxyExecOpts{dialFn: localDial, skipTargetOK: true})
	if err != nil {
		t.Fatalf("302 test failed: %v", err)
	}
	if resp.StatusCode != http.StatusFound {
		t.Fatalf("expected 302, got %d", resp.StatusCode)
	}
	locs := resp.Headers["location"]
	if len(locs) != 1 || locs[0] != "https://v16-webapp.tiktok.com/video/sample_20mb.mp4" {
		t.Fatalf("unexpected Location header: %+v", locs)
	}

	// When follow_redirects=true, redirecting to 127.0.0.1 must be blocked by SSRF check
	_, err = executeHTTPProxyWithOpts(context.Background(), httpProxyRequest{
		Method:          "GET",
		URL:             "http://api16-normal-c-useast1a.tiktokv.com/bad-redirect",
		TLSProfile:      "standard",
		FollowRedirects: true,
	}, proxyExecOpts{dialFn: localDial, skipTargetOK: false})
	if err == nil || !strings.Contains(err.Error(), "redirect_target_not_allowed") {
		t.Fatalf("expected redirect_target_not_allowed, got err=%v", err)
	}
}

func TestHTTPProxyMultiSetCookie(t *testing.T) {
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Add("Set-Cookie", "tt_chain_token=tok1; Path=/; HttpOnly")
		w.Header().Add("Set-Cookie", "ttwid=tok2; Path=/; Secure")
		w.Header().Add("Set-Cookie", "tt_csrf_token=tok3; Path=/")
		w.Header().Add("Set-Cookie", "msToken=tok4; Path=/")
		w.WriteHeader(http.StatusOK)
		_, _ = w.Write([]byte("ok"))
	}))
	defer srv.Close()

	localDial := func(ctx context.Context, addr string) (net.Conn, error) {
		return (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "tcp", srv.Listener.Addr().String())
	}

	resp, err := executeHTTPProxyWithOpts(context.Background(), httpProxyRequest{
		Method:     "GET",
		URL:        "http://www.tiktok.com/@creator/video/123",
		TLSProfile: "standard",
	}, proxyExecOpts{dialFn: localDial, skipTargetOK: true})
	if err != nil {
		t.Fatalf("multi Set-Cookie failed: %v", err)
	}
	if len(resp.SetCookies) != 4 {
		t.Fatalf("expected 4 separate set_cookies, got %d: %+v", len(resp.SetCookies), resp.SetCookies)
	}
	if _, leaked := resp.Headers["set-cookie"]; leaked {
		t.Fatalf("set-cookie should be separated into set_cookies, not duplicated in headers")
	}
}

func TestHTTPProxyDecompressionAndZipBomb(t *testing.T) {
	plain := "Shopee Video Studio V3 — gzip/deflate/brotli decompression verified!"

	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		switch r.URL.Path {
		case "/gzip":
			var buf bytes.Buffer
			gw := gzip.NewWriter(&buf)
			_, _ = gw.Write([]byte(plain))
			_ = gw.Close()
			w.Header().Set("Content-Encoding", "gzip")
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write(buf.Bytes())
		case "/br":
			var buf bytes.Buffer
			bw := brotli.NewWriter(&buf)
			_, _ = bw.Write([]byte(plain))
			_ = bw.Close()
			w.Header().Set("Content-Encoding", "br")
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write(buf.Bytes())
		case "/deflate":
			var buf bytes.Buffer
			zw := zlib.NewWriter(&buf)
			_, _ = zw.Write([]byte(plain))
			_ = zw.Close()
			w.Header().Set("Content-Encoding", "deflate")
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write(buf.Bytes())
		case "/zipbomb":
			// Highly compressible 2 MB payload (~2 KB gzipped)
			var buf bytes.Buffer
			gw := gzip.NewWriter(&buf)
			zeros := bytes.Repeat([]byte("A"), 2*1024*1024)
			_, _ = gw.Write(zeros)
			_ = gw.Close()
			w.Header().Set("Content-Encoding", "gzip")
			w.WriteHeader(http.StatusOK)
			_, _ = w.Write(buf.Bytes())
		}
	}))
	defer srv.Close()

	localDial := func(ctx context.Context, addr string) (net.Conn, error) {
		return (&net.Dialer{Timeout: 5 * time.Second}).DialContext(ctx, "tcp", srv.Listener.Addr().String())
	}

	for _, path := range []string{"/gzip", "/br", "/deflate"} {
		resp, err := executeHTTPProxyWithOpts(context.Background(), httpProxyRequest{
			Method:     "GET",
			URL:        "http://sv.shopee.vn" + path,
			TLSProfile: "standard",
		}, proxyExecOpts{dialFn: localDial, skipTargetOK: true})
		if err != nil {
			t.Fatalf("%s failed: %v", path, err)
		}
		gotBytes, _ := base64.StdEncoding.DecodeString(resp.BodyB64)
		if string(gotBytes) != plain {
			t.Fatalf("%s body mismatch: got %q, want %q", path, string(gotBytes), plain)
		}
		if _, hasCE := resp.Headers["content-encoding"]; hasCE {
			t.Fatalf("%s must strip content-encoding after decompression", path)
		}
		if _, hasCL := resp.Headers["content-length"]; hasCL {
			t.Fatalf("%s must strip stale content-length after decompression", path)
		}
	}

	// Zip-bomb capped at 64 KB must fail with response_too_large
	_, err := executeHTTPProxyWithOpts(context.Background(), httpProxyRequest{
		Method:           "GET",
		URL:              "http://sv.shopee.vn/zipbomb",
		TLSProfile:       "standard",
		MaxResponseBytes: 64 * 1024,
	}, proxyExecOpts{dialFn: localDial, skipTargetOK: true})
	if err == nil || !strings.Contains(err.Error(), "response_too_large") {
		t.Fatalf("expected response_too_large for zipbomb, got err=%v", err)
	}
}

func TestHTTPProxySSRFBlocking(t *testing.T) {
	blockedURLs := []string{
		"http://127.0.0.1/admin",
		"http://192.168.1.1/router",
		"http://169.254.169.254/latest/meta-data/",
		"http://10.0.0.1/internal",
		"http://172.16.0.1/docker",
		"http://[::1]/loopback",
		"http://2130706433/numeric",
		"http://0x7f.0.0.1/hex",
		"https://evil.example.com/steal",
		"https://sv.shopee.vn:8443/badport",
	}
	for _, u := range blockedURLs {
		_, err := executeHTTPProxy(context.Background(), httpProxyRequest{
			Method: "GET",
			URL:    u,
		})
		if err == nil {
			t.Fatalf("SSRF target %q MUST be blocked", u)
		}
	}

	for _, priv := range []string{"127.0.0.1", "10.0.0.1", "172.16.0.1", "192.168.1.1", "169.254.169.254", "::1", "fc00::1", "fe80::1"} {
		if !isPrivateOrSpecialIP(net.ParseIP(priv)) {
			t.Fatalf("expected isPrivateOrSpecialIP(%s) == true", priv)
		}
	}
	if isPrivateOrSpecialIP(net.ParseIP("1.1.1.1")) {
		t.Fatal("expected public IP 1.1.1.1 not to be blocked")
	}
}

func TestRPCCleanupStorageWithProtectedAssetIDs(t *testing.T) {
	store, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("OpenAssetStoreAt: %v", err)
	}
	oldTime := time.Now().Add(-20 * 24 * time.Hour)
	protPath := filepath.Join(store.RenderDir(), "rnd_protected.mp4")
	expPath := filepath.Join(store.RenderDir(), "rnd_expired.mp4")

	if err := os.WriteFile(protPath, []byte("protected-video"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(expPath, []byte("expired-video"), 0o600); err != nil {
		t.Fatal(err)
	}
	_ = os.Chtimes(protPath, oldTime, oldTime)
	_ = os.Chtimes(expPath, oldTime, oldTime)
	if err := store.Put("rnd_protected", protPath); err != nil {
		t.Fatal(err)
	}
	if err := store.Put("rnd_expired", expPath); err != nil {
		t.Fatal(err)
	}

	ok, errMsg, data := executeRPCAction(context.Background(), "cleanup_storage", map[string]any{
		"retention_days":      float64(14),
		"clean_parts":         false,
		"protected_asset_ids": []any{"rnd_protected"},
	}, store)
	if !ok || errMsg != "" {
		t.Fatalf("cleanup_storage failed: ok=%v err=%q data=%+v", ok, errMsg, data)
	}
	if got, _ := data["renders_removed"].(int); got != 1 {
		t.Fatalf("expected renders_removed=1, got %+v", data)
	}
	removedIDs, _ := data["removed_asset_ids"].([]string)
	if len(removedIDs) != 1 || removedIDs[0] != "rnd_expired" {
		t.Fatalf("expected removed_asset_ids=[rnd_expired], got %+v", data["removed_asset_ids"])
	}
	if _, _, exists := store.Exists("rnd_protected"); !exists {
		t.Fatal("rnd_protected must remain on disk and in store")
	}
	if _, err := os.Stat(expPath); !os.IsNotExist(err) {
		t.Fatalf("rnd_expired.mp4 must be deleted from disk, err=%v", err)
	}
	rawIdx, err := os.ReadFile(filepath.Join(store.RootDir(), "assets.json"))
	if err != nil {
		t.Fatal(err)
	}
	var persisted map[string]string
	if err := json.Unmarshal(rawIdx, &persisted); err != nil {
		t.Fatal(err)
	}
	if _, hasExp := persisted["rnd_expired"]; hasExp {
		t.Fatalf("rnd_expired must be pruned from assets.json: %+v", persisted)
	}
	if _, hasProt := persisted["rnd_protected"]; !hasProt {
		t.Fatalf("rnd_protected must stay in assets.json: %+v", persisted)
	}
}

func TestRPCMissingDiskAssetPrunesIndexImmediately(t *testing.T) {
	store, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("OpenAssetStoreAt: %v", err)
	}

	assets := map[string]string{
		"src_mix_gone":   filepath.Join(store.MediaDir(), "src_mix_gone.mp4"),
		"rnd_pub_gone":   filepath.Join(store.RenderDir(), "rnd_pub_gone.mp4"),
		"src_frame_gone": filepath.Join(store.MediaDir(), "src_frame_gone.mp4"),
	}
	for id, p := range assets {
		if err := os.WriteFile(p, []byte("dummy-mp4"), 0o600); err != nil {
			t.Fatal(err)
		}
		if err := store.Put(id, p); err != nil {
			t.Fatal(err)
		}
		// Delete file directly on disk WITHOUT restarting AssetStore
		if err := os.Remove(p); err != nil {
			t.Fatal(err)
		}
	}

	// 1. mix -> source_asset_not_found + prune assets.json
	ok, errMsg, _ := executeRPCAction(context.Background(), "mix", map[string]any{
		"src_asset_id": "src_mix_gone",
		"dst_asset_id": "rnd_mix_out",
	}, store)
	if ok || !strings.Contains(errMsg, "source_asset_not_found") {
		t.Fatalf("expected mix source_asset_not_found, got ok=%v err=%q", ok, errMsg)
	}
	if _, stillIndexed := store.Get("src_mix_gone"); stillIndexed {
		t.Fatal("src_mix_gone must be pruned from AssetStore index after mix detects missing file")
	}

	// 2. upload_cdn -> local_asset_not_found + prune assets.json
	ok, errMsg, _ = executeRPCAction(context.Background(), "upload_cdn", map[string]any{
		"local_asset_id": "rnd_pub_gone",
	}, store)
	if ok || !strings.Contains(errMsg, "local_asset_not_found") {
		t.Fatalf("expected upload_cdn local_asset_not_found, got ok=%v err=%q", ok, errMsg)
	}
	if _, stillIndexed := store.Get("rnd_pub_gone"); stillIndexed {
		t.Fatal("rnd_pub_gone must be pruned from AssetStore index after upload_cdn detects missing file")
	}

	// 3. extract_frame -> asset_not_found + prune assets.json
	ok, errMsg, _ = executeRPCAction(context.Background(), "extract_frame", map[string]any{
		"asset_id": "src_frame_gone",
		"sec":      float64(1),
	}, store)
	if ok || errMsg != "asset_not_found" {
		t.Fatalf("expected extract_frame asset_not_found, got ok=%v err=%q", ok, errMsg)
	}
	if _, stillIndexed := store.Get("src_frame_gone"); stillIndexed {
		t.Fatal("src_frame_gone must be pruned from AssetStore index after extract_frame detects missing file")
	}

	// Confirm persisted assets.json is completely clean of all 3 missing assets
	rawIdx, err := os.ReadFile(filepath.Join(store.RootDir(), "assets.json"))
	if err != nil {
		t.Fatal(err)
	}
	var persisted map[string]string
	if err := json.Unmarshal(rawIdx, &persisted); err != nil {
		t.Fatal(err)
	}
	for id := range assets {
		if _, found := persisted[id]; found {
			t.Fatalf("missing asset %q must be pruned from persisted assets.json: %+v", id, persisted)
		}
	}
}
