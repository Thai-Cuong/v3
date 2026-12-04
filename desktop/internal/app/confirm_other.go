//go:build !windows

package app

func confirmRePair(_ string) bool {
	return true
}
