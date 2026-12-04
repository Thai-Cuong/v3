package config

import (
	"encoding/json"
	"fmt"
	"log"
	"net"
	"net/url"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"time"

	"github.com/google/uuid"
)

const AppVersion = "3.0.0"

// DefaultServerURL is the default cloud API origin; overridable at build time via:
//
//	go build -ldflags "-X svs/desktop/internal/config.DefaultServerURL=https://your-domain.com"
var DefaultServerURL = "https://shopeevideo.duckdns.org"

// TrustedServerHostsOverride allows build-time injection of additional production
// HTTPS server hostnames (comma-separated), e.g.:
//
//	go build -ldflags "-X svs/desktop/internal/config.TrustedServerHostsOverride=svs.example.com,api.example.com"
var TrustedServerHostsOverride = ""

var trustedServerHosts = []string{
	"shopeevideo.duckdns.org",
	"shopeevideo.songgonnhe.com",
}

func normalizeTrustedHostEntry(raw string) (string, bool) {
	entry := strings.TrimSpace(raw)
	if entry == "" {
		return "", false
	}
	if strings.Contains(entry, "://") {
		u, err := url.Parse(entry)
		if err != nil || !strings.EqualFold(u.Scheme, "https") || u.User != nil || u.Host == "" {
			return "", false
		}
		if u.Path != "" && u.Path != "/" {
			return "", false
		}
		entry = u.Hostname()
	} else if strings.ContainsAny(entry, "/\\@:?#* \t\r\n") {
		return "", false
	}
	host := strings.TrimRight(strings.ToLower(strings.TrimSpace(entry)), ".")
	if host == "" || host == "localhost" || !strings.Contains(host, ".") || net.ParseIP(host) != nil {
		return "", false
	}
	for _, r := range host {
		if !((r >= 'a' && r <= 'z') || (r >= '0' && r <= '9') || r == '-' || r == '.') {
			return "", false
		}
	}
	if strings.HasPrefix(host, ".") || strings.HasPrefix(host, "-") || strings.HasSuffix(host, "-") || strings.Contains(host, "..") {
		return "", false
	}
	return host, true
}

// TrustedServerHosts returns the deduplicated list of trusted production HTTPS server hostnames,
// combining built-in defaults, build-time `-ldflags` TrustedServerHostsOverride, and optional
// runtime SVS_TRUSTED_SERVER_HOSTS env overrides.
func TrustedServerHosts() []string {
	seen := make(map[string]struct{}, len(trustedServerHosts)+4)
	out := make([]string, 0, len(trustedServerHosts)+4)
	addRaw := func(raw string) {
		if h, ok := normalizeTrustedHostEntry(raw); ok {
			if _, exists := seen[h]; !exists {
				seen[h] = struct{}{}
				out = append(out, h)
			}
		}
	}
	for _, h := range trustedServerHosts {
		addRaw(h)
	}
	addRaw(DefaultServerURL)
	for _, src := range []string{TrustedServerHostsOverride, os.Getenv("SVS_TRUSTED_SERVER_HOSTS")} {
		for _, part := range strings.FieldsFunc(src, func(r rune) bool {
			return r == ',' || r == ';' || r == ' ' || r == '\t' || r == '\n' || r == '\r'
		}) {
			addRaw(part)
		}
	}
	return out
}

// Store holds persisted desktop companion configuration.
// On Windows, DeviceToken is encrypted via Windows DPAPI into `device_token_enc` on disk.
type Store struct {
	ServerURL   string `json:"server_url"`
	WebURL      string `json:"web_url,omitempty"`
	MachineID   string `json:"machine_id"`
	DeviceToken string `json:"-"`
	UserID      string `json:"user_id,omitempty"`
	DataDir     string `json:"data_dir,omitempty"`

	path string
}

type storeDisk struct {
	ServerURL      string `json:"server_url"`
	WebURL         string `json:"web_url,omitempty"`
	MachineID      string `json:"machine_id"`
	DeviceToken    string `json:"device_token,omitempty"`
	DeviceTokenEnc string `json:"device_token_enc,omitempty"`
	UserID         string `json:"user_id,omitempty"`
	DataDir        string `json:"data_dir,omitempty"`
}

// NormalizeHTTPURL validates and normalizes an http/https origin URL (trimming any trailing slash).
func NormalizeHTTPURL(raw string) (string, bool) {
	s := strings.TrimRight(strings.TrimSpace(raw), "/")
	if s == "" {
		return "", false
	}
	u, err := url.Parse(s)
	if err != nil || u.Host == "" || u.User != nil {
		return "", false
	}
	if (u.Path != "" && u.Path != "/") || u.RawQuery != "" || u.Fragment != "" {
		return "", false
	}
	scheme := strings.ToLower(u.Scheme)
	if scheme != "http" && scheme != "https" {
		return "", false
	}
	return s, true
}

// EffectiveWebURL returns the Studio Website URL distinct from API ServerURL.
// In local dev where ServerURL is http://127.0.0.1:8080 or http://localhost:8080 and WebURL
// has not yet been synced, it maps automatically to http://127.0.0.1:5174 (Vite dev port).
func (s *Store) EffectiveWebURL() string {
	if s == nil {
		return DefaultServerURL
	}
	if w, ok := NormalizeHTTPURL(s.WebURL); ok {
		return w
	}
	srv := strings.TrimRight(strings.TrimSpace(s.ServerURL), "/")
	if srv == "" {
		return DefaultServerURL
	}
	if u, err := url.Parse(srv); err == nil && strings.EqualFold(u.Scheme, "http") {
		host := strings.ToLower(u.Hostname())
		if host == "127.0.0.1" || host == "localhost" {
			switch u.Port() {
			case "8080":
				return "http://127.0.0.1:5174"
			case "8000":
				return "http://127.0.0.1:5176"
			case "8101", "8103":
				return "http://127.0.0.1:5181"
			case "8102":
				return "http://127.0.0.1:5182"
			}
		}
	}
	return srv
}

// DefaultDataDir returns the unified default companion data directory:
// `%LocalAppData%\ShopeeVideoStudio` on Windows, or `<UserCacheDir>/ShopeeVideoStudio` on other OSes.
func DefaultDataDir() string {
	if runtime.GOOS == "windows" {
		if base := strings.TrimSpace(os.Getenv("LOCALAPPDATA")); base != "" {
			return filepath.Join(base, "ShopeeVideoStudio")
		}
	}
	base, err := os.UserCacheDir()
	if err != nil || strings.TrimSpace(base) == "" {
		base = os.TempDir()
	}
	return filepath.Join(base, "ShopeeVideoStudio")
}

// EffectiveDataDir returns the configured DataDir (cleaned) or DefaultDataDir() if unset.
func (s *Store) EffectiveDataDir() string {
	if s != nil {
		if d := strings.TrimSpace(s.DataDir); d != "" {
			return filepath.Clean(d)
		}
	}
	return DefaultDataDir()
}

// IPCInfo stores the active local HTTP listening address and per-boot IPC secret
// so single-instance deep-link handoff reaches the right port even after port fallback.
type IPCInfo struct {
	Secret      string `json:"secret"`
	PreviewAddr string `json:"preview_addr"`
	PID         int    `json:"pid"`
}

// IsDevMode returns true only when compiled with `-tags dev` (AllowLocalDevOrigins=true)
// or when SVS_DEV_MODE is explicitly set to "true"/"1"/"yes".
func IsDevMode() bool {
	if AllowLocalDevOrigins {
		return true
	}
	v := strings.TrimSpace(strings.ToLower(os.Getenv("SVS_DEV_MODE")))
	return v == "true" || v == "1" || v == "yes"
}

func Dir() (string, error) {
	base, err := os.UserConfigDir()
	if err != nil {
		return "", err
	}
	dir := filepath.Join(base, "ShopeeVideo")
	if err := os.MkdirAll(dir, 0o700); err != nil {
		return "", err
	}
	return dir, nil
}

func ConfigPath() (string, error) {
	dir, err := Dir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, "config.json"), nil
}

func IPCSecretPath() (string, error) {
	dir, err := Dir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, "ipc.secret"), nil
}

func IPCInfoPath() (string, error) {
	dir, err := Dir()
	if err != nil {
		return "", err
	}
	return filepath.Join(dir, "ipc.json"), nil
}

func WriteIPCInfo(info IPCInfo) error {
	info.Secret = strings.TrimSpace(info.Secret)
	info.PreviewAddr = strings.TrimSpace(info.PreviewAddr)
	p, err := IPCInfoPath()
	if err != nil {
		return err
	}
	raw, err := json.MarshalIndent(info, "", "  ")
	if err != nil {
		return err
	}
	if err := atomicWriteFile(p, raw, 0o600); err != nil {
		return err
	}
	if info.Secret != "" {
		_ = WriteIPCSecret(info.Secret)
	}
	return nil
}

func ReadIPCInfo() (IPCInfo, bool) {
	var info IPCInfo
	if p, err := IPCInfoPath(); err == nil {
		if raw, rErr := os.ReadFile(p); rErr == nil {
			if json.Unmarshal(raw, &info) == nil {
				info.Secret = strings.TrimSpace(info.Secret)
				info.PreviewAddr = strings.TrimSpace(info.PreviewAddr)
				if info.Secret != "" {
					return info, true
				}
			}
		}
	}
	if sec := ReadIPCSecret(); sec != "" {
		return IPCInfo{Secret: sec}, true
	}
	return IPCInfo{}, false
}

func RemoveIPCInfo() {
	if p, err := IPCInfoPath(); err == nil {
		_ = os.Remove(p)
	}
	RemoveIPCSecret()
}

func WriteIPCSecret(secret string) error {
	p, err := IPCSecretPath()
	if err != nil {
		return err
	}
	return atomicWriteFile(p, []byte(strings.TrimSpace(secret)), 0o600)
}

func ReadIPCSecret() string {
	p, err := IPCSecretPath()
	if err != nil {
		return ""
	}
	raw, err := os.ReadFile(p)
	if err != nil {
		return ""
	}
	return strings.TrimSpace(string(raw))
}

func RemoveIPCSecret() {
	if p, err := IPCSecretPath(); err == nil {
		_ = os.Remove(p)
	}
}

// IsTrustedServerURL prevents untrusted shopeevideo:// deep links or local /pair requests
// from redirecting the desktop companion to an attacker-controlled C2 server.
func IsTrustedServerURL(raw string, existingServerURL string) bool {
	s := strings.TrimRight(strings.TrimSpace(raw), "/")
	if s == "" {
		return false
	}
	u, err := url.Parse(s)
	if err != nil || u.Host == "" || u.User != nil {
		return false
	}
	if (u.Path != "" && u.Path != "/") || u.RawQuery != "" || u.Fragment != "" {
		return false
	}
	scheme := strings.ToLower(u.Scheme)
	host := strings.ToLower(u.Hostname())

	// Allow loopback HTTP/HTTPS ONLY in explicit dev mode (-tags dev or SVS_DEV_MODE=true).
	if IsDevMode() && (host == "127.0.0.1" || host == "localhost") && (scheme == "http" || scheme == "https") {
		return true
	}
	// Production servers MUST use HTTPS and match either the operator's already-configured server
	// (preserving any custom HTTPS port) or a known trusted host on default port 443.
	if scheme != "https" {
		return false
	}
	if cur, err := url.Parse(strings.TrimSpace(existingServerURL)); err == nil && cur.Host != "" {
		if strings.EqualFold(cur.Scheme, u.Scheme) && strings.EqualFold(cur.Host, u.Host) {
			return true
		}
	}
	if port := u.Port(); port != "" && port != "443" {
		return false
	}
	for _, h := range TrustedServerHosts() {
		if host == h {
			return true
		}
	}
	return false
}

// IsTrustedWebURL validates a server-supplied Web UI origin against IsTrustedServerURL,
// and also allows loopback http(s) WebURLs whenever the paired ServerURL itself is loopback.
func IsTrustedWebURL(rawWebURL string, serverURL string) bool {
	if IsTrustedServerURL(rawWebURL, serverURL) {
		return true
	}
	uWeb, err1 := url.Parse(strings.TrimRight(strings.TrimSpace(rawWebURL), "/"))
	uSrv, err2 := url.Parse(strings.TrimRight(strings.TrimSpace(serverURL), "/"))
	if err1 != nil || err2 != nil || uWeb.Host == "" || uWeb.User != nil {
		return false
	}
	if (uWeb.Path != "" && uWeb.Path != "/") || uWeb.RawQuery != "" || uWeb.Fragment != "" {
		return false
	}
	webScheme := strings.ToLower(uWeb.Scheme)
	webHost := strings.ToLower(uWeb.Hostname())
	srvHost := strings.ToLower(uSrv.Hostname())
	isLoopback := func(h string) bool { return h == "127.0.0.1" || h == "localhost" }
	return isLoopback(srvHost) && isLoopback(webHost) && (webScheme == "http" || webScheme == "https")
}

func Load() (*Store, error) {
	p, err := ConfigPath()
	if err != nil {
		return nil, err
	}
	return LoadFrom(p)
}

// LoadFrom reads config JSON from a specific path.
// - If JSON is corrupt, backs it up to `<path>.corrupt.<ts>` and initializes fresh config.
// - If legacy plaintext `device_token` is present on Windows, migrates immediately to DPAPI `device_token_enc`.
func LoadFrom(p string) (*Store, error) {
	if err := os.MkdirAll(filepath.Dir(p), 0o700); err != nil {
		return nil, err
	}
	st := &Store{path: p}
	needsMigrate := false

	raw, err := os.ReadFile(p)
	if err == nil {
		var disk storeDisk
		if uErr := json.Unmarshal(raw, &disk); uErr != nil {
			backupPath := backupCorruptFile(p, raw)
			log.Printf("[ShopeeVideo] Cảnh báo %s bị hỏng JSON (%v). Đã sao lưu sang %s và khởi tạo cấu hình mới.", p, uErr, backupPath)
		} else {
			st.ServerURL = strings.TrimSpace(disk.ServerURL)
			st.WebURL = strings.TrimRight(strings.TrimSpace(disk.WebURL), "/")
			st.MachineID = strings.TrimSpace(disk.MachineID)
			st.UserID = strings.TrimSpace(disk.UserID)
			st.DataDir = strings.TrimSpace(disk.DataDir)

			if strings.TrimSpace(disk.DeviceTokenEnc) != "" {
				plain, dErr := unprotectToken(disk.DeviceTokenEnc)
				if dErr != nil {
					log.Printf("[ShopeeVideo] Cảnh báo không giải mã được device_token_enc: %v", dErr)
				} else {
					st.DeviceToken = plain
				}
			} else if strings.TrimSpace(disk.DeviceToken) != "" {
				st.DeviceToken = strings.TrimSpace(disk.DeviceToken)
				if isDPAPIAvailable() {
					needsMigrate = true
				}
			}
		}
	} else if !os.IsNotExist(err) {
		return nil, err
	}

	if st.MachineID == "" {
		st.MachineID = uuid.NewString()
	}
	if st.ServerURL == "" {
		st.ServerURL = DefaultServerURL
	}
	if needsMigrate {
		if mErr := st.Save(); mErr != nil {
			log.Printf("[ShopeeVideo] Cảnh báo không thể di chuyển device_token sang DPAPI: %v", mErr)
		}
	}
	return st, nil
}

func backupCorruptFile(srcPath string, raw []byte) string {
	ts := time.Now().Format("20060102_150405")
	backupPath := fmt.Sprintf("%s.corrupt.%s", srcPath, ts)
	if _, err := os.Stat(backupPath); err == nil {
		backupPath = fmt.Sprintf("%s.corrupt.%s_%d", srcPath, ts, time.Now().UnixNano())
	}
	if err := os.Rename(srcPath, backupPath); err != nil {
		_ = atomicWriteFile(backupPath, raw, 0o600)
		_ = os.Remove(srcPath)
	}
	return backupPath
}

func (s *Store) Save() error {
	p := s.path
	if p == "" {
		var err error
		p, err = ConfigPath()
		if err != nil {
			return err
		}
	}
	return s.SaveTo(p)
}

func (s *Store) SaveTo(p string) error {
	if err := os.MkdirAll(filepath.Dir(p), 0o700); err != nil {
		return err
	}
	disk := storeDisk{
		ServerURL: strings.TrimSpace(s.ServerURL),
		WebURL:    strings.TrimRight(strings.TrimSpace(s.WebURL), "/"),
		MachineID: strings.TrimSpace(s.MachineID),
		UserID:    strings.TrimSpace(s.UserID),
		DataDir:   strings.TrimSpace(s.DataDir),
	}
	tok := strings.TrimSpace(s.DeviceToken)
	if tok != "" {
		if isDPAPIAvailable() {
			enc, err := protectToken(tok)
			if err != nil {
				return fmt.Errorf("encrypt device token: %w", err)
			}
			disk.DeviceTokenEnc = enc
			disk.DeviceToken = ""
		} else {
			disk.DeviceToken = tok
		}
	}
	raw, err := json.MarshalIndent(disk, "", "  ")
	if err != nil {
		return err
	}
	return atomicWriteFile(p, raw, 0o600)
}

func atomicWriteFile(dst string, data []byte, perm os.FileMode) error {
	dir := filepath.Dir(dst)
	tmp, err := os.CreateTemp(dir, ".tmp_*")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	if _, err := tmp.Write(data); err != nil {
		_ = tmp.Close()
		_ = os.Remove(tmpName)
		return err
	}
	if err := tmp.Sync(); err != nil {
		_ = tmp.Close()
		_ = os.Remove(tmpName)
		return err
	}
	if err := tmp.Close(); err != nil {
		_ = os.Remove(tmpName)
		return err
	}
	_ = os.Chmod(tmpName, perm)
	if err := os.Rename(tmpName, dst); err != nil {
		_ = os.Remove(tmpName)
		return err
	}
	return nil
}
