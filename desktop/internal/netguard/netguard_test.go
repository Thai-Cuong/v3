package netguard

import (
	"bufio"
	"context"
	"crypto/ecdsa"
	"crypto/elliptic"
	"crypto/rand"
	"crypto/tls"
	"crypto/x509"
	"crypto/x509/pkix"
	"errors"
	"io"
	"math/big"
	"net"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestSafeDialControlBlocksPrivateAndMetadataIPs(t *testing.T) {
	blockedAddrs := []string{
		"127.0.0.1:443",
		"10.0.0.1:443",
		"172.16.5.4:80",
		"192.168.1.1:443",
		"169.254.169.254:80",
		"100.64.0.1:443",
		"0.0.0.1:80",
		"224.0.0.1:443",
		"[::1]:443",
		"[fc00::1]:443",
		"[fe80::1]:443",
		"[::ffff:127.0.0.1]:443",
		"[::ffff:169.254.169.254]:80",
		"[::ffff:10.0.0.1]:443",
		"[::ffff:192.168.0.1]:443",
	}
	for _, addr := range blockedAddrs {
		err := SafeDialControl("tcp", addr, nil)
		if !errors.Is(err, ErrPrivateIPBlocked) {
			t.Fatalf("expected SafeDialControl(%q) to return ErrPrivateIPBlocked, got %v", addr, err)
		}
	}

	allowedAddrs := []string{
		"1.1.1.1:443",
		"8.8.8.8:443",
		"[2606:4700:4700::1111]:443",
	}
	for _, addr := range allowedAddrs {
		if err := SafeDialControl("tcp", addr, nil); err != nil {
			t.Fatalf("expected SafeDialControl(%q) to allow public IP, got %v", addr, err)
		}
	}

	// Verify real net.Dialer.Control rejects dialing a local listener on 127.0.0.1.
	ln, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("listen loopback: %v", err)
	}
	defer ln.Close()

	ctx, cancel := context.WithTimeout(context.Background(), 2*time.Second)
	defer cancel()
	conn, err := NewSafeDialer(2*time.Second, 0).DialContext(ctx, "tcp", ln.Addr().String())
	if conn != nil {
		_ = conn.Close()
	}
	if !errors.Is(err, ErrPrivateIPBlocked) {
		t.Fatalf("expected NewSafeDialer loopback dial to fail with ErrPrivateIPBlocked, got %v", err)
	}
}

func makeSelfSignedTLSConfig(t *testing.T, alpn []string) *tls.Config {
	t.Helper()
	priv, err := ecdsa.GenerateKey(elliptic.P256(), rand.Reader)
	if err != nil {
		t.Fatalf("gen key: %v", err)
	}
	tmpl := &x509.Certificate{
		SerialNumber: big.NewInt(1),
		Subject:      pkix.Name{CommonName: "localhost"},
		DNSNames:     []string{"localhost"},
		IPAddresses:  []net.IP{net.ParseIP("127.0.0.1")},
		NotBefore:    time.Now().Add(-time.Hour),
		NotAfter:     time.Now().Add(time.Hour),
		KeyUsage:     x509.KeyUsageDigitalSignature | x509.KeyUsageKeyEncipherment,
		ExtKeyUsage:  []x509.ExtKeyUsage{x509.ExtKeyUsageServerAuth},
	}
	der, err := x509.CreateCertificate(rand.Reader, tmpl, tmpl, &priv.PublicKey, priv)
	if err != nil {
		t.Fatalf("create cert: %v", err)
	}
	return &tls.Config{
		Certificates: []tls.Certificate{{Certificate: [][]byte{der}, PrivateKey: priv}},
		NextProtos:   alpn,
	}
}

func TestHandshakeOkHttp4AndDialProxyConnect(t *testing.T) {
	// 1) Verify bogdanfinn/utls 5-arg HandshakeOkHttp4 works over real TLS listener.
	tlsLn, err := tls.Listen("tcp", "127.0.0.1:0", makeSelfSignedTLSConfig(t, []string{"http/1.1"}))
	if err != nil {
		t.Fatalf("tls listen: %v", err)
	}
	defer tlsLn.Close()

	serverDone := make(chan error, 1)
	go func() {
		c, aerr := tlsLn.Accept()
		if aerr != nil {
			serverDone <- aerr
			return
		}
		defer c.Close()
		buf := make([]byte, 4)
		_, rerr := io.ReadFull(c, buf)
		if rerr != nil {
			serverDone <- rerr
			return
		}
		_, werr := c.Write([]byte("pong"))
		serverDone <- werr
	}()

	rawConn, err := net.DialTimeout("tcp", tlsLn.Addr().String(), 2*time.Second)
	if err != nil {
		t.Fatalf("dial raw: %v", err)
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()

	uconn, err := HandshakeOkHttp4(ctx, rawConn, "localhost:443", []string{"http/1.1"}, true)
	if err != nil {
		t.Fatalf("HandshakeOkHttp4 failed: %v", err)
	}
	defer uconn.Close()
	if _, err := uconn.Write([]byte("ping")); err != nil {
		t.Fatalf("write over uconn: %v", err)
	}
	reply := make([]byte, 4)
	if _, err := io.ReadFull(uconn, reply); err != nil {
		t.Fatalf("read over uconn: %v", err)
	}
	if string(reply) != "pong" {
		t.Fatalf("expected pong, got %q", string(reply))
	}
	if serr := <-serverDone; serr != nil {
		t.Fatalf("server error: %v", serr)
	}

	// 2) Verify DialProxyConnect sends CONNECT + Basic auth and preserves buffered payload.
	proxyLn, err := net.Listen("tcp", "127.0.0.1:0")
	if err != nil {
		t.Fatalf("proxy listen: %v", err)
	}
	defer proxyLn.Close()

	type connectReq struct {
		method string
		target string
		auth   string
	}
	seenCh := make(chan connectReq, 1)
	go func() {
		c, aerr := proxyLn.Accept()
		if aerr != nil {
			return
		}
		defer c.Close()
		req, rerr := http.ReadRequest(bufio.NewReader(c))
		if rerr != nil {
			return
		}
		seenCh <- connectReq{
			method: req.Method,
			target: req.Host,
			auth:   req.Header.Get("Proxy-Authorization"),
		}
		_, _ = c.Write([]byte("HTTP/1.1 200 Connection Established\r\n\r\nHELLO"))
	}()

	proxyURL, _ := url.Parse("http://user1:pass1@" + proxyLn.Addr().String())
	baseDial := func(dctx context.Context, network, addr string) (net.Conn, error) {
		var d net.Dialer
		return d.DialContext(dctx, network, addr)
	}
	pconn, err := DialProxyConnect(ctx, baseDial, proxyURL, "down-ws-vn.vod.susercontent.com:443")
	if err != nil {
		t.Fatalf("DialProxyConnect failed: %v", err)
	}
	defer pconn.Close()

	tail := make([]byte, 5)
	if _, err := io.ReadFull(pconn, tail); err != nil {
		t.Fatalf("read buffered bytes: %v", err)
	}
	if string(tail) != "HELLO" {
		t.Fatalf("expected HELLO from bufferedConn, got %q", string(tail))
	}
	seen := <-seenCh
	if seen.method != http.MethodConnect || seen.target != "down-ws-vn.vod.susercontent.com:443" {
		t.Fatalf("unexpected CONNECT request: %s %s", seen.method, seen.target)
	}
	if !strings.HasPrefix(seen.auth, "Basic ") {
		t.Fatalf("expected Basic Proxy-Authorization header, got %q", seen.auth)
	}
}

func TestGoModUsesSingleBogdanfinnUTLS(t *testing.T) {
	goModPath := filepath.Join("..", "..", "go.mod")
	raw, err := os.ReadFile(goModPath)
	if err != nil {
		t.Fatalf("read go.mod: %v", err)
	}
	content := string(raw)
	if strings.Contains(content, "refraction-networking/utls") {
		t.Fatalf("TC-R4.1 violation: go.mod must not contain github.com/refraction-networking/utls")
	}
	if !strings.Contains(content, "github.com/bogdanfinn/utls") {
		t.Fatalf("TC-R4.1 violation: go.mod must contain github.com/bogdanfinn/utls")
	}
}
