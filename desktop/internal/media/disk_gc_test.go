package media

import (
	"bytes"
	"context"
	"os"
	"path/filepath"
	"testing"
	"time"
)

func TestOfflineDiskGCOnlyRemovesStaleTempArtifacts(t *testing.T) {
	store, err := OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("NewAssetStore: %v", err)
	}

	now := time.Now()
	stalePart := filepath.Join(store.MediaDir(), "dl_stale.part")
	staleTmp := filepath.Join(store.RenderDir(), "mix_stale.tmp")
	freshTmp := filepath.Join(store.ThumbDir(), "thumb_fresh.tmp")
	oldSource := filepath.Join(store.MediaDir(), "src_old.mp4")
	oldRender := filepath.Join(store.RenderDir(), "ren_old.mp4")

	for _, f := range []struct {
		path string
		age  time.Duration
	}{
		{stalePart, 3 * time.Hour},
		{staleTmp, 3 * time.Hour},
		{freshTmp, 30 * time.Minute},
		{oldSource, 20 * 24 * time.Hour},
		{oldRender, 20 * 24 * time.Hour},
	} {
		if err := os.WriteFile(f.path, bytes.Repeat([]byte("a"), 2048), 0o600); err != nil {
			t.Fatalf("write %s: %v", f.path, err)
		}
		ts := now.Add(-f.age)
		if err := os.Chtimes(f.path, ts, ts); err != nil {
			t.Fatalf("chtimes %s: %v", f.path, err)
		}
	}
	_ = store.Put("src_old", oldSource)
	_ = store.Put("ren_old", oldRender)

	ctx, cancel := context.WithCancel(context.Background())
	done := make(chan struct{})
	go func() {
		defer close(done)
		store.StartDiskGCLoop(ctx, 15*time.Millisecond, time.Hour, 14*24*time.Hour, DefaultDiskGCMaxBytes)
	}()

	deadline := time.Now().Add(2 * time.Second)
	for time.Now().Before(deadline) {
		_, errPart := os.Stat(stalePart)
		_, errTmp := os.Stat(staleTmp)
		if os.IsNotExist(errPart) && os.IsNotExist(errTmp) {
			break
		}
		time.Sleep(15 * time.Millisecond)
	}
	cancel()
	<-done

	if _, err := os.Stat(stalePart); !os.IsNotExist(err) {
		t.Fatalf("expected stale .part (>2h) to be deleted offline")
	}
	if _, err := os.Stat(staleTmp); !os.IsNotExist(err) {
		t.Fatalf("expected stale .tmp (>2h) to be deleted offline")
	}
	if _, err := os.Stat(freshTmp); err != nil {
		t.Fatalf("expected fresh .tmp (30m) to be preserved offline: %v", err)
	}
	if _, err := os.Stat(oldSource); err != nil {
		t.Fatalf("expected SOURCE video (>14d) to be preserved offline: %v", err)
	}
	if _, err := os.Stat(oldRender); err != nil {
		t.Fatalf("expected RENDER video (>14d) to be preserved offline: %v", err)
	}
}

func TestUnifiedDiskGC_ThreeDirsLRUCapAndFrameProtection(t *testing.T) {
	store, err := OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatalf("NewAssetStore: %v", err)
	}

	now := time.Now()
	vid1Path := filepath.Join(store.MediaDir(), "vid1.mp4")
	vid1Frame := filepath.Join(store.ThumbDir(), "vid1_frame.jpg")
	vid2Path := filepath.Join(store.RenderDir(), "vid2.mp4")
	vid2Frame := filepath.Join(store.ThumbDir(), "vid2_frame.jpg")
	vid3Path := filepath.Join(store.MediaDir(), "vid3.mp4")

	// vid1 + vid1_frame are old (20d) & protected; vid2 + vid2_frame are old (20d) unprotected;
	// vid3 is fresh (1h) unprotected so LRU cap must evict it when total > maxTotalBytes.
	for _, f := range []struct {
		path string
		size int
		age  time.Duration
	}{
		{vid1Path, 4096, 20 * 24 * time.Hour},
		{vid1Frame, 2048, 20 * 24 * time.Hour},
		{vid2Path, 4096, 20 * 24 * time.Hour},
		{vid2Frame, 1024, 20 * 24 * time.Hour},
		{vid3Path, 4096, 1 * time.Hour},
	} {
		if err := os.WriteFile(f.path, bytes.Repeat([]byte("v"), f.size), 0o600); err != nil {
			t.Fatalf("write %s: %v", f.path, err)
		}
		ts := now.Add(-f.age)
		if err := os.Chtimes(f.path, ts, ts); err != nil {
			t.Fatalf("chtimes %s: %v", f.path, err)
		}
	}
	_ = store.Put("vid1", vid1Path)
	_ = store.Put("vid2", vid2Path)
	_ = store.Put("vid3", vid3Path)

	// Cap at 7000 bytes: protected vid1 (4096) + vid1_frame (2048) = 6144 bytes (<7000),
	// so vid2, vid2_frame (aged) AND vid3 (LRU) must be evicted while vid1 and vid1_frame stay intact.
	res := store.CleanupWithPolicy(7, true, map[string]bool{"vid1": true}, 7000)

	if _, err := os.Stat(vid1Path); err != nil {
		t.Fatalf("protected vid1.mp4 must be preserved: %v", err)
	}
	if _, err := os.Stat(vid1Frame); err != nil {
		t.Fatalf("protected vid1_frame.jpg (after _frame strip) must be preserved: %v", err)
	}
	if _, err := os.Stat(vid2Path); !os.IsNotExist(err) {
		t.Fatalf("unprotected aged vid2.mp4 must be deleted")
	}
	if _, err := os.Stat(vid2Frame); !os.IsNotExist(err) {
		t.Fatalf("unprotected aged vid2_frame.jpg in ThumbDir must be deleted")
	}
	if _, err := os.Stat(vid3Path); !os.IsNotExist(err) {
		t.Fatalf("unprotected over-cap vid3.mp4 must be LRU-evicted")
	}
	if _, _, ok := store.Exists("vid2"); ok {
		t.Fatalf("evicted vid2 must be pruned from AssetStore index")
	}
	if _, _, ok := store.Exists("vid3"); ok {
		t.Fatalf("evicted vid3 must be pruned from AssetStore index")
	}
	if res.RendersRemoved < 3 {
		t.Fatalf("expected at least 3 evicted files (aged+thumb+LRU), got %d", res.RendersRemoved)
	}
}
