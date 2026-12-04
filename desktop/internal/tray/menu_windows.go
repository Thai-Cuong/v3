//go:build windows

package tray

import (
	"fmt"
	"log"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"syscall"
	"unsafe"
)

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
