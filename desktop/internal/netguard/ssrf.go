package netguard

import (
	"context"
	"errors"
	"fmt"
	"net"
	"net/netip"
	"strconv"
	"strings"
	"syscall"
	"time"
)

// ErrPrivateIPBlocked is returned whenever SSRF validation or Dialer.Control rejects
// a private, loopback, link-local, metadata, CGNAT, multicast, or special-use IP.
var ErrPrivateIPBlocked = errors.New("private_ip_blocked")

var specialBlockedPrefixes []netip.Prefix

func init() {
	for _, cidr := range []string{
		"0.0.0.0/8",       // RFC 1122 "this network"
		"10.0.0.0/8",      // RFC 1918
		"100.64.0.0/10",   // RFC 6598 CGNAT
		"127.0.0.0/8",     // Loopback
		"169.254.0.0/16",  // Link-local / Cloud IMDS
		"172.16.0.0/12",   // RFC 1918
		"192.0.0.0/24",    // IETF protocol assignments
		"192.0.2.0/24",    // TEST-NET-1
		"192.168.0.0/16",  // RFC 1918
		"198.18.0.0/15",   // Benchmarking
		"198.51.100.0/24", // TEST-NET-2
		"203.0.113.0/24",  // TEST-NET-3
		"224.0.0.0/4",     // Multicast
		"240.0.0.0/4",     // Reserved / Broadcast
		"::/128",          // Unspecified
		"::1/128",         // Loopback
		"64:ff9b::/96",    // NAT64
		"64:ff9b:1::/48",  // NAT64 local-use
		"100::/64",        // Discard
		"2001::/32",       // Teredo
		"2001:db8::/32",   // Documentation
		"2002::/16",       // 6to4
		"fc00::/7",        // Unique local IPv6 (ULA)
		"fe80::/10",       // Link-local IPv6
		"fec0::/10",       // Deprecated site-local IPv6
		"ff00::/8",        // Multicast IPv6
	} {
		if p, err := netip.ParsePrefix(cidr); err == nil {
			specialBlockedPrefixes = append(specialBlockedPrefixes, p)
		}
	}
}

func isNumericIPLabel(s string) bool {
	if s == "" || strings.Contains(s, "_") || strings.HasPrefix(s, "+") || strings.HasPrefix(s, "-") {
		return false
	}
	_, err := strconv.ParseUint(s, 0, 64)
	return err == nil
}

// IsNonStandardNumericIP detects obfuscated decimal, octal, hex, or shorthand IPv4 literals
// (e.g., 2130706433, 0177.0.0.1, 0x7f000001, 127.1).
func IsNonStandardNumericIP(host string) bool {
	h := strings.TrimSpace(strings.TrimRight(strings.ToLower(host), "."))
	if h == "" || strings.Contains(h, ":") {
		return false
	}
	if isNumericIPLabel(h) {
		return true
	}
	parts := strings.Split(h, ".")
	if len(parts) < 2 || len(parts) > 4 {
		return false
	}
	for _, p := range parts {
		if !isNumericIPLabel(p) {
			return false
		}
	}
	if len(parts) != 4 {
		return true
	}
	for _, p := range parts {
		if len(p) > 1 && p[0] == '0' {
			return true
		}
		if _, err := strconv.ParseUint(p, 10, 8); err != nil {
			return true
		}
	}
	return false
}

// IsBlockedAddr checks whether a parsed netip.Addr (including IPv6-mapped IPv4) is
// private, loopback, link-local, metadata, CGNAT, multicast, unspecified, or reserved.
func IsBlockedAddr(addr netip.Addr) bool {
	if !addr.IsValid() {
		return true
	}
	unmapped := addr.WithZone("").Unmap()
	if unmapped.IsLoopback() ||
		unmapped.IsPrivate() ||
		unmapped.IsLinkLocalUnicast() ||
		unmapped.IsLinkLocalMulticast() ||
		unmapped.IsUnspecified() ||
		unmapped.IsMulticast() {
		return true
	}
	for _, p := range specialBlockedPrefixes {
		if p.Contains(unmapped) {
			return true
		}
	}
	return false
}

// IsBlockedIP checks whether a net.IP is nil, unparseable, or falls within any blocked range.
func IsBlockedIP(ip net.IP) bool {
	if ip == nil {
		return true
	}
	addr, ok := netip.AddrFromSlice(ip)
	if !ok {
		return true
	}
	return IsBlockedAddr(addr)
}

// IsBlockedHost rejects localhost, local/internal DNS suffixes, obfuscated numeric IPs,
// and literal private/special IP addresses.
func IsBlockedHost(host string) bool {
	h := strings.TrimRight(strings.ToLower(strings.TrimSpace(host)), ".")
	if h == "" {
		return true
	}
	if h == "localhost" ||
		strings.HasSuffix(h, ".local") ||
		strings.HasSuffix(h, ".internal") ||
		strings.HasSuffix(h, ".localhost") ||
		strings.HasSuffix(h, ".localdomain") {
		return true
	}
	if IsNonStandardNumericIP(h) {
		return true
	}
	if addr, err := netip.ParseAddr(h); err == nil {
		return IsBlockedAddr(addr)
	}
	if ip := net.ParseIP(h); ip != nil && IsBlockedIP(ip) {
		return true
	}
	return false
}

// SafeDialControl is a net.Dialer.Control hook enforced at socket-creation time so that
// DNS rebinding or direct IP connections can never reach private/loopback/metadata/IPv6-mapped IPv4 hosts.
func SafeDialControl(_ string, address string, _ syscall.RawConn) error {
	host, _, err := net.SplitHostPort(address)
	if err != nil {
		host = address
	}
	addr, err := netip.ParseAddr(strings.TrimSpace(host))
	if err != nil {
		return ErrPrivateIPBlocked
	}
	if IsBlockedAddr(addr) {
		return ErrPrivateIPBlocked
	}
	return nil
}

// NewSafeDialer returns a net.Dialer hardened with SafeDialControl.
func NewSafeDialer(timeout, keepAlive time.Duration) *net.Dialer {
	if timeout <= 0 {
		timeout = 15 * time.Second
	}
	return &net.Dialer{
		Timeout:   timeout,
		KeepAlive: keepAlive,
		Control:   SafeDialControl,
	}
}

// SafeDialContext resolves host via DNS, rejects if ANY resolved IP is blocked,
// and dials validated IPv4 addresses before IPv6 through NewSafeDialer (with Dialer.Control).
func SafeDialContext(ctx context.Context, network, addr string) (net.Conn, error) {
	host, port, err := net.SplitHostPort(addr)
	if err != nil {
		return nil, err
	}
	host = strings.TrimSuffix(strings.ToLower(strings.TrimSpace(host)), ".")
	if host == "" {
		return nil, fmt.Errorf("missing host")
	}
	if IsNonStandardNumericIP(host) {
		return nil, ErrPrivateIPBlocked
	}
	ips, err := net.DefaultResolver.LookupIPAddr(ctx, host)
	if err != nil || len(ips) == 0 {
		return nil, fmt.Errorf("dns lookup failed for %s: %w", host, err)
	}
	var v4s, v6s []net.IP
	for _, ipa := range ips {
		if IsBlockedIP(ipa.IP) {
			return nil, ErrPrivateIPBlocked
		}
		if ipa.IP.To4() != nil {
			v4s = append(v4s, ipa.IP)
		} else {
			v6s = append(v6s, ipa.IP)
		}
	}
	ordered := append(v4s, v6s...)
	d := NewSafeDialer(15*time.Second, 30*time.Second)
	var lastErr error
	for _, ip := range ordered {
		conn, derr := d.DialContext(ctx, network, net.JoinHostPort(ip.String(), port))
		if derr == nil {
			return conn, nil
		}
		lastErr = derr
	}
	if lastErr == nil {
		lastErr = fmt.Errorf("dial failed")
	}
	return nil, lastErr
}
