//go:build !windows

package tray

// Manager is a no-op tray stub on non-Windows platforms.
type Manager struct{}

func New(initial Status, cb Callbacks) *Manager { return &Manager{} }
func (m *Manager) Start() error                 { return nil }
func (m *Manager) SetStatus(st Status)                             {}
func (m *Manager) ShowBalloon(title, msg string, isWarning bool)   {}
func (m *Manager) Close()                                          {}

func IsAutostartEnabled() bool        { return false }
func SetAutostartEnabled(bool) error  { return nil }
