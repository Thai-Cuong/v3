//go:build windows

package main

import (
	"fmt"
	"syscall"
	"unsafe"
)

const (
	mbYesNo         = 0x00000004
	mbIconWarning   = 0x00000030
	mbSetForeground = 0x00010000
	mbTopMost       = 0x00040000
	idYes           = 6
)

func confirmRePair(serverURL string) bool {
	user32 := syscall.NewLazyDLL("user32.dll")
	msgBox := user32.NewProc("MessageBoxW")
	title, err1 := syscall.UTF16PtrFromString("Shopee Video Studio — Xác nhận ghép nối lại")
	bodyText := fmt.Sprintf(
		"Máy tính này hiện đã ghép nối với một tài khoản Shopee Video Studio.\n\n"+
			"Bạn có chắc chắn muốn thay thế ghép nối hiện tại bằng yêu cầu mới tới:\n%s ?",
		serverURL,
	)
	body, err2 := syscall.UTF16PtrFromString(bodyText)
	if err1 != nil || err2 != nil {
		return false
	}
	ret, _, _ := msgBox.Call(
		0,
		uintptr(unsafe.Pointer(body)),
		uintptr(unsafe.Pointer(title)),
		uintptr(mbYesNo|mbIconWarning|mbSetForeground|mbTopMost),
	)
	return ret == idYes
}
