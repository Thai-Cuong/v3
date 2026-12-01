package tray

// Status represents the desktop companion connection state displayed in the System Tray.
type Status string

const (
	StatusUnpaired    Status = "unpaired"
	StatusConnecting  Status = "connecting"
	StatusOnline      Status = "online"
	StatusOffline     Status = "offline"
	StatusAuthRevoked Status = "auth_revoked"
)

// StatusLabel returns the Vietnamese menu label for the current tray status.
func StatusLabel(s Status) string {
	switch s {
	case StatusOnline:
		return "● Trạng thái: Online"
	case StatusOffline:
		return "● Trạng thái: Offline"
	case StatusConnecting:
		return "● Trạng thái: Đang kết nối..."
	case StatusAuthRevoked:
		return "● Trạng thái: Cần ghép nối lại (401)"
	default:
		return "● Trạng thái: Chưa ghép nối"
	}
}

// StatusColorRGB returns the RGB color used to paint the status line in the System Tray menu.
func StatusColorRGB(s Status) (r, g, b uint8) {
	switch s {
	case StatusOnline:
		return 22, 163, 74 // #16A34A (green)
	case StatusConnecting:
		return 217, 119, 6 // #D97706 (amber)
	case StatusOffline, StatusAuthRevoked, StatusUnpaired:
		return 220, 38, 38 // #DC2626 (red)
	default:
		return 220, 38, 38 // #DC2626 (red)
	}
}

// TooltipText returns the system tray hover tooltip text (<= 127 UTF-16 code units).
func TooltipText(s Status) string {
	switch s {
	case StatusOnline:
		return "Shopee Video Studio — Online"
	case StatusOffline:
		return "Shopee Video Studio — Offline"
	case StatusConnecting:
		return "Shopee Video Studio — Đang kết nối..."
	case StatusAuthRevoked:
		return "Shopee Video Studio — Cần ghép nối lại (401)"
	default:
		return "Shopee Video Studio — Chưa ghép nối"
	}
}

// Callbacks wires tray actions back to the main companion application.
type Callbacks struct {
	GetServerURL    func() string
	GetWebURL       func() string
	OnRepair        func()
	GetDataDir      func() string
	OnChangeDataDir func(newDir string) error
	OnQuit          func()
}
