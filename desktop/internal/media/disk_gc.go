package media

import (
	"context"
	"log"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

const (
	// DefaultDiskGCMaxBytes is the unified LRU disk ceiling across MediaDir, RenderDir, and ThumbDir.
	DefaultDiskGCMaxBytes int64 = 10 << 30 // 10 GB
	// DefaultTempArtifactMaxAge is the standardized grace period before stale temp artifacts are deleted.
	DefaultTempArtifactMaxAge = 2 * time.Hour
	// DefaultGCRetentionDays is the default server-synced retention policy in days.
	DefaultGCRetentionDays = 14
)

// CleanupResult summarizes a cleanup_storage / CleanupWithProtection pass.
type CleanupResult struct {
	PartsRemoved    int      `json:"parts_removed"`
	RendersRemoved  int      `json:"renders_removed"`
	FreedBytes      int64    `json:"freed_bytes"`
	RemovedAssetIDs []string `json:"removed_asset_ids,omitempty"`
}

// GCResult summarizes one unified disk garbage-collection pass across MediaDir, RenderDir, and ThumbDir.
type GCResult struct {
	TempRemoved     int      `json:"temp_removed"`
	AgedRemoved     int      `json:"aged_removed"`
	LRURemoved      int      `json:"lru_removed"`
	FreedBytes      int64    `json:"freed_bytes"`
	TotalAfter      int64    `json:"total_after"`
	RemovedAssetIDs []string `json:"removed_asset_ids,omitempty"`
}

// DiskGCOptions configures RunUnifiedDiskGC across all 3 media directories.
type DiskGCOptions struct {
	RetentionDays   int
	MaxAge          time.Duration
	MaxTotalBytes   int64
	CleanTemp       bool
	TempMaxAge      time.Duration
	ProtectedIDs    map[string]bool
	OfflineOnlyTemp bool
}

func isTempArtifactName(name string) bool {
	return strings.HasSuffix(name, ".part") ||
		strings.HasSuffix(name, ".tmp") ||
		strings.HasSuffix(name, ".partial.mp4") ||
		strings.Contains(name, "_pub_") ||
		strings.HasSuffix(name, "_pub.mp4") ||
		strings.Contains(name, "_cover_") ||
		strings.HasSuffix(name, "_cover.jpg") ||
		strings.Contains(name, "_frame_") ||
		strings.Contains(name, "_thumb_") ||
		strings.Contains(name, "_rpc_frame_")
}

// assetIDFromFilename extracts the canonical asset_id from media/render/thumb filenames,
// stripping the file extension and trailing "_frame" suffix (e.g. "vid1_frame.jpg" -> "vid1").
func assetIDFromFilename(name string) string {
	base := strings.TrimSuffix(name, filepath.Ext(name))
	base = strings.TrimSuffix(base, "_frame")
	return base
}

// SetGCRetentionDays stores the synced GC retention policy received via RPC sync_gc_policy.
func (s *AssetStore) SetGCRetentionDays(days int) {
	if days < 0 {
		days = 0
	}
	s.mu.Lock()
	s.gcRetentionDays = days
	s.mu.Unlock()
}

// GetGCRetentionDays returns the current GC retention policy in days.
func (s *AssetStore) GetGCRetentionDays() int {
	s.mu.RLock()
	days := s.gcRetentionDays
	s.mu.RUnlock()
	return days
}

// RunUnifiedDiskGC performs the single SSOT garbage collection pass across MediaDir, RenderDir, and ThumbDir:
//   - Removes temp artifacts (.part, .tmp, .partial.mp4, _frame_, _thumb_, etc.) older than TempMaxAge (default 2h).
//   - When OfflineOnlyTemp is true, stops after temp cleanup (never deletes SOURCE/RENDER/THUMB videos offline).
//   - Otherwise deletes unprotected files older than MaxAge and enforces LRU ceiling MaxTotalBytes (default 10 GB),
//     always preserving any file whose assetID (after stripping "_frame") is in ProtectedIDs.
func (s *AssetStore) RunUnifiedDiskGC(opts DiskGCOptions) GCResult {
	now := time.Now()
	tempAge := opts.TempMaxAge
	if tempAge <= 0 {
		tempAge = DefaultTempArtifactMaxAge
	}
	maxAge := opts.MaxAge
	if maxAge <= 0 && opts.RetentionDays > 0 {
		maxAge = time.Duration(opts.RetentionDays) * 24 * time.Hour
	}
	if maxAge > 0 && maxAge < tempAge {
		tempAge = maxAge
	}
	tempCutoff := now.Add(-tempAge)
	ageCutoff := now.Add(-maxAge)

	type diskEntry struct {
		path      string
		dir       string
		name      string
		assetID   string
		size      int64
		modTime   time.Time
		protected bool
	}

	var res GCResult
	var remaining []diskEntry
	var totalBytes int64
	removedPaths := map[string]bool{}
	removedIDs := map[string]bool{}

	recordAssetRemoval := func(dir, name, assetID, full string) {
		removedPaths[filepath.Clean(full)] = true
		if assetID != "" && !isTempArtifactName(name) &&
			(dir == s.MediaDir() || dir == s.RenderDir()) &&
			strings.HasSuffix(strings.ToLower(name), ".mp4") {
			if !removedIDs[assetID] {
				removedIDs[assetID] = true
				res.RemovedAssetIDs = append(res.RemovedAssetIDs, assetID)
			}
		}
	}

	for _, dir := range []string{s.MediaDir(), s.RenderDir(), s.ThumbDir()} {
		entries, err := os.ReadDir(dir)
		if err != nil {
			continue
		}
		for _, e := range entries {
			if e.IsDir() {
				continue
			}
			info, err := e.Info()
			if err != nil {
				continue
			}
			name := e.Name()
			full := filepath.Join(dir, name)
			sz := info.Size()
			mt := info.ModTime()

			if isTempArtifactName(name) {
				if opts.CleanTemp && mt.Before(tempCutoff) {
					if os.Remove(full) == nil {
						res.TempRemoved++
						res.FreedBytes += sz
						removedPaths[filepath.Clean(full)] = true
					}
				}
				// Never evict active temp artifacts during age or LRU sweep.
				continue
			}

			if opts.OfflineOnlyTemp {
				totalBytes += sz
				continue
			}

			assetID := assetIDFromFilename(name)
			isProtected := opts.ProtectedIDs[assetID]

			if maxAge > 0 && !isProtected && mt.Before(ageCutoff) {
				if os.Remove(full) == nil {
					res.AgedRemoved++
					res.FreedBytes += sz
					recordAssetRemoval(dir, name, assetID, full)
				}
				continue
			}

			remaining = append(remaining, diskEntry{
				path:      full,
				dir:       dir,
				name:      name,
				assetID:   assetID,
				size:      sz,
				modTime:   mt,
				protected: isProtected,
			})
			totalBytes += sz
		}
	}

	if !opts.OfflineOnlyTemp && opts.MaxTotalBytes > 0 && totalBytes > opts.MaxTotalBytes {
		sort.Slice(remaining, func(i, j int) bool {
			return remaining[i].modTime.Before(remaining[j].modTime)
		})
		for _, item := range remaining {
			if totalBytes <= opts.MaxTotalBytes {
				break
			}
			if item.protected {
				continue
			}
			if os.Remove(item.path) == nil {
				res.LRURemoved++
				res.FreedBytes += item.size
				totalBytes -= item.size
				recordAssetRemoval(item.dir, item.name, item.assetID, item.path)
			}
		}
	}

	if len(res.RemovedAssetIDs) > 1 {
		sort.Strings(res.RemovedAssetIDs)
	}
	res.TotalAfter = totalBytes
	if !opts.OfflineOnlyTemp {
		s.pruneIndexEntries(removedPaths, removedIDs, true)
	}
	return res
}

// Cleanup removes orphaned temporary files older than 2 hours and prunes expired/over-cap assets.
func (s *AssetStore) Cleanup(retentionDays int, cleanParts bool) CleanupResult {
	return s.CleanupWithProtection(retentionDays, cleanParts, nil)
}

// CleanupWithProtection runs unified DiskGC across all 3 directories with the 10 GB LRU cap
// while skipping any asset (and its "{assetID}_frame.jpg") listed in protectedIDs.
func (s *AssetStore) CleanupWithProtection(retentionDays int, cleanParts bool, protectedIDs map[string]bool) CleanupResult {
	return s.CleanupWithPolicy(retentionDays, cleanParts, protectedIDs, DefaultDiskGCMaxBytes)
}

// CleanupWithPolicy runs unified DiskGC with an explicit LRU maxTotalBytes cap (defaults to 10 GB when <= 0).
func (s *AssetStore) CleanupWithPolicy(retentionDays int, cleanParts bool, protectedIDs map[string]bool, maxTotalBytes int64) CleanupResult {
	if maxTotalBytes <= 0 {
		maxTotalBytes = DefaultDiskGCMaxBytes
	}
	gc := s.RunUnifiedDiskGC(DiskGCOptions{
		RetentionDays: retentionDays,
		MaxTotalBytes: maxTotalBytes,
		CleanTemp:     cleanParts,
		TempMaxAge:    DefaultTempArtifactMaxAge,
		ProtectedIDs:  protectedIDs,
	})
	return CleanupResult{
		PartsRemoved:    gc.TempRemoved,
		RendersRemoved:  gc.AgedRemoved + gc.LRURemoved,
		FreedBytes:      gc.FreedBytes,
		RemovedAssetIDs: gc.RemovedAssetIDs,
	}
}

// RunDiskGC enforces retention (default 14 days) and disk cap (default 10 GB, LRU oldest-first)
// across media/, renders/, and thumbs/, removes stale temporary files (>2h), and reconciles assets.json.
func (s *AssetStore) RunDiskGC(maxAge time.Duration, maxTotalBytes int64) GCResult {
	if maxAge <= 0 {
		days := s.GetGCRetentionDays()
		if days <= 0 {
			days = DefaultGCRetentionDays
		}
		maxAge = time.Duration(days) * 24 * time.Hour
	}
	if maxTotalBytes <= 0 {
		maxTotalBytes = DefaultDiskGCMaxBytes
	}
	return s.RunUnifiedDiskGC(DiskGCOptions{
		MaxAge:        maxAge,
		MaxTotalBytes: maxTotalBytes,
		CleanTemp:     true,
		TempMaxAge:    DefaultTempArtifactMaxAge,
	})
}

// RunOfflineTempGC cleans ONLY stale temporary artifacts (.part, .tmp, etc. >2h)
// without ever deleting SOURCE or RENDER videos when disconnected from the backend.
func (s *AssetStore) RunOfflineTempGC() GCResult {
	return s.RunUnifiedDiskGC(DiskGCOptions{
		CleanTemp:       true,
		TempMaxAge:      DefaultTempArtifactMaxAge,
		OfflineOnlyTemp: true,
	})
}

// StartDiskGCLoop runs offline-safe temp cleanup once after initialDelay and periodically
// every interval until ctx is cancelled (never auto-deleting SOURCE/RENDER videos offline).
func (s *AssetStore) StartDiskGCLoop(ctx context.Context, initialDelay, interval, _ time.Duration, _ int64) {
	if initialDelay <= 0 {
		initialDelay = time.Minute
	}
	if interval <= 0 {
		interval = 6 * time.Hour
	}

	runOnce := func() {
		res := s.RunOfflineTempGC()
		if res.TempRemoved > 0 {
			log.Printf("[ShopeeVideo] Disk GC (offline temp): đã dọn %d file tạm >2h (giải phóng %.2f MB)",
				res.TempRemoved, float64(res.FreedBytes)/(1024*1024))
		}
	}

	timer := time.NewTimer(initialDelay)
	defer timer.Stop()
	select {
	case <-ctx.Done():
		return
	case <-timer.C:
		runOnce()
	}

	ticker := time.NewTicker(interval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			runOnce()
		}
	}
}
