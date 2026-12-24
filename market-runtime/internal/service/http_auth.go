package service

import (
	"bytes"
	"context"
	"crypto/hmac"
	"crypto/sha256"
	"encoding/hex"
	"io"
	"net/http"
	"net/url"
	"path"
	"strconv"
	"strings"
	"sync"
	"time"

	"kitealgo/market-runtime/internal/config"
)

const (
	subscriptionPath     = "/internal/market-runtime/subscriptions/"
	instrumentHealthPath = "/internal/market-runtime/instruments/health"
	maxSignedBody        = 1 << 20
	timeWindow           = 30
	maxNonces            = 16384
	nonceTimeout         = 500 * time.Millisecond
	nonceTTL             = (2*timeWindow + 1) * time.Second
)

// All handlers in one process share replay protection. Never evict a live nonce
// to make space. Future-dated requests stay reserved until their full expiry.
var processNonces nonceCache

type nonceCache struct {
	mu        sync.Mutex
	expires   map[string]int64
	lastSweep int64
}

func (c *nonceCache) claim(nonce string, timestamp, now int64) bool {
	c.mu.Lock()
	defer c.mu.Unlock()
	if c.expires == nil {
		c.expires = make(map[string]int64)
	}
	if c.lastSweep != now {
		for key, expiry := range c.expires {
			if expiry < now {
				delete(c.expires, key)
			}
		}
		c.lastSweep = now
	}
	if _, exists := c.expires[nonce]; exists || len(c.expires) >= maxNonces {
		return false
	}
	c.expires[nonce] = timestamp + timeWindow
	return true
}

func canonicalPath(u *url.URL) bool {
	if u.ForceQuery || u.RawQuery != "" || u.Fragment != "" || !strings.HasPrefix(u.Path, "/") ||
		u.Path != path.Clean(u.Path) || strings.ContainsAny(u.Path, "\\%?#\r\n\x00") {
		return false
	}
	// Python quotes the entire owner segment, including colons. No encoded
	// slashes, mixed encodings or other aliases are accepted.
	canonical := (&url.URL{Path: u.Path}).EscapedPath()
	return u.RawPath == "" || u.RawPath == canonical ||
		(strings.HasPrefix(u.Path, subscriptionPath) && u.RawPath == strings.ReplaceAll(canonical, ":", "%3A"))
}

func singleHeader(r *http.Request, name string) string {
	values := r.Header.Values(name)
	if len(values) != 1 {
		return ""
	}
	return values[0]
}

func lowerHex(value string, size int) bool {
	if len(value) != size {
		return false
	}
	for _, ch := range value {
		if !(ch >= 'a' && ch <= 'f' || ch >= '0' && ch <= '9') {
			return false
		}
	}
	return true
}

// authorizeRequest returns zero on success. Authenticate the exact bytes that
// the endpoint will parse, then consume the nonce before any handler side effect.
func authorizeRequest(r *http.Request, auth *config.HTTPAuth, nonces *nonceCache, shared nonceStore, now func() time.Time) int {
	if !canonicalPath(r.URL) || r.Method != strings.ToUpper(r.Method) {
		return http.StatusBadRequest
	}
	if r.URL.Path == "/healthz" || (r.Method == http.MethodGet && r.URL.Path == instrumentHealthPath) {
		return 0
	}
	ts := singleHeader(r, "X-Market-Time")
	nonce := singleHeader(r, "X-Market-Nonce")
	sig := singleHeader(r, "X-Market-Signature")
	stamp, err := strconv.ParseInt(ts, 10, 64)
	if err != nil || stamp <= 0 || strconv.FormatInt(stamp, 10) != ts || !lowerHex(nonce, 32) || !lowerHex(sig, 64) {
		return http.StatusUnauthorized
	}
	body, err := io.ReadAll(io.LimitReader(r.Body, maxSignedBody+1))
	if err != nil {
		return http.StatusBadRequest
	}
	if len(body) > maxSignedBody {
		return http.StatusRequestEntityTooLarge
	}
	r.Body = io.NopCloser(bytes.NewReader(body))
	current := now().Unix()
	if stamp < current-timeWindow || stamp > current+timeWindow {
		return http.StatusUnauthorized
	}
	digest := sha256.Sum256(body)
	message := strings.Join([]string{"market-runtime-v1", auth.Account, r.Method, r.URL.Path, ts, nonce, hex.EncodeToString(digest[:])}, "\n")
	mac := hmac.New(sha256.New, []byte(auth.Secret))
	mac.Write([]byte(message))
	if !hmac.Equal([]byte(sig), []byte(hex.EncodeToString(mac.Sum(nil)))) {
		return http.StatusUnauthorized
	}
	if strings.HasPrefix(r.URL.Path, subscriptionPath) {
		owner := strings.TrimPrefix(r.URL.Path, subscriptionPath)
		allowed := false
		for _, scope := range auth.Owners {
			if owner == scope || strings.HasPrefix(owner, scope+":") {
				allowed = true
				break
			}
		}
		if !allowed || !config.ValidOwner(owner) {
			return http.StatusForbidden
		}
	}
	// Keep the local claim even on an ambiguous Redis failure. A fresh
	// process must additionally win the same atomic claim in shared Redis.
	if !nonces.claim(nonce, stamp, current) {
		return http.StatusUnauthorized
	}
	if shared == nil {
		return http.StatusServiceUnavailable
	}
	ctx, cancel := context.WithTimeout(r.Context(), nonceTimeout)
	defer cancel()
	ok, err := shared.SetNX(ctx, "market:auth:v1:nonce:"+nonce, "1", nonceTTL).Result()
	if err != nil || ctx.Err() != nil {
		return http.StatusServiceUnavailable
	}
	if !ok {
		return http.StatusUnauthorized
	}
	return 0
}
