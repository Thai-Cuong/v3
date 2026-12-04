package tunnel

import (
	"context"
	"encoding/json"
	"errors"
	"fmt"
	"log"
	"math/rand"
	"net"
	"net/http"
	"net/url"
	"strings"
	"sync"
	"time"

	"github.com/gorilla/websocket"

	"svs/desktop/internal/config"
	"svs/desktop/internal/media"
	"svs/desktop/internal/netguard"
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
	proxySem     = make(chan struct{}, 64)
	mediaLimiter = newConcurrencyLimiter()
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

func isAllowedTarget(addr string) (host string, port string, ok bool) {
	h, p, err := net.SplitHostPort(strings.TrimSpace(addr))
	if err != nil || h == "" {
		return "", "", false
	}
	if p != "443" && p != "80" {
		return "", "", false
	}
	hl := strings.TrimRight(strings.ToLower(h), ".")
	if hl == "" || netguard.IsNonStandardNumericIP(hl) {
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
	return netguard.IsBlockedIP(ip)
}

// safeDialAllowedTarget enforces BOTH domain+port allowlist AND post-DNS + Dialer.Control public IP checks
// (preventing DNS-rebinding SSRF into the user's home LAN / 127.0.0.1 / 192.168.x.x / 169.254.x.x).
func safeDialAllowedTarget(ctx context.Context, addr string) (net.Conn, error) {
	host, port, ok := isAllowedTarget(addr)
	if !ok {
		return nil, fmt.Errorf("domain_or_port_not_allowed")
	}
	conn, err := netguard.SafeDialContext(ctx, "tcp", net.JoinHostPort(host, port))
	if err != nil {
		if errors.Is(err, netguard.ErrPrivateIPBlocked) {
			return nil, fmt.Errorf("private_ip_blocked")
		}
		if strings.Contains(err.Error(), "dns lookup failed") {
			return nil, fmt.Errorf("dns_lookup_failed")
		}
		return nil, err
	}
	return conn, nil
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
