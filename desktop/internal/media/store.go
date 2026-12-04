package media

import (
	"encoding/json"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"sync"
	"time"

	"svs/desktop/internal/config"
)

var reSafeAssetID = regexp.MustCompile(`^[a-zA-Z0-9_-]{1,64}$`)

// ValidateAssetID blocks path traversal (`..`, `/`, `\`) on all desktop media commands.
func ValidateAssetID(id string) error {
	if !reSafeAssetID.MatchString(id) {
		return fmt.Errorf("invalid asset_id %q (allowed: a-zA-Z0-9_- max 64 chars)", id)
	}
	return nil
}

type DiskStats struct {
	MediaBytes       int64 `json:"media_bytes"`
	RendersBytes     int64 `json:"renders_bytes"`
	ThumbsBytes      int64 `json:"thumbs_bytes"`
	TotalBytes       int64 `json:"total_bytes"`
	MediaCount       int   `json:"media_count"`
	RendersCount     int   `json:"renders_count"`
	OrphanPartsCount int   `json:"orphan_parts_count"`
}

// AssetStore keeps a local-only mapping of abstract `asset_id` -> local file path.
// Cloud PostgreSQL never sees Windows filesystem paths.
type AssetStore struct {
	mu              sync.RWMutex
	dir             string
	index           map[string]string
	gcRetentionDays int
}

func OpenAssetStore() (*AssetStore, error) {
	return OpenAssetStoreAt(config.DefaultDataDir())
}

func OpenAssetStoreAt(dir string) (*AssetStore, error) {
	dir = filepath.Clean(strings.TrimSpace(dir))
	if dir == "" || dir == "." {
		return nil, fmt.Errorf("invalid data directory")
	}
	for _, sub := range []string{"media", "renders", "thumbs", "logs", "bin"} {
		if err := os.MkdirAll(filepath.Join(dir, sub), 0o700); err != nil {
			return nil, err
		}
	}
	s := &AssetStore{dir: dir, index: make(map[string]string), gcRetentionDays: DefaultGCRetentionDays}
	idxPath := filepath.Join(dir, "assets.json")
	if raw, err := os.ReadFile(idxPath); err == nil {
		if uErr := json.Unmarshal(raw, &s.index); uErr != nil {
			backupPath := backupCorruptIndex(idxPath, raw)
			s.index = make(map[string]string)
			rebuilt := s.rebuildIndexFromDiskLocked()
			_ = s.saveIndexLocked()
			log.Printf("[ShopeeVideo] Cảnh báo assets.json bị hỏng (%v); đã sao lưu sang %s và tự động lập lại chỉ mục %d file từ media/ & renders/.", uErr, backupPath, rebuilt)
		}
		if s.index == nil {
			s.index = make(map[string]string)
		}
	} else if !os.IsNotExist(err) {
		return nil, fmt.Errorf("read asset index: %w", err)
	}
	return s, nil
}

func backupCorruptIndex(idxPath string, raw []byte) string {
	ts := time.Now().Format("20060102_150405")
	backupPath := fmt.Sprintf("%s.corrupt.%s", idxPath, ts)
	if _, err := os.Stat(backupPath); err == nil {
		backupPath = fmt.Sprintf("%s.corrupt.%s_%d", idxPath, ts, time.Now().UnixNano())
	}
	if err := os.Rename(idxPath, backupPath); err != nil {
		_ = os.WriteFile(backupPath, raw, 0o600)
		_ = os.Remove(idxPath)
	}
	return backupPath
}

func (s *AssetStore) rebuildIndexFromDiskLocked() int {
	count := 0
	for _, dir := range []string{s.MediaDir(), s.RenderDir()} {
		entries, err := os.ReadDir(dir)
		if err != nil {
			continue
		}
		for _, e := range entries {
			if e.IsDir() {
				continue
			}
			name := e.Name()
			if !strings.HasSuffix(strings.ToLower(name), ".mp4") || isTempArtifactName(name) {
				continue
			}
			assetID := strings.TrimSuffix(name, filepath.Ext(name))
			if ValidateAssetID(assetID) != nil {
				continue
			}
			full := filepath.Join(dir, name)
			if !s.IsInsideAllowedDir(full) {
				continue
			}
			s.index[assetID] = full
			count++
		}
	}
	return count
}

func (s *AssetStore) RootDir() string   { return s.dir }
func (s *AssetStore) MediaDir() string  { return filepath.Join(s.dir, "media") }
func (s *AssetStore) RenderDir() string { return filepath.Join(s.dir, "renders") }
func (s *AssetStore) ThumbDir() string  { return filepath.Join(s.dir, "thumbs") }
func (s *AssetStore) LogsDir() string   { return filepath.Join(s.dir, "logs") }
func (s *AssetStore) BinDir() string    { return filepath.Join(s.dir, "bin") }

// resolvePathFollowingSymlinks resolves symlinks even if the final leaf does not yet exist
// by walking up to the nearest existing ancestor directory and rejoining the suffix.
func resolvePathFollowingSymlinks(p string) (string, error) {
	abs, err := filepath.Abs(p)
	if err != nil {
		return "", err
	}
	if resolved, err := evalRealPath(abs); err == nil {
		return resolved, nil
	} else if !os.IsNotExist(err) {
		return "", err
	}
	cur := abs
	var tail []string
	for {
		parent := filepath.Dir(cur)
		if parent == cur {
			return abs, nil
		}
		tail = append([]string{filepath.Base(cur)}, tail...)
		cur = parent
		if resolved, err := evalRealPath(cur); err == nil {
			parts := append([]string{resolved}, tail...)
			return filepath.Join(parts...), nil
		} else if !os.IsNotExist(err) {
			return "", err
		}
	}
}

// IsInsideAllowedDir verifies that targetPath (after resolving symlinks) stays cleanly
// inside MediaDir, RenderDir, or ThumbDir, blocking symlink escape and path traversal.
func (s *AssetStore) IsInsideAllowedDir(targetPath string) bool {
	if strings.TrimSpace(targetPath) == "" {
		return false
	}
	evalTarget, err := resolvePathFollowingSymlinks(targetPath)
	if err != nil {
		return false
	}
	for _, root := range []string{s.MediaDir(), s.RenderDir(), s.ThumbDir()} {
		evalRoot, err := resolvePathFollowingSymlinks(root)
		if err != nil {
			continue
		}
		rel, err := filepath.Rel(evalRoot, evalTarget)
		if err == nil && rel != "" && rel != "." && rel != ".." && !strings.HasPrefix(rel, ".."+string(os.PathSeparator)) {
			return true
		}
	}
	return false
}

func (s *AssetStore) saveIndexLocked() error {
	raw, err := json.MarshalIndent(s.index, "", "  ")
	if err != nil {
		return err
	}
	dst := filepath.Join(s.dir, "assets.json")
	tmp, err := os.CreateTemp(s.dir, "assets_*.tmp")
	if err != nil {
		return err
	}
	tmpName := tmp.Name()
	if _, err := tmp.Write(raw); err != nil {
		_ = tmp.Close()
		_ = os.Remove(tmpName)
		return err
	}
	if err := tmp.Sync(); err != nil {
		_ = tmp.Close()
		_ = os.Remove(tmpName)
		return err
	}
	if err := tmp.Close(); err != nil {
		_ = os.Remove(tmpName)
		return err
	}
	_ = os.Chmod(tmpName, 0o600)
	if err := os.Rename(tmpName, dst); err != nil {
		_ = os.Remove(tmpName)
		return err
	}
	return nil
}

func (s *AssetStore) Put(assetID, localPath string) error {
	if err := ValidateAssetID(assetID); err != nil {
		return err
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	previous, existed := s.index[assetID]
	s.index[assetID] = localPath
	if err := s.saveIndexLocked(); err != nil {
		if existed {
			s.index[assetID] = previous
		} else {
			delete(s.index, assetID)
		}
		return err
	}
	return nil
}

func (s *AssetStore) Get(assetID string) (string, bool) {
	if err := ValidateAssetID(assetID); err != nil {
		return "", false
	}
	s.mu.RLock()
	p, ok := s.index[assetID]
	s.mu.RUnlock()
	if !ok {
		for _, cand := range []string{
			filepath.Join(s.MediaDir(), assetID+".mp4"),
			filepath.Join(s.RenderDir(), assetID+".mp4"),
		} {
			if st, err := os.Stat(cand); err == nil && !st.IsDir() {
				return cand, true
			}
		}
		return "", false
	}
	return p, true
}

func (s *AssetStore) Exists(assetID string) (string, int64, bool) {
	p, ok := s.Get(assetID)
	if !ok || !s.IsInsideAllowedDir(p) {
		return "", 0, false
	}
	info, err := os.Stat(p)
	if err != nil || info.IsDir() {
		return "", 0, false
	}
	return p, info.Size(), true
}

// PruneMissingAsset removes an orphaned asset_id entry from the in-memory index
// and persists assets.json when the underlying file is no longer present on disk.
func (s *AssetStore) PruneMissingAsset(assetID string) {
	if err := ValidateAssetID(assetID); err != nil {
		return
	}
	s.mu.Lock()
	defer s.mu.Unlock()
	if _, existed := s.index[assetID]; !existed {
		return
	}
	delete(s.index, assetID)
	_ = s.saveIndexLocked()
}

func (s *AssetStore) Delete(assetID string) error {
	if err := ValidateAssetID(assetID); err != nil {
		return err
	}
	s.mu.Lock()
	p, existed := s.index[assetID]
	delete(s.index, assetID)
	err := s.saveIndexLocked()
	if err != nil {
		if existed {
			s.index[assetID] = p
		}
		s.mu.Unlock()
		return err
	}
	s.mu.Unlock()
	if p != "" && s.IsInsideAllowedDir(p) {
		_ = os.Remove(p)
	}
	for _, extra := range []string{
		filepath.Join(s.MediaDir(), assetID+".mp4"),
		filepath.Join(s.RenderDir(), assetID+".mp4"),
		filepath.Join(s.ThumbDir(), assetID+".jpg"),
		filepath.Join(s.ThumbDir(), assetID+"_frame.jpg"),
	} {
		_ = os.Remove(extra)
	}
	return nil
}

func (s *AssetStore) DiskStats() DiskStats {
	var st DiskStats
	walkDir := func(root string, isMedia, isRender bool) {
		entries, err := os.ReadDir(root)
		if err != nil {
			return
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
			sz := info.Size()
			if isTempArtifactName(name) {
				st.OrphanPartsCount++
			}
			if isMedia {
				st.MediaBytes += sz
				if strings.HasSuffix(name, ".mp4") && !isTempArtifactName(name) {
					st.MediaCount++
				}
			} else if isRender {
				st.RendersBytes += sz
				if strings.HasSuffix(name, ".mp4") && !isTempArtifactName(name) {
					st.RendersCount++
				}
			} else {
				st.ThumbsBytes += sz
			}
		}
	}
	walkDir(s.MediaDir(), true, false)
	walkDir(s.RenderDir(), false, true)
	walkDir(s.ThumbDir(), false, false)
	st.TotalBytes = st.MediaBytes + st.RendersBytes + st.ThumbsBytes
	return st
}

func (s *AssetStore) pruneIndexPaths(removedPaths map[string]bool, dropMissing bool) {
	s.pruneIndexEntries(removedPaths, nil, dropMissing)
}

func (s *AssetStore) pruneIndexEntries(removedPaths, removedIDs map[string]bool, dropMissing bool) {
	s.mu.Lock()
	defer s.mu.Unlock()
	changed := false
	for k, v := range s.index {
		cleaned := filepath.Clean(v)
		if removedPaths[cleaned] || removedIDs[k] {
			delete(s.index, k)
			changed = true
			continue
		}
		if dropMissing {
			if _, err := os.Stat(v); os.IsNotExist(err) {
				delete(s.index, k)
				changed = true
			}
		}
	}
	if changed {
		_ = s.saveIndexLocked()
	}
}
