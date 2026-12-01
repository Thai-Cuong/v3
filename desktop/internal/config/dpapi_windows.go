//go:build windows

package config

import (
	"encoding/base64"
	"fmt"
	"strings"
	"syscall"
	"unsafe"
)

const (
	dpapiPrefix             = "dpapi:"
	cryptProtectUIForbidden = 0x1
)

var (
	crypt32DLL            = syscall.NewLazyDLL("crypt32.dll")
	procCryptProtectData  = crypt32DLL.NewProc("CryptProtectData")
	procCryptUnprotectData = crypt32DLL.NewProc("CryptUnprotectData")
	kernel32DLL           = syscall.NewLazyDLL("kernel32.dll")
	procLocalFree         = kernel32DLL.NewProc("LocalFree")
)

type dataBlob struct {
	cbData uint32
	pbData *byte
}

func isDPAPIAvailable() bool {
	return true
}

func protectToken(plaintext string) (string, error) {
	if plaintext == "" {
		return "", nil
	}
	raw := []byte(plaintext)
	in := dataBlob{
		cbData: uint32(len(raw)),
		pbData: &raw[0],
	}
	var out dataBlob
	r1, _, err := procCryptProtectData.Call(
		uintptr(unsafe.Pointer(&in)),
		0,
		0,
		0,
		0,
		cryptProtectUIForbidden,
		uintptr(unsafe.Pointer(&out)),
	)
	if r1 == 0 {
		return "", fmt.Errorf("CryptProtectData failed: %w", err)
	}
	defer procLocalFree.Call(uintptr(unsafe.Pointer(out.pbData)))

	cipher := make([]byte, out.cbData)
	if out.cbData > 0 && out.pbData != nil {
		copy(cipher, unsafe.Slice(out.pbData, out.cbData))
	}
	return dpapiPrefix + base64.StdEncoding.EncodeToString(cipher), nil
}

func unprotectToken(encoded string) (string, error) {
	s := strings.TrimSpace(encoded)
	if s == "" {
		return "", nil
	}
	if !strings.HasPrefix(s, dpapiPrefix) {
		return "", fmt.Errorf("invalid dpapi token format")
	}
	cipher, err := base64.StdEncoding.DecodeString(strings.TrimPrefix(s, dpapiPrefix))
	if err != nil {
		return "", fmt.Errorf("decode dpapi token: %w", err)
	}
	if len(cipher) == 0 {
		return "", nil
	}
	in := dataBlob{
		cbData: uint32(len(cipher)),
		pbData: &cipher[0],
	}
	var out dataBlob
	r1, _, callErr := procCryptUnprotectData.Call(
		uintptr(unsafe.Pointer(&in)),
		0,
		0,
		0,
		0,
		cryptProtectUIForbidden,
		uintptr(unsafe.Pointer(&out)),
	)
	if r1 == 0 {
		return "", fmt.Errorf("CryptUnprotectData failed: %w", callErr)
	}
	defer procLocalFree.Call(uintptr(unsafe.Pointer(out.pbData)))

	plain := make([]byte, out.cbData)
	if out.cbData > 0 && out.pbData != nil {
		copy(plain, unsafe.Slice(out.pbData, out.cbData))
	}
	return string(plain), nil
}
