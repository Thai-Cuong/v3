package handlers

import "context"

// HandleHTTPProxy executes a proxied HTTP call under proxySem concurrency control.
func HandleHTTPProxy(
	ctx context.Context,
	payload map[string]any,
	proxySem chan struct{},
	exec func(context.Context, map[string]any) (map[string]any, error),
) (bool, string, map[string]any) {
	select {
	case proxySem <- struct{}{}:
		defer func() { <-proxySem }()
	case <-ctx.Done():
		return false, "cancelled", nil
	}
	data, err := exec(ctx, payload)
	if err != nil {
		return false, err.Error(), nil
	}
	return true, "", data
}

// HandleCheckIP executes the egress IP check via the provided probe function.
func HandleCheckIP(
	ctx context.Context,
	exec func(context.Context) (map[string]any, error),
) (bool, string, map[string]any) {
	data, err := exec(ctx)
	if err != nil {
		return false, err.Error(), nil
	}
	return true, "", data
}

// HandleSetConcurrency updates download/mix/upload concurrency limits and returns the snapshot.
func HandleSetConcurrency(
	payload map[string]any,
	apply func(map[string]any) map[string]int,
) (bool, string, map[string]any) {
	snap := apply(payload)
	return true, "", map[string]any{
		"download": snap["download"],
		"mix":      snap["mix"],
		"upload":   snap["upload"],
	}
}
