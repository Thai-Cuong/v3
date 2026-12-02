package tunnel

import (
	"context"
	"errors"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestDynamicSemaphoreIncreaseWakesWaiters(t *testing.T) {
	sem := newDynamicSemaphore(1)
	if sem.Limit() != 1 {
		t.Fatalf("expected initial limit 1, got %d", sem.Limit())
	}
	if err := sem.Acquire(context.Background()); err != nil {
		t.Fatalf("initial acquire failed: %v", err)
	}

	acquired := make(chan int, 3)
	releaseCh := make(chan struct{})
	var wg sync.WaitGroup
	for i := 0; i < 3; i++ {
		wg.Add(1)
		go func(id int) {
			defer wg.Done()
			if err := sem.Acquire(context.Background()); err != nil {
				t.Errorf("waiter %d acquire failed: %v", id, err)
				return
			}
			acquired <- id
			<-releaseCh
			sem.Release()
		}(i)
	}

	select {
	case id := <-acquired:
		t.Fatalf("waiter %d should not acquire while limit=1 and inUse=1", id)
	case <-time.After(40 * time.Millisecond):
	}

	// Increase limit from 1 -> 3: exactly 2 waiters must wake and acquire.
	sem.SetLimit(3)
	if sem.Limit() != 3 {
		t.Fatalf("expected limit 3, got %d", sem.Limit())
	}

	for i := 0; i < 2; i++ {
		select {
		case <-acquired:
		case <-time.After(2 * time.Second):
			t.Fatalf("timed out waiting for waiter %d after SetLimit(3)", i)
		}
	}

	// 3rd waiter must still be blocked (inUse == 3).
	select {
	case id := <-acquired:
		t.Fatalf("waiter %d should remain blocked when inUse==3", id)
	case <-time.After(40 * time.Millisecond):
	}

	// Release initial holder -> 3rd waiter wakes and acquires.
	sem.Release()
	select {
	case <-acquired:
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for 3rd waiter after Release")
	}

	close(releaseCh)
	wg.Wait()
	if got := sem.InUse(); got != 0 {
		t.Fatalf("expected inUse=0 after all releases, got %d", got)
	}
}

func TestDynamicSemaphoreDecreaseNoDeadlock(t *testing.T) {
	sem := newDynamicSemaphore(4)
	for i := 0; i < 4; i++ {
		if err := sem.Acquire(context.Background()); err != nil {
			t.Fatalf("acquire %d failed: %v", i, err)
		}
	}

	// Lower limit below current in-flight count (4 -> 1).
	sem.SetLimit(1)
	if sem.Limit() != 1 {
		t.Fatalf("expected limit 1, got %d", sem.Limit())
	}

	waiterDone := make(chan error, 1)
	go func() {
		err := sem.Acquire(context.Background())
		if err == nil {
			sem.Release()
		}
		waiterDone <- err
	}()

	// Releasing 3 of 4 leaves inUse=1 == limit, so waiter must still block.
	for i := 0; i < 3; i++ {
		sem.Release()
	}
	select {
	case err := <-waiterDone:
		t.Fatalf("waiter acquired too early while inUse=1, limit=1 (err=%v)", err)
	case <-time.After(40 * time.Millisecond):
	}

	// Releasing the 4th drops inUse to 0 < 1, waking the waiter without deadlock.
	sem.Release()
	select {
	case err := <-waiterDone:
		if err != nil {
			t.Fatalf("waiter acquire failed: %v", err)
		}
	case <-time.After(2 * time.Second):
		t.Fatal("timed out waiting for waiter after in-flight dropped below new limit")
	}

	if got := sem.InUse(); got != 0 {
		t.Fatalf("expected inUse=0, got %d", got)
	}
}

func TestDynamicSemaphoreContextCancellationNoLeak(t *testing.T) {
	sem := newDynamicSemaphore(1)

	// Pre-cancelled context must fail even when slot is free.
	preCtx, preCancel := context.WithCancel(context.Background())
	preCancel()
	if err := sem.Acquire(preCtx); !errors.Is(err, context.Canceled) {
		t.Fatalf("expected context.Canceled for pre-cancelled ctx, got %v", err)
	}
	if got := sem.InUse(); got != 0 {
		t.Fatalf("pre-cancelled acquire leaked slot: inUse=%d", got)
	}

	// Hold the single slot.
	if err := sem.Acquire(context.Background()); err != nil {
		t.Fatalf("initial acquire failed: %v", err)
	}

	var wg sync.WaitGroup
	errs := make(chan error, 5)
	for i := 0; i < 5; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			ctx, cancel := context.WithTimeout(context.Background(), 35*time.Millisecond)
			defer cancel()
			errs <- sem.Acquire(ctx)
		}()
	}
	wg.Wait()
	close(errs)

	for err := range errs {
		if !errors.Is(err, context.DeadlineExceeded) {
			t.Fatalf("expected context.DeadlineExceeded, got %v", err)
		}
	}
	if got := sem.InUse(); got != 1 {
		t.Fatalf("expected inUse=1 after cancelled waiters, got %d", got)
	}

	// Releasing the held slot must leave semaphore completely healthy.
	sem.Release()
	if got := sem.InUse(); got != 0 {
		t.Fatalf("expected inUse=0 after release, got %d", got)
	}
	if err := sem.Acquire(context.Background()); err != nil {
		t.Fatalf("fresh acquire after cancellations failed: %v", err)
	}
	sem.Release()
}

func TestDynamicSemaphoreConcurrentRaceStress(t *testing.T) {
	sem := newDynamicSemaphore(2)
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()

	var completed atomic.Int32
	var wg sync.WaitGroup

	// Controller mutates limits continuously while workers acquire/release.
	stopCtrl := make(chan struct{})
	ctrlDone := make(chan struct{})
	go func() {
		defer close(ctrlDone)
		limits := []int{1, 4, 2, 8, 1, 3, 6, 2}
		idx := 0
		for {
			select {
			case <-stopCtrl:
				return
			default:
				sem.SetLimit(limits[idx%len(limits)])
				idx++
				time.Sleep(2 * time.Millisecond)
			}
		}
	}()

	for w := 0; w < 24; w++ {
		wg.Add(1)
		go func(id int) {
			defer wg.Done()
			for iter := 0; iter < 15; iter++ {
				wctx := ctx
				var wcancel context.CancelFunc
				if (id+iter)%7 == 0 {
					wctx, wcancel = context.WithTimeout(ctx, 3*time.Millisecond)
				}
				err := sem.Acquire(wctx)
				if wcancel != nil {
					wcancel()
				}
				if err != nil {
					continue
				}
				time.Sleep(time.Millisecond)
				sem.Release()
				completed.Add(1)
			}
		}(w)
	}

	wg.Wait()
	close(stopCtrl)
	<-ctrlDone

	if completed.Load() == 0 {
		t.Fatal("expected stress workers to complete acquisitions")
	}
	if got := sem.InUse(); got != 0 {
		t.Fatalf("expected inUse=0 after stress test, got %d", got)
	}
}

func TestRPCSetConcurrencyClampingAndNonBlocking(t *testing.T) {
	t.Cleanup(func() {
		mediaLimiter.ApplyLimits(defaultDownloadLimit, defaultMixLimit, defaultUploadLimit)
	})
	mediaLimiter.ApplyLimits(defaultDownloadLimit, defaultMixLimit, defaultUploadLimit)

	journal, err := openTaskJournal(t.TempDir())
	if err != nil {
		t.Fatalf("openTaskJournal: %v", err)
	}

	// 1. Valid update
	resp := dispatchRPC(context.Background(), rpcRequest{
		ProtocolVersion: 2,
		ID:              "c1",
		MessageID:       "msg_conc_1",
		Action:          "set_concurrency",
		Payload:         map[string]any{"download": float64(5), "mix": float64(4), "upload": float64(3)},
	}, nil, journal)
	if !resp.OK || resp.Error != "" {
		t.Fatalf("expected OK set_concurrency, got %+v", resp)
	}
	assertConcurrencyData(t, resp.Data, 5, 4, 3)

	// 2. Out-of-range upper clamping (99 -> 8, 6, 4)
	resp = dispatchRPC(context.Background(), rpcRequest{
		ProtocolVersion: 2,
		ID:              "c2",
		MessageID:       "msg_conc_1", // Same MessageID must NOT fail duplicate journal
		Action:          "set_concurrency",
		Payload:         map[string]any{"download": float64(99), "mix": float64(99), "upload": float64(99)},
	}, nil, journal)
	if !resp.OK || resp.Error != "" {
		t.Fatalf("expected OK clamped set_concurrency (no duplicate journal error), got %+v", resp)
	}
	assertConcurrencyData(t, resp.Data, 8, 6, 4)

	// 3. Zero and negative values are ignored (keep current limits)
	resp = dispatchRPC(context.Background(), rpcRequest{
		ProtocolVersion: 2,
		ID:              "c3",
		Action:          "set_concurrency",
		Payload:         map[string]any{"download": float64(0), "mix": float64(-3), "upload": float64(-1)},
	}, nil, journal)
	if !resp.OK {
		t.Fatalf("expected OK for zero/negative payload, got %+v", resp)
	}
	assertConcurrencyData(t, resp.Data, 8, 6, 4)

	// 4. Partial update
	resp = dispatchRPC(context.Background(), rpcRequest{
		ProtocolVersion: 2,
		ID:              "c4",
		Action:          "set_concurrency",
		Payload:         map[string]any{"download": float64(1)},
	}, nil, journal)
	if !resp.OK {
		t.Fatalf("expected OK for partial payload, got %+v", resp)
	}
	assertConcurrencyData(t, resp.Data, 1, 6, 4)

	// 5. Non-blocking control RPC even when all media semaphores are saturated
	mediaLimiter.ApplyLimits(1, 1, 1)
	if err := mediaLimiter.download.Acquire(context.Background()); err != nil {
		t.Fatalf("saturate download: %v", err)
	}
	defer mediaLimiter.download.Release()
	if err := mediaLimiter.mix.Acquire(context.Background()); err != nil {
		t.Fatalf("saturate mix: %v", err)
	}
	defer mediaLimiter.mix.Release()
	if err := mediaLimiter.upload.Acquire(context.Background()); err != nil {
		t.Fatalf("saturate upload: %v", err)
	}
	defer mediaLimiter.upload.Release()

	done := make(chan rpcResponse, 1)
	go func() {
		done <- dispatchRPC(context.Background(), rpcRequest{
			ProtocolVersion: 2,
			ID:              "c5",
			Action:          "set_concurrency",
			Payload:         map[string]any{"download": float64(4), "mix": float64(3), "upload": float64(2)},
		}, nil, journal)
	}()

	select {
	case r := <-done:
		if !r.OK {
			t.Fatalf("non-blocking set_concurrency failed: %+v", r)
		}
		assertConcurrencyData(t, r.Data, 4, 3, 2)
	case <-time.After(500 * time.Millisecond):
		t.Fatal("set_concurrency blocked while media semaphores were saturated")
	}
}

func assertConcurrencyData(t *testing.T, data map[string]any, wantDL, wantMix, wantUp int) {
	t.Helper()
	gotDL, _ := data["download"].(int)
	gotMix, _ := data["mix"].(int)
	gotUp, _ := data["upload"].(int)
	if gotDL != wantDL || gotMix != wantMix || gotUp != wantUp {
		t.Fatalf("unexpected concurrency data: got (dl=%v, mix=%v, upload=%v), want (%d, %d, %d)",
			data["download"], data["mix"], data["upload"], wantDL, wantMix, wantUp)
	}
}
