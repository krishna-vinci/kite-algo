package service

import (
	"bytes"
	"errors"
	"log"
	"net/http/httptest"
	"strings"
	"testing"
)

func TestDirectMarketwatchUpgradeDenied(t *testing.T) {
	handler := NewHTTPHandler(&Service{})
	for _, origin := range []string{"", "https://browser.invalid"} {
		r := httptest.NewRequest("GET", "/ws/marketwatch", nil)
		r.Header.Set("Upgrade", "websocket")
		r.Header.Set("Connection", "Upgrade")
		if origin != "" {
			r.Header.Set("Origin", origin)
		}
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, r)
		if w.Code != 403 {
			t.Fatalf("direct upgrade with origin %q returned %d", origin, w.Code)
		}
	}
}

func TestBrowserCannotAccessRuntime(t *testing.T) {
	handler := NewHTTPHandler(&Service{})
	for _, tc := range []struct{ method, path string }{
		{"GET", "/internal/market-runtime/status"},
		{"GET", "/internal/market-runtime/subscriptions/backend:options-sessions"},
		{"PUT", "/internal/market-runtime/subscriptions/backend:options-sessions"},
		{"DELETE", "/internal/market-runtime/subscriptions/backend:options-sessions"},
		{"POST", "/internal/market-runtime/instruments/refresh"},
		{"GET", "/internal/market-runtime/instruments/health"},
		{"GET", "/instruments/123"},
	} {
		for key, value := range map[string]string{"Origin": "null", "Sec-Fetch-Mode": "navigate"} {
			r := httptest.NewRequest(tc.method, tc.path, nil)
			r.Header.Set(key, value)
			w := httptest.NewRecorder()
			handler.ServeHTTP(w, r)
			if w.Code != 403 {
				t.Errorf("%s %s with %s returned %d", tc.method, tc.path, key, w.Code)
			}
		}
	}
}

func TestSubscriptionUpdatesRequireExplicitTokenMap(t *testing.T) {
	s := newPriorityService()
	s.publisher = &RedisPublisher{}
	handler := NewHTTPHandler(s)
	const owner = "backend:options-sessions"
	const path = "/internal/market-runtime/subscriptions/"
	put := func(id, body string, want int) {
		t.Helper()
		w := httptest.NewRecorder()
		handler.ServeHTTP(w, httptest.NewRequest("PUT", path+id, strings.NewReader(body)))
		if w.Code != want || strings.Contains(w.Body.String(), "private-marker") {
			t.Fatalf("expected %d, got %d %s", want, w.Code, w.Body.String())
		}
	}
	put(owner, `{"tokens":{"9":"full"}}`, 200)
	for _, body := range []string{`{}`, `{"tokens":null}`, `{"tokens":{}} {}`, `{"tokens":{"0":"quote"}}`,
		`{"tokens":{"09":"ltp"}}`, `{"tokens":{"9":"private-marker"}}`, `{"owner":"other","tokens":{}}`} {
		put(owner, body, 400)
	}
	put("%20"+owner, `{"tokens":{}}`, 400)
	put(owner+"%2Fother", `{"tokens":{}}`, 400)
	if got := s.GetOwner(owner); len(got) != 1 || got[9] != ModeFull {
		t.Fatal("invalid update changed existing subscriptions")
	}
	put(owner, `{"tokens":{}}`, 200)
	if s.registry.OwnerCount() != 0 {
		t.Fatal("explicit empty map did not clear the owner")
	}
}

func TestTickerErrorsDoNotReachLogsOrStatus(t *testing.T) {
	var logs bytes.Buffer
	defer log.SetOutput(log.Writer())
	log.SetOutput(&logs)
	s := NewKiteShard(1, "", 1, nil, nil, nil, nil)
	const marker = "private-marker"
	s.handleError(s.ctx, errors.New(marker))
	first := s.Snapshot()
	s.handleClose(s.ctx, 1006, marker)
	if strings.Contains(logs.String()+first.LastError+s.Snapshot().LastError, marker) || first.Status != "degraded" {
		t.Fatal("ticker diagnostics exposed raw error or lost the degradation signal")
	}
}
