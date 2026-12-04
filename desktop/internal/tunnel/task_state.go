package tunnel

import (
	"encoding/json"
	"fmt"
	"log"
	"os"
	"path/filepath"
	"sync"
	"time"
)

const taskJournalMaxRecords = 1000
const taskJournalRetention = 7 * 24 * time.Hour

// taskJournal is local-only. It records no paths, cookies, upload tickets or
// media bytes; it makes duplicate delivery and a desktop restart safe.
type taskRecord struct {
	Status    string         `json:"status"`
	Action    string         `json:"action"`
	UpdatedAt time.Time      `json:"updated_at"`
	Response  map[string]any `json:"response,omitempty"`
}

type taskJournal struct {
	mu    sync.Mutex
	path  string
	Tasks map[string]taskRecord `json:"tasks"`
}

func openTaskJournal(root string) (*taskJournal, error) {
	j := &taskJournal{path: filepath.Join(root, "tasks.json"), Tasks: map[string]taskRecord{}}
	loaded := false
	if raw, err := os.ReadFile(j.path); err == nil {
		if err := json.Unmarshal(raw, &j.Tasks); err != nil {
			backupPath := fmt.Sprintf("%s.corrupt.%s", j.path, time.Now().Format("20060102_150405"))
			if rErr := os.Rename(j.path, backupPath); rErr != nil {
				_ = os.WriteFile(backupPath, raw, 0o600)
				_ = os.Remove(j.path)
			}
			log.Printf("[ShopeeVideo] Cảnh báo tasks.json bị hỏng JSON (%v). Đã sao lưu sang %s và khởi tạo journal mới.", err, backupPath)
			j.Tasks = map[string]taskRecord{}
		} else {
			loaded = true
		}
	} else if !os.IsNotExist(err) {
		return nil, err
	}
	cleaned := false
	for id, rec := range j.Tasks {
		if rec.Status == "RUNNING" && safeToRecreateLocalArtifact(rec.Action) {
			delete(j.Tasks, id)
			cleaned = true
		}
	}
	j.pruneLocked(time.Now().UTC())
	if loaded && cleaned {
		_ = j.saveLocked()
	}
	return j, nil
}

func (j *taskJournal) begin(id, action string) (taskRecord, bool, error) {
	if j == nil || id == "" {
		return taskRecord{}, false, nil
	}
	j.mu.Lock()
	defer j.mu.Unlock()
	if old, ok := j.Tasks[id]; ok {
		return old, true, nil
	}
	j.Tasks[id] = taskRecord{Status: "RUNNING", Action: action, UpdatedAt: time.Now().UTC()}
	if err := j.saveLocked(); err != nil {
		delete(j.Tasks, id)
		return taskRecord{}, false, err
	}
	return taskRecord{}, false, nil
}

func (j *taskJournal) beginOrRetry(id, action string, isCachedValid func(taskRecord) bool) (taskRecord, string, error) {
	if j == nil || id == "" {
		return taskRecord{}, "started", nil
	}
	j.mu.Lock()
	defer j.mu.Unlock()
	if old, ok := j.Tasks[id]; ok {
		if old.Status == "COMPLETED" && isCachedValid != nil && isCachedValid(old) {
			return old, "duplicate", nil
		}
		if old.Status == "FAILED" || (old.Status == "COMPLETED" && safeToRecreateLocalArtifact(old.Action)) {
			prev := old
			j.Tasks[id] = taskRecord{Status: "RUNNING", Action: action, UpdatedAt: time.Now().UTC()}
			if err := j.saveLocked(); err != nil {
				j.Tasks[id] = prev
				return taskRecord{}, "", err
			}
			return taskRecord{}, "started", nil
		}
		return old, "recovery_required", nil
	}
	j.Tasks[id] = taskRecord{Status: "RUNNING", Action: action, UpdatedAt: time.Now().UTC()}
	if err := j.saveLocked(); err != nil {
		delete(j.Tasks, id)
		return taskRecord{}, "", err
	}
	return taskRecord{}, "started", nil
}

func (j *taskJournal) finish(id, status string, response map[string]any) {
	if j == nil || id == "" {
		return
	}
	j.mu.Lock()
	defer j.mu.Unlock()
	r := j.Tasks[id]
	r.Status, r.Response, r.UpdatedAt = status, response, time.Now().UTC()
	j.Tasks[id] = r
	_ = j.saveLocked()
}

func (j *taskJournal) forget(id string) {
	if j == nil || id == "" {
		return
	}
	j.mu.Lock()
	defer j.mu.Unlock()
	delete(j.Tasks, id)
	_ = j.saveLocked()
}

func (j *taskJournal) pruneLocked(now time.Time) {
	for id, rec := range j.Tasks {
		if (rec.Status == "COMPLETED" || rec.Status == "FAILED") && now.Sub(rec.UpdatedAt) > taskJournalRetention {
			delete(j.Tasks, id)
		}
	}
	for len(j.Tasks) > taskJournalMaxRecords {
		var oldest string
		var at time.Time
		for id, rec := range j.Tasks {
			if oldest == "" || rec.UpdatedAt.Before(at) {
				oldest, at = id, rec.UpdatedAt
			}
		}
		delete(j.Tasks, oldest)
	}
}

func (j *taskJournal) saveLocked() error {
	j.pruneLocked(time.Now().UTC())
	raw, err := json.Marshal(j.Tasks)
	if err != nil {
		return err
	}
	tmp, err := os.CreateTemp(filepath.Dir(j.path), "tasks_*.tmp")
	if err != nil {
		return err
	}
	name := tmp.Name()
	if _, err = tmp.Write(raw); err == nil {
		err = tmp.Sync()
	}
	_ = tmp.Close()
	if err == nil {
		_ = os.Chmod(name, 0o600)
		if rErr := os.Rename(name, j.path); rErr != nil {
			_ = os.Remove(name)
			err = rErr
		}
	} else {
		_ = os.Remove(name)
	}
	return err
}
