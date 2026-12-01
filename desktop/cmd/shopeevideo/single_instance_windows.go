//go:build windows

package main

import (
	"fmt"
	"syscall"
	"unsafe"
)

var (
	kernel32        = syscall.NewLazyDLL("kernel32.dll")
	procCreateMutex = kernel32.NewProc("CreateMutexW")
	procCloseHandle = kernel32.NewProc("CloseHandle")
)

const errorAlreadyExists = 183

// acquireSingleInstanceLock acquires a named Windows kernel mutex so only one
// ShopeeVideo.exe daemon runs per user session. Released automatically by the OS on exit/crash.
func acquireSingleInstanceLock() (release func(), alreadyRunning bool, err error) {
	namePtr, err := syscall.UTF16PtrFromString(`Local\ShopeeVideoStudioCompanionV2Mutex`)
	if err != nil {
		return nil, false, err
	}
	h, _, callErr := procCreateMutex.Call(0, 0, uintptr(unsafe.Pointer(namePtr)))
	if h == 0 {
		return nil, false, fmt.Errorf("CreateMutexW failed: %w", callErr)
	}
	if errno, ok := callErr.(syscall.Errno); ok && errno == errorAlreadyExists {
		_, _, _ = procCloseHandle.Call(h)
		return nil, true, nil
	}
	return func() {
		_, _, _ = procCloseHandle.Call(h)
	}, false, nil
}
