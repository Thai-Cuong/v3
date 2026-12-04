package localhttp

import (
	"crypto/md5"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"net/http"
	"os"
	"path/filepath"

	"svs/desktop/internal/media"
)

const maxLocalImportBytes = 500 * 1024 * 1024 // 500 MB

var importSem = make(chan struct{}, 2)

// handleLocalImport handles POST /local/import (0 bytes through VPS) for local-video / Excel sheet workflow.
func (h *serverHandlers) handleLocalImport(w http.ResponseWriter, r *http.Request) {
	setCORS(w, r, h.getOrigins()...)
	if r.Method == http.MethodOptions {
		w.WriteHeader(http.StatusNoContent)
		return
	}
	if r.Method != http.MethodPost {
		http.Error(w, "method_not_allowed", http.StatusMethodNotAllowed)
		return
	}
	if !h.checkAuth(r) {
		http.Error(w, "unauthorized", http.StatusUnauthorized)
		return
	}
	store := h.getStore()
	if store == nil {
		http.Error(w, "store_unavailable", http.StatusServiceUnavailable)
		return
	}
	select {
	case importSem <- struct{}{}:
		defer func() { <-importSem }()
	case <-r.Context().Done():
		http.Error(w, "request_cancelled", http.StatusRequestTimeout)
		return
	}
	tmp, err := os.CreateTemp(store.MediaDir(), "import_*.part")
	if err != nil {
		http.Error(w, "create_temp_failed", http.StatusInternalServerError)
		return
	}
	tmpName := tmp.Name()
	hMD5 := md5.New()
	hSHA := sha256.New()
	n, err := io.Copy(io.MultiWriter(tmp, hMD5, hSHA), io.LimitReader(r.Body, maxLocalImportBytes+1))
	_ = tmp.Close()
	if n > maxLocalImportBytes {
		_ = os.Remove(tmpName)
		http.Error(w, "file_too_large", http.StatusRequestEntityTooLarge)
		return
	}
	if err != nil || n < 1024 {
		_ = os.Remove(tmpName)
		http.Error(w, "invalid_video_upload", http.StatusBadRequest)
		return
	}

	if !media.IsValidVideoMagicHeader(tmpName) {
		_ = os.Remove(tmpName)
		http.Error(w, "invalid_video_file", http.StatusBadRequest)
		return
	}
	meta, probeErr := media.ProbeVideoMeta(r.Context(), tmpName)
	if probeErr != nil && media.ResolveFFprobePath() != "" {
		_ = os.Remove(tmpName)
		http.Error(w, "invalid_video_file", http.StatusBadRequest)
		return
	}

	shaHex := hex.EncodeToString(hSHA.Sum(nil))
	assetID := "local_" + shaHex[:22]
	dstPath := filepath.Join(store.MediaDir(), assetID+".mp4")
	stDst, alreadyExistedErr := os.Stat(dstPath)
	alreadyExisted := alreadyExistedErr == nil && stDst.Size() > 0
	if alreadyExisted {
		_ = os.Remove(tmpName)
	} else if err := os.Rename(tmpName, dstPath); err != nil {
		_ = os.Remove(tmpName)
		// Re-check if a concurrent duplicate upload just finished creating the same content-addressed file.
		if stAfter, statErr := os.Stat(dstPath); statErr == nil && stAfter.Size() > 0 {
			alreadyExisted = true
		} else {
			http.Error(w, "store_failed", http.StatusInternalServerError)
			return
		}
	}
	if err := store.Put(assetID, dstPath); err != nil {
		if !alreadyExisted {
			_ = os.Remove(dstPath)
		}
		http.Error(w, "store_index_failed", http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "application/json")
	_ = json.NewEncoder(w).Encode(map[string]any{
		"asset_id":    assetID,
		"file_size":   n,
		"sha256":      shaHex,
		"md5":         hex.EncodeToString(hMD5.Sum(nil)),
		"duration_ms": meta.DurationMS,
		"width":       meta.Width,
		"height":      meta.Height,
	})
}
