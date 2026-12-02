package tunnel

import (
	"context"
	"encoding/json"
	"math"
	"sync"
)

const (
	defaultDownloadLimit = 3
	minDownloadLimit     = 1
	maxDownloadLimit     = 8

	defaultMixLimit = 2
	minMixLimit     = 1
	maxMixLimit     = 6

	defaultUploadLimit = 2
	minUploadLimit     = 1
	maxUploadLimit     = 4
)

// dynamicSemaphore is a goroutine-safe counting semaphore whose concurrency limit
// can be raised or lowered at runtime without deadlocking in-flight holders or
// leaking waiters on context cancellation.
type dynamicSemaphore struct {
	mu     sync.Mutex
	limit  int
	inUse  int
	notify chan struct{}
}

func newDynamicSemaphore(initialLimit int) *dynamicSemaphore {
	if initialLimit < 1 {
		initialLimit = 1
	}
	return &dynamicSemaphore{
		limit:  initialLimit,
		notify: make(chan struct{}),
	}
}

// Acquire blocks until a slot is available or ctx is cancelled.
func (s *dynamicSemaphore) Acquire(ctx context.Context) error {
	if ctx == nil {
		ctx = context.Background()
	}
	for {
		if err := ctx.Err(); err != nil {
			return err
		}
		s.mu.Lock()
		if s.inUse < s.limit {
			s.inUse++
			s.mu.Unlock()
			return nil
		}
		ch := s.notify
		s.mu.Unlock()

		select {
		case <-ch:
		case <-ctx.Done():
			return ctx.Err()
		}
	}
}

// Release frees one acquired slot and wakes blocked waiters if capacity is now available.
func (s *dynamicSemaphore) Release() {
	s.mu.Lock()
	if s.inUse > 0 {
		s.inUse--
	}
	if s.inUse < s.limit {
		close(s.notify)
		s.notify = make(chan struct{})
	}
	s.mu.Unlock()
}

// SetLimit updates the concurrency ceiling at runtime. Values < 1 are clamped to 1.
// Lowering the limit below current in-flight holders never deadlocks: in-flight work
// finishes normally and new acquires wait until in-flight count drops below the new limit.
func (s *dynamicSemaphore) SetLimit(n int) {
	if n < 1 {
		n = 1
	}
	s.mu.Lock()
	old := s.limit
	s.limit = n
	if n > old && s.inUse < s.limit {
		close(s.notify)
		s.notify = make(chan struct{})
	}
	s.mu.Unlock()
}

// Limit returns the current concurrency limit.
func (s *dynamicSemaphore) Limit() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.limit
}

// InUse returns the number of currently acquired slots.
func (s *dynamicSemaphore) InUse() int {
	s.mu.Lock()
	defer s.mu.Unlock()
	return s.inUse
}

func clampLimit(v, minVal, maxVal int) int {
	if v < minVal {
		return minVal
	}
	if v > maxVal {
		return maxVal
	}
	return v
}

// concurrencyLimiter holds the three runtime-adjustable media semaphores for the desktop tunnel.
type concurrencyLimiter struct {
	download *dynamicSemaphore
	mix      *dynamicSemaphore
	upload   *dynamicSemaphore
}

func newConcurrencyLimiter() *concurrencyLimiter {
	return &concurrencyLimiter{
		download: newDynamicSemaphore(defaultDownloadLimit),
		mix:      newDynamicSemaphore(defaultMixLimit),
		upload:   newDynamicSemaphore(defaultUploadLimit),
	}
}

// ApplyLimits updates each semaphore whose input value is > 0, clamping to safe bounds.
// Values <= 0 leave the corresponding current limit unchanged.
func (c *concurrencyLimiter) ApplyLimits(dl, mix, upload int) {
	if dl > 0 {
		c.download.SetLimit(clampLimit(dl, minDownloadLimit, maxDownloadLimit))
	}
	if mix > 0 {
		c.mix.SetLimit(clampLimit(mix, minMixLimit, maxMixLimit))
	}
	if upload > 0 {
		c.upload.SetLimit(clampLimit(upload, minUploadLimit, maxUploadLimit))
	}
}

// Snapshot returns the current effective limits for download, mix, and upload.
func (c *concurrencyLimiter) Snapshot() map[string]int {
	return map[string]int{
		"download": c.download.Limit(),
		"mix":      c.mix.Limit(),
		"upload":   c.upload.Limit(),
	}
}

func parseOptionalInt(payload map[string]any, key string) int {
	if payload == nil {
		return 0
	}
	raw, ok := payload[key]
	if !ok || raw == nil {
		return 0
	}
	switch v := raw.(type) {
	case float64:
		if math.IsNaN(v) || math.IsInf(v, 0) {
			return 0
		}
		return int(v)
	case int:
		return v
	case int64:
		return int(v)
	case int32:
		return int(v)
	case json.Number:
		if n, err := v.Int64(); err == nil {
			return int(n)
		}
	}
	return 0
}
