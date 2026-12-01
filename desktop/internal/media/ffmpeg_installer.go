package media

import (
	"archive/zip"
	"context"
	"crypto/sha256"
	"crypto/subtle"
	"encoding/hex"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"

	"svs/desktop/internal/config"
)

type ffmpegDownloadSource struct {
	URL    string
	SHA256 string // required 64-char lowercase hex SHA-256 checksum
}

var (
	ffmpegStateMu    sync.RWMutex
	ffmpegInstallMu  sync.Mutex
	ffmpegBinDir     string
	ffmpegInstalling bool
	ffmpegInstallErr string

	// Optional build-time pinned release (can be injected via -ldflags with a real verified hash).
	PinnedFFmpegZipURL string
	PinnedFFmpegSHA256 string

	// Overridable in unit tests only.
	ffmpegDownloadSources      []ffmpegDownloadSource
	allowInsecureFFmpegTestURL = false
	maxFFmpegZipBytes int64    = 512 << 20
)

var allowedFFmpegDownloadHosts = []string{
	"www.gyan.dev",
	"gyan.dev",
	"github.com",
	"objects.githubusercontent.com",
	"release-assets.githubusercontent.com",
	"codeload.github.com",
}

// FFmpegInstallInfo reports the current runtime status of the managed FFmpeg/FFprobe binaries.
type FFmpegInstallInfo struct {
	Installing  bool   `json:"installing"`
	Ready       bool   `json:"ready"`
	BinDir      string `json:"bin_dir"`
	FFmpegPath  string `json:"ffmpeg_path"`
	FFprobePath string `json:"ffprobe_path"`
	LastError   string `json:"last_error,omitempty"`
}

// SetFFmpegBinDir sets the managed directory where ShopeeVideo.exe stores auto-installed
// ffmpeg.exe and ffprobe.exe (typically `<AssetStore.RootDir()>/bin`).
func SetFFmpegBinDir(dir string) {
	clean := strings.TrimSpace(dir)
	ffmpegStateMu.Lock()
	ffmpegBinDir = clean
	ffmpegStateMu.Unlock()
	if clean != "" {
		prependToProcessPATH(clean)
	}
}

func getFFmpegBinDir() string {
	ffmpegStateMu.RLock()
	dir := ffmpegBinDir
	ffmpegStateMu.RUnlock()
	if dir != "" {
		return dir
	}
	return filepath.Join(config.DefaultDataDir(), "bin")
}

func binaryFileName(base string) string {
	if runtime.GOOS == "windows" {
		return base + ".exe"
	}
	return base
}

func isRegularNonEmptyFile(p string) bool {
	st, err := os.Stat(p)
	return err == nil && !st.IsDir() && st.Size() > 0
}

// ResolveFFmpegPath locates ffmpeg in managed bin dir, next to ShopeeVideo.exe, or system PATH.
func ResolveFFmpegPath() string {
	return resolveBinaryPath("ffmpeg")
}

// ResolveFFprobePath locates ffprobe in managed bin dir, next to ShopeeVideo.exe, or system PATH.
func ResolveFFprobePath() string {
	return resolveBinaryPath("ffprobe")
}

func resolveBinaryPath(name string) string {
	exeName := binaryFileName(name)

	// 1. Managed ShopeeVideo bin directory (`%LOCALAPPDATA%\ShopeeVideo\bin`)
	if dir := getFFmpegBinDir(); dir != "" {
		cand := filepath.Join(dir, exeName)
		if isRegularNonEmptyFile(cand) {
			return cand
		}
	}

	// 2. Next to the running ShopeeVideo.exe (or `<exeDir>/bin`)
	if selfExe, err := os.Executable(); err == nil {
		selfDir := filepath.Dir(selfExe)
		for _, cand := range []string{
			filepath.Join(selfDir, "bin", exeName),
			filepath.Join(selfDir, exeName),
		} {
			if isRegularNonEmptyFile(cand) {
				return cand
			}
		}
	}

	// 3. System PATH
	if p, err := exec.LookPath(name); err == nil && p != "" {
		return p
	}
	return ""
}

// FFmpegInstallStatus returns a snapshot of the auto-installer and resolved binaries.
func FFmpegInstallStatus() FFmpegInstallInfo {
	ff := ResolveFFmpegPath()
	fp := ResolveFFprobePath()
	ffmpegStateMu.RLock()
	inst := ffmpegInstalling
	lastErr := ffmpegInstallErr
	ffmpegStateMu.RUnlock()
	return FFmpegInstallInfo{
		Installing:  inst,
		Ready:       ff != "" && fp != "",
		BinDir:      getFFmpegBinDir(),
		FFmpegPath:  ff,
		FFprobePath: fp,
		LastError:   lastErr,
	}
}

func prependToProcessPATH(dir string) {
	if dir == "" {
		return
	}
	cur := os.Getenv("PATH")
	sep := string(os.PathListSeparator)
	for _, part := range strings.Split(cur, sep) {
		if strings.EqualFold(strings.TrimSpace(part), dir) {
			return
		}
	}
	if cur == "" {
		_ = os.Setenv("PATH", dir)
	} else {
		_ = os.Setenv("PATH", dir+sep+cur)
	}
}

func normalizeSHA256Hex(raw string) (string, bool) {
	s := strings.ToLower(strings.TrimSpace(raw))
	if len(s) != 64 {
		return "", false
	}
	if _, err := hex.DecodeString(s); err != nil {
		return "", false
	}
	return s, true
}

func validateFFmpegDownloadURL(raw string) (*url.URL, error) {
	u, err := url.Parse(strings.TrimSpace(raw))
	if err != nil || u.Hostname() == "" {
		return nil, fmt.Errorf("invalid ffmpeg download URL")
	}
	host := strings.ToLower(strings.TrimSuffix(u.Hostname(), "."))
	if allowInsecureFFmpegTestURL && (host == "127.0.0.1" || host == "localhost") {
		return u, nil
	}
	if !strings.EqualFold(u.Scheme, "https") {
		return nil, fmt.Errorf("ffmpeg download URL must use https")
	}
	for _, allowed := range allowedFFmpegDownloadHosts {
		if host == allowed {
			return u, nil
		}
	}
	return nil, fmt.Errorf("ffmpeg download host %q not in allowlist", host)
}

func resolveFFmpegDownloadSources() ([]ffmpegDownloadSource, error) {
	envURL := strings.TrimSpace(os.Getenv("SVS_FFMPEG_ZIP_URL"))
	envSHA := strings.TrimSpace(os.Getenv("SVS_FFMPEG_SHA256"))
	if envURL != "" || envSHA != "" {
		if envURL == "" {
			return nil, fmt.Errorf("ffmpeg_checksum_required: SVS_FFMPEG_ZIP_URL is empty")
		}
		normSHA, ok := normalizeSHA256Hex(envSHA)
		if !ok {
			return nil, fmt.Errorf("ffmpeg_checksum_required: SVS_FFMPEG_SHA256 must be a valid 64-char hex SHA-256")
		}
		return []ffmpegDownloadSource{{URL: envURL, SHA256: normSHA}}, nil
	}

	if len(ffmpegDownloadSources) > 0 {
		out := make([]ffmpegDownloadSource, 0, len(ffmpegDownloadSources))
		for _, src := range ffmpegDownloadSources {
			u := strings.TrimSpace(src.URL)
			normSHA, ok := normalizeSHA256Hex(src.SHA256)
			if u == "" || !ok {
				return nil, fmt.Errorf("ffmpeg_checksum_required: configured FFmpeg source lacks valid SHA-256")
			}
			out = append(out, ffmpegDownloadSource{URL: u, SHA256: normSHA})
		}
		return out, nil
	}

	if strings.TrimSpace(PinnedFFmpegZipURL) != "" {
		normSHA, ok := normalizeSHA256Hex(PinnedFFmpegSHA256)
		if !ok {
			return nil, fmt.Errorf("ffmpeg_checksum_required: pinned FFmpeg build lacks valid SHA-256")
		}
		return []ffmpegDownloadSource{{URL: strings.TrimSpace(PinnedFFmpegZipURL), SHA256: normSHA}}, nil
	}

	return nil, fmt.Errorf("ffmpeg_checksum_required: chưa cấu hình nguồn FFmpeg có mã kiểm tra SHA-256 hợp lệ (thiết lập SVS_FFMPEG_ZIP_URL + SVS_FFMPEG_SHA256 hoặc cài sẵn ffmpeg.exe & ffprobe.exe trong PATH/bin)")
}

// EnsureFFmpegInstalled ensures both ffmpeg and ffprobe are available on the PC.
// Any remote download MUST provide and pass strict SHA-256 checksum verification
// before extraction or execution.
func EnsureFFmpegInstalled(ctx context.Context) error {
	if ResolveFFmpegPath() != "" && ResolveFFprobePath() != "" {
		prependToProcessPATH(getFFmpegBinDir())
		return nil
	}

	ffmpegInstallMu.Lock()
	defer ffmpegInstallMu.Unlock()

	// Re-check after acquiring lock in case another goroutine finished installing.
	if ResolveFFmpegPath() != "" && ResolveFFprobePath() != "" {
		prependToProcessPATH(getFFmpegBinDir())
		return nil
	}

	if runtime.GOOS != "windows" {
		err := fmt.Errorf("ffmpeg/ffprobe chưa được cài trên hệ thống (%s); hãy cài qua trình quản lý gói (apt/brew)", runtime.GOOS)
		setInstallErr(err)
		return err
	}

	sources, err := resolveFFmpegDownloadSources()
	if err != nil {
		setInstallErr(err)
		return err
	}

	ffmpegStateMu.Lock()
	ffmpegInstalling = true
	ffmpegInstallErr = ""
	ffmpegStateMu.Unlock()
	defer func() {
		ffmpegStateMu.Lock()
		ffmpegInstalling = false
		ffmpegStateMu.Unlock()
	}()

	binDir := getFFmpegBinDir()
	if err := os.MkdirAll(binDir, 0o700); err != nil {
		setInstallErr(err)
		return fmt.Errorf("không tạo được thư mục cài FFmpeg (%s): %w", binDir, err)
	}

	tmpZip, err := os.CreateTemp(binDir, "ffmpeg_download_*.zip")
	if err != nil {
		setInstallErr(err)
		return err
	}
	tmpZipPath := tmpZip.Name()
	_ = tmpZip.Close()
	defer os.Remove(tmpZipPath)

	var lastErr error
	downloaded := false
	for _, src := range sources {
		if ctx.Err() != nil {
			lastErr = ctx.Err()
			break
		}
		if err := downloadFileWithAllowlistAndSHA256(ctx, src.URL, src.SHA256, tmpZipPath); err != nil {
			_ = os.Remove(tmpZipPath)
			lastErr = err
			continue
		}
		downloaded = true
		break
	}
	if !downloaded {
		if lastErr == nil {
			lastErr = fmt.Errorf("không tải được gói FFmpeg")
		}
		setInstallErr(lastErr)
		return fmt.Errorf("tự cài FFmpeg thất bại: %w", lastErr)
	}

	if err := extractFFmpegBinariesFromZip(tmpZipPath, binDir); err != nil {
		setInstallErr(err)
		return fmt.Errorf("giải nén FFmpeg thất bại: %w", err)
	}

	// Verify both extracted binaries actually execute `-version` cleanly (skip only in mock-binary unit tests).
	if !allowInsecureFFmpegTestURL {
		for _, tool := range []string{"ffmpeg", "ffprobe"} {
			p := filepath.Join(binDir, binaryFileName(tool))
			vCtx, cancel := context.WithTimeout(ctx, 15*time.Second)
			cmd := exec.CommandContext(vCtx, p, "-version")
			applyHiddenProcess(cmd)
			out, vErr := cmd.CombinedOutput()
			cancel()
			if vErr != nil {
				_ = os.Remove(p)
				err := fmt.Errorf("xác minh %s -version thất bại: %w (%s)", tool, vErr, strings.TrimSpace(string(out)))
				setInstallErr(err)
				return err
			}
		}
	}

	prependToProcessPATH(binDir)
	return nil
}

func setInstallErr(err error) {
	if err == nil {
		return
	}
	ffmpegStateMu.Lock()
	ffmpegInstallErr = err.Error()
	ffmpegStateMu.Unlock()
}

func downloadFileWithAllowlistAndSHA256(ctx context.Context, rawURL, expectedSHA256, dstPath string) error {
	normExpected, ok := normalizeSHA256Hex(expectedSHA256)
	if !ok {
		return fmt.Errorf("ffmpeg_checksum_required: missing or invalid expected SHA-256")
	}
	if _, err := validateFFmpegDownloadURL(rawURL); err != nil {
		return err
	}
	client := &http.Client{
		Timeout: 10 * time.Minute,
		CheckRedirect: func(req *http.Request, via []*http.Request) error {
			if len(via) >= 8 {
				return fmt.Errorf("too many redirects")
			}
			_, err := validateFFmpegDownloadURL(req.URL.String())
			return err
		},
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return err
	}
	req.Header.Set("User-Agent", "ShopeeVideoStudio-Desktop/2.0")
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return fmt.Errorf("HTTP %d từ %s", resp.StatusCode, rawURL)
	}
	f, err := os.OpenFile(dstPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o600)
	if err != nil {
		return err
	}
	maxBytes := maxFFmpegZipBytes
	if maxBytes <= 0 {
		maxBytes = 512 << 20
	}
	hasher := sha256.New()
	n, copyErr := io.Copy(io.MultiWriter(f, hasher), io.LimitReader(resp.Body, maxBytes+1))
	closeErr := f.Close()
	if copyErr != nil {
		_ = os.Remove(dstPath)
		return copyErr
	}
	if closeErr != nil {
		_ = os.Remove(dstPath)
		return closeErr
	}
	if n > maxBytes {
		_ = os.Remove(dstPath)
		return fmt.Errorf("ffmpeg_download_too_large: download exceeded limit (%d bytes)", maxBytes)
	}
	actualHex := hex.EncodeToString(hasher.Sum(nil))
	if subtle.ConstantTimeCompare([]byte(actualHex), []byte(normExpected)) != 1 {
		_ = os.Remove(dstPath)
		return fmt.Errorf("ffmpeg_checksum_mismatch: expected %s got %s", normExpected, actualHex)
	}
	return nil
}

// extractFFmpegBinariesFromZip extracts only `ffmpeg.exe` and `ffprobe.exe` (or `ffmpeg`/`ffprobe`)
// from the downloaded archive into binDir using atomic `.tmp` -> rename.
func extractFFmpegBinariesFromZip(zipPath, binDir string) error {
	zr, err := zip.OpenReader(zipPath)
	if err != nil {
		return err
	}
	defer zr.Close()

	wantFFmpeg := strings.ToLower(binaryFileName("ffmpeg"))
	wantFFprobe := strings.ToLower(binaryFileName("ffprobe"))
	found := map[string]bool{}
	const maxSingleBinaryBytes = 250 << 20

	for _, f := range zr.File {
		if f.FileInfo().IsDir() {
			continue
		}
		base := strings.ToLower(filepath.Base(f.Name))
		if base != wantFFmpeg && base != wantFFprobe {
			continue
		}
		if found[base] {
			continue
		}
		rc, err := f.Open()
		if err != nil {
			return err
		}
		targetPath := filepath.Join(binDir, base)
		tmpPath := targetPath + ".tmp"
		out, err := os.OpenFile(tmpPath, os.O_CREATE|os.O_WRONLY|os.O_TRUNC, 0o755)
		if err != nil {
			_ = rc.Close()
			return err
		}
		n, copyErr := io.Copy(out, io.LimitReader(rc, maxSingleBinaryBytes+1))
		closeErr := out.Close()
		_ = rc.Close()
		if copyErr != nil {
			_ = os.Remove(tmpPath)
			return copyErr
		}
		if closeErr != nil {
			_ = os.Remove(tmpPath)
			return closeErr
		}
		if n > maxSingleBinaryBytes {
			_ = os.Remove(tmpPath)
			return fmt.Errorf("ffmpeg_download_too_large: extracted binary %s exceeds %d bytes", base, maxSingleBinaryBytes)
		}
		if err := os.Rename(tmpPath, targetPath); err != nil {
			_ = os.Remove(tmpPath)
			return err
		}
		found[base] = true
		if found[wantFFmpeg] && found[wantFFprobe] {
			break
		}
	}

	if !found[wantFFmpeg] || !found[wantFFprobe] {
		return fmt.Errorf("gói zip thiếu binary cần thiết (ffmpeg=%v, ffprobe=%v)", found[wantFFmpeg], found[wantFFprobe])
	}
	return nil
}

func resolveOrInstallTool(ctx context.Context, tool string) (string, error) {
	if p := resolveBinaryPath(tool); p != "" {
		return p, nil
	}
	if err := EnsureFFmpegInstalled(ctx); err != nil {
		return "", err
	}
	if p := resolveBinaryPath(tool); p != "" {
		return p, nil
	}
	return "", fmt.Errorf("không tìm thấy %s sau khi tự cài đặt", tool)
}
