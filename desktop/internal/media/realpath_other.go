//go:build !windows

package media

import "path/filepath"

func evalRealPath(p string) (string, error) {
	return filepath.EvalSymlinks(p)
}
