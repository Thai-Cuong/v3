package logging

import (
	"fmt"
	"io"
	"log"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"time"
)

const (
	DefaultMaxBytes   = 10 << 20 // 10 MB per log file
	DefaultMaxBackups = 3        // shopeevideo.log.1 .. .3
	DefaultLogFile    = "shopeevideo.log"
)

// DefaultLogDir returns `%LocalAppData%\ShopeeVideoStudio\logs` on Windows
// (or `<UserCacheDir>/ShopeeVideoStudio/logs` on other platforms).
func DefaultLogDir() string {
	if runtime.GOOS == "windows" {
		if base := os.Getenv("LOCALAPPDATA"); base != "" {
			return filepath.Join(base, "ShopeeVideoStudio", "logs")
		}
	}
	base, err := os.UserCacheDir()
	if err != nil || base == "" {
		base = os.TempDir()
	}
	return filepath.Join(base, "ShopeeVideoStudio", "logs")
}

// RollingWriter writes logs to a size-bounded file with backup rotation (`.1` .. `.N`).
type RollingWriter struct {
	mu                 sync.Mutex
	path               string
	maxBytes           int64
	maxBackups         int
	file               *os.File
	size               int64
	tee                io.Writer
	closed             bool
	rotateBackoffUntil time.Time
}

// NewRollingWriter opens or creates the rolling log file at `path`.
func NewRollingWriter(path string, maxBytes int64, maxBackups int, tee io.Writer) (*RollingWriter, error) {
	if maxBytes <= 0 {
		maxBytes = DefaultMaxBytes
	}
	if maxBackups < 1 {
		maxBackups = DefaultMaxBackups
	}
	if err := os.MkdirAll(filepath.Dir(path), 0o700); err != nil {
		return nil, err
	}
	rw := &RollingWriter{
		path:       path,
		maxBytes:   maxBytes,
		maxBackups: maxBackups,
		tee:        tee,
	}
	if err := rw.openLocked(); err != nil {
		return nil, err
	}
	return rw, nil
}

func (w *RollingWriter) openLocked() error {
	f, err := os.OpenFile(w.path, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	var sz int64
	if st, err := f.Stat(); err == nil {
		sz = st.Size()
	}
	w.file = f
	w.size = sz
	return nil
}

func (w *RollingWriter) rotateLocked() error {
	if w.file != nil {
		_ = w.file.Sync()
		_ = w.file.Close()
		w.file = nil
	}
	oldest := fmt.Sprintf("%s.%d", w.path, w.maxBackups)
	_ = os.Remove(oldest)
	for i := w.maxBackups - 1; i >= 1; i-- {
		src := fmt.Sprintf("%s.%d", w.path, i)
		dst := fmt.Sprintf("%s.%d", w.path, i+1)
		_ = os.Rename(src, dst)
	}
	if err := os.Rename(w.path, fmt.Sprintf("%s.1", w.path)); err != nil && !os.IsNotExist(err) {
		// On Windows, AV or log viewers can briefly lock shopeevideo.log; back off rotation instead of thrashing.
		w.rotateBackoffUntil = time.Now().Add(30 * time.Second)
	} else {
		w.rotateBackoffUntil = time.Time{}
	}
	return w.openLocked()
}

func (w *RollingWriter) Write(p []byte) (int, error) {
	w.mu.Lock()
	defer w.mu.Unlock()

	if w.closed {
		if w.tee != nil {
			_, _ = w.tee.Write(p)
		}
		return 0, os.ErrClosed
	}
	if w.file == nil {
		if err := w.openLocked(); err != nil {
			return 0, err
		}
	}
	if w.size > 0 && w.size+int64(len(p)) > w.maxBytes && time.Now().After(w.rotateBackoffUntil) {
		if err := w.rotateLocked(); err != nil {
			return 0, err
		}
	}
	n, err := w.file.Write(p)
	w.size += int64(n)
	if w.tee != nil {
		// Ignore stderr write errors (e.g., when launched with -H=windowsgui without console).
		_, _ = w.tee.Write(p)
	}
	return n, err
}

// Path returns the active log file path safely.
func (w *RollingWriter) Path() string {
	w.mu.Lock()
	defer w.mu.Unlock()
	return w.path
}

// SwitchPath atomically switches the rolling log writer to a new file path,
// opening the new destination before closing the previous file so logs are never lost.
func (w *RollingWriter) SwitchPath(newPath string) error {
	clean := strings.TrimSpace(newPath)
	if clean == "" {
		return fmt.Errorf("empty log path")
	}
	clean = filepath.Clean(clean)
	if err := os.MkdirAll(filepath.Dir(clean), 0o700); err != nil {
		return err
	}

	w.mu.Lock()
	defer w.mu.Unlock()

	if filepath.Clean(w.path) == clean && w.file != nil {
		return nil
	}

	f, err := os.OpenFile(clean, os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0o600)
	if err != nil {
		return err
	}
	var sz int64
	if st, statErr := f.Stat(); statErr == nil {
		sz = st.Size()
	}

	if w.file != nil {
		_ = w.file.Sync()
		_ = w.file.Close()
	}
	w.path = clean
	w.file = f
	w.size = sz
	return nil
}

func (w *RollingWriter) Close() error {
	w.mu.Lock()
	defer w.mu.Unlock()
	w.closed = true
	if w.file != nil {
		err := w.file.Close()
		w.file = nil
		return err
	}
	return nil
}

// InitAt initializes standard `log` output to `<logDir>/shopeevideo.log`
// (10 MB x 3 backups) while also teeing to stderr when a console is attached.
func InitAt(logDir string) (*RollingWriter, string, error) {
	dir := strings.TrimSpace(logDir)
	if dir == "" {
		dir = DefaultLogDir()
	}
	dir = filepath.Clean(dir)
	logPath := filepath.Join(dir, DefaultLogFile)
	rw, err := NewRollingWriter(logPath, DefaultMaxBytes, DefaultMaxBackups, os.Stderr)
	if err != nil {
		return nil, dir, err
	}
	log.SetFlags(log.LstdFlags | log.Lmicroseconds)
	log.SetOutput(rw)
	return rw, dir, nil
}

// InitDefault initializes standard `log` output to `%LocalAppData%\ShopeeVideoStudio\logs\shopeevideo.log`
// (10 MB x 3 backups) while also teeing to stderr when a console is attached.
func InitDefault() (string, io.Closer, error) {
	rw, logDir, err := InitAt(DefaultLogDir())
	if err != nil {
		return logDir, nil, err
	}
	return logDir, rw, nil
}
