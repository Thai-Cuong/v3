package media

import (
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
	"time"
)

func TestOpenAssetStoreAtRecoversCorruptIndexAndRebuildsFromDisk(t *testing.T) {
	dir := t.TempDir()
	mediaDir := filepath.Join(dir, "media")
	renderDir := filepath.Join(dir, "renders")
	if err := os.MkdirAll(mediaDir, 0o700); err != nil {
		t.Fatal(err)
	}
	if err := os.MkdirAll(renderDir, 0o700); err != nil {
		t.Fatal(err)
	}
	mediaFile := filepath.Join(mediaDir, "vid_recovered_1.mp4")
	renderFile := filepath.Join(renderDir, "mix_recovered_2.mp4")
	partFile := filepath.Join(mediaDir, "tmp_ignored.part")
	_ = os.WriteFile(mediaFile, []byte("mp4-data"), 0o600)
	_ = os.WriteFile(renderFile, []byte("render-data"), 0o600)
	_ = os.WriteFile(partFile, []byte("partial"), 0o600)

	corruptRaw := `{"asset":`
	if err := os.WriteFile(filepath.Join(dir, "assets.json"), []byte(corruptRaw), 0o600); err != nil {
		t.Fatal(err)
	}

	store, err := OpenAssetStoreAt(dir)
	if err != nil {
		t.Fatalf("expected corrupt assets.json to recover instead of crashing, got: %v", err)
	}
	backups, _ := filepath.Glob(filepath.Join(dir, "assets.json.corrupt.*"))
	if len(backups) != 1 {
		t.Fatalf("expected 1 corrupt backup file, got %v", backups)
	}
	if p, ok := store.Get("vid_recovered_1"); !ok || p != mediaFile {
		t.Fatalf("expected rebuilt media asset, got ok=%v p=%q", ok, p)
	}
	if p, ok := store.Get("mix_recovered_2"); !ok || p != renderFile {
		t.Fatalf("expected rebuilt render asset, got ok=%v p=%q", ok, p)
	}
	if _, ok := store.Get("tmp_ignored"); ok {
		t.Fatalf("temp .part file must not be indexed")
	}
}

func TestOpenAssetStoreAtLoadsValidIndex(t *testing.T) {
	dir := t.TempDir()
	raw, err := json.Marshal(map[string]string{"asset_1": filepath.Join(dir, "media", "asset_1.mp4")})
	if err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(dir, "assets.json"), raw, 0o600); err != nil {
		t.Fatal(err)
	}
	store, err := OpenAssetStoreAt(dir)
	if err != nil {
		t.Fatal(err)
	}
	if path, ok := store.Get("asset_1"); !ok || path == "" {
		t.Fatalf("expected persisted asset, got path=%q ok=%v", path, ok)
	}
}

func TestPutRollsBackMemoryWhenIndexCannotBePersisted(t *testing.T) {
	store, err := OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	blocked := filepath.Join(t.TempDir(), "not-a-directory")
	if err := os.WriteFile(blocked, []byte("x"), 0o600); err != nil {
		t.Fatal(err)
	}
	store.dir = blocked
	if err := store.Put("asset_1", "C:/local/asset_1.mp4"); err == nil {
		t.Fatal("expected persistence failure")
	}
	if _, ok := store.index["asset_1"]; ok {
		t.Fatal("memory index must roll back after persistence failure")
	}
}

func TestIsInsideAllowedDirBlocksSymlinkEscape(t *testing.T) {
	store, err := OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	outsideDir := t.TempDir()
	secretFile := filepath.Join(outsideDir, "secret.txt")
	if err := os.WriteFile(secretFile, []byte("top-secret"), 0o600); err != nil {
		t.Fatal(err)
	}

	validFile := filepath.Join(store.MediaDir(), "ok.mp4")
	if err := os.WriteFile(validFile, []byte("video"), 0o600); err != nil {
		t.Fatal(err)
	}
	if !store.IsInsideAllowedDir(validFile) {
		t.Fatalf("expected normal file inside MediaDir to be allowed")
	}
	if store.IsInsideAllowedDir(secretFile) {
		t.Fatalf("expected outside file to be rejected")
	}

	linkPath := filepath.Join(store.MediaDir(), "escape.mp4")
	if err := os.Symlink(secretFile, linkPath); err != nil {
		if runtime.GOOS == "windows" {
			// On non-admin Windows, directory junctions work without SeCreateSymbolicLinkPrivilege
			// and are resolved by filepath.EvalSymlinks identically to symlinks.
			juncDir := filepath.Join(store.MediaDir(), "junc_escape")
			if jErr := exec.Command("cmd", "/c", "mklink", "/J", juncDir, outsideDir).Run(); jErr == nil {
				defer os.Remove(juncDir)
				escapedViaJunction := filepath.Join(juncDir, "secret.txt")
				if store.IsInsideAllowedDir(escapedViaJunction) {
					et, eErr := resolvePathFollowingSymlinks(escapedViaJunction)
					er, rErr := resolvePathFollowingSymlinks(store.MediaDir())
					t.Fatalf("directory junction inside MediaDir pointing outside MUST be rejected by IsInsideAllowedDir (evalTarget=%q err=%v, evalRoot=%q err=%v)", et, eErr, er, rErr)
				}
				return
			}
		}
		t.Logf("os.Symlink skipped due to OS privilege: %v", err)
		return
	}
	if store.IsInsideAllowedDir(linkPath) {
		t.Fatalf("symlink inside MediaDir pointing outside MUST be rejected by IsInsideAllowedDir")
	}
}

func TestRunDiskGCAgeTempAndLRU(t *testing.T) {
	store, err := OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()

	// 1. Expired media file (20 days old)
	oldMedia := filepath.Join(store.MediaDir(), "old_vid.mp4")
	_ = os.WriteFile(oldMedia, make([]byte, 500), 0o600)
	_ = os.Chtimes(oldMedia, now.Add(-20*24*time.Hour), now.Add(-20*24*time.Hour))
	_ = store.Put("old_vid", oldMedia)

	// 2. Stale temp frame & thumb files (3 hours old)
	staleFrame := filepath.Join(store.ThumbDir(), "a_frame_123.jpg")
	staleThumb := filepath.Join(store.ThumbDir(), "a_thumb_123.jpg")
	_ = os.WriteFile(staleFrame, make([]byte, 200), 0o600)
	_ = os.WriteFile(staleThumb, make([]byte, 200), 0o600)
	_ = os.Chtimes(staleFrame, now.Add(-3*time.Hour), now.Add(-3*time.Hour))
	_ = os.Chtimes(staleThumb, now.Add(-3*time.Hour), now.Add(-3*time.Hour))

	// 3. Two fresh files for LRU cap testing (each 600 bytes; cap = 800 bytes -> older one evicted)
	midRender := filepath.Join(store.RenderDir(), "mid_render.mp4")
	newRender := filepath.Join(store.RenderDir(), "new_render.mp4")
	_ = os.WriteFile(midRender, make([]byte, 600), 0o600)
	_ = os.WriteFile(newRender, make([]byte, 600), 0o600)
	_ = os.Chtimes(midRender, now.Add(-48*time.Hour), now.Add(-48*time.Hour))
	_ = os.Chtimes(newRender, now.Add(-1*time.Hour), now.Add(-1*time.Hour))
	_ = store.Put("mid_render", midRender)
	_ = store.Put("new_render", newRender)

	res := store.RunDiskGC(14*24*time.Hour, 800)
	if res.TempRemoved != 2 {
		t.Fatalf("expected 2 temp files removed, got %+v", res)
	}
	if res.AgedRemoved != 1 {
		t.Fatalf("expected 1 aged file removed, got %+v", res)
	}
	if res.LRURemoved != 1 {
		t.Fatalf("expected 1 LRU file removed, got %+v", res)
	}
	if res.TotalAfter != 600 {
		t.Fatalf("expected 600 bytes remaining, got %+v", res)
	}

	if _, ok := store.Get("old_vid"); ok {
		t.Fatal("expired asset should be removed from index")
	}
	if _, ok := store.Get("mid_render"); ok {
		t.Fatal("LRU-evicted asset should be removed from index")
	}
	if _, _, ok := store.Exists("new_render"); !ok {
		t.Fatal("newest asset should be retained")
	}
}

func TestOpenAssetStoreAtCreatesUnifiedSubdirectories(t *testing.T) {
	root := filepath.Join(t.TempDir(), "UnifiedData")
	store, err := OpenAssetStoreAt(root)
	if err != nil {
		t.Fatalf("OpenAssetStoreAt failed: %v", err)
	}
	for _, sub := range []string{"media", "renders", "thumbs", "logs", "bin"} {
		st, err := os.Stat(filepath.Join(store.RootDir(), sub))
		if err != nil || !st.IsDir() {
			t.Fatalf("expected unified subdirectory %q to exist as dir, err=%v", sub, err)
		}
	}
}

func TestCleanupWithProtectionKeepsProtectedAndPrunesExpired(t *testing.T) {
	store, err := OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	now := time.Now()
	oldTime := now.Add(-20 * 24 * time.Hour)

	protPath := filepath.Join(store.RenderDir(), "rnd_protected.mp4")
	expPath := filepath.Join(store.RenderDir(), "rnd_expired.mp4")
	protBytes := []byte("protected-render-bytes")
	expBytes := []byte("expired-render-bytes-to-delete")

	if err := os.WriteFile(protPath, protBytes, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(expPath, expBytes, 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.Chtimes(protPath, oldTime, oldTime); err != nil {
		t.Fatal(err)
	}
	if err := os.Chtimes(expPath, oldTime, oldTime); err != nil {
		t.Fatal(err)
	}
	if err := store.Put("rnd_protected", protPath); err != nil {
		t.Fatal(err)
	}
	if err := store.Put("rnd_expired", expPath); err != nil {
		t.Fatal(err)
	}

	res := store.CleanupWithProtection(14, false, map[string]bool{"rnd_protected": true})
	if res.RendersRemoved != 1 {
		t.Fatalf("expected 1 render removed, got %+v", res)
	}
	if res.FreedBytes != int64(len(expBytes)) {
		t.Fatalf("expected freed_bytes=%d, got %d", len(expBytes), res.FreedBytes)
	}
	if len(res.RemovedAssetIDs) != 1 || res.RemovedAssetIDs[0] != "rnd_expired" {
		t.Fatalf("expected removed_asset_ids=[rnd_expired], got %+v", res.RemovedAssetIDs)
	}

	// Expired render must be removed from disk and assets.json
	if _, err := os.Stat(expPath); !os.IsNotExist(err) {
		t.Fatalf("expected rnd_expired.mp4 to be deleted from disk, stat err=%v", err)
	}
	if _, ok := store.Get("rnd_expired"); ok {
		t.Fatal("expected rnd_expired to be removed from in-memory index")
	}

	// Protected render must remain intact on disk and in assets.json
	if _, sz, ok := store.Exists("rnd_protected"); !ok || sz != int64(len(protBytes)) {
		t.Fatalf("expected rnd_protected to stay intact, ok=%v sz=%d", ok, sz)
	}

	rawIdx, err := os.ReadFile(filepath.Join(store.RootDir(), "assets.json"))
	if err != nil {
		t.Fatal(err)
	}
	var persisted map[string]string
	if err := json.Unmarshal(rawIdx, &persisted); err != nil {
		t.Fatal(err)
	}
	if _, ok := persisted["rnd_expired"]; ok {
		t.Fatalf("rnd_expired must be pruned from persisted assets.json: %+v", persisted)
	}
	if _, ok := persisted["rnd_protected"]; !ok {
		t.Fatalf("rnd_protected must remain in persisted assets.json: %+v", persisted)
	}

	// Backward-compatible Cleanup (nil protection) removes remaining expired render
	res2 := store.Cleanup(14, false)
	if res2.RendersRemoved != 1 || len(res2.RemovedAssetIDs) != 1 || res2.RemovedAssetIDs[0] != "rnd_protected" {
		t.Fatalf("expected Cleanup(14, false) to prune unprotected render, got %+v", res2)
	}
}

func TestPruneMissingAssetRemovesOrphanFromIndexAndDisk(t *testing.T) {
	store, err := OpenAssetStoreAt(t.TempDir())
	if err != nil {
		t.Fatal(err)
	}
	orphanPath := filepath.Join(store.MediaDir(), "src_orphan.mp4")
	keepPath := filepath.Join(store.MediaDir(), "src_keep.mp4")
	if err := os.WriteFile(orphanPath, []byte("orphan"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := os.WriteFile(keepPath, []byte("keep"), 0o600); err != nil {
		t.Fatal(err)
	}
	if err := store.Put("src_orphan", orphanPath); err != nil {
		t.Fatal(err)
	}
	if err := store.Put("src_keep", keepPath); err != nil {
		t.Fatal(err)
	}

	// Remove file directly on disk without restarting store
	if err := os.Remove(orphanPath); err != nil {
		t.Fatal(err)
	}
	if _, _, ok := store.Exists("src_orphan"); ok {
		t.Fatal("store.Exists must detect missing file immediately via os.Stat")
	}

	store.PruneMissingAsset("src_orphan")

	if _, ok := store.Get("src_orphan"); ok {
		t.Fatal("src_orphan must be removed from in-memory index after PruneMissingAsset")
	}
	if _, _, ok := store.Exists("src_keep"); !ok {
		t.Fatal("src_keep must remain intact")
	}

	rawIdx, err := os.ReadFile(filepath.Join(store.RootDir(), "assets.json"))
	if err != nil {
		t.Fatal(err)
	}
	var persisted map[string]string
	if err := json.Unmarshal(rawIdx, &persisted); err != nil {
		t.Fatal(err)
	}
	if _, ok := persisted["src_orphan"]; ok {
		t.Fatalf("src_orphan must be pruned from assets.json: %+v", persisted)
	}
	if _, ok := persisted["src_keep"]; !ok {
		t.Fatalf("src_keep must remain in assets.json: %+v", persisted)
	}
}
