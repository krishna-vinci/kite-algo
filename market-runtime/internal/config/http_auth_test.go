package config

import (
	"os"
	"strings"
	"testing"
)

func TestRuntimeAuthOptIn(t *testing.T) {
	t.Setenv("MARKET_RUNTIME_REQUIRE_AUTH", "0")
	if auth, err := loadHTTPAuth(); auth != nil || err != nil {
		t.Fatal("explicit off should require no credentials")
	}
	if err := os.Unsetenv("MARKET_RUNTIME_REQUIRE_AUTH"); err != nil {
		t.Fatal(err)
	}
	if auth, err := loadHTTPAuth(); auth != nil || err != nil {
		t.Fatal("default must remain off")
	}
	t.Setenv("MARKET_RUNTIME_REQUIRE_AUTH", "1")
	t.Setenv("MARKET_RUNTIME_AUTH_ACCOUNT", "demo-account")
	t.Setenv("MARKET_RUNTIME_AUTH_SECRET", strings.Repeat("x", 32))
	t.Setenv("MARKET_RUNTIME_AUTH_OWNERS", "backend:options-sessions, alerts-ui")
	auth, err := loadHTTPAuth()
	if err != nil || auth == nil || len(auth.Owners) != 2 || auth.Owners[1] != "alerts-ui" {
		t.Fatal("expected configured scopes")
	}
	for key, invalid := range map[string][]string{
		"MARKET_RUNTIME_REQUIRE_AUTH": {"", "true", " 1"},
		"MARKET_RUNTIME_AUTH_ACCOUNT": {"", "a b", "a\nb"},
		"MARKET_RUNTIME_AUTH_SECRET":  {"", strings.Repeat("x", 31), strings.Repeat("x", 32) + " "},
		"MARKET_RUNTIME_AUTH_OWNERS":  {"", "alerts-ui,", "*", "owner:", "bad/path"},
	} {
		for _, value := range invalid {
			t.Run(key, func(t *testing.T) {
				t.Setenv(key, value)
				if auth, err := loadHTTPAuth(); auth != nil || err == nil || strings.Contains(err.Error(), strings.Repeat("x", 31)) {
					t.Fatal("invalid configuration must fail without disclosing values")
				}
			})
		}
	}
}
