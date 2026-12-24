package service

import (
	"context"
	"fmt"
	"log"
	"sort"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	kiteconnect "github.com/zerodha/gokiteconnect/v4"
	kitemodels "github.com/zerodha/gokiteconnect/v4/models"
	kiteticker "github.com/zerodha/gokiteconnect/v4/ticker"
)

// errorLogInterval rate-limits ticker error logging per shard so a fast
// reconnect/error loop cannot flood stdout.
const errorLogInterval = 10 * time.Second

type tickerClient interface {
	OnConnect(func())
	OnError(func(error))
	OnClose(func(int, string))
	OnReconnect(func(int, time.Duration))
	OnNoReconnect(func(int))
	OnTick(func(kitemodels.Tick))
	OnOrderUpdate(func(kiteconnect.Order))
	SetReconnectMaxRetries(int)
	ServeWithContext(context.Context)
	Stop()
	Subscribe([]uint32) error
	Unsubscribe([]uint32) error
	SetMode(kiteticker.Mode, []uint32) error
}

type tickerFactory interface {
	New(apiKey, accessToken string) tickerClient
}

type defaultTickerFactory struct{}

func (defaultTickerFactory) New(apiKey, accessToken string) tickerClient {
	return kiteticker.New(apiKey, accessToken)
}

// A reconnect starts a new ordering domain, even if no upstream gap is measurable.
type feedPartition struct {
	epoch     string
	sequence  atomic.Uint64
	retired   atomic.Bool
	published atomic.Pointer[time.Time]
}

type KiteShard struct {
	feed                atomic.Pointer[feedPartition]
	mu                  sync.Mutex
	id                  int
	apiKey              string
	token               string
	status              string
	desired             OwnerSubscriptions
	connected           bool
	ticker              tickerClient
	factory             tickerFactory
	reconnectMaxRetries int
	ctx                 context.Context
	cancel              context.CancelFunc
	onTick              func(NormalizedTick)
	onOrderUpdate       func(kiteconnect.Order, int)
	onStateChange       func()
	lastConnectAt       *time.Time
	lastDisconnectAt    *time.Time
	lastError           string
	lastErrorLogAt      time.Time
}

func NewKiteShard(id int, apiKey string, reconnectMaxRetries int, factory tickerFactory, onTick func(NormalizedTick), onOrderUpdate func(kiteconnect.Order, int), onStateChange func()) *KiteShard {
	if factory == nil {
		factory = defaultTickerFactory{}
	}
	return &KiteShard{
		id:                  id,
		apiKey:              apiKey,
		status:              "idle",
		desired:             OwnerSubscriptions{},
		factory:             factory,
		reconnectMaxRetries: reconnectMaxRetries,
		onTick:              onTick,
		onOrderUpdate:       onOrderUpdate,
		onStateChange:       onStateChange,
	}
}

func (s *KiteShard) Start(accessToken string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if accessToken == "" {
		s.status = "waiting_for_token"
		s.connected = false
		s.signalStateChange()
		return
	}
	if s.token == accessToken && s.ticker != nil {
		return
	}
	s.startLocked(accessToken)
}

func (s *KiteShard) Rotate(accessToken string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.startLocked(accessToken)
}

func (s *KiteShard) Stop() {
	s.mu.Lock()
	defer s.mu.Unlock()
	s.stopLocked("stopped")
}

func (s *KiteShard) ApplySubscriptions(desired OwnerSubscriptions) error {
	s.mu.Lock()
	defer s.mu.Unlock()
	previous := copyOwnerSubscriptions(s.desired)
	s.desired = copyOwnerSubscriptions(desired)
	if s.ticker == nil || !s.connected {
		s.signalStateChange()
		return nil
	}
	if err := s.syncLocked(previous); err != nil {
		s.lastError = "subscription sync failed"
		s.status = "degraded"
		s.signalStateChange()
		return err
	}
	s.signalStateChange()
	return nil
}

func (s *KiteShard) Snapshot() ShardRuntimeStatus {
	s.mu.Lock()
	defer s.mu.Unlock()
	modes := map[string]int{"ltp": 0, "quote": 0, "full": 0}
	for _, mode := range s.desired {
		modes[string(mode)]++
	}
	var epoch string
	var sequence uint64
	var published *time.Time
	if feed := s.feed.Load(); feed != nil {
		epoch, sequence = feed.epoch, feed.sequence.Load()
		published = feed.published.Load()
	}
	return ShardRuntimeStatus{
		FeedEpoch:           epoch,
		LastPublishedTickAt: published,
		Sequence:            sequence,
		ShardID:             s.id,
		Status:              s.status,
		Tokens:              len(s.desired),
		Modes:               modes,
		Connected:           s.connected,
		LastConnectAt:       s.lastConnectAt,
		LastDisconnectAt:    s.lastDisconnectAt,
		LastError:           s.lastError,
	}
}

func (s *KiteShard) startLocked(accessToken string) {
	s.stopLocked("restarting")
	s.token = accessToken
	if accessToken == "" {
		s.status = "waiting_for_token"
		s.connected = false
		s.signalStateChange()
		return
	}
	ctx, cancel := context.WithCancel(context.Background())
	ticker := s.factory.New(s.apiKey, accessToken)
	ticker.SetReconnectMaxRetries(s.reconnectMaxRetries)
	ticker.OnConnect(func() {
		s.handleConnect(ctx)
	})
	ticker.OnError(func(err error) {
		s.handleError(ctx, err)
	})
	ticker.OnClose(func(code int, reason string) {
		s.handleClose(ctx, code, reason)
	})
	ticker.OnReconnect(func(attempt int, delay time.Duration) {
		s.handleReconnect(ctx, attempt, delay)
	})
	ticker.OnNoReconnect(func(attempt int) {
		s.handleNoReconnect(ctx, attempt)
	})
	s.ctx = ctx
	s.cancel = cancel
	s.ticker = ticker
	s.status = "connecting"
	s.connected = false
	s.signalStateChange()
	go ticker.ServeWithContext(ctx)
}

func (s *KiteShard) stopLocked(nextStatus string) {
	if s.cancel != nil {
		s.cancel()
		s.cancel = nil
	}
	if s.ticker != nil {
		s.ticker.Stop()
		s.ticker = nil
	}
	if s.connected {
		now := time.Now().UTC()
		s.lastDisconnectAt = &now
	}
	s.connected = false
	if nextStatus != "" {
		s.status = nextStatus
	}
}

func (s *KiteShard) syncLocked(previous OwnerSubscriptions) error {
	removed := make([]uint32, 0)
	for token := range previous {
		if _, ok := s.desired[token]; !ok {
			removed = append(removed, token)
		}
	}
	sort.Slice(removed, func(i, j int) bool { return removed[i] < removed[j] })
	if len(removed) > 0 {
		if err := s.ticker.Unsubscribe(removed); err != nil {
			return fmt.Errorf("unsubscribe: %w", err)
		}
	}

	// Only tokens that are new, or whose mode changed, are (re)subscribed.
	// Kite answers every subscribe with a full snapshot of the named tokens,
	// so re-subscribing an unchanged set on every owner update floods the
	// tick feed with repeated snapshots. A reconnect passes an empty
	// previous set, so it still subscribes everything.
	added := make([]uint32, 0)
	byMode := map[Mode][]uint32{}
	for token, mode := range s.desired {
		previousMode, existed := previous[token]
		if !existed {
			added = append(added, token)
		}
		if !existed || previousMode != mode {
			byMode[mode] = append(byMode[mode], token)
		}
	}
	sort.Slice(added, func(i, j int) bool { return added[i] < added[j] })
	if len(added) > 0 {
		if err := s.ticker.Subscribe(added); err != nil {
			return fmt.Errorf("subscribe: %w", err)
		}
	}
	for _, mode := range []Mode{ModeLTP, ModeQuote, ModeFull} {
		tokens := byMode[mode]
		sort.Slice(tokens, func(i, j int) bool { return tokens[i] < tokens[j] })
		if len(tokens) == 0 {
			continue
		}
		if err := s.ticker.SetMode(modeToTicker(mode), tokens); err != nil {
			return fmt.Errorf("set_mode(%s): %w", mode, err)
		}
	}
	return nil
}

// The Kite SDK delivers ticks serially per connection. Allocate the ID before
// enrichment or Redis I/O, so even a failed publication leaves a visible gap.
func (s *KiteShard) receiveTick(ctx context.Context, feed *feedPartition, tick kitemodels.Tick) {
	if ctx.Err() != nil || feed != s.feed.Load() || feed.retired.Load() || s.onTick == nil {
		return
	}
	sequence := feed.sequence.Add(1)
	normalized := normalizeTick(tick, s.id)
	normalized.FeedEpoch, normalized.Sequence = feed.epoch, sequence
	s.onTick(normalized)
}

func (s *KiteShard) published(tick NormalizedTick) {
	// A Redis write can finish after rotation. Keep the original receipt time
	// and never apply it to the replacement connection.
	if feed := s.feed.Load(); feed != nil && feed.epoch == tick.FeedEpoch {
		stamp := tick.ReceivedAt
		feed.published.Store(&stamp)
	}
}

func (s *KiteShard) handleConnect(ctx context.Context) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if ctx != s.ctx || (ctx != nil && ctx.Err() != nil) {
		return
	}
	now := time.Now().UTC()
	feed := &feedPartition{epoch: strconv.FormatInt(now.UnixNano(), 10)}
	s.feed.Store(feed)
	// The SDK joins its previous reader before OnConnect and starts the new
	// reader afterwards. Bind callbacks here so a delayed call keeps its epoch.
	s.ticker.OnTick(func(tick kitemodels.Tick) {
		s.receiveTick(ctx, feed, tick)
	})
	s.ticker.OnOrderUpdate(func(order kiteconnect.Order) {
		if ctx.Err() != nil || feed != s.feed.Load() || feed.retired.Load() {
			return
		}
		log.Printf("shard=%d order update received order_id=%s status=%s", s.id, order.OrderID, order.Status)
		if s.onOrderUpdate != nil {
			s.onOrderUpdate(order, s.id)
		}
	})
	s.lastConnectAt = &now
	s.connected = true
	s.status = "connected"
	s.lastError = ""
	if err := s.syncLocked(OwnerSubscriptions{}); err != nil {
		s.connected = false
		s.status = "degraded"
		s.lastError = "subscription sync failed"
	}
	s.signalStateChange()
}

func (s *KiteShard) handleError(ctx context.Context, err error) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if ctx != s.ctx || (ctx != nil && ctx.Err() != nil) {
		return
	}
	s.lastError = "ticker connection error"
	if s.status != "reconnecting" {
		s.status = "degraded"
	}
	if now := time.Now(); now.Sub(s.lastErrorLogAt) >= errorLogInterval {
		log.Printf("shard=%d ticker error: %T", s.id, err)
		s.lastErrorLogAt = now
	}
	s.signalStateChange()
}

// Keep the last cursor visible in disconnected snapshots.
func (s *KiteShard) retireFeedLocked() {
	if feed := s.feed.Load(); feed != nil {
		feed.retired.Store(true)
	}
}

func (s *KiteShard) handleClose(ctx context.Context, code int, reason string) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if ctx != s.ctx || (ctx != nil && ctx.Err() != nil) {
		return
	}
	now := time.Now().UTC()
	s.lastDisconnectAt = &now
	s.retireFeedLocked()
	s.connected = false
	s.status = fmt.Sprintf("closed:%d", code)
	if reason != "" {
		s.lastError = "ticker connection closed"
	}
	s.signalStateChange()
}

func (s *KiteShard) handleReconnect(ctx context.Context, attempt int, _ time.Duration) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if ctx != s.ctx || (ctx != nil && ctx.Err() != nil) {
		return
	}
	s.retireFeedLocked()
	s.connected = false
	s.status = fmt.Sprintf("reconnecting:%d", attempt)
	s.signalStateChange()
}

func (s *KiteShard) handleNoReconnect(ctx context.Context, attempt int) {
	s.mu.Lock()
	defer s.mu.Unlock()
	if ctx != s.ctx || (ctx != nil && ctx.Err() != nil) {
		return
	}
	s.retireFeedLocked()
	s.connected = false
	s.status = fmt.Sprintf("no_reconnect:%d", attempt)
	s.signalStateChange()
}

func (s *KiteShard) signalStateChange() {
	if s.onStateChange != nil {
		s.onStateChange()
	}
}
