//go:build !windows

package main

func confirmRePair(_ string) bool {
	return true
}
