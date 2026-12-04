package tunnel

import (
	"context"
	"net/http"
	"net/http/httptest"
	"testing"
)

func TestExecuteCheckIPWithEndpoints_IPWhoAndFallback(t *testing.T) {
	srvPrimaryFail := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"success":false,"message":"rate limit"}`))
	}))
	defer srvPrimaryFail.Close()

	srvFallback := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"ip":"113.161.72.45"}`))
	}))
	defer srvFallback.Close()

	res, err := executeCheckIPWithEndpoints(context.Background(), []ipCheckEndpoint{
		{URL: srvPrimaryFail.URL, Format: "ipwho"},
		{URL: srvFallback.URL, Format: "ipify"},
	}, srvFallback.Client())
	if err != nil {
		t.Fatalf("expected fallback check_ip to succeed, got err: %v", err)
	}
	if res.IP != "113.161.72.45" {
		t.Fatalf("expected IP 113.161.72.45, got %q", res.IP)
	}

	srvIPWho := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		w.Header().Set("Content-Type", "application/json")
		_, _ = w.Write([]byte(`{"success":true,"ip":"14.161.22.9","country_code":"VN","connection":{"isp":"VNPT"}}`))
	}))
	defer srvIPWho.Close()

	res2, err := executeCheckIPWithEndpoints(context.Background(), []ipCheckEndpoint{
		{URL: srvIPWho.URL, Format: "ipwho"},
	}, srvIPWho.Client())
	if err != nil {
		t.Fatalf("expected ipwho check_ip to succeed, got err: %v", err)
	}
	if res2.IP != "14.161.22.9" || res2.ISP != "VNPT" || res2.Country != "VN" {
		t.Fatalf("unexpected ipwho result: %+v", res2)
	}
}
