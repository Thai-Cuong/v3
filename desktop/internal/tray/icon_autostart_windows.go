//go:build windows

package tray

import (
	"encoding/binary"
	"fmt"
	"os"
	"runtime"
	"strings"
	"syscall"
	"unsafe"

	"golang.org/x/sys/windows/registry"
)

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
