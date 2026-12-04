package tunnel

import (
	"context"
	"encoding/json"
	"errors"
	"log"

	"svs/desktop/internal/media"
	"svs/desktop/internal/tunnel/handlers"
)

func dispatchRPC(ctx context.Context, cmd rpcRequest, store *media.AssetStore, journal *taskJournal) rpcResponse {
	if cmd.ProtocolVersion < 0 || cmd.ProtocolVersion > maxProtocolVersion {
		return rpcResponse{ID: cmd.ID, OK: false, Error: "unsupported_protocol_version"}
	}
	if cmd.Payload == nil {
		cmd.Payload = map[string]any{}
	}
	if cmd.CorrelationID != "" || cmd.JobID != "" {
		log.Printf("[ShopeeVideo] RPC start action=%s id=%s correlation_id=%s job_id=%s", cmd.Action, cmd.ID, cmd.CorrelationID, cmd.JobID)
	}

	useJournal := cmd.MessageID != "" &&
		cmd.Action != "http_proxy" &&
		cmd.Action != "set_concurrency" &&
		cmd.Action != "check_ip" &&
		cmd.Action != "hardware_profile" &&
		cmd.Action != "sync_gc_policy"
	if useJournal {
		prior, outcome, err := journal.beginOrRetry(cmd.MessageID, cmd.Action, func(rec taskRecord) bool {
			return cachedTaskResultValid(store, rec)
		})
		if err != nil {
			return rpcResponse{ID: cmd.ID, OK: false, Error: "task_journal_write_failed"}
		}
		switch outcome {
		case "duplicate":
			return rpcResponse{ID: cmd.ID, OK: true, Error: "duplicate_command", Data: prior.Response}
		case "recovery_required":
			return rpcResponse{ID: cmd.ID, OK: false, Error: "task_recovery_required"}
		}
	}

	ok, errMsg, data := executeRPCAction(ctx, cmd.Action, cmd.Payload, store)
	if !ok && (cmd.CorrelationID != "" || cmd.JobID != "") {
		log.Printf("[ShopeeVideo] RPC failed action=%s id=%s correlation_id=%s job_id=%s err=%s", cmd.Action, cmd.ID, cmd.CorrelationID, cmd.JobID, errMsg)
	}
	if useJournal {
		jData := map[string]any{}
		for k, v := range data {
			if cmd.Action == "extract_frame" && k == "image_b64" {
				continue
			}
			jData[k] = v
		}
		if errMsg != "" {
			jData["error"] = errMsg
		}
		status := "FAILED"
		if ok {
			status = "COMPLETED"
		}
		journal.finish(cmd.MessageID, status, jData)
	}
	return rpcResponse{ID: cmd.ID, OK: ok, Error: errMsg, Data: data}
}

func executeRPCAction(ctx context.Context, action string, payload map[string]any, store *media.AssetStore) (bool, string, map[string]any) {
	switch action {
	case "http_proxy":
		return handlers.HandleHTTPProxy(ctx, payload, proxySem, func(hctx context.Context, p map[string]any) (map[string]any, error) {
			raw, err := json.Marshal(p)
			if err != nil {
				return nil, errors.New("invalid_http_proxy_payload")
			}
			var preq httpProxyRequest
			if err := json.Unmarshal(raw, &preq); err != nil {
				return nil, errors.New("invalid_http_proxy_payload")
			}
			presp, err := executeHTTPProxy(hctx, preq)
			if err != nil {
				return nil, err
			}
			return map[string]any{
				"status_code": presp.StatusCode,
				"final_url":   presp.FinalURL,
				"headers":     presp.Headers,
				"set_cookies": presp.SetCookies,
				"body_b64":    presp.BodyB64,
				"elapsed_ms":  presp.ElapsedMS,
			}, nil
		})

	case "check_ip":
		return handlers.HandleCheckIP(ctx, func(cctx context.Context) (map[string]any, error) {
			res, err := executeCheckIP(cctx)
			if err != nil {
				return nil, err
			}
			return map[string]any{
				"ip":         res.IP,
				"isp":        res.ISP,
				"country":    res.Country,
				"latency_ms": res.LatencyMS,
			}, nil
		})

	case "hardware_profile":
		return handlers.HandleHardwareProfile(ctx, payload)

	case "set_concurrency":
		return handlers.HandleSetConcurrency(payload, func(p map[string]any) map[string]int {
			dl := parseOptionalInt(p, "download")
			mix := parseOptionalInt(p, "mix")
			up := parseOptionalInt(p, "upload")
			mediaLimiter.ApplyLimits(dl, mix, up)
			return mediaLimiter.Snapshot()
		})

	case "download":
		return handlers.HandleDownload(ctx, payload, store, mediaLimiter.download)

	case "mix":
		return handlers.HandleMix(ctx, payload, store, mediaLimiter.mix)

	case "probe":
		return handlers.HandleProbe(ctx, payload, store)

	case "check_assets":
		return handlers.HandleCheckAssets(payload, store)

	case "delete_asset":
		return handlers.HandleDeleteAsset(payload, store)

	case "disk_stats":
		return handlers.HandleDiskStats(store)

	case "install_ffmpeg":
		return handlers.HandleInstallFFmpeg(ctx)

	case "cleanup_storage":
		return handlers.HandleCleanupStorage(payload, store)

	case "sync_gc_policy":
		return handlers.HandleSyncGCPolicy(payload, store)

	case "extract_frame":
		return handlers.HandleExtractFrame(ctx, payload, store, extractFrameSem)

	case "upload_cdn":
		return handlers.HandleUploadCDN(ctx, payload, store, mediaLimiter.upload)

	default:
		return false, "unknown_action: " + action, nil
	}
}

func cachedTaskResultValid(store *media.AssetStore, rec taskRecord) bool {
	if rec.Status != "COMPLETED" {
		return false
	}
	switch rec.Action {
	case "download", "mix", "probe":
		if store == nil {
			return false
		}
		assetID, _ := rec.Response["asset_id"].(string)
		_, _, ok := store.Exists(assetID)
		return ok
	case "extract_frame":
		return false
	default:
		return true
	}
}

func safeToRecreateLocalArtifact(action string) bool {
	return action == "download" || action == "mix" || action == "probe" || action == "extract_frame"
}
