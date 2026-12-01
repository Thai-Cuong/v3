package logging

import (
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"sync"
	"testing"
)

func TestRollingWriterRotatesAndCapsBackups(t *testing.T) {
	dir := t.TempDir()
	logPath := filepath.Join(dir, "shopeevideo.log")

	rw, err := NewRollingWriter(logPath, 100, 3, nil)
	if err != nil {
		t.Fatalf("NewRollingWriter failed: %v", err)
	}
	defer rw.Close()

	// Write enough lines to trigger at least 5 rotations.
	line := strings.Repeat("A", 40) + "\n"
	for i := 0; i < 20; i++ {
		if _, err := rw.Write([]byte(fmt.Sprintf("%02d:%s", i, line))); err != nil {
			t.Fatalf("write %d failed: %v", i, err)
		}
	}
	if err := rw.Close(); err != nil {
		t.Fatalf("Close failed: %v", err)
	}

	for _, name := range []string{"shopeevideo.log", "shopeevideo.log.1", "shopeevideo.log.2", "shopeevideo.log.3"} {
		st, err := os.Stat(filepath.Join(dir, name))
		if err != nil || st.Size() == 0 {
			t.Fatalf("expected non-empty rotated log %s, err=%v", name, err)
		}
	}
	if _, err := os.Stat(filepath.Join(dir, "shopeevideo.log.4")); !os.IsNotExist(err) {
		t.Fatalf("expected backup .4 NOT to exist (maxBackups=3)")
	}
}

func TestRollingWriterConcurrentSafe(t *testing.T) {
	dir := t.TempDir()
	logPath := filepath.Join(dir, "concurrent.log")
	rw, err := NewRollingWriter(logPath, 256, 3, nil)
	if err != nil {
		t.Fatal(err)
	}
	defer rw.Close()

	var wg sync.WaitGroup
	for g := 0; g < 8; g++ {
		wg.Add(1)
		go func(id int) {
			defer wg.Done()
			for i := 0; i < 30; i++ {
				_, _ = rw.Write([]byte(fmt.Sprintf("goroutine-%d line-%d payload\n", id, i)))
			}
		}(g)
	}
	wg.Wait()
}

func TestRollingWriterSwitchPathConcurrentSafe(t *testing.T) {
	dirA := filepath.Join(t.TempDir(), "dataA", "logs")
	dirB := filepath.Join(t.TempDir(), "dataB", "logs")
	dirC := filepath.Join(t.TempDir(), "dataC", "logs")

	pathA := filepath.Join(dirA, DefaultLogFile)
	pathB := filepath.Join(dirB, DefaultLogFile)
	pathC := filepath.Join(dirC, DefaultLogFile)

	rw, err := NewRollingWriter(pathA, 4096, 2, nil)
	if err != nil {
		t.Fatalf("NewRollingWriter failed: %v", err)
	}
	defer rw.Close()

	if _, err := rw.Write([]byte("before-switch-A\n")); err != nil {
		t.Fatalf("initial write failed: %v", err)
	}

	var wg sync.WaitGroup
	for g := 0; g < 6; g++ {
		wg.Add(1)
		go func(id int) {
			defer wg.Done()
			for i := 0; i < 40; i++ {
				_, _ = rw.Write([]byte(fmt.Sprintf("worker-%d msg-%d\n", id, i)))
			}
		}(g)
	}

	if err := rw.SwitchPath(pathB); err != nil {
		t.Fatalf("SwitchPath to B failed: %v", err)
	}
	if err := rw.SwitchPath(pathC); err != nil {
		t.Fatalf("SwitchPath to C failed: %v", err)
	}
	wg.Wait()

	if _, err := rw.Write([]byte("after-switch-C\n")); err != nil {
		t.Fatalf("write after switch failed: %v", err)
	}
	if got := rw.Path(); got != filepath.Clean(pathC) {
		t.Fatalf("expected active path %q, got %q", filepath.Clean(pathC), got)
	}
	if err := rw.Close(); err != nil {
		t.Fatalf("Close failed: %v", err)
	}

	rawA, err := os.ReadFile(pathA)
	if err != nil || !strings.Contains(string(rawA), "before-switch-A") {
		t.Fatalf("expected pathA to retain pre-switch log, err=%v content=%q", err, string(rawA))
	}
	rawC, err := os.ReadFile(pathC)
	if err != nil || !strings.Contains(string(rawC), "after-switch-C") {
		t.Fatalf("expected pathC to contain post-switch log, err=%v content=%q", err, string(rawC))
	}
}
