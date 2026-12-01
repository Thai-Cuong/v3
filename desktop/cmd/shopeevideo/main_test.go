package main

import (
	"net"
	"testing"
)

func TestBindPreviewListenerFallsBackWhenPortBusy(t *testing.T) {
	occupied, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatal(err)
	}
	defer occupied.Close()

	busyAddr := occupied.Addr().String()
	ln, actualAddr, err := bindPreviewListener(busyAddr)
	if err != nil {
		t.Fatalf("bindPreviewListener should fall back when %s is busy, got err: %v", busyAddr, err)
	}
	defer ln.Close()

	if actualAddr == busyAddr || actualAddr == "" {
		t.Fatalf("expected dynamic fallback address different from %s, got %q", busyAddr, actualAddr)
	}
}
