//go:build !dev

package config

// AllowLocalDevOrigins defaults to false in production builds so 127.0.0.1/localhost
// origins are never implicitly trusted unless built with `-tags dev` or SVS_DEV_MODE=true.
var AllowLocalDevOrigins = false
