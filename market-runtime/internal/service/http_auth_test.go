package service

import (
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"errors"
	"fmt"
	"net/http"
	"net/http/httptest"
	"strings"
	"sync"
	"testing"
	"time"

	"kitealgo/market-runtime/internal/config"

	"github.com/redis/go-redis/v9"
)

const (
	fixtureTime    = 1700000000
	fixtureNonce   = "0123456789abcdef0123456789abcdef"
	fixtureAccount = "demo-account"
	fixtureSecret  = "fixture-only-xxxxxxxxxxxxxxxxxxxx"
	fixtureOwner   = "backend:options-sessions"
	fixtureBody    = `{"tokens":{"9":"full"}}`
)

func authService() *Service {
	s := newPriorityService()
	s.publisher = &RedisPublisher{nonces: &fakeNonces{}}
	s.config.HTTPAuth = &config.HTTPAuth{Account: fixtureAccount, Secret: fixtureSecret, Owners: []string{fixtureOwner}}
	return s
}

func signedRequest(method, target, body string) *http.Request {
	r := httptest.NewRequest(method, target, strings.NewReader(body))
	mac := hmac.New(sha256.New, []byte(fixtureSecret))
	fmt.Fprintf(mac, "market-runtime-v1\n%s\n%s\n%s\n%d\n%s\n%x", fixtureAccount, method, r.URL.Path, fixtureTime, fixtureNonce, sha256.Sum256([]byte(body)))
	r.Header.Set("X-Market-Time", fmt.Sprint(fixtureTime))
	r.Header.Set("X-Market-Nonce", fixtureNonce)
	r.Header.Set("X-Market-Signature", fmt.Sprintf("%x", mac.Sum(nil)))
	return r
}

func checkStatus(t *testing.T, h http.Handler, r *http.Request, want int) {
	t.Helper()
	w := httptest.NewRecorder()
	h.ServeHTTP(w, r)
	if w.Code != want {
		t.Fatalf("expected status %d, got %d", want, w.Code)
	}
}

func TestRuntimeAuthPythonVectorAndReplay(t *testing.T) {
	s, cache := authService(), &nonceCache{}
	now := func() time.Time { return time.Unix(fixtureTime, 0) }
	const target = subscriptionPath + "backend%3Aoptions-sessions"
	r := signedRequest("PUT", target, fixtureBody)
	// Fixed Python client vector, including the exact body bytes.
	if r.Header.Get("X-Market-Signature") != "de65890a362b366dc7518820fad08eeff9c68de9780b5b0bfce90d3998859600" {
		t.Fatal("Python and Go request formats diverged")
	}
	checkStatus(t, newHTTPHandler(s, cache, now), r, 200)
	if s.GetOwner(fixtureOwner)[9] != ModeFull {
		t.Fatal("signed body was not delivered")
	}
	checkStatus(t, newHTTPHandler(s, cache, now), signedRequest("PUT", target, fixtureBody), 401)
}

func TestRuntimeAuthRejectsInvalidRequestsBeforeMutation(t *testing.T) {
	s := authService()
	now := func() time.Time { return time.Unix(fixtureTime, 0) }
	h := newHTTPHandler(s, &nonceCache{}, now)
	const target = subscriptionPath + fixtureOwner
	checkStatus(t, h, httptest.NewRequest("PUT", target, nil), 401)
	for _, header := range []string{"X-Market-Time", "X-Market-Nonce", "X-Market-Signature"} {
		r := signedRequest("PUT", target, fixtureBody)
		r.Header.Add(header, r.Header.Get(header))
		checkStatus(t, h, r, 401)
	}
	for _, path := range []string{target + "?", target + "?a=b", "/./healthz", "/%68ealthz", "//healthz", target + "%2Fmore", target + "/.."} {
		checkStatus(t, h, signedRequest("PUT", path, fixtureBody), 400)
	}
	for _, offset := range []int64{-31, 31} {
		checkStatus(t, newHTTPHandler(s, &nonceCache{}, func() time.Time { return time.Unix(fixtureTime+offset, 0) }), signedRequest("PUT", target, fixtureBody), 401)
	}
	r := signedRequest("PUT", target, fixtureBody)
	r.Method = "DELETE"
	checkStatus(t, h, r, 401)
	r = signedRequest("PUT", target, fixtureBody)
	r.URL.Path += ":other"
	checkStatus(t, h, r, 401)
	r = signedRequest("PUT", target, fixtureBody)
	r.Body = httptest.NewRequest("PUT", target, strings.NewReader(`{"tokens":{}}`)).Body
	checkStatus(t, h, r, 401)
	checkStatus(t, h, signedRequest("PUT", target, strings.Repeat("x", maxSignedBody+1)), 413)
	s.config.HTTPAuth.Account = "different-account"
	checkStatus(t, h, signedRequest("PUT", target, fixtureBody), 401)
	s.config.HTTPAuth.Account = fixtureAccount
	if s.registry.OwnerCount() != 0 {
		t.Fatal("refused update changed subscriptions")
	}
	// A rejected signature cannot consume a valid request's nonce.
	checkStatus(t, h, signedRequest("PUT", target, fixtureBody), 200)
}

func TestRuntimeAuthOwnerScopesAndHealth(t *testing.T) {
	s := authService()
	h := newHTTPHandler(s, &nonceCache{}, func() time.Time { return time.Unix(fixtureTime, 0) })
	for _, path := range []string{"/healthz", instrumentHealthPath} {
		checkStatus(t, h, httptest.NewRequest("GET", path, nil), 200)
	}
	for _, path := range []string{"/internal/market-runtime/status", subscriptionPath + fixtureOwner, "/instruments/9", "/internal/market-runtime/instruments/refresh"} {
		checkStatus(t, h, httptest.NewRequest("GET", path, nil), 401)
	}
	checkStatus(t, h, httptest.NewRequest("POST", instrumentHealthPath, nil), 401)
	for _, method := range []string{"GET", "PUT", "DELETE"} {
		checkStatus(t, h, signedRequest(method, subscriptionPath+fixtureOwner+"-other", fixtureBody), 403)
	}
	checkStatus(t, h, signedRequest("GET", subscriptionPath+fixtureOwner+":child", ""), 200)
}

func TestRuntimeAuthSymbolLookup(t *testing.T) {
	s := authService()
	h := newHTTPHandler(s, &nonceCache{}, func() time.Time { return time.Unix(fixtureTime, 0) })
	const path = "/instruments/by-symbol"
	const query = "?exchange=NFO&symbol=SAMPLE"
	checkStatus(t, h, signedRequest("GET", path+query, ""), 400)
	// Empty symbol index returns the same lookup miss with either protocol.
	checkStatus(t, h, signedRequest("POST", path, `{"exchange":"NFO","symbol":"SAMPLE"}`), 404)
	checkStatus(t, NewHTTPHandler(newPriorityService()), httptest.NewRequest("GET", path+query, nil), 404)
}

func TestRuntimeNonceCapacityAndExpiry(t *testing.T) {
	cache := &nonceCache{}
	for i := 0; i < maxNonces; i++ {
		if !cache.claim(fmt.Sprint(i), fixtureTime+30, fixtureTime) {
			t.Fatal("cache denied a fresh nonce before capacity")
		}
	}
	if cache.claim("other", fixtureTime+60, fixtureTime+60) || cache.claim("0", fixtureTime+30, fixtureTime+60) {
		t.Fatal("live entries must not be evicted even at the time boundary")
	}
	if !cache.claim("other", fixtureTime+61, fixtureTime+61) {
		t.Fatal("expired entries should free capacity")
	}
}

type fakeNonces struct {
	mu    sync.Mutex
	seen  map[string]bool
	fail  bool
	calls int
}

func (f *fakeNonces) SetNX(ctx context.Context, key string, _ interface{}, ttl time.Duration) *redis.BoolCmd {
	f.mu.Lock()
	defer f.mu.Unlock()
	f.calls++
	deadline, bounded := ctx.Deadline()
	if !bounded || time.Until(deadline) > 500*time.Millisecond || ttl < 61*time.Second {
		return redis.NewBoolResult(false, errors.New("invalid nonce policy"))
	}
	if f.seen == nil {
		f.seen = make(map[string]bool)
	}
	won := !f.seen[key]
	f.seen[key] = true
	if f.fail {
		return redis.NewBoolResult(false, errors.New("lost reply"))
	}
	return redis.NewBoolResult(won, nil)
}

func (f *fakeNonces) Close() error { return nil }

func TestRuntimeReplayAcrossRestarts(t *testing.T) {
	now := func() time.Time { return time.Unix(fixtureTime, 0) }
	request := func() *http.Request { return signedRequest("PUT", subscriptionPath+fixtureOwner, fixtureBody) }
	s := authService()
	local := &nonceCache{}
	checkStatus(t, newHTTPHandler(s, local, now), request(), 200)
	restarted := authService()
	restarted.publisher.nonces = s.publisher.nonces
	checkStatus(t, newHTTPHandler(restarted, &nonceCache{}, now), request(), 401)
	if restarted.registry.OwnerCount() != 0 {
		t.Fatal("replay changed the new runtime's state")
	}
	// Conversely, loss of Redis state alone leaves local protection intact.
	s.publisher.nonces = &fakeNonces{}
	checkStatus(t, newHTTPHandler(s, local, now), request(), 401)
}

func TestRuntimeNonceStoreFailure(t *testing.T) {
	now := func() time.Time { return time.Unix(fixtureTime, 0) }
	s := authService()
	store := &fakeNonces{fail: true}
	s.publisher.nonces = store
	h := newHTTPHandler(s, &nonceCache{}, now)
	request := func() *http.Request { return signedRequest("PUT", subscriptionPath+fixtureOwner, fixtureBody) }
	checkStatus(t, h, request(), 503)
	checkStatus(t, h, request(), 401)
	checkStatus(t, h, httptest.NewRequest("GET", instrumentHealthPath, nil), 200)
	if store.calls != 1 || s.registry.OwnerCount() != 0 {
		t.Fatal("ambiguous failure must never retry or change subscriptions")
	}
}

func TestRuntimeConcurrentNonceClaim(t *testing.T) {
	now := func() time.Time { return time.Unix(fixtureTime, 0) }
	shared := &fakeNonces{}
	const workers = 8
	outcomes := make(chan int, workers)
	start := make(chan struct{})
	for i := 0; i < workers; i++ {
		go func() {
			s := authService()
			s.publisher.nonces = shared
			h := newHTTPHandler(s, &nonceCache{}, now)
			r := signedRequest("PUT", subscriptionPath+fixtureOwner, fixtureBody)
			w := httptest.NewRecorder()
			<-start
			h.ServeHTTP(w, r)
			outcomes <- w.Code
		}()
	}
	close(start)
	counts := map[int]int{}
	for i := 0; i < workers; i++ {
		counts[<-outcomes]++
	}
	if counts[200] != 1 || counts[401] != workers-1 {
		t.Fatalf("unexpected concurrent results: %v", counts)
	}
}
