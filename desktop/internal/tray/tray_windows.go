//go:build windows

package tray

import (
	"encoding/binary"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"syscall"
	"unsafe"

	"golang.org/x/sys/windows/registry"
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

func appendMenuItem(hMenu uintptr, flags uint32, id uintptr, text string) {
	if text == "" {
		_, _, _ = procAppendMenuW.Call(hMenu, uintptr(flags), id, 0)
		return
	}
	ptr, err := syscall.UTF16PtrFromString(text)
	if err != nil {
		return
	}
	_, _, _ = procAppendMenuW.Call(hMenu, uintptr(flags), id, uintptr(unsafe.Pointer(ptr)))
}

func rgbColorRef(r, g, b uint8) uint32 {
	return uint32(r) | (uint32(g) << 8) | (uint32(b) << 16)
}

func menuItemFlagsForRepair(st Status) uint32 {
	if st == StatusOnline {
		return mfString | mfGrayed | mfDisabled
	}
	return mfString
}

func resolveWebURL(cb Callbacks) string {
	if cb.GetWebURL != nil {
		if u := strings.TrimSpace(cb.GetWebURL()); u != "" {
			return u
		}
	}
	if cb.GetServerURL != nil {
		return strings.TrimSpace(cb.GetServerURL())
	}
	return ""
}

func measureItemFromLParam(lParam uintptr) *measureItemStruct {
	if lParam == 0 {
		return nil
	}
	return *(**measureItemStruct)(unsafe.Pointer(&lParam))
}

func drawItemFromLParam(lParam uintptr) *drawItemStruct {
	if lParam == 0 {
		return nil
	}
	return *(**drawItemStruct)(unsafe.Pointer(&lParam))
}

func createStatusMenuFont(hwnd uintptr) uintptr {
	var ncm nonClientMetricsW
	ncm.CbSize = uint32(unsafe.Sizeof(ncm))
	ok, _, _ := procSystemParametersInfoW.Call(
		spiGetNonClientMetrics,
		uintptr(ncm.CbSize),
		uintptr(unsafe.Pointer(&ncm)),
		0,
	)
	var lf logFontW
	if ok != 0 && ncm.MenuFont.FaceName[0] != 0 {
		lf = ncm.MenuFont
		if lf.Weight < fwSemiBold {
			lf.Weight = fwSemiBold
		}
		lf.Quality = clearTypeQuality
	} else {
		dpiY := int32(96)
		if hdc, _, _ := procGetDC.Call(hwnd); hdc != 0 {
			if v, _, _ := procGetDeviceCaps.Call(hdc, logPixelsY); v > 0 {
				dpiY = int32(v)
			}
			_, _, _ = procReleaseDC.Call(hwnd, hdc)
		}
		lf.Height = -(9*dpiY + 36) / 72
		lf.Weight = fwSemiBold
		lf.CharSet = defaultCharset
		lf.Quality = clearTypeQuality
		copyUTF16Fixed(lf.FaceName[:], "Segoe UI")
	}
	hFont, _, _ := procCreateFontIndirectW.Call(uintptr(unsafe.Pointer(&lf)))
	return hFont
}

func (m *Manager) handleMeasureItem(lParam uintptr) bool {
	mis := measureItemFromLParam(lParam)
	if mis == nil || mis.CtlType != odtMenu || mis.ItemID != menuIDStatus {
		return false
	}
	text := StatusLabel(m.menuStatus)
	textPtr, err := syscall.UTF16PtrFromString(text)
	if err != nil {
		return false
	}

	var textRc rect
	if hdc, _, _ := procGetDC.Call(m.hwnd); hdc != 0 {
		var oldFont uintptr
		if m.menuFont != 0 {
			oldFont, _, _ = procSelectObject.Call(hdc, m.menuFont)
		}
		_, _, _ = procDrawTextW.Call(
			hdc,
			uintptr(unsafe.Pointer(textPtr)),
			^uintptr(0),
			uintptr(unsafe.Pointer(&textRc)),
			dtSingleLine|dtNoPrefix|dtCalcRect,
		)
		if oldFont != 0 {
			_, _, _ = procSelectObject.Call(hdc, oldFont)
		}
		_, _, _ = procReleaseDC.Call(m.hwnd, hdc)
	}

	w := textRc.Right - textRc.Left + 24
	if w < 160 {
		w = 160
	}
	h := textRc.Bottom - textRc.Top + 8
	if minH, _, _ := procGetSystemMetrics.Call(smCyMenu); int32(minH)+4 > h {
		h = int32(minH) + 4
	}
	if h < 24 {
		h = 24
	}
	mis.ItemWidth = uint32(w)
	mis.ItemHeight = uint32(h)
	return true
}

func (m *Manager) handleDrawItem(lParam uintptr) bool {
	dis := drawItemFromLParam(lParam)
	if dis == nil || dis.CtlType != odtMenu || dis.ItemID != menuIDStatus || dis.HDC == 0 {
		return false
	}

	hBrush, _, _ := procGetSysColorBrush.Call(colorMenu)
	if hBrush == 0 {
		hBrush = colorMenu + 1
	}
	_, _, _ = procFillRect.Call(dis.HDC, uintptr(unsafe.Pointer(&dis.RcItem)), hBrush)

	text := StatusLabel(m.menuStatus)
	textPtr, err := syscall.UTF16PtrFromString(text)
	if err != nil {
		return true
	}

	leftPad := int32(20)
	if cxCheck, _, _ := procGetSystemMetrics.Call(smCxMenuCheck); cxCheck > 0 {
		leftPad = int32(cxCheck) + 6
	}
	textRc := dis.RcItem
	textRc.Left += leftPad
	textRc.Right -= 8

	oldBk, _, _ := procSetBkMode.Call(dis.HDC, transparentBkMode)
	r, g, b := StatusColorRGB(m.menuStatus)
	oldColor, _, _ := procSetTextColor.Call(dis.HDC, uintptr(rgbColorRef(r, g, b)))
	var oldFont uintptr
	if m.menuFont != 0 {
		oldFont, _, _ = procSelectObject.Call(dis.HDC, m.menuFont)
	}

	_, _, _ = procDrawTextW.Call(
		dis.HDC,
		uintptr(unsafe.Pointer(textPtr)),
		^uintptr(0),
		uintptr(unsafe.Pointer(&textRc)),
		dtLeft|dtVCenter|dtSingleLine|dtNoPrefix,
	)

	if oldFont != 0 {
		_, _, _ = procSelectObject.Call(dis.HDC, oldFont)
	}
	_, _, _ = procSetTextColor.Call(dis.HDC, oldColor)
	_, _, _ = procSetBkMode.Call(dis.HDC, oldBk)
	return true
}

func (m *Manager) showContextMenu() {
	m.mu.Lock()
	hwnd := m.hwnd
	st := m.status
	cb := m.cb
	m.mu.Unlock()
	if hwnd == 0 {
		return
	}

	hMenu, _, _ := procCreatePopupMenu.Call()
	if hMenu == 0 {
		return
	}
	defer procDestroyMenu.Call(hMenu)

	m.menuStatus = st
	m.menuFont = createStatusMenuFont(hwnd)
	defer func() {
		if m.menuFont != 0 {
			_, _, _ = procDeleteObject.Call(m.menuFont)
			m.menuFont = 0
		}
	}()

	appendMenuItem(hMenu, mfOwnerDraw|mfDisabled, menuIDStatus, "")
	appendMenuItem(hMenu, mfSeparator, 0, "")
	appendMenuItem(hMenu, mfString, menuIDOpenWeb, "Mở Shopee Video Studio")
	appendMenuItem(hMenu, menuItemFlagsForRepair(st), menuIDRepair, "Kết nối lại")
	appendMenuItem(hMenu, mfString, menuIDOpenDataDir, "Mở thư mục lưu video")
	appendMenuItem(hMenu, mfString, menuIDChangeDataDir, "Đổi thư mục lưu...")
	appendMenuItem(hMenu, mfSeparator, 0, "")

	autoFlags := uint32(mfString)
	if IsAutostartEnabled() {
		autoFlags |= mfChecked
	}
	appendMenuItem(hMenu, autoFlags, menuIDAutostart, "Khởi động cùng Windows")
	appendMenuItem(hMenu, mfSeparator, 0, "")
	appendMenuItem(hMenu, mfString, menuIDQuit, "Thoát")

	var pt point
	_, _, _ = procGetCursorPos.Call(uintptr(unsafe.Pointer(&pt)))
	_, _, _ = procSetForegroundWindow.Call(hwnd)
	cmdID, _, _ := procTrackPopupMenu.Call(
		hMenu,
		tpmReturnCmd|tpmRightButton|tpmNoNotify,
		uintptr(pt.x),
		uintptr(pt.y),
		0,
		hwnd,
		0,
	)
	_, _, _ = procPostMessageW.Call(hwnd, wmNull, 0, 0)

	switch uint32(cmdID) {
	case menuIDOpenWeb:
		if u := resolveWebURL(cb); u != "" {
			openShellTarget(u, "")
		}
	case menuIDRepair:
		if st == StatusOnline {
			break
		}
		if u := resolveWebURL(cb); u != "" {
			openShellTarget(u, "")
		}
		if cb.OnRepair != nil {
			go cb.OnRepair()
		}
	case menuIDOpenDataDir:
		if cb.GetDataDir != nil {
			if dir := strings.TrimSpace(cb.GetDataDir()); dir != "" {
				cleanDir := filepath.Clean(dir)
				_ = os.MkdirAll(cleanDir, 0o700)
				openShellTarget("explorer.exe", fmt.Sprintf(`"%s"`, cleanDir))
			}
		}
	case menuIDChangeDataDir:
		if cb.OnChangeDataDir != nil {
			m.launchFolderPicker(cb.OnChangeDataDir)
		}
	case menuIDAutostart:
		next := !IsAutostartEnabled()
		if err := SetAutostartEnabled(next); err != nil {
			log.Printf("[ShopeeVideo] Không thể thay đổi Khởi động cùng Windows (%v): %v", next, err)
		}
	case menuIDQuit:
		if cb.OnQuit != nil {
			go cb.OnQuit()
		}
	}
}

func (m *Manager) launchFolderPicker(onChange func(string) error) {
	m.mu.Lock()
	if m.pickingFolder {
		m.mu.Unlock()
		return
	}
	m.pickingFolder = true
	m.mu.Unlock()

	go func() {
		runtime.LockOSThread()
		defer runtime.UnlockOSThread()
		defer func() {
			m.mu.Lock()
			m.pickingFolder = false
			m.mu.Unlock()
		}()

		selected, ok := browseForFolder("Chọn thư mục lưu video cho Shopee Video Studio")
		if !ok || strings.TrimSpace(selected) == "" {
			return
		}
		if err := onChange(selected); err != nil {
			log.Printf("[ShopeeVideo] Không thể đổi thư mục lưu sang %q: %v", selected, err)
			m.ShowBalloon("Shopee Video Studio", fmt.Sprintf("Không thể đổi thư mục lưu: %v", err), true)
		}
	}()
}

// browseForFolder opens the native Windows folder selection dialog (0 CGO) on the caller's locked OS thread.
func browseForFolder(title string) (string, bool) {
	hr, _, _ := procCoInitializeEx.Call(0, coinitApartmentThreaded)
	if hr != rpcEChangedMode {
		defer procCoUninitialize.Call()
	}

	titlePtr, err := syscall.UTF16PtrFromString(title)
	if err != nil {
		return "", false
	}
	displayBuf := make([]uint16, 260)
	bi := browseInfoW{
		pszDisplayName: &displayBuf[0],
		lpszTitle:      titlePtr,
		ulFlags:        bifReturnOnlyFSDirs | bifNewDialogStyle,
	}

	pidl, _, _ := procSHBrowseForFolderW.Call(uintptr(unsafe.Pointer(&bi)))
	if pidl == 0 {
		return "", false
	}
	defer procCoTaskMemFree.Call(pidl)

	pathBuf := make([]uint16, 1024)
	ok, _, _ := procSHGetPathFromIDListW.Call(pidl, uintptr(unsafe.Pointer(&pathBuf[0])))
	if ok == 0 {
		return "", false
	}
	return syscall.UTF16ToString(pathBuf), true
}

// loadAppIcon loads the brand HICON for the tray:
// 1. Creates a DPI-aware HICON directly from embedded app.ico via LookupIconIdFromDirectoryEx + CreateIconFromResourceEx.
// 2. Falls back to LoadIconW(hInst, 1) (PE resource ID=1 from .syso).
// 3. Finally falls back to the standard Windows IDI_APPLICATION icon.
func loadAppIcon(hInst uintptr) (hIcon uintptr, owned bool) {
	cx, _, _ := procGetSystemMetrics.Call(smCxSmIcon)
	cy, _, _ := procGetSystemMetrics.Call(smCySmIcon)
	if cx == 0 {
		cx = 16
	}
	if cy == 0 {
		cy = 16
	}

	if h := createIconFromICOBytes(appIconICO, int(cx), int(cy)); h != 0 {
		return h, true
	}
	if hInst != 0 {
		if h, _, _ := procLoadIconW.Call(hInst, 1); h != 0 {
			return h, false
		}
	}
	h, _, _ := procLoadIconW.Call(0, idiApplication)
	return h, false
}

func createIconFromICOBytes(ico []byte, cx, cy int) uintptr {
	if len(ico) < 6 {
		return 0
	}
	reserved := binary.LittleEndian.Uint16(ico[0:2])
	imgType := binary.LittleEndian.Uint16(ico[2:4])
	count := int(binary.LittleEndian.Uint16(ico[4:6]))
	if reserved != 0 || imgType != 1 || count <= 0 || len(ico) < 6+count*16 {
		return 0
	}

	// Build Win32 GRPICONDIR (6 + count*14 bytes) so LookupIconIdFromDirectoryEx selects the best DPI frame.
	grpDir := make([]byte, 6+count*14)
	copy(grpDir[0:6], ico[0:6])
	for i := 0; i < count; i++ {
		src := ico[6+i*16 : 6+(i+1)*16]
		dst := grpDir[6+i*14 : 6+(i+1)*14]
		copy(dst[0:12], src[0:12])
		binary.LittleEndian.PutUint16(dst[12:14], uint16(i+1))
	}

	idRet, _, _ := procLookupIconIdFromDirectoryEx.Call(
		uintptr(unsafe.Pointer(&grpDir[0])),
		1, // fIcon = TRUE
		uintptr(cx),
		uintptr(cy),
		lrDefaultColor,
	)
	runtime.KeepAlive(grpDir)

	id := int(int32(idRet))
	if id < 1 || id > count {
		id = 1
	}

	entryOff := 6 + (id-1)*16
	imgSize := binary.LittleEndian.Uint32(ico[entryOff+8 : entryOff+12])
	imgOffset := binary.LittleEndian.Uint32(ico[entryOff+12 : entryOff+16])
	if imgSize == 0 || uint64(imgOffset)+uint64(imgSize) > uint64(len(ico)) {
		return 0
	}

	img := ico[imgOffset : imgOffset+imgSize]
	hIcon, _, _ := procCreateIconFromResourceEx.Call(
		uintptr(unsafe.Pointer(&img[0])),
		uintptr(len(img)),
		1,          // fIcon = TRUE
		0x00030000, // dwVer
		uintptr(cx),
		uintptr(cy),
		lrDefaultColor,
	)
	runtime.KeepAlive(img)
	return hIcon
}

func openShellTarget(target, args string) {
	verbPtr, _ := syscall.UTF16PtrFromString("open")
	targetPtr, err := syscall.UTF16PtrFromString(target)
	if err != nil {
		return
	}
	var argsUTF16 *uint16
	var argsPtr uintptr
	if args != "" {
		if p, err := syscall.UTF16PtrFromString(args); err == nil {
			argsUTF16 = p
			argsPtr = uintptr(unsafe.Pointer(p))
		}
	}
	_, _, _ = procShellExecuteW.Call(0, uintptr(unsafe.Pointer(verbPtr)), uintptr(unsafe.Pointer(targetPtr)), argsPtr, 0, swShowNormal)
	runtime.KeepAlive(verbPtr)
	runtime.KeepAlive(targetPtr)
	runtime.KeepAlive(argsUTF16)
}

// IsAutostartEnabled checks HKCU\Software\Microsoft\Windows\CurrentVersion\Run for ShopeeVideoStudio.
func IsAutostartEnabled() bool {
	k, err := registry.OpenKey(registry.CURRENT_USER, autostartRegPath, registry.QUERY_VALUE)
	if err != nil {
		return false
	}
	defer k.Close()
	v, _, err := k.GetStringValue(autostartValueName)
	return err == nil && strings.TrimSpace(v) != ""
}

// SetAutostartEnabled registers or removes ShopeeVideoStudio under HKCU Run.
func SetAutostartEnabled(enable bool) error {
	k, _, err := registry.CreateKey(registry.CURRENT_USER, autostartRegPath, registry.SET_VALUE)
	if err != nil {
		return err
	}
	defer k.Close()
	if !enable {
		if err := k.DeleteValue(autostartValueName); err != nil && err != registry.ErrNotExist {
			return err
		}
		return nil
	}
	exePath, err := os.Executable()
	if err != nil {
		return err
	}
	return k.SetStringValue(autostartValueName, fmt.Sprintf(`"%s"`, exePath))
}
