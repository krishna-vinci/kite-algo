package main

import (
	"net/http"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestValidateHTTPToken(t *testing.T) {
	for _, tc := range []struct {
		name, http, worker, wantError string
	}{
		{name: "absent", worker: "test-worker-token", wantError: "is required"},
		{name: "whitespace", http: " \t ", wantError: "is required"},
		{name: "worker token reused", http: "test-worker-token", worker: "test-worker-token", wantError: "must differ"},
		{name: "worker token with whitespace", http: "test-worker-token", worker: " test-worker-token ", wantError: "must differ"},
		{name: "joined tokens", http: "one,two", wantError: "cannot contain"},
		{name: "separate credentials", http: "test-http-token", worker: "test-worker-token"},
	} {
		t.Run(tc.name, func(t *testing.T) {
			err := validateHTTPToken(tc.http, tc.worker)
			if tc.wantError == "" {
				if err != nil {
					t.Fatalf("unexpected error: %v", err)
				}
			} else if err == nil || !strings.Contains(err.Error(), tc.wantError) {
				t.Fatalf("error = %v, want error containing %q", err, tc.wantError)
			}
		})
	}
}

func TestBearerGuard(t *testing.T) {
	const token = "test-http-token"
	const authorized = "Bearer " + token
	for _, tc := range []struct {
		name, path string
		headers    http.Header
		want       int
	}{
		{name: "anonymous health", path: "/healthz", want: http.StatusOK},
		{name: "health with trailing slash", path: "/healthz/", want: http.StatusUnauthorized},
		{name: "escaped health path", path: "/%68ealthz", want: http.StatusUnauthorized},
		{name: "noncanonical health path", path: "/mcp/../healthz", want: http.StatusUnauthorized},
		{name: "anonymous MCP", path: "/mcp", want: http.StatusUnauthorized},
		{name: "anonymous root", path: "/", want: http.StatusUnauthorized},
		{name: "valid bearer", path: "/mcp", headers: http.Header{"Authorization": {authorized}}, want: http.StatusOK},
		{name: "valid bearer at root", path: "/", headers: http.Header{"Authorization": {authorized}}, want: http.StatusOK},
		{name: "non-bearer auth", path: "/mcp", headers: http.Header{"Authorization": {"Basic " + token}}, want: http.StatusUnauthorized},
		{name: "wrong bearer", path: "/mcp", headers: http.Header{"Authorization": {"Bearer test-worker-token"}}, want: http.StatusUnauthorized},
		{name: "duplicate auth fields", path: "/mcp", headers: http.Header{"Authorization": {authorized, authorized}}, want: http.StatusUnauthorized},
		{name: "joined auth fields", path: "/mcp", headers: http.Header{"Authorization": {authorized + ", " + authorized}}, want: http.StatusUnauthorized},
		{name: "browser origin", path: "/mcp", headers: http.Header{"Authorization": {authorized}, "Origin": {"https://example.invalid"}}, want: http.StatusForbidden},
		{name: "blank origin", path: "/mcp", headers: http.Header{"Authorization": {authorized}, "Origin": {""}}, want: http.StatusForbidden},
		{name: "browser fetch", path: "/", headers: http.Header{"Authorization": {authorized}, "Sec-Fetch-Site": {"same-origin"}}, want: http.StatusForbidden},
	} {
		t.Run(tc.name, func(t *testing.T) {
			called := false
			inner := http.NewServeMux()
			inner.HandleFunc("/", func(w http.ResponseWriter, _ *http.Request) {
				called = true
				w.WriteHeader(http.StatusOK)
			})
			req := httptest.NewRequest(http.MethodGet, tc.path, nil)
			req.Header = tc.headers
			rec := httptest.NewRecorder()

			bearerGuard(inner, token).ServeHTTP(rec, req)

			if rec.Code != tc.want || called != (tc.want == http.StatusOK) {
				t.Fatalf("status = %d, want %d, downstream handler called = %t", rec.Code, tc.want, called)
			}
			if tc.want == http.StatusUnauthorized && rec.Header().Get("WWW-Authenticate") != `Bearer realm="kite-algo-mcp"` {
				t.Fatal("missing bearer challenge")
			}
		})
	}
}
