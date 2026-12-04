//go:build windows

package pairing

import (
	"fmt"
	"os"

	"golang.org/x/sys/windows/registry"
)

// RegisterURIScheme registers `shopeevideo://` under HKCU (no Admin rights required)
// so clicking "Kết nối ShopeeVideo.exe" in the browser pairs automatically.
func RegisterURIScheme() error {
	exePath, err := os.Executable()
	if err != nil {
		return err
	}
	k, _, err := registry.CreateKey(registry.CURRENT_USER, `Software\Classes\shopeevideo`, registry.SET_VALUE)
	if err != nil {
		return err
	}
	defer k.Close()
	if err := k.SetStringValue("", "URL:ShopeeVideo Protocol"); err != nil {
		return err
	}
	if err := k.SetStringValue("URL Protocol", ""); err != nil {
		return err
	}

	cmdKey, _, err := registry.CreateKey(registry.CURRENT_USER, `Software\Classes\shopeevideo\shell\open\command`, registry.SET_VALUE)
	if err != nil {
		return err
	}
	defer cmdKey.Close()
	return cmdKey.SetStringValue("", fmt.Sprintf(`"%s" -- "%%1"`, exePath))
}
