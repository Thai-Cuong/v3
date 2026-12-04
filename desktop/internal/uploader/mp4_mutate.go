package uploader

import "svs/desktop/internal/media"

// MutateMP4FreeBox delegates to the single media.MutateMP4FreeBox SSOT so upload flows
// can append a valid ISO BMFF `free` atom to randomize MP4 MD5 without duplicating box logic.
func MutateMP4FreeBox(srcPath, dstPath string) (md5Hex string, size int64, err error) {
	return media.MutateMP4FreeBox(srcPath, dstPath)
}
