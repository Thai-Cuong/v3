package media

import (
	"bytes"
	"io"
	"os"
)

// IsValidVideoMagicBytes validates MP4/MOV ISO BMFF container atoms (including "skip")
// or WebM/Matroska EBML magic bytes from at least the first 12 bytes of a file.
func IsValidVideoMagicBytes(hdr []byte) bool {
	if len(hdr) < 12 {
		return false
	}
	// WebM / Matroska EBML header: 0x1A 0x45 0xDF 0xA3
	if bytes.Equal(hdr[0:4], []byte{0x1A, 0x45, 0xDF, 0xA3}) {
		return true
	}
	// ISO BMFF (MP4 / MOV): 4-byte box size followed by known top-level box type at offset 4..8
	switch string(hdr[4:8]) {
	case "ftyp", "moov", "mdat", "wide", "free", "skip":
		return true
	}
	return false
}

// IsValidVideoMagicHeader opens path and checks for valid MP4/MOV ISO BMFF container atoms
// (including "skip") or WebM/MKV EBML magic bytes.
func IsValidVideoMagicHeader(path string) bool {
	f, err := os.Open(path)
	if err != nil {
		return false
	}
	defer f.Close()
	var hdr [16]byte
	n, err := io.ReadFull(f, hdr[:12])
	if err != nil || n < 12 {
		return false
	}
	return IsValidVideoMagicBytes(hdr[:n])
}
