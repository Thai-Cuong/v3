package handlers

import (
	"context"
	"encoding/json"
	"strings"

	"svs/desktop/internal/media"
)

func parseInt64Payload(payload map[string]any, key string) (int64, bool) {
	raw, exists := payload[key]
	if !exists || raw == nil {
		return 0, false
	}
	switch v := raw.(type) {
	case float64:
		return int64(v), true
	case int:
		return int64(v), true
	case int64:
		return v, true
	case json.Number:
		if n, err := v.Int64(); err == nil {
			return n, true
		}
		if f, err := v.Float64(); err == nil {
			return int64(f), true
		}
	}
	return 0, false
}

// HandleHardwareProfile returns the desktop hardware and encoder profile.
func HandleHardwareProfile(ctx context.Context, payload map[string]any) (bool, string, map[string]any) {
	refresh, _ := payload["refresh"].(bool)
	prof := media.DetectHardwareProfile(ctx, refresh)
	return true, "", map[string]any{
		"os":                 prof.OS,
		"arch":               prof.Arch,
		"cpu_model":          prof.CPUModel,
		"cpu_cores":          prof.CPUCores,
		"ram_gb":             prof.RAMGB,
		"gpu_name":           prof.GPUName,
		"gpu_vendor":         prof.GPUVendor,
		"gpus":               prof.GPUs,
		"ffmpeg_ok":          prof.FFmpegOK,
		"available_encoders": prof.AvailableEncoders,
		"recommended":        prof.Recommended,
	}
}

// HandleDiskStats returns disk usage and FFmpeg installation status.
func HandleDiskStats(store *media.AssetStore) (bool, string, map[string]any) {
	st := store.DiskStats()
	ffOK, ffPath, fpOK := media.CheckFFmpegTools()
	ffInfo := media.FFmpegInstallStatus()
	return true, "", map[string]any{
		"data_dir":             store.RootDir(),
		"media_bytes":          st.MediaBytes,
		"renders_bytes":        st.RendersBytes,
		"thumbs_bytes":         st.ThumbsBytes,
		"total_bytes":          st.TotalBytes,
		"media_count":          st.MediaCount,
		"renders_count":        st.RendersCount,
		"orphan_parts_count":   st.OrphanPartsCount,
		"ffmpeg_ok":            ffOK,
		"ffmpeg_path":          ffPath,
		"ffprobe_ok":           fpOK,
		"ffmpeg_installing":    ffInfo.Installing,
		"ffmpeg_bin_dir":       ffInfo.BinDir,
		"ffmpeg_install_error": ffInfo.LastError,
	}
}

// HandleInstallFFmpeg ensures FFmpeg and FFprobe binaries are installed.
func HandleInstallFFmpeg(ctx context.Context) (bool, string, map[string]any) {
	if err := media.EnsureFFmpegInstalled(ctx); err != nil {
		return false, err.Error(), nil
	}
	info := media.FFmpegInstallStatus()
	return true, "", map[string]any{
		"ready":        info.Ready,
		"bin_dir":      info.BinDir,
		"ffmpeg_path":  info.FFmpegPath,
		"ffprobe_path": info.FFprobePath,
	}
}

// HandleCleanupStorage runs unified DiskGC across MediaDir, RenderDir, and ThumbDir
// with retention age, LRU cap (default 10 GB), and protected_asset_ids (preserving _frame thumbnails).
func HandleCleanupStorage(payload map[string]any, store *media.AssetStore) (bool, string, map[string]any) {
	retDays := 0
	if v, ok := parseInt64Payload(payload, "retention_days"); ok {
		retDays = int(v)
	}
	cleanParts := true
	if v, ok := payload["clean_parts"].(bool); ok {
		cleanParts = v
	}
	protectedSet := make(map[string]bool)
	switch rawProt := payload["protected_asset_ids"].(type) {
	case []any:
		for _, item := range rawProt {
			if id, ok := item.(string); ok {
				id = strings.TrimSpace(id)
				if id != "" {
					protectedSet[id] = true
				}
			}
		}
	case []string:
		for _, id := range rawProt {
			id = strings.TrimSpace(id)
			if id != "" {
				protectedSet[id] = true
			}
		}
	}
	var res media.CleanupResult
	if maxBytes, ok := parseInt64Payload(payload, "max_total_bytes"); ok && maxBytes > 0 {
		res = store.CleanupWithPolicy(retDays, cleanParts, protectedSet, maxBytes)
	} else {
		res = store.CleanupWithProtection(retDays, cleanParts, protectedSet)
	}
	removedIDs := res.RemovedAssetIDs
	if removedIDs == nil {
		removedIDs = []string{}
	}
	return true, "", map[string]any{
		"parts_removed":     res.PartsRemoved,
		"renders_removed":   res.RendersRemoved,
		"freed_bytes":       res.FreedBytes,
		"removed_asset_ids": removedIDs,
	}
}

// HandleSyncGCPolicy updates the desktop retention policy received from the backend server.
func HandleSyncGCPolicy(payload map[string]any, store *media.AssetStore) (bool, string, map[string]any) {
	if store == nil {
		return false, "store_unavailable", nil
	}
	retDays, ok := parseInt64Payload(payload, "retention_days")
	if !ok || retDays <= 0 {
		return false, "invalid_retention_days", nil
	}
	store.SetGCRetentionDays(int(retDays))
	return true, "", map[string]any{
		"retention_days": store.GetGCRetentionDays(),
	}
}
