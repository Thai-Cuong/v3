package app

import (
	"bufio"
	"io/fs"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

func TestDesktopGoProductionLineCeilingAndNoLegacyUTLS(t *testing.T) {
	_, thisFile, _, ok := runtime.Caller(0)
	if !ok {
		t.Fatalf("failed to resolve caller path")
	}
	desktopRoot := filepath.Clean(filepath.Join(filepath.Dir(thisFile), "..", ".."))

	// 1. Verify cmd/shopeevideo/main.go < 80 lines and 0 non-test .go files > 650 lines.
	err := filepath.WalkDir(desktopRoot, func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() {
			if d.Name() == ".git" || d.Name() == "vendor" {
				return filepath.SkipDir
			}
			return nil
		}
		if !strings.HasSuffix(d.Name(), ".go") || strings.HasSuffix(d.Name(), "_test.go") {
			return nil
		}
		lines, lErr := countFileLines(path)
		if lErr != nil {
			return lErr
		}
		rel, _ := filepath.Rel(desktopRoot, path)
		relSlash := filepath.ToSlash(rel)
		if relSlash == "cmd/shopeevideo/main.go" && lines >= 80 {
			t.Errorf("cmd/shopeevideo/main.go has %d lines, must be < 80", lines)
		}
		if lines > 650 {
			t.Errorf("production Go file %s has %d lines, exceeds 650-line ceiling", relSlash, lines)
		}
		return nil
	})
	if err != nil {
		t.Fatalf("walk desktop root: %v", err)
	}

	// 2. Verify go.mod contains 0 refraction-networking/utls.
	goModRaw, err := os.ReadFile(filepath.Join(desktopRoot, "go.mod"))
	if err != nil {
		t.Fatalf("read go.mod: %v", err)
	}
	if strings.Contains(string(goModRaw), "refraction-networking/utls") {
		t.Fatalf("desktop/go.mod still references refraction-networking/utls")
	}
}

func countFileLines(path string) (int, error) {
	f, err := os.Open(path)
	if err != nil {
		return 0, err
	}
	defer f.Close()
	sc := bufio.NewScanner(f)
	sc.Buffer(make([]byte, 0, 64*1024), 4*1024*1024)
	n := 0
	for sc.Scan() {
		n++
	}
	return n, sc.Err()
}
