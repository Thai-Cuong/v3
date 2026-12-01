package tray

import "testing"

func TestStatusLabelsAndTooltips(t *testing.T) {
	cases := []Status{StatusUnpaired, StatusConnecting, StatusOnline, StatusOffline, StatusAuthRevoked}
	for _, st := range cases {
		if StatusLabel(st) == "" {
			t.Fatalf("empty status label for %q", st)
		}
		if tip := TooltipText(st); tip == "" || len(tip) >= 128 {
			t.Fatalf("invalid tooltip for %q: %q", st, tip)
		}
	}
	if got := StatusLabel(StatusOnline); got != "● Trạng thái: Online" {
		t.Fatalf("unexpected online label: %q", got)
	}
	if got := StatusLabel(StatusOffline); got != "● Trạng thái: Offline" {
		t.Fatalf("unexpected offline label: %q", got)
	}
	if got := StatusLabel(StatusUnpaired); got != "● Trạng thái: Chưa ghép nối" {
		t.Fatalf("unexpected unpaired label: %q", got)
	}
	if got := StatusLabel(StatusAuthRevoked); got != "● Trạng thái: Cần ghép nối lại (401)" {
		t.Fatalf("unexpected auth revoked label: %q", got)
	}
	if got := StatusLabel(StatusConnecting); got != "● Trạng thái: Đang kết nối..." {
		t.Fatalf("unexpected connecting label: %q", got)
	}
}

func TestStatusColorRGB(t *testing.T) {
	if r, g, b := StatusColorRGB(StatusOnline); r != 22 || g != 163 || b != 74 {
		t.Fatalf("expected Online green RGB(22,163,74), got (%d,%d,%d)", r, g, b)
	}
	for _, redStatus := range []Status{StatusOffline, StatusUnpaired, StatusAuthRevoked} {
		if r, g, b := StatusColorRGB(redStatus); r != 220 || g != 38 || b != 38 {
			t.Fatalf("expected %q red RGB(220,38,38), got (%d,%d,%d)", redStatus, r, g, b)
		}
	}
	if r, g, b := StatusColorRGB(StatusConnecting); r != 217 || g != 119 || b != 6 {
		t.Fatalf("expected Connecting amber RGB(217,119,6), got (%d,%d,%d)", r, g, b)
	}
}
