//go:build windows

package tray

import (
	"fmt"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"unsafe"
)

const (
	autostartRegPath   = `Software\Microsoft\Windows\CurrentVersion\Run`
	autostartValueName = "ShopeeVideoStudio"

	wmNull        = 0x0000
	wmDestroy     = 0x0002
	wmDrawItem    = 0x002B
	wmMeasureItem = 0x002C
	wmLButtonUp   = 0x0202
	wmRButtonUp   = 0x0205
	wmContextMenu = 0x007B
	wmApp         = 0x8000
	wmTrayIcon    = wmApp + 1
	wmUpdateState = wmApp + 2
	wmQuitTray    = wmApp + 3
	wmShowBalloon = wmApp + 4

	odtMenu = 1

	spiGetNonClientMetrics = 0x0029

	colorMenu         = 4
	transparentBkMode = 1

	dtLeft       = 0x00000000
	dtVCenter    = 0x00000004
	dtSingleLine = 0x00000020
	dtCalcRect   = 0x00000400
	dtNoPrefix   = 0x00000800

	smCyMenu      = 15
	smCxMenuCheck = 71

	logPixelsY       = 90
	fwSemiBold       = 600
	defaultCharset   = 1
	clearTypeQuality = 5

	nifMessage = 0x00000001
	nifIcon    = 0x00000002
	nifTip     = 0x00000004
	nifInfo    = 0x00000010

	niifInfo    = 0x00000001
	niifWarning = 0x00000002

	nimAdd    = 0x00000000
	nimModify = 0x00000001
	nimDelete = 0x00000002

	idiApplication = 32512

	smCxSmIcon     = 49
	smCySmIcon     = 50
	lrDefaultColor = 0x00000000

	coinitApartmentThreaded = 0x00000002
	rpcEChangedMode         = 0x80010106

	bifReturnOnlyFSDirs = 0x00000001
	bifNewDialogStyle   = 0x00000040

	mfString    = 0x00000000
	mfGrayed    = 0x00000001
	mfDisabled  = 0x00000002
	mfChecked   = 0x00000008
	mfOwnerDraw = 0x00000100
	mfSeparator = 0x00000800

	tpmRightButton = 0x0002
	tpmNoNotify    = 0x0080
	tpmReturnCmd   = 0x0100

	swShowNormal = 1

	menuIDStatus        = 1001
	menuIDOpenWeb       = 1002
	menuIDRepair        = 1003
	menuIDOpenDataDir   = 1004
	menuIDChangeDataDir = 1005
	menuIDAutostart     = 1006
	menuIDQuit          = 1007
)

var (
	user32                          = syscall.NewLazyDLL("user32.dll")
	gdi32                           = syscall.NewLazyDLL("gdi32.dll")
	shell32                         = syscall.NewLazyDLL("shell32.dll")
	kernel32                        = syscall.NewLazyDLL("kernel32.dll")
	ole32                           = syscall.NewLazyDLL("ole32.dll")
	procGetModuleHandleW            = kernel32.NewProc("GetModuleHandleW")
	procRegisterClassExW            = user32.NewProc("RegisterClassExW")
	procCreateWindowExW             = user32.NewProc("CreateWindowExW")
	procDestroyWindow               = user32.NewProc("DestroyWindow")
	procDefWindowProcW              = user32.NewProc("DefWindowProcW")
	procGetMessageW                 = user32.NewProc("GetMessageW")
	procTranslateMessage            = user32.NewProc("TranslateMessage")
	procDispatchMessageW            = user32.NewProc("DispatchMessageW")
	procPostMessageW                = user32.NewProc("PostMessageW")
	procPostQuitMessage             = user32.NewProc("PostQuitMessage")
	procLoadIconW                   = user32.NewProc("LoadIconW")
	procDestroyIcon                 = user32.NewProc("DestroyIcon")
	procGetSystemMetrics            = user32.NewProc("GetSystemMetrics")
	procLookupIconIdFromDirectoryEx = user32.NewProc("LookupIconIdFromDirectoryEx")
	procCreateIconFromResourceEx    = user32.NewProc("CreateIconFromResourceEx")
	procCreatePopupMenu             = user32.NewProc("CreatePopupMenu")
	procDestroyMenu                 = user32.NewProc("DestroyMenu")
	procAppendMenuW                 = user32.NewProc("AppendMenuW")
	procTrackPopupMenu              = user32.NewProc("TrackPopupMenu")
	procSetForegroundWindow         = user32.NewProc("SetForegroundWindow")
	procGetCursorPos                = user32.NewProc("GetCursorPos")
	procRegisterWindowMsgW          = user32.NewProc("RegisterWindowMessageW")
	procSystemParametersInfoW       = user32.NewProc("SystemParametersInfoW")
	procGetDC                       = user32.NewProc("GetDC")
	procReleaseDC                   = user32.NewProc("ReleaseDC")
	procGetSysColorBrush            = user32.NewProc("GetSysColorBrush")
	procFillRect                    = user32.NewProc("FillRect")
	procDrawTextW                   = user32.NewProc("DrawTextW")
	procCreateFontIndirectW         = gdi32.NewProc("CreateFontIndirectW")
	procSelectObject                = gdi32.NewProc("SelectObject")
	procDeleteObject                = gdi32.NewProc("DeleteObject")
	procSetBkMode                   = gdi32.NewProc("SetBkMode")
	procSetTextColor                = gdi32.NewProc("SetTextColor")
	procGetDeviceCaps               = gdi32.NewProc("GetDeviceCaps")
	procShellNotifyIconW            = shell32.NewProc("Shell_NotifyIconW")
	procShellExecuteW               = shell32.NewProc("ShellExecuteW")
	procSHBrowseForFolderW          = shell32.NewProc("SHBrowseForFolderW")
	procSHGetPathFromIDListW        = shell32.NewProc("SHGetPathFromIDListW")
	procCoInitializeEx              = ole32.NewProc("CoInitializeEx")
	procCoUninitialize              = ole32.NewProc("CoUninitialize")
	procCoTaskMemFree               = ole32.NewProc("CoTaskMemFree")
)

type wndClassExW struct {
	cbSize        uint32
	style         uint32
	lpfnWndProc   uintptr
	cbClsExtra    int32
	cbWndExtra    int32
	hInstance     uintptr
	hIcon         uintptr
	hCursor       uintptr
	hbrBackground uintptr
	lpszMenuName  *uint16
	lpszClassName *uint16
	hIconSm       uintptr
}

type guid struct {
	Data1 uint32
	Data2 uint16
	Data3 uint16
	Data4 [8]byte
}

type notifyIconDataW struct {
	cbSize           uint32
	hWnd             uintptr
	uID              uint32
	uFlags           uint32
	uCallbackMessage uint32
	hIcon            uintptr
	szTip            [128]uint16
	dwState          uint32
	dwStateMask      uint32
	szInfo           [256]uint16
	uVersion         uint32
	szInfoTitle      [64]uint16
	dwInfoFlags      uint32
	guidItem         guid
	hBalloonIcon     uintptr
}

type point struct {
	x int32
	y int32
}

type winMsg struct {
	hWnd    uintptr
	message uint32
	wParam  uintptr
	lParam  uintptr
	time    uint32
	pt      point
}

type browseInfoW struct {
	hwndOwner      uintptr
	pidlRoot       uintptr
	pszDisplayName *uint16
	lpszTitle      *uint16
	ulFlags        uint32
	lpfn           uintptr
	lParam         uintptr
	iImage         int32
}

type rect struct {
	Left   int32
	Top    int32
	Right  int32
	Bottom int32
}

type measureItemStruct struct {
	CtlType    uint32
	CtlID      uint32
	ItemID     uint32
	ItemWidth  uint32
	ItemHeight uint32
	ItemData   uintptr
}

type drawItemStruct struct {
	CtlType    uint32
	CtlID      uint32
	ItemID     uint32
	ItemAction uint32
	ItemState  uint32
	HwndItem   uintptr
	HDC        uintptr
	RcItem     rect
	ItemData   uintptr
}

type logFontW struct {
	Height         int32
	Width          int32
	Escapement     int32
	Orientation    int32
	Weight         int32
	Italic         byte
	Underline      byte
	StrikeOut      byte
	CharSet        byte
	OutPrecision   byte
	ClipPrecision  byte
	Quality        byte
	PitchAndFamily byte
	FaceName       [32]uint16
}

type nonClientMetricsW struct {
	CbSize            uint32
	BorderWidth       int32
	ScrollWidth       int32
	ScrollHeight      int32
	CaptionWidth      int32
	CaptionHeight     int32
	CaptionFont       logFontW
	SmCaptionWidth    int32
	SmCaptionHeight   int32
	SmCaptionFont     logFontW
	MenuWidth         int32
	MenuHeight        int32
	MenuFont          logFontW
	StatusFont        logFontW
	MessageFont       logFontW
	PaddedBorderWidth int32
}

var (
	activeMu   sync.RWMutex
	activeInst = map[uintptr]*Manager{}
)

// Manager owns the pure-Go Win32 System Tray icon and context menu.
type Manager struct {
	mu               sync.Mutex
	cb               Callbacks
	status           Status
	hwnd             uintptr
	hIcon            uintptr
	hIconOwned       bool
	taskbarCreatedID uint32
	iconAdded        bool
	pickingFolder    bool
	menuStatus       Status
	menuFont         uintptr
	balloonTitle     string
	balloonMsg       string
	balloonWarn      bool
	started          bool
	closed           bool
	readyCh          chan struct{}
	doneCh           chan struct{}
}

func New(initial Status, cb Callbacks) *Manager {
	return &Manager{
		cb:      cb,
		status:  initial,
		readyCh: make(chan struct{}),
		doneCh:  make(chan struct{}),
	}
}

// Start spawns the locked Win32 OS-thread message loop and registers the tray icon.
func (m *Manager) Start() error {
	m.mu.Lock()
	if m.started || m.closed {
		m.mu.Unlock()
		return nil
	}
	m.started = true
	m.mu.Unlock()

	errCh := make(chan error, 1)
	go m.runLoop(errCh)

	select {
	case err := <-errCh:
		return err
	case <-m.readyCh:
		return nil
	}
}

// SetStatus updates the displayed tray status and hover tooltip thread-safely.
func (m *Manager) SetStatus(st Status) {
	m.mu.Lock()
	prev := m.status
	m.status = st
	hwnd := m.hwnd
	closed := m.closed
	m.mu.Unlock()

	if hwnd != 0 && !closed {
		var showBalloon uintptr
		if st == StatusAuthRevoked && prev != StatusAuthRevoked {
			showBalloon = 1
		}
		_, _, _ = procPostMessageW.Call(hwnd, wmUpdateState, showBalloon, 0)
	}
}

// ShowBalloon displays a Windows tray balloon notification thread-safely.
func (m *Manager) ShowBalloon(title, msg string, isWarning bool) {
	m.mu.Lock()
	m.balloonTitle = title
	m.balloonMsg = msg
	m.balloonWarn = isWarning
	hwnd := m.hwnd
	closed := m.closed
	m.mu.Unlock()

	if hwnd != 0 && !closed {
		_, _, _ = procPostMessageW.Call(hwnd, wmShowBalloon, 0, 0)
	}
}

// Close removes the tray icon and terminates the Win32 message loop cleanly.
func (m *Manager) Close() {
	m.mu.Lock()
	if m.closed {
		m.mu.Unlock()
		return
	}
	m.closed = true
	started := m.started
	hwnd := m.hwnd
	m.mu.Unlock()

	if !started {
		return
	}
	if hwnd != 0 {
		_, _, _ = procPostMessageW.Call(hwnd, wmQuitTray, 0, 0)
	}
	<-m.doneCh
}

func (m *Manager) runLoop(errCh chan<- error) {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	defer close(m.doneCh)

	hInst, _, _ := procGetModuleHandleW.Call(0)
	className, err := syscall.UTF16PtrFromString("ShopeeVideoStudioTrayWindowV2")
	if err != nil {
		errCh <- err
		return
	}
	wndTitle, _ := syscall.UTF16PtrFromString("Shopee Video Studio")

	hIcon, owned := loadAppIcon(hInst)
	m.hIcon = hIcon
	m.hIconOwned = owned
	defer func() {
		if m.hIconOwned && m.hIcon != 0 {
			_, _, _ = procDestroyIcon.Call(m.hIcon)
			m.hIcon = 0
			m.hIconOwned = false
		}
	}()

	if msgName, err := syscall.UTF16PtrFromString("TaskbarCreated"); err == nil {
		id, _, _ := procRegisterWindowMsgW.Call(uintptr(unsafe.Pointer(msgName)))
		m.taskbarCreatedID = uint32(id)
	}

	wc := wndClassExW{
		cbSize:        uint32(unsafe.Sizeof(wndClassExW{})),
		lpfnWndProc:   syscall.NewCallback(trayWndProc),
		hInstance:     hInst,
		hIcon:         hIcon,
		hIconSm:       hIcon,
		lpszClassName: className,
	}
	_, _, _ = procRegisterClassExW.Call(uintptr(unsafe.Pointer(&wc)))

	hwnd, _, callErr := procCreateWindowExW.Call(
		0,
		uintptr(unsafe.Pointer(className)),
		uintptr(unsafe.Pointer(wndTitle)),
		0,
		0, 0, 0, 0,
		0, 0, hInst, 0,
	)
	if hwnd == 0 {
		errCh <- fmt.Errorf("CreateWindowExW failed: %w", callErr)
		return
	}

	activeMu.Lock()
	activeInst[hwnd] = m
	activeMu.Unlock()

	m.mu.Lock()
	m.hwnd = hwnd
	alreadyClosed := m.closed
	m.mu.Unlock()

	if alreadyClosed {
		close(m.readyCh)
		activeMu.Lock()
		delete(activeInst, hwnd)
		activeMu.Unlock()
		_, _, _ = procDestroyWindow.Call(hwnd)
		return
	}

	m.addOrUpdateTrayIcon(nimAdd, false)
	close(m.readyCh)

	var msg winMsg
	for {
		ret, _, _ := procGetMessageW.Call(uintptr(unsafe.Pointer(&msg)), 0, 0, 0)
		if int32(ret) <= 0 {
			break
		}
		_, _, _ = procTranslateMessage.Call(uintptr(unsafe.Pointer(&msg)))
		_, _, _ = procDispatchMessageW.Call(uintptr(unsafe.Pointer(&msg)))
	}

	m.removeTrayIcon()
	activeMu.Lock()
	delete(activeInst, hwnd)
	activeMu.Unlock()
}

func trayWndProc(hwnd uintptr, msg uint32, wParam, lParam uintptr) uintptr {
	activeMu.RLock()
	mgr := activeInst[hwnd]
	activeMu.RUnlock()

	if mgr != nil {
		if mgr.taskbarCreatedID != 0 && msg == mgr.taskbarCreatedID {
			mgr.addOrUpdateTrayIcon(nimAdd, false)
			return 0
		}
		switch msg {
		case wmTrayIcon:
			ev := uint32(lParam & 0xFFFF)
			if ev == wmRButtonUp || ev == wmLButtonUp || ev == wmContextMenu {
				mgr.showContextMenu()
			}
			return 0
		case wmMeasureItem:
			if mgr.handleMeasureItem(lParam) {
				return 1
			}
		case wmDrawItem:
			if mgr.handleDrawItem(lParam) {
				return 1
			}
		case wmUpdateState:
			mgr.addOrUpdateTrayIcon(nimModify, wParam != 0)
			return 0
		case wmShowBalloon:
			mgr.showPendingBalloon()
			return 0
		case wmQuitTray:
			mgr.removeTrayIcon()
			_, _, _ = procDestroyWindow.Call(hwnd)
			return 0
		case wmDestroy:
			mgr.removeTrayIcon()
			_, _, _ = procPostQuitMessage.Call(0)
			return 0
		}
	}

	ret, _, _ := procDefWindowProcW.Call(hwnd, uintptr(msg), wParam, lParam)
	return ret
}

func copyUTF16Fixed(dst []uint16, s string) {
	u, err := syscall.UTF16FromString(s)
	if err != nil {
		return
	}
	n := len(u)
	if n > len(dst) {
		n = len(dst)
		u[n-1] = 0
	}
	copy(dst[:n], u[:n])
}

func (m *Manager) addOrUpdateTrayIcon(action uint32, showAuthBalloon bool) {
	m.mu.Lock()
	hwnd := m.hwnd
	st := m.status
	hIcon := m.hIcon
	m.mu.Unlock()
	if hwnd == 0 {
		return
	}

	var nid notifyIconDataW
	nid.cbSize = uint32(unsafe.Sizeof(nid))
	nid.hWnd = hwnd
	nid.uID = 1
	nid.uFlags = nifMessage | nifIcon | nifTip
	nid.uCallbackMessage = wmTrayIcon
	nid.hIcon = hIcon
	copyUTF16Fixed(nid.szTip[:], TooltipText(st))

	if showAuthBalloon {
		nid.uFlags |= nifInfo
		nid.dwInfoFlags = niifWarning
		copyUTF16Fixed(nid.szInfoTitle[:], "Shopee Video Studio")
		copyUTF16Fixed(nid.szInfo[:], "Máy tính đã bị ngắt kết nối. Bấm 'Kết nối lại' để tiếp tục.")
	}

	r, _, _ := procShellNotifyIconW.Call(uintptr(action), uintptr(unsafe.Pointer(&nid)))
	if r != 0 && action == nimAdd {
		m.mu.Lock()
		m.iconAdded = true
		m.mu.Unlock()
	}
}

func (m *Manager) showPendingBalloon() {
	m.mu.Lock()
	hwnd := m.hwnd
	st := m.status
	hIcon := m.hIcon
	title := m.balloonTitle
	msg := m.balloonMsg
	warn := m.balloonWarn
	m.mu.Unlock()
	if hwnd == 0 || strings.TrimSpace(msg) == "" {
		return
	}
	if strings.TrimSpace(title) == "" {
		title = "Shopee Video Studio"
	}

	var nid notifyIconDataW
	nid.cbSize = uint32(unsafe.Sizeof(nid))
	nid.hWnd = hwnd
	nid.uID = 1
	nid.uFlags = nifMessage | nifIcon | nifTip | nifInfo
	nid.uCallbackMessage = wmTrayIcon
	nid.hIcon = hIcon
	copyUTF16Fixed(nid.szTip[:], TooltipText(st))
	if warn {
		nid.dwInfoFlags = niifWarning
	} else {
		nid.dwInfoFlags = niifInfo
	}
	copyUTF16Fixed(nid.szInfoTitle[:], title)
	copyUTF16Fixed(nid.szInfo[:], msg)

	_, _, _ = procShellNotifyIconW.Call(nimModify, uintptr(unsafe.Pointer(&nid)))
}

func (m *Manager) removeTrayIcon() {
	m.mu.Lock()
	hwnd := m.hwnd
	added := m.iconAdded
	m.iconAdded = false
	m.mu.Unlock()
	if !added || hwnd == 0 {
		return
	}
	var nid notifyIconDataW
	nid.cbSize = uint32(unsafe.Sizeof(nid))
	nid.hWnd = hwnd
	nid.uID = 1
	_, _, _ = procShellNotifyIconW.Call(nimDelete, uintptr(unsafe.Pointer(&nid)))
}
