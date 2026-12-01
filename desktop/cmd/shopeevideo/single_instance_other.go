//go:build !windows

package main

import (
	"errors"
	"os"
	"path/filepath"
	"syscall"

	"svs/desktop/internal/config"
)

// acquireSingleInstanceLock uses advisory flock(LOCK_EX|LOCK_NB) so the kernel
// automatically releases the lock on crash without leaving a stale lockfile behind.
func acquireSingleInstanceLock() (release func(), alreadyRunning bool, err error) {
	dir, err := config.Dir()
	if err != nil {
		return func() {}, false, nil
	}
	lockPath := filepath.Join(dir, "instance.lock")
	f, err := os.OpenFile(lockPath, os.O_CREATE|os.O_RDWR, 0o600)
	if err != nil {
		return nil, false, err
	}
	if err := syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		_ = f.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) || errors.Is(err, syscall.EAGAIN) {
			return nil, true, nil
		}
		return nil, false, err
	}
	return func() {
		_ = syscall.Flock(int(f.Fd()), syscall.LOCK_UN)
		_ = f.Close()
	}, false, nil
}
