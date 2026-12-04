package handlers

import (
	"context"
	"log"
	"math"
	"os"
	"time"

	"svs/desktop/internal/media"
	"svs/desktop/internal/uploader"
)

// HandleUploadCDN mutates the MP4 free box, uploads to S3 SigV4 / Wangsu fallback,
// probes metadata, and extracts + uploads the video cover image.
func HandleUploadCDN(ctx context.Context, payload map[string]any, store *media.AssetStore, sem Semaphore) (bool, string, map[string]any) {
	if sem != nil {
		if err := sem.Acquire(ctx); err != nil {
			return false, "cancelled", nil
		}
		defer sem.Release()
	}
	uploadCtx, uploadCancel := context.WithTimeout(ctx, 15*time.Minute)
	defer uploadCancel()

	assetID, _ := payload["local_asset_id"].(string)
	if err := media.ValidateAssetID(assetID); err != nil {
		return false, err.Error(), nil
	}
	s3URL, _ := payload["s3_url"].(string)
	ak, _ := payload["access_key"].(string)
	sk, _ := payload["secret_key"].(string)
	s3VideoURL, _ := payload["s3_video_url"].(string)
	wsURL, _ := payload["wangsu_url"].(string)
	wsToken, _ := payload["wangsu_token"].(string)
	wsVideoURL, _ := payload["wangsu_video_url"].(string)
	vid, _ := payload["vid"].(string)
	cookie, _ := payload["cookie"].(string)
	egressMode, _ := payload["egress_mode"].(string)
	proxyURL, _ := payload["proxy_url"].(string)
	deviceID, _ := payload["device_id"].(string)
	deviceModel, _ := payload["device_model"].(string)
	sdkVer, _ := payload["sdk"].(string)
	var sliceSize int64 = 1048576
	if sf, ok := payload["slice_size"].(float64); ok && sf > 0 {
		sliceSize = int64(sf)
	}

	srcPath, _, ok := store.Exists(assetID)
	if !ok {
		store.PruneMissingAsset(assetID)
		return false, "local_asset_not_found: " + assetID, nil
	}
	mutFile, err := os.CreateTemp(store.RenderDir(), assetID+"_pub_*.mp4")
	if err != nil {
		return false, "create_temp_pub: " + err.Error(), nil
	}
	mutatedPath := mutFile.Name()
	_ = mutFile.Close()
	defer os.Remove(mutatedPath)

	md5Hex, fsize, err := media.MutateMP4FreeBox(srcPath, mutatedPath)
	if err != nil {
		return false, "mutate_mp4: " + err.Error(), nil
	}

	cdnOpts := uploader.CDNUploadOpts{
		EgressMode: egressMode,
		ProxyURL:   proxyURL,
	}
	activeServiceID := ""
	finalVideoURL := ""
	var lastErr error
	if s3URL != "" && ak != "" && sk != "" {
		if err := uploader.UploadS3SigV4WithOpts(uploadCtx, s3URL, ak, sk, "us-east-1", mutatedPath, sliceSize, cdnOpts); err == nil {
			activeServiceID = "shopeeuss"
			finalVideoURL = s3VideoURL
		} else {
			lastErr = err
		}
	}
	if activeServiceID == "" && wsURL != "" && wsToken != "" {
		if err := uploader.UploadWangsuFallback(uploadCtx, wsURL, wsToken, vid, mutatedPath, cdnOpts); err == nil {
			activeServiceID = "wscloud"
			finalVideoURL = wsVideoURL
		} else {
			lastErr = err
		}
	}
	if activeServiceID == "" {
		errMsg := "no valid CDN upload credentials"
		if lastErr != nil {
			errMsg = lastErr.Error()
		}
		return false, "cdn_upload_failed: " + errMsg, nil
	}

	meta, _ := media.ProbeVideoMeta(uploadCtx, mutatedPath)
	var coverURL, coverErrStr string
	if covFile, cErr := os.CreateTemp(store.RenderDir(), assetID+"_cover_*.jpg"); cErr == nil {
		coverJPG := covFile.Name()
		_ = covFile.Close()
		defer os.Remove(coverJPG)
		var extErr error
		if sec, ok := payload["cover_time_sec"].(float64); ok && !math.IsNaN(sec) && !math.IsInf(sec, 0) && sec >= 0 {
			extErr = media.ExtractFrameJPEG(uploadCtx, mutatedPath, sec, coverJPG)
		} else {
			extErr = media.ExtractCoverJPEG(uploadCtx, mutatedPath, coverJPG)
		}
		if extErr != nil {
			coverErrStr = extErr.Error()
			log.Printf("[ShopeeVideo] Cảnh báo tách ảnh bìa thất bại (%s): %v", assetID, extErr)
		} else if cu, err := uploader.UploadCoverImage(uploadCtx, "", cookie, coverJPG, uploader.CoverUploadOpts{
			EgressMode:  egressMode,
			ProxyURL:    proxyURL,
			DeviceID:    deviceID,
			DeviceModel: deviceModel,
			SDK:         sdkVer,
		}); err != nil {
			coverErrStr = err.Error()
			log.Printf("[ShopeeVideo] Cảnh báo tải ảnh bìa lên Shopee thất bại (%s): %v", assetID, err)
		} else {
			coverURL = cu
		}
	}
	return true, "", map[string]any{
		"serviceid":   activeServiceID,
		"vid":         vid,
		"video_url":   finalVideoURL,
		"cover_url":   coverURL,
		"cover_error": coverErrStr,
		"md5":         md5Hex,
		"file_size":   fsize,
		"duration_ms": meta.DurationMS,
		"width":       meta.Width,
		"height":      meta.Height,
		"fps":         meta.FPS,
		"vbitrate":    meta.VBitrate,
		"abitrate":    meta.ABitrate,
	}
}
