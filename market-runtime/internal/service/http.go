package service

import (
	"encoding/json"
	"fmt"
	"io"
	"log"
	"net/http"
	"strconv"
	"strings"
	"time"

	"kitealgo/market-runtime/internal/instruments"
)

func NewHTTPHandler(svc *Service) http.Handler {
	return newHTTPHandler(svc, &processNonces, time.Now)
}

func newHTTPHandler(svc *Service, nonces *nonceCache, now func() time.Time) http.Handler {
	var shared nonceStore
	if svc.publisher != nil {
		shared = svc.publisher.nonces
	}
	mux := http.NewServeMux()
	mux.HandleFunc("/healthz", func(w http.ResponseWriter, _ *http.Request) {
		writeJSON(w, http.StatusOK, map[string]string{"status": "ok"})
	})
	mux.HandleFunc("/ws/marketwatch", func(w http.ResponseWriter, r *http.Request) {
		// Browser sessions and account scope are checked by /api/alerts/market/ws.
		// Never upgrade here without an authenticated, scoped handoff.
		writeError(w, http.StatusForbidden, "direct websocket disabled")
	})
	mux.HandleFunc("/internal/market-runtime/status", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			w.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		writeJSON(w, http.StatusOK, svc.Status())
	})
	mux.HandleFunc(subscriptionPath, func(w http.ResponseWriter, r *http.Request) {
		owner := strings.TrimPrefix(r.URL.Path, subscriptionPath)
		if owner == "" || owner != strings.TrimSpace(owner) || strings.ContainsAny(owner, "/\\\r\n\x00") {
			writeError(w, http.StatusBadRequest, "invalid owner")
			return
		}

		switch r.Method {
		case http.MethodPut:
			var body PutSubscriptionsRequest
			if !decodeObject(r.Body, &body) || body.Tokens == nil {
				writeError(w, http.StatusBadRequest, "invalid json body")
				return
			}
			subscriptions, err := parseOwnerSubscriptions(body.Tokens)
			if err != nil {
				writeError(w, http.StatusBadRequest, "invalid subscription token or mode")
				return
			}
			if err := svc.SetOwnerSubscriptions(owner, subscriptions); err != nil {
				writeError(w, http.StatusConflict, "subscription update failed")
				return
			}
			status := svc.Status()
			writeJSON(w, http.StatusOK, PutSubscriptionsResponse{
				OwnerID:         owner,
				Subscriptions:   stringifyOwnerSubscriptions(svc.GetOwner(owner)),
				EffectiveTokens: status.EffectiveTokens,
				Exhausted:       status.Exhausted,
			})
		case http.MethodGet:
			writeJSON(w, http.StatusOK, GetSubscriptionsResponse{OwnerID: owner, Subscriptions: stringifyOwnerSubscriptions(svc.GetOwner(owner))})
		case http.MethodDelete:
			if err := svc.DeleteOwner(owner); err != nil {
				writeError(w, http.StatusInternalServerError, "subscription removal failed")
				return
			}
			writeJSON(w, http.StatusOK, map[string]string{"status": "ok", "owner_id": owner})
		default:
			w.WriteHeader(http.StatusMethodNotAllowed)
		}
	})
	mux.HandleFunc("/internal/market-runtime/instruments/refresh", func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodPost {
			w.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		newStore, err := instruments.Reload(r.Context(), svc.config.PostgresDSN, svc.instruments)
		if err != nil {
			writeError(w, http.StatusInternalServerError, "instrument reload failed")
			return
		}
		svc.instrumentsMu.Lock()
		oldStore := svc.instruments
		svc.instruments = newStore
		svc.instrumentsMu.Unlock()
		if oldStore != nil {
			oldStore.Close()
		}

		log.Printf("instruments: reloaded generation=%s count=%d", newStore.Generation(), newStore.Len())
		writeJSON(w, http.StatusOK, map[string]any{
			"status":     "ok",
			"count":      newStore.Len(),
			"generation": newStore.Generation(),
		})
	})
	mux.HandleFunc(instrumentHealthPath, func(w http.ResponseWriter, r *http.Request) {
		if r.Method != http.MethodGet {
			w.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		svc.instrumentsMu.RLock()
		store := svc.instruments
		svc.instrumentsMu.RUnlock()
		if store == nil {
			writeError(w, http.StatusServiceUnavailable, "instrument store is not loaded")
			return
		}
		writeJSON(w, http.StatusOK, map[string]any{
			"status":     "ok",
			"generation": store.Generation(),
			"count":      store.Len(),
		})
	})

	// Instrument lookup by token: GET /instruments/{token}
	mux.HandleFunc("/instruments/", func(w http.ResponseWriter, r *http.Request) {
		path := strings.TrimPrefix(r.URL.Path, "/instruments/")
		signedLookup := svc.config.HTTPAuth != nil && path == "by-symbol" && r.Method == http.MethodPost
		if r.Method != http.MethodGet && !signedLookup {
			w.WriteHeader(http.StatusMethodNotAllowed)
			return
		}
		svc.instrumentsMu.RLock()
		store := svc.instruments
		svc.instrumentsMu.RUnlock()
		if store == nil {
			writeError(w, http.StatusServiceUnavailable, "instrument store is not loaded")
			return
		}

		if path == "by-symbol" {
			// Signed requests carry both fields in the authenticated body.
			exchange, symbol := r.URL.Query().Get("exchange"), r.URL.Query().Get("symbol")
			if signedLookup {
				var lookup struct {
					Exchange string `json:"exchange"`
					Symbol   string `json:"symbol"`
				}
				if !decodeObject(r.Body, &lookup) {
					writeError(w, http.StatusBadRequest, "invalid json body")
					return
				}
				exchange, symbol = lookup.Exchange, lookup.Symbol
			}
			exchange = strings.ToUpper(strings.TrimSpace(exchange))
			symbol = strings.ToUpper(strings.TrimSpace(symbol))
			if exchange == "" || symbol == "" {
				writeError(w, http.StatusBadRequest, "exchange and symbol required")
				return
			}
			key := exchange + ":" + symbol
			if meta := store.BySymbol(key); meta != nil {
				writeJSON(w, http.StatusOK, meta)
			} else {
				writeError(w, http.StatusNotFound, fmt.Sprintf("instrument not found: %s", key))
			}
			return
		}

		// GET /instruments/{token}
		token, err := strconv.ParseUint(strings.TrimSpace(path), 10, 32)
		if err != nil {
			writeError(w, http.StatusBadRequest, "invalid instrument token")
			return
		}
		if meta := store.ByToken(uint32(token)); meta != nil {
			writeJSON(w, http.StatusOK, meta)
		} else {
			writeError(w, http.StatusNotFound, fmt.Sprintf("instrument not found: %d", token))
		}
	})

	return http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/healthz" {
			for key := range r.Header {
				name := strings.ToLower(key)
				if name == "origin" || strings.HasPrefix(name, "sec-fetch-") {
					writeError(w, http.StatusForbidden, "browser access denied")
					return
				}
			}
		}
		if svc.config.HTTPAuth != nil {
			if status := authorizeRequest(r, svc.config.HTTPAuth, nonces, shared, now); status != 0 {
				writeError(w, status, "runtime request denied")
				return
			}
		}
		mux.ServeHTTP(w, r)
	})
}

func decodeObject(body io.Reader, target any) bool {
	decoder := json.NewDecoder(body)
	decoder.DisallowUnknownFields()
	return decoder.Decode(target) == nil && decoder.Decode(new(any)) == io.EOF
}

func stringifyOwnerSubscriptions(subscriptions OwnerSubscriptions) map[string]string {
	out := make(map[string]string, len(subscriptions))
	for token, mode := range subscriptions {
		out[formatToken(token)] = string(mode)
	}
	return out
}

func formatToken(token uint32) string {
	return strconv.FormatUint(uint64(token), 10)
}

func writeJSON(w http.ResponseWriter, status int, payload any) {
	w.Header().Set("Content-Type", "application/json")
	w.WriteHeader(status)
	_ = json.NewEncoder(w).Encode(payload)
}

func writeError(w http.ResponseWriter, status int, message string) {
	writeJSON(w, status, map[string]string{"status": "error", "message": message})
}
