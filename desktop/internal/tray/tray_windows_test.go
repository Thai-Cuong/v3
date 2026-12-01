//go:build windows

package tray

import (
	"testing"
	"unsafe"
)

func TestLoadAppIconFromEmbeddedICO(t *testing.T) {
	if len(appIconICO) < 22 {
		t.Fatalf("expected embedded app.ico to be non-empty, got %d bytes", len(appIconICO))
	}
	hIcon, owned := loadAppIcon(0)
	if hIcon == 0 {
		t.Fatal("expected loadAppIcon(0) to return non-zero HICON")
	}
	if !owned {
		t.Fatalf("expected loadAppIcon(0) to load brand icon from embedded app.ico (owned=true), fell back to shared/default icon")
	}
	t.Cleanup(func() {
		_, _, _ = procDestroyIcon.Call(hIcon)
	})
}

func TestMenuItemFlagsForRepair(t *testing.T) {
	onlineFlags := menuItemFlagsForRepair(StatusOnline)
	if onlineFlags&(mfDisabled|mfGrayed) != (mfDisabled | mfGrayed) {
		t.Fatalf("expected StatusOnline repair flags to include mfDisabled|mfGrayed, got 0x%x", onlineFlags)
	}
	for _, st := range []Status{StatusOffline, StatusUnpaired, StatusAuthRevoked, StatusConnecting} {
		flags := menuItemFlagsForRepair(st)
		if flags&(mfDisabled|mfGrayed) != 0 {
			t.Fatalf("expected %q repair flags to be enabled (not disabled/grayed), got 0x%x", st, flags)
		}
	}
}

func TestRGBColorRefAndStatusMenuFont(t *testing.T) {
	// Win32 COLORREF is 0x00BBGGRR.
	r, g, b := StatusColorRGB(StatusOnline)
	if got, want := rgbColorRef(r, g, b), uint32(0x004AA316); got != want {
		t.Fatalf("Online COLORREF: got 0x%08x, want 0x%08x", got, want)
	}
	r, g, b = StatusColorRGB(StatusOffline)
	if got, want := rgbColorRef(r, g, b), uint32(0x002626DC); got != want {
		t.Fatalf("Offline COLORREF: got 0x%08x, want 0x%08x", got, want)
	}

	if sz := unsafe.Sizeof(logFontW{}); sz != 92 {
		t.Fatalf("unexpected LOGFONTW size: got %d, want 92", sz)
	}
	if sz := unsafe.Sizeof(nonClientMetricsW{}); sz != 504 {
		t.Fatalf("unexpected NONCLIENTMETRICSW size: got %d, want 504", sz)
	}

	hFont := createStatusMenuFont(0)
	if hFont == 0 {
		t.Fatal("expected createStatusMenuFont(0) to return non-zero HFONT")
	}
	t.Cleanup(func() {
		_, _, _ = procDeleteObject.Call(hFont)
	})
}

func TestResolveWebURLPrefersGetWebURL(t *testing.T) {
	cb := Callbacks{
		GetServerURL: func() string { return "http://127.0.0.1:8080" },
		GetWebURL:    func() string { return "http://127.0.0.1:5174" },
	}
	if got := resolveWebURL(cb); got != "http://127.0.0.1:5174" {
		t.Fatalf("expected GetWebURL to take precedence, got %q", got)
	}
}

func TestHandleMeasureItemStatusRow(t *testing.T) {
	hFont := createStatusMenuFont(0)
	if hFont == 0 {
		t.Fatal("expected valid HFONT")
	}
	defer procDeleteObject.Call(hFont)

	mgr := &Manager{
		menuStatus: StatusOnline,
		menuFont:   hFont,
	}
	mis := measureItemStruct{
		CtlType: odtMenu,
		ItemID:  menuIDStatus,
	}
	if !mgr.handleMeasureItem(uintptr(unsafe.Pointer(&mis))) {
		t.Fatal("expected handleMeasureItem to handle menuIDStatus")
	}
	if mis.ItemWidth < 160 || mis.ItemHeight < 24 {
		t.Fatalf("unexpected measured dimensions: width=%d height=%d", mis.ItemWidth, mis.ItemHeight)
	}

	other := measureItemStruct{
		CtlType: odtMenu,
		ItemID:  menuIDOpenWeb,
	}
	if mgr.handleMeasureItem(uintptr(unsafe.Pointer(&other))) {
		t.Fatal("expected handleMeasureItem to ignore non-status menu IDs")
	}
}
