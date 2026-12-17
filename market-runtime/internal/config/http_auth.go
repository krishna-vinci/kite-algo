package config

import (
	"fmt"
	"os"
	"strings"
	"unicode"
)

type HTTPAuth struct {
	Account string
	Secret  string
	Owners  []string
}

func loadHTTPAuth() (*HTTPAuth, error) {
	flag, set := os.LookupEnv("MARKET_RUNTIME_REQUIRE_AUTH")
	if !set || flag == "0" {
		return nil, nil
	}
	if flag != "1" {
		return nil, fmt.Errorf("MARKET_RUNTIME_REQUIRE_AUTH must be 0 or 1")
	}
	auth := &HTTPAuth{
		Account: os.Getenv("MARKET_RUNTIME_AUTH_ACCOUNT"),
		Secret:  os.Getenv("MARKET_RUNTIME_AUTH_SECRET"),
	}
	if auth.Account == "" || strings.IndexFunc(auth.Account, unicode.IsSpace) >= 0 || strings.IndexFunc(auth.Account, unicode.IsControl) >= 0 {
		return nil, fmt.Errorf("invalid MARKET_RUNTIME_AUTH_ACCOUNT")
	}
	if len(auth.Secret) < 32 || auth.Secret != strings.TrimSpace(auth.Secret) || strings.ContainsAny(auth.Secret, "\r\n") {
		return nil, fmt.Errorf("invalid MARKET_RUNTIME_AUTH_SECRET")
	}
	for _, owner := range strings.Split(os.Getenv("MARKET_RUNTIME_AUTH_OWNERS"), ",") {
		owner = strings.TrimSpace(owner)
		if !ValidOwner(owner) {
			return nil, fmt.Errorf("invalid MARKET_RUNTIME_AUTH_OWNERS")
		}
		auth.Owners = append(auth.Owners, owner)
	}
	return auth, nil
}

// Owners use colon-delimited namespaces, never paths, wildcards or empty segments.
func ValidOwner(owner string) bool {
	if owner == "" || strings.ContainsAny(owner, "/\\%?#*,") || strings.IndexFunc(owner, unicode.IsSpace) >= 0 || strings.IndexFunc(owner, unicode.IsControl) >= 0 {
		return false
	}
	for _, part := range strings.Split(owner, ":") {
		if part == "" || part == "." || part == ".." {
			return false
		}
	}
	return true
}
