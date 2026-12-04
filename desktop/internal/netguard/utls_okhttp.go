package netguard

import (
	"bufio"
	"context"
	"crypto/tls"
	"encoding/base64"
	"fmt"
	"net"
	"net/http"
	"net/url"
	"strings"
	"time"

	butls "github.com/bogdanfinn/utls"
)

// OkHttp4Android13Spec returns the bogdanfinn/utls ClientHelloSpec emulating
// OkHttp4 on Android 13 with the requested ALPN protocol list (defaults to http/1.1).
func OkHttp4Android13Spec(alpn []string) *butls.ClientHelloSpec {
	if len(alpn) == 0 {
		alpn = []string{"http/1.1"}
	}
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

type bufferedConn struct {
	net.Conn
	r *bufio.Reader
}

func (c *bufferedConn) Read(p []byte) (int, error) {
	return c.r.Read(p)
}

// DialProxyConnect opens an HTTP/HTTPS CONNECT tunnel through proxyURL using baseDial.
func DialProxyConnect(
	ctx context.Context,
	baseDial func(context.Context, string, string) (net.Conn, error),
	proxyURL *url.URL,
	targetAddr string,
) (net.Conn, error) {
	pHost := proxyURL.Hostname()
	pPort := proxyURL.Port()
	if pPort == "" {
		if strings.EqualFold(proxyURL.Scheme, "https") {
			pPort = "443"
		} else {
			pPort = "80"
		}
	}
	rawConn, err := baseDial(ctx, "tcp", net.JoinHostPort(pHost, pPort))
	if err != nil {
		return nil, fmt.Errorf("dial proxy %s: %w", pHost, err)
	}
	if strings.EqualFold(proxyURL.Scheme, "https") {
		tlsProxy := tls.Client(rawConn, &tls.Config{ServerName: pHost, MinVersion: tls.VersionTLS12})
		if err := tlsProxy.HandshakeContext(ctx); err != nil {
			_ = rawConn.Close()
			return nil, fmt.Errorf("proxy TLS handshake failed: %w", err)
		}
		rawConn = tlsProxy
	}
	connectDeadline := time.Now().Add(15 * time.Second)
	if dl, ok := ctx.Deadline(); ok && dl.Before(connectDeadline) {
		connectDeadline = dl
	}
	_ = rawConn.SetDeadline(connectDeadline)
	req := &http.Request{
		Method: http.MethodConnect,
		URL:    &url.URL{Opaque: targetAddr},
		Host:   targetAddr,
		Header: make(http.Header),
	}
	req.Header.Set("User-Agent", "okhttp/3.12.4")
	if proxyURL.User != nil {
		pw, _ := proxyURL.User.Password()
		cred := base64.StdEncoding.EncodeToString([]byte(proxyURL.User.Username() + ":" + pw))
		req.Header.Set("Proxy-Authorization", "Basic "+cred)
	}
	if err := req.Write(rawConn); err != nil {
		_ = rawConn.Close()
		return nil, fmt.Errorf("proxy CONNECT write failed: %w", err)
	}
	br := bufio.NewReader(rawConn)
	resp, err := http.ReadResponse(br, req)
	if err != nil {
		_ = rawConn.Close()
		return nil, fmt.Errorf("proxy CONNECT read failed: %w", err)
	}
	_ = resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		_ = rawConn.Close()
		return nil, fmt.Errorf("proxy CONNECT rejected: HTTP %d", resp.StatusCode)
	}
	_ = rawConn.SetDeadline(time.Time{})
	if br.Buffered() > 0 {
		return &bufferedConn{Conn: rawConn, r: br}, nil
	}
	return rawConn, nil
}

// HandshakeOkHttp4 performs a bogdanfinn/utls 5-argument UClient handshake with the
// OkHttp4 Android 13 preset and requested ALPN list.
func HandshakeOkHttp4(
	ctx context.Context,
	rawConn net.Conn,
	targetAddr string,
	alpn []string,
	insecure bool,
) (net.Conn, error) {
	host, _, err := net.SplitHostPort(targetAddr)
	if err != nil {
		host = targetAddr
	}
	uconn := butls.UClient(rawConn, &butls.Config{
		ServerName:         host,
		InsecureSkipVerify: insecure,
	}, butls.HelloCustom, false, false)
	if err := uconn.ApplyPreset(OkHttp4Android13Spec(alpn)); err != nil {
		_ = rawConn.Close()
		return nil, fmt.Errorf("apply okhttp4_android_13 uTLS preset: %w", err)
	}
	if err := uconn.HandshakeContext(ctx); err != nil {
		_ = rawConn.Close()
		return nil, err
	}
	return uconn, nil
}

// HandshakeOkHttp4Android13 performs a standard verified OkHttp4 Android 13 HTTP/1.1 TLS handshake.
func HandshakeOkHttp4Android13(ctx context.Context, rawConn net.Conn, targetAddr string) (net.Conn, error) {
	return HandshakeOkHttp4(ctx, rawConn, targetAddr, []string{"http/1.1"}, false)
}
