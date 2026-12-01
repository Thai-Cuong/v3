//go:build !windows

package config

import "fmt"

const dpapiPrefix = "dpapi:"

func isDPAPIAvailable() bool {
	return false
}

func protectToken(plaintext string) (string, error) {
	return "", fmt.Errorf("dpapi not supported on this platform")
}

func unprotectToken(encoded string) (string, error) {
	return "", fmt.Errorf("dpapi not supported on this platform")
}
