//go:build windows

package media

import (
	"path/filepath"
	"strings"

	"golang.org/x/sys/windows"
)

// evalRealPath resolves symlinks AND Windows NTFS directory junctions / mount points
// using filepath.EvalSymlinks plus Win32 GetFinalPathNameByHandleW.
func evalRealPath(p string) (string, error) {
	resolved, err := filepath.EvalSymlinks(p)
	if err != nil {
		return "", err
	}
	u16, err := windows.UTF16PtrFromString(resolved)
	if err != nil {
		return resolved, nil
	}
	h, err := windows.CreateFile(
		u16,
		0,
		windows.FILE_SHARE_READ|windows.FILE_SHARE_WRITE|windows.FILE_SHARE_DELETE,
		nil,
		windows.OPEN_EXISTING,
		windows.FILE_FLAG_BACKUP_SEMANTICS,
		0,
	)
	if err != nil {
		return resolved, nil
	}
	defer windows.CloseHandle(h)

	const fileNameNormalized uint32 = 0x0
	buf := make([]uint16, 1024)
	n, err := windows.GetFinalPathNameByHandle(h, &buf[0], uint32(len(buf)), fileNameNormalized)
	if err != nil {
		return resolved, nil
	}
	if int(n) >= len(buf) {
		buf = make([]uint16, n+1)
		n, err = windows.GetFinalPathNameByHandle(h, &buf[0], uint32(len(buf)), fileNameNormalized)
		if err != nil {
			return resolved, nil
		}
	}
	final := windows.UTF16ToString(buf[:n])
	if strings.HasPrefix(final, `\\?\UNC\`) {
		final = `\\` + strings.TrimPrefix(final, `\\?\UNC\`)
	} else {
		final = strings.TrimPrefix(final, `\\?\`)
	}
	if final == "" {
		return resolved, nil
	}
	return filepath.Clean(final), nil
}
