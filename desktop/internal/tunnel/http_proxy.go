package tunnel

import (
	"bytes"
	"compress/flate"
	"compress/gzip"
	"compress/zlib"
	"context"
	"crypto/tls"
	"encoding/base64"
	"errors"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"

	"github.com/andybalholm/brotli"
	fhttp "github.com/bogdanfinn/fhttp"
	fhttp2 "github.com/bogdanfinn/fhttp/http2"
	butls "github.com/bogdanfinn/utls"
)

const (
	defaultProxyTimeoutSec   = 25
	maxProxyTimeoutSec       = 120
	maxProxyRequestBodyBytes = 8 << 20 // 8 MB
	defaultProxyMaxRespBytes = 8 << 20 // 8 MB
	maxProxyRespBytesCap     = 8 << 20 // 8 MB
	maxProxyRedirects        = 10
)

// httpProxyRequest matches docs/06_API_AND_WS_SPEC.md Section 4.2.
type httpProxyRequest struct {
	Method           string     `json:"method"`
	URL              string     `json:"url"`
	Headers          [][]string `json:"headers"`
	BodyB64          string     `json:"body_b64"`
	TLSProfile       string     `json:"tls_profile"`
	FollowRedirects  bool       `json:"follow_redirects"`
	TimeoutSec       int        `json:"timeout_sec"`
	MaxResponseBytes int64      `json:"max_response_bytes"`
}

// httpProxyResponse matches docs/06_API_AND_WS_SPEC.md Section 4.2.
type httpProxyResponse struct {
	StatusCode int                 `json:"status_code"`
	FinalURL   string              `json:"final_url"`
	Headers    map[string][]string `json:"headers"`
	SetCookies []string            `json:"set_cookies"`
	BodyB64    string              `json:"body_b64"`
	ElapsedMS  int64               `json:"elapsed_ms"`
}

// proxyExecOpts allows package-internal Go unit tests to inject a local mock dialer
// without ever relaxing production SSRF defaults.
type proxyExecOpts struct {
	dialFn       func(ctx context.Context, addr string) (net.Conn, error)
	insecureTLS  bool
	skipTargetOK bool
}

func okHttp4Android13SpecWithALPN(alpn []string) *butls.ClientHelloSpec {
	return &butls.ClientHelloSpec{
		TLSVersMin: butls.VersionTLS12,
		TLSVersMax: butls.VersionTLS13,
		CipherSuites: []uint16{
			butls.TLS_AES_128_GCM_SHA256,
			butls.TLS_AES_256_GCM_SHA384,
			butls.TLS_CHACHA20_POLY1305_SHA256,
			butls.TLS_ECDHE_ECDSA_WITH_AES_128_GCM_SHA256,
			butls.TLS_ECDHE_ECDSA_WITH_AES_256_GCM_SHA384,
			butls.TLS_ECDHE_ECDSA_WITH_CHACHA20_POLY1305_SHA256,
			butls.TLS_ECDHE_RSA_WITH_AES_128_GCM_SHA256,
			butls.TLS_ECDHE_RSA_WITH_AES_256_GCM_SHA384,
			butls.TLS_ECDHE_RSA_WITH_CHACHA20_POLY1305_SHA256,
			butls.TLS_ECDHE_RSA_WITH_AES_128_CBC_SHA,
			butls.TLS_ECDHE_RSA_WITH_AES_256_CBC_SHA,
			butls.TLS_RSA_WITH_AES_128_GCM_SHA256,
			butls.TLS_RSA_WITH_AES_256_GCM_SHA384,
			butls.TLS_RSA_WITH_AES_128_CBC_SHA,
			butls.TLS_RSA_WITH_AES_256_CBC_SHA,
		},
		CompressionMethods: []byte{0x00},
		Extensions: butls.ShuffleChromeTLSExtensions([]butls.TLSExtension{
			&butls.SNIExtension{},
			&butls.ExtendedMasterSecretExtension{},
			&butls.RenegotiationInfoExtension{Renegotiation: butls.RenegotiateOnceAsClient},
			&butls.SupportedCurvesExtension{Curves: []butls.CurveID{
				butls.X25519,
				butls.CurveP256,
				butls.CurveP384,
			}},
			&butls.SupportedPointsExtension{SupportedPoints: []byte{0x00}},
			&butls.SessionTicketExtension{},
			&butls.ALPNExtension{AlpnProtocols: alpn},
			&butls.StatusRequestExtension{},
			&butls.SignatureAlgorithmsExtension{SupportedSignatureAlgorithms: []butls.SignatureScheme{
				butls.ECDSAWithP256AndSHA256,
				butls.PSSWithSHA256,
				butls.PKCS1WithSHA256,
				butls.ECDSAWithP384AndSHA384,
				butls.PSSWithSHA384,
				butls.PKCS1WithSHA384,
				butls.PSSWithSHA512,
				butls.PKCS1WithSHA512,
				butls.PKCS1WithSHA1,
			}},
			&butls.SCTExtension{},
			&butls.PSKKeyExchangeModesExtension{Modes: []uint8{butls.PskModeDHE}},
			&butls.SupportedVersionsExtension{Versions: []uint16{
				butls.VersionTLS13,
				butls.VersionTLS12,
			}},
			&butls.KeyShareExtension{KeyShares: []butls.KeyShare{
				{Group: butls.X25519},
			}},
		}),
	}
}

func handshakeOkHttp4(ctx context.Context, rawConn net.Conn, targetAddr string, alpn []string, insecure bool) (net.Conn, error) {
	host, _, err := net.SplitHostPort(targetAddr)
	if err != nil {
		host = targetAddr
	}
	uconn := butls.UClient(rawConn, &butls.Config{
		ServerName:         host,
		InsecureSkipVerify: insecure,
	}, butls.HelloCustom, false, false)
	if err := uconn.ApplyPreset(okHttp4Android13SpecWithALPN(alpn)); err != nil {
		_ = rawConn.Close()
		return nil, fmt.Errorf("apply okhttp4 uTLS preset: %w", err)
	}
	if err := uconn.HandshakeContext(ctx); err != nil {
		_ = rawConn.Close()
		return nil, err
	}
	return uconn, nil
}

// setHeaderExact writes a header preserving its exact wire casing (critical for
// lowercase Shopee anti-fraud headers like x-sap-type, x-sap-ri, af-ac-enc-dat, 8-hex keys).
func setHeaderExact(h http.Header, k, v string) {
	if k == "" {
		return
	}
	if ck := http.CanonicalHeaderKey(k); ck != k {
		delete(h, ck)
	}
	h[k] = append(h[k], v)
}

// fhttpOkHttp4RoundTripper adapts bogdanfinn/fhttp/http2.Transport (configured with exact
// OkHttp4 Android 13 HTTP/2 SETTINGS, ConnectionFlow, and PseudoHeaderOrder) to net/http.RoundTripper.
type fhttpOkHttp4RoundTripper struct {
	tr *fhttp2.Transport
}

func (rt *fhttpOkHttp4RoundTripper) CloseIdleConnections() {
	if rt != nil && rt.tr != nil {
		rt.tr.CloseIdleConnections()
	}
}

func (rt *fhttpOkHttp4RoundTripper) RoundTrip(req *http.Request) (*http.Response, error) {
	freq, err := fhttp.NewRequestWithContext(req.Context(), req.Method, req.URL.String(), req.Body)
	if err != nil {
		return nil, err
	}
	freq.ContentLength = req.ContentLength
	freq.Host = req.Host
	freq.Header = make(fhttp.Header, len(req.Header))
	for k, vals := range req.Header {
		cp := make([]string, len(vals))
		copy(cp, vals)
		freq.Header[k] = cp
	}
	fresp, err := rt.tr.RoundTrip(freq)
	if err != nil {
		return nil, err
	}
	stdHdr := make(http.Header, len(fresp.Header))
	for k, vals := range fresp.Header {
		cp := make([]string, len(vals))
		copy(cp, vals)
		stdHdr[k] = cp
	}
	return &http.Response{
		Status:        fresp.Status,
		StatusCode:    fresp.StatusCode,
		Proto:         fresp.Proto,
		ProtoMajor:    fresp.ProtoMajor,
		ProtoMinor:    fresp.ProtoMinor,
		Header:        stdHdr,
		Body:          fresp.Body,
		ContentLength: fresp.ContentLength,
		Request:       req,
	}, nil
}

func newOkHttp4H2Transport(dialFn func(ctx context.Context, addr string) (net.Conn, error)) *fhttpOkHttp4RoundTripper {
	h2tr := &fhttp2.Transport{
		DisableCompression: true,
		Settings: map[fhttp2.SettingID]uint32{
			fhttp2.SettingInitialWindowSize: 16777216,
		},
		SettingsOrder: []fhttp2.SettingID{
			fhttp2.SettingInitialWindowSize,
		},
		ConnectionFlow: 16777216,
		PseudoHeaderOrder: []string{
			":method",
			":path",
			":scheme",
			":authority",
		},
		DialTLS: func(network, addr string, _ *butls.Config) (net.Conn, error) {
			ctx, cancel := context.WithTimeout(context.Background(), 20*time.Second)
			defer cancel()
			return dialFn(ctx, addr)
		},
	}
	return &fhttpOkHttp4RoundTripper{tr: h2tr}
}

func targetAddrFromURL(u *url.URL) (string, error) {
	scheme := strings.ToLower(strings.TrimSpace(u.Scheme))
	if scheme != "http" && scheme != "https" {
		return "", fmt.Errorf("unsupported_scheme")
	}
	host := u.Hostname()
	if host == "" {
		return "", fmt.Errorf("missing_host")
	}
	port := u.Port()
	if port == "" {
		if scheme == "https" {
			port = "443"
		} else {
			port = "80"
		}
	}
	return net.JoinHostPort(host, port), nil
}

func readBounded(r io.Reader, maxBytes int64) ([]byte, error) {
	if maxBytes <= 0 {
		maxBytes = defaultProxyMaxRespBytes
	}
	data, err := io.ReadAll(io.LimitReader(r, maxBytes+1))
	if err != nil {
		return nil, err
	}
	if int64(len(data)) > maxBytes {
		return nil, errors.New("response_too_large")
	}
	return data, nil
}

// readAndDecompressBounded reads respBody safely and decodes gzip, deflate, or br
// with strict output size capping to block zip-bombs.
func readAndDecompressBounded(body io.Reader, contentEncoding string, maxBytes int64) ([]byte, bool, error) {
	if maxBytes <= 0 {
		maxBytes = defaultProxyMaxRespBytes
	}
	enc := strings.ToLower(strings.TrimSpace(contentEncoding))
	if enc == "" || enc == "identity" {
		b, err := readBounded(body, maxBytes)
		return b, false, err
	}
	// Limit compressed wire input as well (at most maxBytes) to avoid unbounded memory reads.
	raw, err := readBounded(body, maxBytes)
	if err != nil {
		return nil, false, err
	}
	if len(raw) == 0 {
		return raw, true, nil
	}

	switch enc {
	case "gzip", "x-gzip":
		gr, err := gzip.NewReader(bytes.NewReader(raw))
		if err != nil {
			return nil, false, fmt.Errorf("gzip_decode_failed: %w", err)
		}
		defer gr.Close()
		out, err := readBounded(gr, maxBytes)
		return out, true, err

	case "br":
		br := brotli.NewReader(bytes.NewReader(raw))
		out, err := readBounded(br, maxBytes)
		return out, true, err

	case "deflate":
		// RFC 1950 (zlib-wrapped) first, fallback to raw RFC 1951 deflate.
		if zr, err := zlib.NewReader(bytes.NewReader(raw)); err == nil {
			defer zr.Close()
			out, rerr := readBounded(zr, maxBytes)
			return out, true, rerr
		}
		fr := flate.NewReader(bytes.NewReader(raw))
		defer fr.Close()
		out, err := readBounded(fr, maxBytes)
		return out, true, err

	default:
		// Unknown encoding: return raw bytes unmodified and preserve Content-Encoding header.
		return raw, false, nil
	}
}

func executeHTTPProxy(ctx context.Context, req httpProxyRequest) (*httpProxyResponse, error) {
	return executeHTTPProxyWithOpts(ctx, req, proxyExecOpts{})
}

func executeHTTPProxyWithOpts(ctx context.Context, req httpProxyRequest, opts proxyExecOpts) (*httpProxyResponse, error) {
	started := time.Now()

	method := strings.ToUpper(strings.TrimSpace(req.Method))
	if method == "" {
		method = http.MethodGet
	}
	parsedURL, err := url.Parse(strings.TrimSpace(req.URL))
	if err != nil || parsedURL.Host == "" {
		return nil, errors.New("invalid_url")
	}
	targetAddr, err := targetAddrFromURL(parsedURL)
	if err != nil {
		return nil, err
	}
	if !opts.skipTargetOK {
		if _, _, ok := isAllowedTarget(targetAddr); !ok {
			return nil, errors.New("domain_or_port_not_allowed")
		}
	}

	var bodyBytes []byte
	if req.BodyB64 != "" {
		if len(req.BodyB64) > maxProxyRequestBodyBytes*2 {
			return nil, errors.New("request_body_too_large")
		}
		decoded, decErr := base64.StdEncoding.DecodeString(req.BodyB64)
		if decErr != nil {
			return nil, errors.New("invalid_body_b64")
		}
		if len(decoded) > maxProxyRequestBodyBytes {
			return nil, errors.New("request_body_too_large")
		}
		bodyBytes = decoded
	}

	timeoutSec := req.TimeoutSec
	if timeoutSec <= 0 {
		timeoutSec = defaultProxyTimeoutSec
	}
	if timeoutSec > maxProxyTimeoutSec {
		timeoutSec = maxProxyTimeoutSec
	}
	maxRespBytes := req.MaxResponseBytes
	if maxRespBytes <= 0 {
		maxRespBytes = defaultProxyMaxRespBytes
	}
	if maxRespBytes > maxProxyRespBytesCap {
		maxRespBytes = maxProxyRespBytesCap
	}

	baseDial := opts.dialFn
	if baseDial == nil {
		baseDial = safeDialAllowedTarget
	}

	profile := strings.ToLower(strings.TrimSpace(req.TLSProfile))
	if profile == "" {
		profile = "okhttp4_h1"
	}

	var rt http.RoundTripper
	var closer func()
	switch profile {
	case "okhttp4_h2":
		if strings.EqualFold(parsedURL.Scheme, "https") {
			h2rt := newOkHttp4H2Transport(func(dctx context.Context, addr string) (net.Conn, error) {
				rawConn, derr := baseDial(dctx, addr)
				if derr != nil {
					return nil, derr
				}
				return handshakeOkHttp4(dctx, rawConn, addr, []string{"h2", "http/1.1"}, opts.insecureTLS)
			})
			rt = h2rt
			closer = h2rt.CloseIdleConnections
		} else {
			tr := &http.Transport{
				DisableKeepAlives:     true,
				DisableCompression:    true,
				ForceAttemptHTTP2:     false,
				TLSHandshakeTimeout:   15 * time.Second,
				ExpectContinueTimeout: 2 * time.Second,
				DialContext: func(dctx context.Context, _, addr string) (net.Conn, error) {
					return baseDial(dctx, addr)
				},
			}
			rt = tr
			closer = tr.CloseIdleConnections
		}

	case "okhttp4_h1":
		tr := &http.Transport{
			DisableKeepAlives:     true,
			DisableCompression:    true,
			ForceAttemptHTTP2:     false,
			TLSHandshakeTimeout:   15 * time.Second,
			ExpectContinueTimeout: 2 * time.Second,
			DialContext: func(dctx context.Context, _, addr string) (net.Conn, error) {
				return baseDial(dctx, addr)
			},
			DialTLSContext: func(dctx context.Context, _, addr string) (net.Conn, error) {
				rawConn, derr := baseDial(dctx, addr)
				if derr != nil {
					return nil, derr
				}
				return handshakeOkHttp4(dctx, rawConn, addr, []string{"http/1.1"}, opts.insecureTLS)
			},
		}
		rt = tr
		closer = tr.CloseIdleConnections

	case "standard":
		tr := &http.Transport{
			DisableKeepAlives:     true,
			DisableCompression:    true,
			TLSHandshakeTimeout:   15 * time.Second,
			ExpectContinueTimeout: 2 * time.Second,
			TLSClientConfig:       &tls.Config{InsecureSkipVerify: opts.insecureTLS},
			DialContext: func(dctx context.Context, _, addr string) (net.Conn, error) {
				return baseDial(dctx, addr)
			},
		}
		rt = tr
		closer = tr.CloseIdleConnections

	default:
		return nil, fmt.Errorf("unsupported_tls_profile: %s", profile)
	}
	defer func() {
		if closer != nil {
			closer()
		}
	}()

	reqCtx, cancel := context.WithTimeout(ctx, time.Duration(timeoutSec)*time.Second)
	defer cancel()

	client := &http.Client{
		Transport: rt,
		Timeout:   time.Duration(timeoutSec) * time.Second,
		CheckRedirect: func(nextReq *http.Request, via []*http.Request) error {
			if !req.FollowRedirects {
				return http.ErrUseLastResponse
			}
			if len(via) >= maxProxyRedirects {
				return errors.New("too_many_redirects")
			}
			hopAddr, aErr := targetAddrFromURL(nextReq.URL)
			if aErr != nil {
				return aErr
			}
			if !opts.skipTargetOK {
				if _, _, ok := isAllowedTarget(hopAddr); !ok {
					return errors.New("redirect_target_not_allowed")
				}
			}
			return nil
		},
	}

	var bodyReader io.Reader
	if len(bodyBytes) > 0 {
		bodyReader = bytes.NewReader(bodyBytes)
	}
	httpReq, err := http.NewRequestWithContext(reqCtx, method, parsedURL.String(), bodyReader)
	if err != nil {
		return nil, err
	}
	httpReq.Header = make(http.Header, len(req.Headers))
	for _, pair := range req.Headers {
		if len(pair) < 2 {
			continue
		}
		k := strings.TrimSpace(pair[0])
		if k == "" {
			continue
		}
		if strings.EqualFold(k, "Host") {
			httpReq.Host = pair[1]
			continue
		}
		setHeaderExact(httpReq.Header, k, pair[1])
	}

	resp, err := client.Do(httpReq)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()

	contentEnc := resp.Header.Get("Content-Encoding")
	decodedBody, decompressed, err := readAndDecompressBounded(resp.Body, contentEnc, maxRespBytes)
	if err != nil {
		return nil, err
	}

	outHeaders := make(map[string][]string, len(resp.Header))
	setCookies := make([]string, 0)
	for k, vals := range resp.Header {
		lk := strings.ToLower(k)
		if lk == "set-cookie" {
			setCookies = append(setCookies, vals...)
			continue
		}
		if decompressed && (lk == "content-encoding" || lk == "content-length") {
			continue
		}
		cp := make([]string, len(vals))
		copy(cp, vals)
		outHeaders[lk] = cp
	}

	finalURL := parsedURL.String()
	if resp.Request != nil && resp.Request.URL != nil {
		finalURL = resp.Request.URL.String()
	}

	return &httpProxyResponse{
		StatusCode: resp.StatusCode,
		FinalURL:   finalURL,
		Headers:    outHeaders,
		SetCookies: setCookies,
		BodyB64:    base64.StdEncoding.EncodeToString(decodedBody),
		ElapsedMS:  time.Since(started).Milliseconds(),
	}, nil
}
