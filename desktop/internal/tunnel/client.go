package tunnel

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"math"
	"math/rand"
	"net"
	"net/http"
	"net/netip"
	"net/url"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"

	"svs/desktop/internal/config"
	"svs/desktop/internal/media"
	"svs/desktop/internal/uploader"
)

const (
	wsReadLimitBytes   = 16 << 20 // 16 MB per docs/06 Section 4.2
	wsWriteWait        = 15 * time.Second
	wsPingInterval     = 25 * time.Second
	wsPongWait         = 65 * time.Second
	maxProtocolVersion = 2
	maxConcurrentRPC   = 32
)

var extractFrameSem = make(chan struct{}, 2)

var allowedSuffixes = []string{
	".shopee.vn",
	"shopee.vn",
	".shopeemobile.com",
	".susercontent.com",
	".shp.ee",
	"shp.ee",
	".shope.ee",
	"shope.ee",
	".tiktok.com",
	"tiktok.com",
	".tiktokcdn.com",
	".tiktokcdn-us.com",
	".tiktokcdn-eu.com",
	".tiktokv.com",
	".ibyteimg.com",
	".ibytedtos.com",
	".byteimg.com",
	".byteoversea.com",
	".muscdn.com",
}

var (
	specialPrefixes []netip.Prefix
	proxySem        = make(chan struct{}, 64)
	mediaLimiter    = newConcurrencyLimiter()
)

// ConnectionState reports high-level desktop tunnel connectivity to Tray/Main.
type ConnectionState string

const (
	StateConnecting  ConnectionState = "connecting"
	StateOnline      ConnectionState = "online"
	StateOffline     ConnectionState = "offline"
	StateAuthRevoked ConnectionState = "auth_revoked"
)

// ErrAuthRevoked is returned when the Cloud Server rejects the desktop WebSocket handshake with HTTP 401.
var ErrAuthRevoked = errors.New("device_auth_revoked")

// rpcRequest is the JSON-RPC multiplexed frame sent from Server -> Desktop Companion.
type rpcRequest struct {
	ProtocolVersion int            `json:"protocol_version,omitempty"`
	ID              string         `json:"id"`
	MessageID       string         `json:"message_id,omitempty"`
	CorrelationID   string         `json:"correlation_id,omitempty"`
	JobID           string         `json:"job_id,omitempty"`
	Action          string         `json:"action"`
	Payload         map[string]any `json:"payload"`
}

// rpcResponse is the JSON-RPC multiplexed frame sent from Desktop Companion -> Server.
type rpcResponse struct {
	ID    string         `json:"id"`
	OK    bool           `json:"ok"`
	Error string         `json:"error"`
	Data  map[string]any `json:"data,omitempty"`
}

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
			specialPrefixes = append(specialPrefixes, p)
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

func isAllowedTarget(addr string) (host string, port string, ok bool) {
	h, p, err := net.SplitHostPort(strings.TrimSpace(addr))
	if err != nil || h == "" {
		return "", "", false
	}
	if p != "443" && p != "80" {
		return "", "", false
	}
	hl := strings.TrimRight(strings.ToLower(h), ".")
	if hl == "" || isNonStandardNumericIP(hl) {
		return "", "", false
	}
	for _, s := range allowedSuffixes {
		if strings.HasPrefix(s, ".") {
			if strings.HasSuffix(hl, s) && len(hl) > len(s) {
				return hl, p, true
			}
		} else if hl == s {
			return hl, p, true
		}
	}
	return "", "", false
}

func isPrivateOrSpecialIP(ip net.IP) bool {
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
	for _, p := range specialPrefixes {
		if p.Contains(addr) {
			return true
		}
	}
	return false
}

// safeDialAllowedTarget enforces BOTH domain+port allowlist AND post-DNS public IP check
// (preventing DNS-rebinding SSRF into the user's home LAN / 127.0.0.1 / 192.168.x.x / 169.254.x.x),
// trying validated IPv4 addresses before IPv6 so broken IPv6 paths never blackhole traffic.
func safeDialAllowedTarget(ctx context.Context, addr string) (net.Conn, error) {
	host, port, ok := isAllowedTarget(addr)
	if !ok {
		return nil, fmt.Errorf("domain_or_port_not_allowed")
	}
	ips, err := net.DefaultResolver.LookupIPAddr(ctx, host)
	if err != nil || len(ips) == 0 {
		return nil, fmt.Errorf("dns_lookup_failed")
	}
	var v4s, v6s []net.IP
	for _, ipa := range ips {
		if isPrivateOrSpecialIP(ipa.IP) {
			return nil, fmt.Errorf("private_ip_blocked")
		}
		if ipa.IP.To4() != nil {
			v4s = append(v4s, ipa.IP)
		} else {
			v6s = append(v6s, ipa.IP)
		}
	}
	ordered := append(v4s, v6s...)
	d := net.Dialer{Timeout: 15 * time.Second}
	var lastErr error
	for _, ip := range ordered {
		conn, derr := d.DialContext(ctx, "tcp", net.JoinHostPort(ip.String(), port))
		if derr == nil {
			return conn, nil
		}
		lastErr = derr
	}
	if lastErr == nil {
		lastErr = fmt.Errorf("dial_failed")
	}
	return nil, lastErr
}

type wsSafeWriter struct {
	mu sync.Mutex
	ws *websocket.Conn
}

func (w *wsSafeWriter) writeJSON(v any) error {
	raw, err := json.Marshal(v)
	if err != nil {
		return err
	}
	w.mu.Lock()
	defer w.mu.Unlock()
	_ = w.ws.SetWriteDeadline(time.Now().Add(wsWriteWait))
	return w.ws.WriteMessage(websocket.TextMessage, raw)
}

func (w *wsSafeWriter) writePing() error {
	w.mu.Lock()
	defer w.mu.Unlock()
	_ = w.ws.SetWriteDeadline(time.Now().Add(wsWriteWait))
	return w.ws.WriteMessage(websocket.PingMessage, nil)
}

type RunConfig struct {
	ServerURL     string
	DeviceToken   string
	PreviewToken  string
	PreviewAddr   string
	AppVersion    string
	OnStateChange func(ConnectionState)
	OnWebURL      func(string)
}

func notifyState(cfg RunConfig, st ConnectionState) {
	if cfg.OnStateChange != nil {
		cfg.OnStateChange(st)
	}
}

func buildDesktopWSURL(serverURL string) (string, error) {
	u, err := url.Parse(strings.TrimRight(strings.TrimSpace(serverURL), "/"))
	if err != nil || u.Host == "" {
		return "", fmt.Errorf("invalid server URL %q", serverURL)
	}
	switch strings.ToLower(u.Scheme) {
	case "https":
		u.Scheme = "wss"
	case "http":
		u.Scheme = "ws"
	case "wss", "ws":
	default:
		return "", fmt.Errorf("unsupported scheme %q", u.Scheme)
	}
	u.Path = strings.TrimRight(u.Path, "/") + "/ws/desktop"
	return u.String(), nil
}

// RunLoop maintains an outbound WSS JSON-RPC multiplexed connection to the Cloud Server with
// jittered exponential-backoff reconnect that resets after healthy sessions (>30s).
// On HTTP 401 (revoked token), it notifies StateAuthRevoked and stops retrying until re-paired.
func RunLoop(ctx context.Context, cfg RunConfig, store *media.AssetStore) {
	journal, err := openTaskJournal(store.RootDir())
	if err != nil {
		log.Printf("[ShopeeVideo] task journal unavailable: %v", err)
	}
	wsURL, err := buildDesktopWSURL(cfg.ServerURL)
	if err != nil {
		log.Printf("[ShopeeVideo] Lỗi URL Server: %v", err)
		return
	}

	var activeTasks sync.WaitGroup
	defer waitWithTimeout(&activeTasks, 15*time.Second)

	rng := rand.New(rand.NewSource(time.Now().UnixNano()))
	backoff := 2 * time.Second
	for {
		if ctx.Err() != nil {
			return
		}
		startedAt := time.Now()
		err := connectOnce(ctx, wsURL, cfg, store, journal, &activeTasks)
		if ctx.Err() != nil {
			return
		}
		if errors.Is(err, ErrAuthRevoked) {
			log.Printf("[ShopeeVideo] Token thiết bị đã bị thu hồi (HTTP 401). Dừng tự động kết nối lại — vui lòng ghép nối lại từ Website.")
			notifyState(cfg, StateAuthRevoked)
			return
		}
		notifyState(cfg, StateOffline)
		if time.Since(startedAt) > 30*time.Second {
			backoff = 2 * time.Second
		}
		jitter := time.Duration(rng.Int63n(int64(backoff/4 + time.Millisecond)))
		wait := backoff + jitter
		log.Printf("[ShopeeVideo] Kết nối bị ngắt (%v). Thử kết nối lại sau %s...", err, wait.Round(100*time.Millisecond))
		select {
		case <-ctx.Done():
			return
		case <-time.After(wait):
		}
		if backoff < 30*time.Second {
			backoff *= 2
		}
	}
}

func waitWithTimeout(wg *sync.WaitGroup, timeout time.Duration) {
	done := make(chan struct{})
	go func() {
		wg.Wait()
		close(done)
	}()
	timer := time.NewTimer(timeout)
	defer timer.Stop()
	select {
	case <-done:
	case <-timer.C:
	}
}

func connectOnce(ctx context.Context, wsURL string, cfg RunConfig, store *media.AssetStore, journal *taskJournal, activeTasks *sync.WaitGroup) error {
	notifyState(cfg, StateConnecting)
	headers := http.Header{}
	headers.Set("Authorization", "Bearer "+cfg.DeviceToken)
	if cfg.PreviewToken != "" {
		headers.Set("X-Preview-Token", cfg.PreviewToken)
	}
	if cfg.PreviewAddr != "" {
		headers.Set("X-Preview-Addr", cfg.PreviewAddr)
	}
	appVersion := strings.TrimSpace(cfg.AppVersion)
	if appVersion == "" {
		appVersion = config.AppVersion
	}
	if appVersion != "" {
		headers.Set("X-App-Version", appVersion)
	}

	dialer := websocket.Dialer{HandshakeTimeout: 15 * time.Second}
	ws, resp, err := dialer.DialContext(ctx, wsURL, headers)
	if resp != nil && resp.Body != nil {
		_ = resp.Body.Close()
	}
	if err != nil {
		if resp != nil {
			if resp.StatusCode == http.StatusUnauthorized {
				return fmt.Errorf("%w: ws HTTP 401", ErrAuthRevoked)
			}
			return fmt.Errorf("ws HTTP %d: %w", resp.StatusCode, err)
		}
		return err
	}
	if resp != nil && cfg.OnWebURL != nil {
		if rawWebURL := strings.TrimSpace(resp.Header.Get("X-Web-URL")); rawWebURL != "" {
			if u, uErr := url.Parse(rawWebURL); uErr == nil && u.Host != "" {
				scheme := strings.ToLower(u.Scheme)
				if scheme == "http" || scheme == "https" {
					cfg.OnWebURL(strings.TrimRight(rawWebURL, "/"))
				}
			}
		}
	}
	defer ws.Close()

	notifyState(cfg, StateOnline)
	log.Printf("[ShopeeVideo] Đã kết nối Server (%s) — JSON-RPC Multiplexed Tunnel & Media Engine sẵn sàng!", wsURL)
	return serveWSLoop(ctx, ws, store, journal, activeTasks)
}

func serveWSLoop(ctx context.Context, ws *websocket.Conn, store *media.AssetStore, journal *taskJournal, activeTasks *sync.WaitGroup) error {
	ws.SetReadLimit(wsReadLimitBytes)
	_ = ws.SetReadDeadline(time.Now().Add(wsPongWait))
	ws.SetPongHandler(func(string) error {
		_ = ws.SetReadDeadline(time.Now().Add(wsPongWait))
		return nil
	})
	ws.SetPingHandler(func(appData string) error {
		_ = ws.SetReadDeadline(time.Now().Add(wsPongWait))
		return ws.WriteControl(websocket.PongMessage, []byte(appData), time.Now().Add(wsWriteWait))
	})

	writer := &wsSafeWriter{ws: ws}
	connCtx, connCancel := context.WithCancel(ctx)
	defer connCancel()

	// Close websocket cleanly on parent context cancellation.
	go func() {
		<-connCtx.Done()
		_ = ws.Close()
	}()

	// Periodic ping keepalive.
	go func() {
		ticker := time.NewTicker(wsPingInterval)
		defer ticker.Stop()
		for {
			select {
			case <-connCtx.Done():
				return
			case <-ticker.C:
				if err := writer.writePing(); err != nil {
					connCancel()
					return
				}
			}
		}
	}()

	rpcSem := make(chan struct{}, maxConcurrentRPC)

	for {
		mt, raw, err := ws.ReadMessage()
		if err != nil {
			if closeErr, ok := err.(*websocket.CloseError); ok && (closeErr.Code == 4001 || closeErr.Code == 4003) {
				return fmt.Errorf("%w: ws close %d", ErrAuthRevoked, closeErr.Code)
			}
			return err
		}
		_ = ws.SetReadDeadline(time.Now().Add(wsPongWait))
		if mt != websocket.TextMessage && mt != websocket.BinaryMessage {
			continue
		}

		var req rpcRequest
		if err := json.Unmarshal(raw, &req); err != nil {
			_ = writer.writeJSON(rpcResponse{OK: false, Error: "invalid_cmd_json"})
			continue
		}

		select {
		case rpcSem <- struct{}{}:
		default:
			_ = writer.writeJSON(rpcResponse{ID: req.ID, OK: false, Error: "rpc_concurrency_limit_exceeded"})
			continue
		}

		activeTasks.Add(1)
		go func(r rpcRequest) {
			defer func() {
				<-rpcSem
				activeTasks.Done()
			}()
			resp := dispatchRPC(connCtx, r, store, journal)
			if wErr := writer.writeJSON(resp); wErr != nil {
				log.Printf("[ShopeeVideo] WS write response failed (id=%s action=%s): %v", r.ID, r.Action, wErr)
			}
		}(req)
	}
}

func dispatchRPC(ctx context.Context, cmd rpcRequest, store *media.AssetStore, journal *taskJournal) rpcResponse {
	if cmd.ProtocolVersion < 0 || cmd.ProtocolVersion > maxProtocolVersion {
		return rpcResponse{ID: cmd.ID, OK: false, Error: "unsupported_protocol_version"}
	}
	if cmd.Payload == nil {
		cmd.Payload = map[string]any{}
	}

	useJournal := cmd.MessageID != "" && cmd.Action != "http_proxy" && cmd.Action != "set_concurrency" && cmd.Action != "check_ip" && cmd.Action != "hardware_profile"
	if useJournal {
		prior, outcome, err := journal.beginOrRetry(cmd.MessageID, cmd.Action, func(rec taskRecord) bool {
			return cachedTaskResultValid(store, rec)
		})
		if err != nil {
			return rpcResponse{ID: cmd.ID, OK: false, Error: "task_journal_write_failed"}
		}
		switch outcome {
		case "duplicate":
			return rpcResponse{ID: cmd.ID, OK: true, Error: "duplicate_command", Data: prior.Response}
		case "recovery_required":
			return rpcResponse{ID: cmd.ID, OK: false, Error: "task_recovery_required"}
		}
	}

	ok, errMsg, data := executeRPCAction(ctx, cmd.Action, cmd.Payload, store)
	if useJournal {
		jData := map[string]any{}
		for k, v := range data {
			if cmd.Action == "extract_frame" && k == "image_b64" {
				continue
			}
			jData[k] = v
		}
		if errMsg != "" {
			jData["error"] = errMsg
		}
		status := "FAILED"
		if ok {
			status = "COMPLETED"
		}
		journal.finish(cmd.MessageID, status, jData)
	}
	return rpcResponse{ID: cmd.ID, OK: ok, Error: errMsg, Data: data}
}

func executeRPCAction(ctx context.Context, action string, payload map[string]any, store *media.AssetStore) (bool, string, map[string]any) {
	switch action {
	case "http_proxy":
		select {
		case proxySem <- struct{}{}:
			defer func() { <-proxySem }()
		case <-ctx.Done():
			return false, "cancelled", nil
		}
		raw, err := json.Marshal(payload)
		if err != nil {
			return false, "invalid_http_proxy_payload", nil
		}
		var preq httpProxyRequest
		if err := json.Unmarshal(raw, &preq); err != nil {
			return false, "invalid_http_proxy_payload", nil
		}
		presp, err := executeHTTPProxy(ctx, preq)
		if err != nil {
			return false, err.Error(), nil
		}
		return true, "", map[string]any{
			"status_code": presp.StatusCode,
			"final_url":   presp.FinalURL,
			"headers":     presp.Headers,
			"set_cookies": presp.SetCookies,
			"body_b64":    presp.BodyB64,
			"elapsed_ms":  presp.ElapsedMS,
		}

	case "check_ip":
		res, err := executeCheckIP(ctx)
		if err != nil {
			return false, err.Error(), nil
		}
		return true, "", map[string]any{
			"ip":         res.IP,
			"isp":        res.ISP,
			"country":    res.Country,
			"latency_ms": res.LatencyMS,
		}

	case "hardware_profile":
		refresh, _ := payload["refresh"].(bool)
		prof := media.DetectHardwareProfile(ctx, refresh)
		return true, "", map[string]any{
			"os":                 prof.OS,
			"arch":               prof.Arch,
			"cpu_model":          prof.CPUModel,
			"cpu_cores":          prof.CPUCores,
			"ram_gb":             prof.RAMGB,
			"gpu_name":           prof.GPUName,
			"gpu_vendor":         prof.GPUVendor,
			"gpus":               prof.GPUs,
			"ffmpeg_ok":          prof.FFmpegOK,
			"available_encoders": prof.AvailableEncoders,
			"recommended":        prof.Recommended,
		}

	case "set_concurrency":
		dl := parseOptionalInt(payload, "download")
		mix := parseOptionalInt(payload, "mix")
		up := parseOptionalInt(payload, "upload")
		mediaLimiter.ApplyLimits(dl, mix, up)
		snap := mediaLimiter.Snapshot()
		return true, "", map[string]any{
			"download": snap["download"],
			"mix":      snap["mix"],
			"upload":   snap["upload"],
		}

	case "download":
		if err := mediaLimiter.download.Acquire(ctx); err != nil {
			return false, "cancelled", nil
		}
		defer mediaLimiter.download.Release()
		assetID, _ := payload["asset_id"].(string)
		cdnURL, _ := payload["cdn_url"].(string)
		ttToken, _ := payload["tt_chain_token"].(string)
		res, err := media.DownloadMP4(ctx, store, assetID, cdnURL, ttToken)
		if err != nil {
			return false, err.Error(), nil
		}
		return true, "", map[string]any{
			"asset_id":    res.AssetID,
			"file_size":   res.FileSize,
			"md5":         res.MD5Hex,
			"sha256":      res.SHA256Hex,
			"width":       res.Width,
			"height":      res.Height,
			"duration_ms": res.DurationMS,
		}

	case "mix":
		if err := mediaLimiter.mix.Acquire(ctx); err != nil {
			return false, "cancelled", nil
		}
		defer mediaLimiter.mix.Release()
		srcAsset, _ := payload["src_asset_id"].(string)
		dstAsset, _ := payload["dst_asset_id"].(string)
		if err := media.ValidateAssetID(dstAsset); err != nil {
			return false, err.Error(), nil
		}
		srcPath, _, ok := store.Exists(srcAsset)
		if !ok {
			store.PruneMissingAsset(srcAsset)
			return false, "source_asset_not_found: " + srcAsset, nil
		}
		dstPath := filepath.Join(store.RenderDir(), dstAsset+".mp4")
		var opt media.MixOptions
		if rawOpt, err := json.Marshal(payload["options"]); err == nil {
			_ = json.Unmarshal(rawOpt, &opt)
		}
		mixCtx, mixCancel := context.WithTimeout(ctx, 20*time.Minute)
		defer mixCancel()
		meta, err := media.RunMix(mixCtx, srcPath, dstPath, opt)
		if err != nil {
			return false, err.Error(), nil
		}
		_ = store.Put(dstAsset, dstPath)
		return true, "", map[string]any{
			"asset_id":    dstAsset,
			"file_size":   meta.FileSize,
			"duration_ms": meta.DurationMS,
			"width":       meta.Width,
			"height":      meta.Height,
			"fps":         meta.FPS,
			"md5":         meta.MD5,
			"sha256":      meta.SHA256,
			"encoder":     meta.ResolvedEncoder,
		}

	case "probe":
		assetID, _ := payload["asset_id"].(string)
		p, sz, ok := store.Exists(assetID)
		if !ok {
			return false, "asset_not_found", nil
		}
		probeCtx, probeCancel := context.WithTimeout(ctx, 30*time.Second)
		defer probeCancel()
		meta, _ := media.ProbeVideoMeta(probeCtx, p)
		meta.FileSize = sz
		return true, "", map[string]any{
			"asset_id":    assetID,
			"exists":      true,
			"file_size":   meta.FileSize,
			"width":       meta.Width,
			"height":      meta.Height,
			"duration_ms": meta.DurationMS,
			"fps":         meta.FPS,
			"video_codec": meta.VideoCodec,
			"has_audio":   meta.HasAudio,
		}

	case "check_assets":
		rawIDs, _ := payload["asset_ids"].([]any)
		found := make(map[string]int64)
		for _, r := range rawIDs {
			if id, ok := r.(string); ok {
				if _, sz, ex := store.Exists(id); ex {
					found[id] = sz
				}
			}
		}
		return true, "", map[string]any{"assets": found}

	case "delete_asset":
		assetID, _ := payload["asset_id"].(string)
		if err := store.Delete(assetID); err != nil {
			return false, err.Error(), nil
		}
		return true, "", map[string]any{"deleted": true, "asset_id": assetID}

	case "disk_stats":
		st := store.DiskStats()
		ffOK, ffPath, fpOK := media.CheckFFmpegTools()
		ffInfo := media.FFmpegInstallStatus()
		return true, "", map[string]any{
			"data_dir":             store.RootDir(),
			"media_bytes":          st.MediaBytes,
			"renders_bytes":        st.RendersBytes,
			"thumbs_bytes":         st.ThumbsBytes,
			"total_bytes":          st.TotalBytes,
			"media_count":          st.MediaCount,
			"renders_count":        st.RendersCount,
			"orphan_parts_count":   st.OrphanPartsCount,
			"ffmpeg_ok":            ffOK,
			"ffmpeg_path":          ffPath,
			"ffprobe_ok":           fpOK,
			"ffmpeg_installing":    ffInfo.Installing,
			"ffmpeg_bin_dir":       ffInfo.BinDir,
			"ffmpeg_install_error": ffInfo.LastError,
		}

	case "install_ffmpeg":
		if err := media.EnsureFFmpegInstalled(ctx); err != nil {
			return false, err.Error(), nil
		}
		info := media.FFmpegInstallStatus()
		return true, "", map[string]any{
			"ready":        info.Ready,
			"bin_dir":      info.BinDir,
			"ffmpeg_path":  info.FFmpegPath,
			"ffprobe_path": info.FFprobePath,
		}

	case "cleanup_storage":
		retDays := 0
		if v, ok := payload["retention_days"].(float64); ok {
			retDays = int(v)
		}
		cleanParts := true
		if v, ok := payload["clean_parts"].(bool); ok {
			cleanParts = v
		}
		protectedSet := make(map[string]bool)
		switch rawProt := payload["protected_asset_ids"].(type) {
		case []any:
			for _, item := range rawProt {
				if id, ok := item.(string); ok {
					id = strings.TrimSpace(id)
					if id != "" {
						protectedSet[id] = true
					}
				}
			}
		case []string:
			for _, id := range rawProt {
				id = strings.TrimSpace(id)
				if id != "" {
					protectedSet[id] = true
				}
			}
		}
		res := store.CleanupWithProtection(retDays, cleanParts, protectedSet)
		removedIDs := res.RemovedAssetIDs
		if removedIDs == nil {
			removedIDs = []string{}
		}
		return true, "", map[string]any{
			"parts_removed":     res.PartsRemoved,
			"renders_removed":   res.RendersRemoved,
			"freed_bytes":       res.FreedBytes,
			"removed_asset_ids": removedIDs,
		}

	case "extract_frame":
		assetID, _ := payload["asset_id"].(string)
		sec, _ := payload["sec"].(float64)
		if math.IsNaN(sec) || math.IsInf(sec, 0) {
			return false, "invalid_time_param", nil
		}
		srcPath, _, ok := store.Exists(assetID)
		if !ok {
			store.PruneMissingAsset(assetID)
			return false, "asset_not_found", nil
		}
		select {
		case extractFrameSem <- struct{}{}:
			defer func() { <-extractFrameSem }()
		case <-ctx.Done():
			return false, "cancelled", nil
		}
		tmpF, err := os.CreateTemp(store.ThumbDir(), assetID+"_rpc_frame_*.jpg")
		if err != nil {
			return false, err.Error(), nil
		}
		tmpJPG := tmpF.Name()
		_ = tmpF.Close()
		defer os.Remove(tmpJPG)
		frameCtx, frameCancel := context.WithTimeout(ctx, 30*time.Second)
		defer frameCancel()
		if err := media.ExtractFrameJPEG(frameCtx, srcPath, sec, tmpJPG); err != nil {
			return false, err.Error(), nil
		}
		raw, err := os.ReadFile(tmpJPG)
		if err != nil {
			return false, err.Error(), nil
		}
		return true, "", map[string]any{
			"image_b64": base64.StdEncoding.EncodeToString(raw),
		}

	case "upload_cdn":
		if err := mediaLimiter.upload.Acquire(ctx); err != nil {
			return false, "cancelled", nil
		}
		defer mediaLimiter.upload.Release()
		uploadCtx, uploadCancel := context.WithTimeout(ctx, 15*time.Minute)
		defer uploadCancel()

		assetID, _ := payload["local_asset_id"].(string)
		if err := media.ValidateAssetID(assetID); err != nil {
			return false, err.Error(), nil
		}
		s3URL, _ := payload["s3_url"].(string)
		ak, _ := payload["access_key"].(string)
		sk, _ := payload["secret_key"].(string)
		s3VideoURL, _ := payload["s3_video_url"].(string)
		wsURL, _ := payload["wangsu_url"].(string)
		wsToken, _ := payload["wangsu_token"].(string)
		wsVideoURL, _ := payload["wangsu_video_url"].(string)
		vid, _ := payload["vid"].(string)
		cookie, _ := payload["cookie"].(string)
		egressMode, _ := payload["egress_mode"].(string)
		proxyURL, _ := payload["proxy_url"].(string)
		deviceID, _ := payload["device_id"].(string)
		deviceModel, _ := payload["device_model"].(string)
		sdkVer, _ := payload["sdk"].(string)
		var sliceSize int64 = 1048576
		if sf, ok := payload["slice_size"].(float64); ok && sf > 0 {
			sliceSize = int64(sf)
		}

		srcPath, _, ok := store.Exists(assetID)
		if !ok {
			store.PruneMissingAsset(assetID)
			return false, "local_asset_not_found: " + assetID, nil
		}
		mutFile, err := os.CreateTemp(store.RenderDir(), assetID+"_pub_*.mp4")
		if err != nil {
			return false, "create_temp_pub: " + err.Error(), nil
		}
		mutatedPath := mutFile.Name()
		_ = mutFile.Close()
		defer os.Remove(mutatedPath)

		md5Hex, fsize, err := media.MutateMP4FreeBox(srcPath, mutatedPath)
		if err != nil {
			return false, "mutate_mp4: " + err.Error(), nil
		}

		cdnOpts := uploader.CDNUploadOpts{
			EgressMode: egressMode,
			ProxyURL:   proxyURL,
		}
		activeServiceID := ""
		finalVideoURL := ""
		var lastErr error
		if s3URL != "" && ak != "" && sk != "" {
			if err := uploader.UploadS3SigV4WithOpts(uploadCtx, s3URL, ak, sk, "us-east-1", mutatedPath, sliceSize, cdnOpts); err == nil {
				activeServiceID = "shopeeuss"
				finalVideoURL = s3VideoURL
			} else {
				lastErr = err
			}
		}
		if activeServiceID == "" && wsURL != "" && wsToken != "" {
			if err := uploader.UploadWangsuFallback(uploadCtx, wsURL, wsToken, vid, mutatedPath, cdnOpts); err == nil {
				activeServiceID = "wscloud"
				finalVideoURL = wsVideoURL
			} else {
				lastErr = err
			}
		}
		if activeServiceID == "" {
			errMsg := "no valid CDN upload credentials"
			if lastErr != nil {
				errMsg = lastErr.Error()
			}
			return false, "cdn_upload_failed: " + errMsg, nil
		}

		meta, _ := media.ProbeVideoMeta(uploadCtx, mutatedPath)
		var coverURL, coverErrStr string
		if covFile, cErr := os.CreateTemp(store.RenderDir(), assetID+"_cover_*.jpg"); cErr == nil {
			coverJPG := covFile.Name()
			_ = covFile.Close()
			defer os.Remove(coverJPG)
			var extErr error
			if sec, ok := payload["cover_time_sec"].(float64); ok && !math.IsNaN(sec) && !math.IsInf(sec, 0) && sec >= 0 {
				extErr = media.ExtractFrameJPEG(uploadCtx, mutatedPath, sec, coverJPG)
			} else {
				extErr = media.ExtractCoverJPEG(uploadCtx, mutatedPath, coverJPG)
			}
			if extErr != nil {
				coverErrStr = extErr.Error()
				log.Printf("[ShopeeVideo] Cảnh báo tách ảnh bìa thất bại (%s): %v", assetID, extErr)
			} else if cu, err := uploader.UploadCoverImage(uploadCtx, "", cookie, coverJPG, uploader.CoverUploadOpts{
				EgressMode:  egressMode,
				ProxyURL:    proxyURL,
				DeviceID:    deviceID,
				DeviceModel: deviceModel,
				SDK:         sdkVer,
			}); err != nil {
				coverErrStr = err.Error()
				log.Printf("[ShopeeVideo] Cảnh báo tải ảnh bìa lên Shopee thất bại (%s): %v", assetID, err)
			} else {
				coverURL = cu
			}
		}
		return true, "", map[string]any{
			"serviceid":   activeServiceID,
			"vid":         vid,
			"video_url":   finalVideoURL,
			"cover_url":   coverURL,
			"cover_error": coverErrStr,
			"md5":         md5Hex,
			"file_size":   fsize,
			"duration_ms": meta.DurationMS,
			"width":       meta.Width,
			"height":      meta.Height,
			"fps":         meta.FPS,
			"vbitrate":    meta.VBitrate,
			"abitrate":    meta.ABitrate,
		}

	default:
		return false, "unknown_action: " + action, nil
	}
}

func cachedTaskResultValid(store *media.AssetStore, rec taskRecord) bool {
	if rec.Status != "COMPLETED" {
		return false
	}
	switch rec.Action {
	case "download", "mix", "probe":
		if store == nil {
			return false
		}
		assetID, _ := rec.Response["asset_id"].(string)
		_, _, ok := store.Exists(assetID)
		return ok
	case "extract_frame":
		return false
	default:
		return true
	}
}

func safeToRecreateLocalArtifact(action string) bool {
	return action == "download" || action == "mix" || action == "probe" || action == "extract_frame"
}
