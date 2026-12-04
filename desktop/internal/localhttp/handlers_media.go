package localhttp

import (
	"context"
	"math"
	"net/http"
	"os"
	"path/filepath"
	"strconv"
	"strings"
	"sync"
	"time"

	"svs/desktop/internal/media"
)

var (
	frameSem    = make(chan struct{}, 2)
	thumbSem    = make(chan struct{}, 2)
	thumbFlight struct {
		mu sync.Mutex
		m  map[string]chan struct{}
	}
)

func (h *serverHandlers) handleMedia(w http.ResponseWriter, r *http.Request) {
	setCORS(w, r, h.getOrigins()...)
	if r.Method == http.MethodOptions {
		w.WriteHeader(http.StatusNoContent)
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
	assetID := strings.TrimPrefix(r.URL.Path, "/media/")
	p, ok := store.Get(assetID)
	if !ok || !store.IsInsideAllowedDir(p) {
		http.NotFound(w, r)
		return
	}
	http.ServeFile(w, r, p)
}

func (h *serverHandlers) handleThumb(w http.ResponseWriter, r *http.Request) {
	setCORS(w, r, h.getOrigins()...)
	if r.Method == http.MethodOptions {
		w.WriteHeader(http.StatusNoContent)
		return
	}
	if !h.checkAuth(r) {
		http.Error(w, "unauthorized", http.StatusUnauthorized)
		return
	}
	assetID := strings.TrimPrefix(r.URL.Path, "/thumb/")
	if err := media.ValidateAssetID(assetID); err != nil {
		http.NotFound(w, r)
		return
	}
	store := h.getStore()
	if store == nil {
		http.Error(w, "store_unavailable", http.StatusServiceUnavailable)
		return
	}
	thumbPath := filepath.Join(store.ThumbDir(), assetID+".jpg")
	if _, err := os.Stat(thumbPath); err != nil {
		srcPath, ok := store.Get(assetID)
		if !ok || !store.IsInsideAllowedDir(srcPath) {
			http.NotFound(w, r)
			return
		}
		// Singleflight deduplication per assetID + bounded FFmpeg concurrency
		thumbFlight.mu.Lock()
		if thumbFlight.m == nil {
			thumbFlight.m = make(map[string]chan struct{})
		}
		if waitCh, busy := thumbFlight.m[assetID]; busy {
			thumbFlight.mu.Unlock()
			select {
			case <-waitCh:
			case <-r.Context().Done():
				http.Error(w, "request_cancelled", http.StatusRequestTimeout)
				return
			}
		} else {
			doneCh := make(chan struct{})
			thumbFlight.m[assetID] = doneCh
			thumbFlight.mu.Unlock()

			func() {
				defer func() {
					thumbFlight.mu.Lock()
					delete(thumbFlight.m, assetID)
					thumbFlight.mu.Unlock()
					close(doneCh)
				}()
				select {
				case thumbSem <- struct{}{}:
					defer func() { <-thumbSem }()
				case <-r.Context().Done():
					return
				}
				if _, statErr := os.Stat(thumbPath); statErr == nil {
					return
				}
				tmpF, tErr := os.CreateTemp(store.ThumbDir(), assetID+"_thumb_*.jpg")
				if tErr != nil {
					return
				}
				tmpName := tmpF.Name()
				_ = tmpF.Close()
				// Detach shared thumbnail extraction from leader's r.Context() so cancelling requester A does not fail waiter B.
				tCtx, tCancel := context.WithTimeout(context.Background(), 30*time.Second)
				defer tCancel()
				if err := media.ExtractThumbnailJPEG(tCtx, srcPath, tmpName); err != nil {
					_ = os.Remove(tmpName)
					return
				}
				if err := os.Rename(tmpName, thumbPath); err != nil {
					_ = os.Remove(tmpName)
				}
			}()
		}
		if _, statErr := os.Stat(thumbPath); statErr != nil {
			http.Error(w, "thumb_failed", http.StatusInternalServerError)
			return
		}
	}
	if !store.IsInsideAllowedDir(thumbPath) {
		http.NotFound(w, r)
		return
	}
	w.Header().Set("Content-Type", "image/jpeg")
	w.Header().Set("X-Content-Type-Options", "nosniff")
	w.Header().Set("Cache-Control", "private, max-age=3600")
	http.ServeFile(w, r, thumbPath)
}

func (h *serverHandlers) handleFrame(w http.ResponseWriter, r *http.Request) {
	setCORS(w, r, h.getOrigins()...)
	if r.Method == http.MethodOptions {
		w.WriteHeader(http.StatusNoContent)
		return
	}
	if !h.checkAuth(r) {
		http.Error(w, "unauthorized", http.StatusUnauthorized)
		return
	}
	assetID := strings.TrimPrefix(r.URL.Path, "/frame/")
	if err := media.ValidateAssetID(assetID); err != nil {
		http.NotFound(w, r)
		return
	}
	store := h.getStore()
	if store == nil {
		http.Error(w, "store_unavailable", http.StatusServiceUnavailable)
		return
	}
	srcPath, ok := store.Get(assetID)
	if !ok || !store.IsInsideAllowedDir(srcPath) {
		http.NotFound(w, r)
		return
	}
	sec := 0.5
	if tRaw := strings.TrimSpace(r.URL.Query().Get("t")); tRaw != "" {
		parsed, pErr := strconv.ParseFloat(tRaw, 64)
		if pErr != nil || math.IsNaN(parsed) || math.IsInf(parsed, 0) {
			http.Error(w, "invalid_time_param", http.StatusBadRequest)
			return
		}
		if parsed < 0 {
			sec = 0.5
		} else {
			sec = parsed
		}
	}

	select {
	case frameSem <- struct{}{}:
		defer func() { <-frameSem }()
	case <-r.Context().Done():
		http.Error(w, "request_cancelled", http.StatusRequestTimeout)
		return
	}

	tmpF, tErr := os.CreateTemp(store.ThumbDir(), assetID+"_frame_*.jpg")
	if tErr != nil {
		http.Error(w, "frame_tmp_failed", http.StatusInternalServerError)
		return
	}
	tmpJPG := tmpF.Name()
	_ = tmpF.Close()
	defer os.Remove(tmpJPG)
	if err := media.ExtractFrameJPEG(r.Context(), srcPath, sec, tmpJPG); err != nil {
		http.Error(w, "frame_failed", http.StatusInternalServerError)
		return
	}
	w.Header().Set("Content-Type", "image/jpeg")
	http.ServeFile(w, r, tmpJPG)
}
