package app

import (
	"bytes"
	"context"
	"encoding/json"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"time"

	"github.com/google/uuid"

	"svs/desktop/internal/config"
	"svs/desktop/internal/localhttp"
	"svs/desktop/internal/logging"
	"svs/desktop/internal/media"
	"svs/desktop/internal/pairing"
	"svs/desktop/internal/tray"
	"svs/desktop/internal/tunnel"
)

// Options holds CLI flags parsed by cmd/shopeevideo/main.go.
type Options struct {
	PairCode    string
	ServerURL   string
	PreviewAddr string
	RegisterURI bool
	Args        []string
}

func tryForwardPairToRunningInstance(fallbackPreviewAddr, code, serverURL string) bool {
	ipcInfo, ok := config.ReadIPCInfo()
	if !ok || ipcInfo.Secret == "" {
		return false
	}
	targetAddr := ipcInfo.PreviewAddr
	if targetAddr == "" {
		targetAddr = fallbackPreviewAddr
	}
	client := &http.Client{Timeout: 4 * time.Second}
	resp, err := client.Get("http://" + targetAddr + "/health")
	if err != nil {
		return false
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return false
	}
	payload, _ := json.Marshal(map[string]string{
		"code":       code,
		"server_url": serverURL,
	})
	req, err := http.NewRequest(http.MethodPost, "http://"+targetAddr+"/pair", bytes.NewReader(payload))
	if err != nil {
		return false
	}
	req.Header.Set("Content-Type", "application/json")
	req.Header.Set("X-IPC-Secret", ipcInfo.Secret)
	pResp, err := client.Do(req)
	if err != nil {
		return false
	}
	defer pResp.Body.Close()
	return pResp.StatusCode == http.StatusOK
}

func bindPreviewListener(preferredAddr string) (net.Listener, string, error) {
	ln, err := net.Listen("tcp", preferredAddr)
	if err == nil {
		return ln, ln.Addr().String(), nil
	}
	log.Printf("[ShopeeVideo] Cổng %s đang bận (%v), tự động chuyển sang cổng động 127.0.0.1:0...", preferredAddr, err)
	ln, err = net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		return nil, "", err
	}
	return ln, ln.Addr().String(), nil
}

func samePath(a, b string) bool {
	ca := filepath.Clean(strings.TrimSpace(a))
	cb := filepath.Clean(strings.TrimSpace(b))
	if runtime.GOOS == "windows" {
		return strings.EqualFold(ca, cb)
	}
	return ca == cb
}

func verifyWritableDir(dir string) error {
	f, err := os.CreateTemp(dir, ".svs_write_check_*")
	if err != nil {
		return err
	}
	name := f.Name()
	_ = f.Close()
	_ = os.Remove(name)
	return nil
}

// Run executes the ShopeeVideo Desktop Companion lifecycle.
func Run(opts Options) {
	pairCode := opts.PairCode
	previewAddr := opts.PreviewAddr
	if strings.TrimSpace(previewAddr) == "" {
		previewAddr = "127.0.0.1:17890"
	}

	st, err := config.Load()
	if err != nil {
		log.Fatalf("[ShopeeVideo] Lỗi đọc cấu hình: %v", err)
	}
	dataDir := st.EffectiveDataDir()
	logWriter, _, logErr := logging.InitAt(filepath.Join(dataDir, "logs"))
	if logErr != nil {
		log.Printf("[ShopeeVideo] Cảnh báo không khởi tạo được file log xoay vòng tại %s: %v", filepath.Join(dataDir, "logs"), logErr)
	} else if logWriter != nil {
		defer logWriter.Close()
	}
	explicitServer := strings.TrimRight(strings.TrimSpace(opts.ServerURL), "/")
	if explicitServer != "" {
		if norm, ok := config.NormalizeHTTPURL(explicitServer); ok && config.IsTrustedServerURL(norm, st.ServerURL) {
			explicitServer = norm
		} else {
			log.Printf("[ShopeeVideo] Từ chối địa chỉ -server không hợp lệ/không tin cậy: %s", explicitServer)
			explicitServer = ""
		}
	}
	if opts.RegisterURI {
		if err := pairing.RegisterURIScheme(); err != nil {
			log.Printf("[ShopeeVideo] Cảnh báo chưa đăng ký được shopeevideo://: %v", err)
		}
	}

	deepLinkServer := ""
	deepLinkProvided := false
	for _, arg := range opts.Args {
		if code, srv, ok := pairing.ParseDeepLink(arg); ok {
			pairCode = code
			deepLinkServer = srv
			deepLinkProvided = true
		}
	}

	// Single-instance handoff FIRST: if ShopeeVideo.exe is already running (e.g. Local Dev launched
	// with SVS_DEV_MODE=true), forward securely via ipc.json so the running instance validates
	// server trust using its own IsDevMode() and st.ServerURL inside onPair.
	if pairCode != "" {
		fwdSrv := explicitServer
		if fwdSrv == "" {
			fwdSrv = deepLinkServer
		}
		if tryForwardPairToRunningInstance(previewAddr, pairCode, fwdSrv) {
			log.Printf("[ShopeeVideo] Đã chuyển mã ghép nối sang tiến trình ShopeeVideo.exe đang chạy.")
			return
		}
	}

	// Cold-start validation: when no running instance accepted the handoff, enforce server trust locally
	// and abort the entire deep link if `server=` is untrusted.
	if deepLinkProvided && deepLinkServer != "" && !config.IsTrustedServerURL(deepLinkServer, st.ServerURL) {
		log.Printf("[ShopeeVideo] Từ chối toàn bộ deep link có server không tin cậy: %s", deepLinkServer)
		pairCode = ""
		deepLinkServer = ""
	}

	releaseLock, alreadyRunning, lockErr := acquireSingleInstanceLock()
	if lockErr != nil {
		log.Printf("[ShopeeVideo] Cảnh báo khóa single-instance: %v", lockErr)
	} else if alreadyRunning {
		log.Println("[ShopeeVideo] Một tiến trình ShopeeVideo.exe khác đang chạy sẵn trên máy này.")
		return
	} else {
		defer releaseLock()
	}

	if explicitServer != "" {
		st.ServerURL = explicitServer
		_ = st.Save()
	}
	if deepLinkServer != "" {
		st.ServerURL = deepLinkServer
	}

	if pairCode != "" {
		if strings.TrimSpace(st.DeviceToken) != "" && !confirmRePair(st.ServerURL) {
			log.Printf("[ShopeeVideo] Người dùng đã hủy yêu cầu ghép nối lại qua deep link.")
		} else {
			log.Printf("[ShopeeVideo] Đang ghép nối với Server %s...", st.ServerURL)
			if err := pairing.ExchangeCode(st, pairCode); err != nil {
				log.Printf("[ShopeeVideo] Ghép nối thất bại: %v (ứng dụng tiếp tục chạy ở khay hệ thống để chờ ghép nối lại)", err)
			} else {
				log.Printf("[ShopeeVideo] Ghép nối thành công! (MachineID: %s)", st.MachineID)
			}
		}
	}

	assetStore, err := media.OpenAssetStoreAt(dataDir)
	if err != nil {
		log.Fatalf("[ShopeeVideo] Lỗi mở kho media cục bộ tại %s: %v", dataDir, err)
	}
	media.SetFFmpegBinDir(filepath.Join(assetStore.RootDir(), "bin"))

	ctx, stop := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer stop()

	// Managed background Disk GC: restarted cleanly whenever the user switches DataDir.
	var gcMu sync.Mutex
	var gcCancel context.CancelFunc
	var gcDone chan struct{}
	stopDiskGC := func() {
		gcMu.Lock()
		cancel := gcCancel
		done := gcDone
		gcCancel = nil
		gcDone = nil
		gcMu.Unlock()
		if cancel != nil {
			cancel()
		}
		if done != nil {
			<-done
		}
	}
	startDiskGC := func(store *media.AssetStore) {
		if store == nil {
			return
		}
		gcMu.Lock()
		prevCancel := gcCancel
		prevDone := gcDone
		gcCancel = nil
		gcDone = nil
		if prevCancel != nil {
			prevCancel()
		}
		if prevDone != nil {
			<-prevDone
		}
		gCtx, cancel := context.WithCancel(ctx)
		done := make(chan struct{})
		gcCancel = cancel
		gcDone = done
		gcMu.Unlock()

		go func() {
			defer close(done)
			store.StartDiskGCLoop(gCtx, 1*time.Minute, 6*time.Hour, 14*24*time.Hour, media.DefaultDiskGCMaxBytes)
		}()
	}
	defer stopDiskGC()
	startDiskGC(assetStore)

	go func() {
		if ffOK, _, fpOK := media.CheckFFmpegTools(); !ffOK || !fpOK {
			log.Println("[ShopeeVideo] Chưa phát hiện FFmpeg/FFprobe trên máy — kiểm tra nguồn cài đặt đã xác thực SHA-256...")
			if err := media.EnsureFFmpegInstalled(ctx); err != nil {
				log.Printf("[ShopeeVideo] FFmpeg chưa được tự cài: %v", err)
			} else {
				_, ffPath, _ := media.CheckFFmpegTools()
				log.Printf("[ShopeeVideo] Đã cài đặt sẵn FFmpeg & FFprobe tại: %s", ffPath)
			}
		}
	}()

	ln, actualPreviewAddr, err := bindPreviewListener(previewAddr)
	if err != nil {
		log.Fatalf("[ShopeeVideo] Không thể mở cổng xem trước cục bộ: %v", err)
	}

	// Per-boot IPC secret + actual listening address (0600) protects local /pair handoff from cross-origin CSRF
	// and lets new single-instance launches find our fallback port.
	ipcSecret := uuid.NewString() + uuid.NewString()
	if err := config.WriteIPCInfo(config.IPCInfo{
		Secret:      ipcSecret,
		PreviewAddr: actualPreviewAddr,
		PID:         os.Getpid(),
	}); err != nil {
		log.Printf("[ShopeeVideo] Cảnh báo không ghi được ipc.json: %v", err)
	}
	defer config.RemoveIPCInfo()

	// Mutex-guarded runtime state so re-pairing and DataDir switches safely update previewToken, allowedOrigin, and currentStore.
	var stateMu sync.RWMutex
	var dataDirMu sync.Mutex
	currentStore := assetStore
	previewToken := uuid.NewString()
	lastTunnelState := tunnel.StateOffline
	getStore := func() *media.AssetStore {
		stateMu.RLock()
		defer stateMu.RUnlock()
		return currentStore
	}
	getDataDir := func() string {
		stateMu.RLock()
		defer stateMu.RUnlock()
		if currentStore != nil {
			return currentStore.RootDir()
		}
		return st.EffectiveDataDir()
	}
	getPreviewToken := func() string {
		stateMu.RLock()
		defer stateMu.RUnlock()
		return previewToken
	}
	getAllowedOrigin := func() string {
		stateMu.RLock()
		defer stateMu.RUnlock()
		return st.ServerURL
	}
	getAllowedOrigins := func() []string {
		stateMu.RLock()
		defer stateMu.RUnlock()
		srv := strings.TrimSpace(st.ServerURL)
		web := strings.TrimSpace(st.EffectiveWebURL())
		out := make([]string, 0, 2)
		if srv != "" {
			out = append(out, srv)
		}
		if web != "" && web != srv {
			out = append(out, web)
		}
		return out
	}
	getWebURL := func() string {
		stateMu.RLock()
		defer stateMu.RUnlock()
		return st.EffectiveWebURL()
	}

	var trayMgr *tray.Manager

	// Serialized tunnel lifecycle: re-pairing or DataDir changes ALWAYS cancel and wait for <-tunnelDone
	// before spawning the next RunLoop so two taskJournals never race on tasks.json.
	var tunnelMu sync.Mutex
	var tunnelCancel context.CancelFunc
	var tunnelDone chan struct{}

	stopTunnel := func(timeout time.Duration) {
		tunnelMu.Lock()
		cancel := tunnelCancel
		done := tunnelDone
		tunnelCancel = nil
		tunnelDone = nil
		tunnelMu.Unlock()

		if cancel != nil {
			cancel()
		}
		if done != nil {
			if timeout <= 0 {
				<-done
			} else {
				timer := time.NewTimer(timeout)
				defer timer.Stop()
				select {
				case <-done:
				case <-timer.C:
					log.Printf("[ShopeeVideo] Hết thời gian chờ tunnel dừng (%s), tiếp tục tắt ứng dụng.", timeout)
				}
			}
		}
	}

	startTunnel := func() {
		tunnelMu.Lock()
		prevCancel := tunnelCancel
		prevDone := tunnelDone
		tunnelCancel = nil
		tunnelDone = nil
		if prevCancel != nil {
			prevCancel()
		}
		if prevDone != nil {
			// Wait for old RunLoop + taskJournal to finish cleanly before starting new one.
			<-prevDone
		}

		// Snapshot latest config & AssetStore after stopping any previous tunnel to avoid stale state races.
		stateMu.RLock()
		srvURL := st.ServerURL
		devTok := st.DeviceToken
		pTok := previewToken
		store := currentStore
		stateMu.RUnlock()

		if strings.TrimSpace(devTok) == "" {
			tunnelMu.Unlock()
			if trayMgr != nil {
				trayMgr.SetStatus(tray.StatusUnpaired)
			}
			return
		}

		tCtx, cancel := context.WithCancel(ctx)
		done := make(chan struct{})
		tunnelCancel = cancel
		tunnelDone = done
		tunnelMu.Unlock()

		if trayMgr != nil {
			trayMgr.SetStatus(tray.StatusConnecting)
		}
		go func() {
			defer close(done)
			tunnel.RunLoop(tCtx, tunnel.RunConfig{
				ServerURL:    srvURL,
				DeviceToken:  devTok,
				PreviewToken: pTok,
				PreviewAddr:  "http://" + actualPreviewAddr,
				OnWebURL: func(webURL string) {
					norm, ok := config.NormalizeHTTPURL(webURL)
					if !ok || !config.IsTrustedWebURL(norm, srvURL) {
						return
					}
					stateMu.Lock()
					if st.WebURL != norm {
						st.WebURL = norm
						if err := st.Save(); err != nil {
							log.Printf("[ShopeeVideo] Cảnh báo không lưu được web_url=%s: %v", norm, err)
						} else {
							log.Printf("[ShopeeVideo] Đã đồng bộ Web URL từ server: %s", norm)
						}
					}
					stateMu.Unlock()
				},
				OnStateChange: func(cs tunnel.ConnectionState) {
					stateMu.Lock()
					lastTunnelState = cs
					stateMu.Unlock()
					if trayMgr == nil {
						return
					}
					switch cs {
					case tunnel.StateOnline:
						trayMgr.SetStatus(tray.StatusOnline)
					case tunnel.StateOffline:
						trayMgr.SetStatus(tray.StatusOffline)
					case tunnel.StateAuthRevoked:
						trayMgr.SetStatus(tray.StatusAuthRevoked)
					default:
						trayMgr.SetStatus(tray.StatusConnecting)
					}
				},
			}, store)
		}()
	}

	onChangeDataDir := func(newDir string) error {
		trimmed := strings.TrimSpace(newDir)
		if trimmed == "" {
			return fmt.Errorf("đường dẫn thư mục dữ liệu trống")
		}
		cleanDir := filepath.Clean(trimmed)
		if cleanDir == "." || cleanDir == "" {
			return fmt.Errorf("đường dẫn thư mục dữ liệu không hợp lệ")
		}

		dataDirMu.Lock()
		defer dataDirMu.Unlock()

		if samePath(getDataDir(), cleanDir) {
			return nil
		}

		newStore, err := media.OpenAssetStoreAt(cleanDir)
		if err != nil {
			return fmt.Errorf("không thể khởi tạo thư mục dữ liệu: %w", err)
		}
		if err := verifyWritableDir(cleanDir); err != nil {
			return fmt.Errorf("thư mục không có quyền ghi: %w", err)
		}
		if err := verifyWritableDir(filepath.Join(cleanDir, "logs")); err != nil {
			return fmt.Errorf("không thể ghi log tại thư mục mới: %w", err)
		}

		stateMu.Lock()
		prevDataDir := st.DataDir
		st.DataDir = cleanDir
		if err := st.Save(); err != nil {
			st.DataDir = prevDataDir
			stateMu.Unlock()
			return fmt.Errorf("không thể lưu cấu hình thư mục dữ liệu mới: %w", err)
		}
		currentStore = newStore
		stateMu.Unlock()

		media.SetFFmpegBinDir(filepath.Join(cleanDir, "bin"))
		if logWriter != nil {
			if swErr := logWriter.SwitchPath(filepath.Join(cleanDir, "logs", logging.DefaultLogFile)); swErr != nil {
				log.Printf("[ShopeeVideo] Cảnh báo không thể chuyển file log sang %s: %v", cleanDir, swErr)
			}
		}

		log.Printf("[ShopeeVideo] Đã chuyển thư mục dữ liệu sang: %s", cleanDir)
		startDiskGC(newStore)
		startTunnel()

		if trayMgr != nil {
			trayMgr.ShowBalloon("Shopee Video Studio", fmt.Sprintf("Đã chuyển thư mục dữ liệu sang: %s", cleanDir), false)
		}
		return nil
	}

	initialTrayStatus := tray.StatusUnpaired
	if st.DeviceToken != "" {
		initialTrayStatus = tray.StatusConnecting
	}
	trayMgr = tray.New(initialTrayStatus, tray.Callbacks{
		GetServerURL: getAllowedOrigin,
		GetWebURL:    getWebURL,
		OnRepair: func() {
			stateMu.RLock()
			hasTok := strings.TrimSpace(st.DeviceToken) != ""
			cs := lastTunnelState
			stateMu.RUnlock()
			if hasTok && cs == tunnel.StateOffline {
				go startTunnel()
			}
		},
		GetDataDir:      getDataDir,
		OnChangeDataDir: onChangeDataDir,
		OnQuit:          stop,
	})
	if err := trayMgr.Start(); err != nil {
		log.Printf("[ShopeeVideo] Cảnh báo không khởi tạo được System Tray: %v", err)
	}
	defer trayMgr.Close()

	onPair := func(code, srvURL string) error {
		stateMu.Lock()
		targetSrv := st.ServerURL
		alreadyPaired := strings.TrimSpace(st.DeviceToken) != ""
		if srvURL != "" {
			if !config.IsTrustedServerURL(srvURL, st.ServerURL) {
				stateMu.Unlock()
				return fmt.Errorf("untrusted server_url: %s", srvURL)
			}
			targetSrv = strings.TrimRight(srvURL, "/")
		}
		tmpStore := *st
		tmpStore.ServerURL = targetSrv
		stateMu.Unlock()

		if alreadyPaired && !confirmRePair(targetSrv) {
			return fmt.Errorf("pair_cancelled_by_user")
		}

		if err := pairing.ExchangeCode(&tmpStore, code); err != nil {
			return fmt.Errorf("exchange pair code: %w", err)
		}

		stateMu.Lock()
		curDataDir := st.DataDir
		*st = tmpStore
		if curDataDir != tmpStore.DataDir {
			st.DataDir = curDataDir
		}
		_ = st.Save()
		previewToken = uuid.NewString()
		stateMu.Unlock()

		log.Printf("[ShopeeVideo] Ghép nối lại thành công với %s (MachineID: %s)", tmpStore.ServerURL, tmpStore.MachineID)
		startTunnel()
		return nil
	}

	previewSrv := &http.Server{
		Addr: actualPreviewAddr,
		Handler: localhttp.NewServerHandler(localhttp.Config{
			StoreFunc:   getStore,
			TokenFunc:   getPreviewToken,
			OriginFunc:  getAllowedOrigin,
			OriginsFunc: getAllowedOrigins,
			IPCSecret:   ipcSecret,
			MachineID:   st.MachineID,
			OnPair:      onPair,
		}),
		ReadHeaderTimeout: 10 * time.Second,
		IdleTimeout:       60 * time.Second,
	}
	go func() {
		log.Printf("[ShopeeVideo] Cổng xem trước cục bộ đang chạy tại http://%s", actualPreviewAddr)
		if err := previewSrv.Serve(ln); err != nil && err != http.ErrServerClosed {
			log.Printf("[ShopeeVideo] Cảnh báo cổng preview: %v", err)
		}
	}()

	if st.DeviceToken != "" {
		log.Printf("[ShopeeVideo v%s] Đang kết nối đường ống tới %s...", config.AppVersion, st.ServerURL)
		startTunnel()
	} else {
		log.Printf("[ShopeeVideo v%s] Chưa ghép nối tài khoản — đang chạy nền trên System Tray và lắng nghe tại http://%s chờ deep-link shopeevideo://pair...", config.AppVersion, actualPreviewAddr)
	}

	<-ctx.Done()
	log.Println("[ShopeeVideo] Nhận tín hiệu thoát — đang đóng dịch vụ gọn gàng...")
	trayMgr.Close()

	sCtx, sCancel := context.WithTimeout(context.Background(), 5*time.Second)
	_ = previewSrv.Shutdown(sCtx)
	sCancel()

	stopTunnel(15 * time.Second)
	log.Println("[ShopeeVideo] Đã thoát an toàn.")
}
