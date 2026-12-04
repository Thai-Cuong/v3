package handlers

import (
	"context"
	"encoding/base64"
	"encoding/json"
	"math"
	"os"
	"path/filepath"
	"time"

	"svs/desktop/internal/media"
)

// Semaphore abstracts a runtime-adjustable concurrency limiter slot.
type Semaphore interface {
	Acquire(ctx context.Context) error
	Release()
}

// HandleDownload downloads a remote MP4 video into the local AssetStore.
func HandleDownload(ctx context.Context, payload map[string]any, store *media.AssetStore, sem Semaphore) (bool, string, map[string]any) {
	if sem != nil {
		if err := sem.Acquire(ctx); err != nil {
			return false, "cancelled", nil
		}
		defer sem.Release()
	}
	assetID, _ := payload["asset_id"].(string)
	cdnURL, _ := payload["cdn_url"].(string)
	ttToken, _ := payload["tt_chain_token"].(string)
	res, err := media.DownloadMP4(ctx, store, assetID, cdnURL, ttToken)
	if err != nil {
		return false, err.Error(), nil
	}
	return true, "", map[string]any{
		"asset_id":    res.AssetID,
		"file_size":   res.FileSize,
		"md5":         res.MD5Hex,
		"sha256":      res.SHA256Hex,
		"width":       res.Width,
		"height":      res.Height,
		"duration_ms": res.DurationMS,
	}
}

// HandleMix renders a mixed video from a local source asset into RenderDir.
func HandleMix(ctx context.Context, payload map[string]any, store *media.AssetStore, sem Semaphore) (bool, string, map[string]any) {
	if sem != nil {
		if err := sem.Acquire(ctx); err != nil {
			return false, "cancelled", nil
		}
		defer sem.Release()
	}
	srcAsset, _ := payload["src_asset_id"].(string)
	dstAsset, _ := payload["dst_asset_id"].(string)
	if err := media.ValidateAssetID(dstAsset); err != nil {
		return false, err.Error(), nil
	}
	srcPath, _, ok := store.Exists(srcAsset)
	if !ok {
		store.PruneMissingAsset(srcAsset)
		return false, "source_asset_not_found: " + srcAsset, nil
	}
	dstPath := filepath.Join(store.RenderDir(), dstAsset+".mp4")
	var opt media.MixOptions
	if rawOpt, err := json.Marshal(payload["options"]); err == nil {
		_ = json.Unmarshal(rawOpt, &opt)
	}
	mixCtx, mixCancel := context.WithTimeout(ctx, 20*time.Minute)
	defer mixCancel()
	meta, err := media.RunMix(mixCtx, srcPath, dstPath, opt)
	if err != nil {
		return false, err.Error(), nil
	}
	_ = store.Put(dstAsset, dstPath)
	return true, "", map[string]any{
		"asset_id":    dstAsset,
		"file_size":   meta.FileSize,
		"duration_ms": meta.DurationMS,
		"width":       meta.Width,
		"height":      meta.Height,
		"fps":         meta.FPS,
		"md5":         meta.MD5,
		"sha256":      meta.SHA256,
		"encoder":     meta.ResolvedEncoder,
	}
}

// HandleProbe probes video metadata for an existing asset.
func HandleProbe(ctx context.Context, payload map[string]any, store *media.AssetStore) (bool, string, map[string]any) {
	assetID, _ := payload["asset_id"].(string)
	p, sz, ok := store.Exists(assetID)
	if !ok {
		return false, "asset_not_found", nil
	}
	probeCtx, probeCancel := context.WithTimeout(ctx, 30*time.Second)
	defer probeCancel()
	meta, _ := media.ProbeVideoMeta(probeCtx, p)
	meta.FileSize = sz
	return true, "", map[string]any{
		"asset_id":    assetID,
		"exists":      true,
		"file_size":   meta.FileSize,
		"width":       meta.Width,
		"height":      meta.Height,
		"duration_ms": meta.DurationMS,
		"fps":         meta.FPS,
		"video_codec": meta.VideoCodec,
		"has_audio":   meta.HasAudio,
	}
}

// HandleCheckAssets checks existence and file sizes for a list of asset IDs.
func HandleCheckAssets(payload map[string]any, store *media.AssetStore) (bool, string, map[string]any) {
	rawIDs, _ := payload["asset_ids"].([]any)
	found := make(map[string]int64)
	for _, r := range rawIDs {
		if id, ok := r.(string); ok {
			if _, sz, ex := store.Exists(id); ex {
				found[id] = sz
			}
		}
	}
	return true, "", map[string]any{"assets": found}
}

// HandleDeleteAsset removes an asset from disk and the store index.
func HandleDeleteAsset(payload map[string]any, store *media.AssetStore) (bool, string, map[string]any) {
	assetID, _ := payload["asset_id"].(string)
	if err := store.Delete(assetID); err != nil {
		return false, err.Error(), nil
	}
	return true, "", map[string]any{"deleted": true, "asset_id": assetID}
}

// HandleExtractFrame extracts a single JPEG frame at timestamp sec and returns base64.
func HandleExtractFrame(ctx context.Context, payload map[string]any, store *media.AssetStore, extractFrameSem chan struct{}) (bool, string, map[string]any) {
	assetID, _ := payload["asset_id"].(string)
	sec, _ := payload["sec"].(float64)
	if math.IsNaN(sec) || math.IsInf(sec, 0) {
		return false, "invalid_time_param", nil
	}
	srcPath, _, ok := store.Exists(assetID)
	if !ok {
		store.PruneMissingAsset(assetID)
		return false, "asset_not_found", nil
	}
	select {
	case extractFrameSem <- struct{}{}:
		defer func() { <-extractFrameSem }()
	case <-ctx.Done():
		return false, "cancelled", nil
	}
	tmpF, err := os.CreateTemp(store.ThumbDir(), assetID+"_rpc_frame_*.jpg")
	if err != nil {
		return false, err.Error(), nil
	}
	tmpJPG := tmpF.Name()
	_ = tmpF.Close()
	defer os.Remove(tmpJPG)
	frameCtx, frameCancel := context.WithTimeout(ctx, 30*time.Second)
	defer frameCancel()
	if err := media.ExtractFrameJPEG(frameCtx, srcPath, sec, tmpJPG); err != nil {
		return false, err.Error(), nil
	}
	raw, err := os.ReadFile(tmpJPG)
	if err != nil {
		return false, err.Error(), nil
	}
	return true, "", map[string]any{
		"image_b64": base64.StdEncoding.EncodeToString(raw),
	}
}
