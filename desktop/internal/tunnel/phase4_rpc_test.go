package tunnel

import (
	"bytes"
	"context"
	"log"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"svs/desktop/internal/media"
)

func TestRPCSyncGCPolicyAndCorrelationIDLogging(t *testing.T) {
	store, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("NewAssetStore: %v", err)
	}

	var logBuf bytes.Buffer
	origOut := log.Writer()
	log.SetOutput(&logBuf)
	defer log.SetOutput(origOut)

	resp := dispatchRPC(context.Background(), rpcRequest{
		ID:            "req-gc-1",
		CorrelationID: "corr-phase4-xyz",
		JobID:         "job-phase4-99",
		Action:        "sync_gc_policy",
		Payload:       map[string]any{"retention_days": float64(7)},
	}, store, nil)

	if !resp.OK {
		t.Fatalf("expected sync_gc_policy OK, got err=%q", resp.Error)
	}
	if got := store.GetGCRetentionDays(); got != 7 {
		t.Fatalf("expected store retention_days == 7, got %d", got)
	}
	if got, ok := resp.Data["retention_days"].(int); !ok || got != 7 {
		t.Fatalf("expected response retention_days == 7, got %#v", resp.Data["retention_days"])
	}

	logged := logBuf.String()
	if !strings.Contains(logged, "correlation_id=corr-phase4-xyz") {
		t.Fatalf("expected structured log to include correlation_id, got: %s", logged)
	}
	if !strings.Contains(logged, "job_id=job-phase4-99") {
		t.Fatalf("expected structured log to include job_id, got: %s", logged)
	}

	// Negative case: invalid retention_days <= 0 must be rejected cleanly.
	badResp := dispatchRPC(context.Background(), rpcRequest{
		ID:            "req-gc-bad",
		CorrelationID: "corr-phase4-bad",
		Action:        "sync_gc_policy",
		Payload:       map[string]any{"retention_days": float64(0)},
	}, store, nil)
	if badResp.OK || badResp.Error != "invalid_retention_days" {
		t.Fatalf("expected invalid_retention_days error, got ok=%v err=%q", badResp.OK, badResp.Error)
	}
	if store.GetGCRetentionDays() != 7 {
		t.Fatalf("invalid sync_gc_policy must not clobber retention_days=7, got %d", store.GetGCRetentionDays())
	}
}

func TestRPCCleanupStorageUnifiedThreeDirsAndFrameProtection(t *testing.T) {
	store, err := media.OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("NewAssetStore: %v", err)
	}

	now := time.Now()
	vid1 := filepath.Join(store.MediaDir(), "vid1.mp4")
	vid1Frame := filepath.Join(store.ThumbDir(), "vid1_frame.jpg")
	vid2 := filepath.Join(store.RenderDir(), "vid2.mp4")
	vid2Frame := filepath.Join(store.ThumbDir(), "vid2_frame.jpg")
	vid3 := filepath.Join(store.MediaDir(), "vid3.mp4")

	for _, f := range []struct {
		path string
		size int
		age  time.Duration
	}{
		{vid1, 4096, 15 * 24 * time.Hour},
		{vid1Frame, 2048, 15 * 24 * time.Hour},
		{vid2, 4096, 15 * 24 * time.Hour},
		{vid2Frame, 1024, 15 * 24 * time.Hour},
		{vid3, 4096, 30 * time.Minute},
	} {
		if err := os.WriteFile(f.path, bytes.Repeat([]byte("x"), f.size), 0o600); err != nil {
			t.Fatalf("write %s: %v", f.path, err)
		}
		ts := now.Add(-f.age)
		if err := os.Chtimes(f.path, ts, ts); err != nil {
			t.Fatalf("chtimes %s: %v", f.path, err)
		}
	}
	_ = store.Put("vid1", vid1)
	_ = store.Put("vid2", vid2)
	_ = store.Put("vid3", vid3)

	resp := dispatchRPC(context.Background(), rpcRequest{
		ID:     "req-cleanup-1",
		Action: "cleanup_storage",
		Payload: map[string]any{
			"retention_days":      float64(7),
			"clean_parts":         true,
			"max_total_bytes":     float64(7000),
			"protected_asset_ids": []any{"vid1"},
		},
	}, store, nil)

	if !resp.OK {
		t.Fatalf("expected cleanup_storage OK, got err=%q", resp.Error)
	}
	if _, err := os.Stat(vid1); err != nil {
		t.Fatalf("expected protected vid1.mp4 preserved: %v", err)
	}
	if _, err := os.Stat(vid1Frame); err != nil {
		t.Fatalf("expected protected vid1_frame.jpg preserved: %v", err)
	}
	if _, err := os.Stat(vid2); !os.IsNotExist(err) {
		t.Fatalf("expected unprotected aged vid2.mp4 deleted")
	}
	if _, err := os.Stat(vid2Frame); !os.IsNotExist(err) {
		t.Fatalf("expected unprotected aged vid2_frame.jpg deleted")
	}
	if _, err := os.Stat(vid3); !os.IsNotExist(err) {
		t.Fatalf("expected unprotected LRU-over-cap vid3.mp4 deleted")
	}
	if _, _, ok := store.Exists("vid2"); ok {
		t.Fatalf("expected evicted vid2 pruned from index")
	}
	if _, _, ok := store.Exists("vid3"); ok {
		t.Fatalf("expected evicted vid3 pruned from index")
	}
	removedIDs, ok := resp.Data["removed_asset_ids"].([]string)
	if !ok || len(removedIDs) != 2 || removedIDs[0] != "vid2" || removedIDs[1] != "vid3" {
		t.Fatalf("expected removed_asset_ids=[vid2 vid3], got %#v", resp.Data["removed_asset_ids"])
	}
}
