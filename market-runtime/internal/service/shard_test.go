package service

import (
	"context"
	"errors"
	"testing"
	"time"

	kiteconnect "github.com/zerodha/gokiteconnect/v4"
	kitemodels "github.com/zerodha/gokiteconnect/v4/models"
	kiteticker "github.com/zerodha/gokiteconnect/v4/ticker"
)

type fakeTicker struct {
	tick         func(kitemodels.Tick)
	order        func(kiteconnect.Order)
	subscribeErr error
	subscribed   [][]uint32
	modes        [][]uint32
}

func (f *fakeTicker) OnConnect(func())                               {}
func (f *fakeTicker) OnError(func(error))                            {}
func (f *fakeTicker) OnClose(func(int, string))                      {}
func (f *fakeTicker) OnReconnect(func(int, time.Duration))           {}
func (f *fakeTicker) OnNoReconnect(func(int))                        {}
func (f *fakeTicker) OnTick(callback func(kitemodels.Tick))          { f.tick = callback }
func (f *fakeTicker) OnOrderUpdate(callback func(kiteconnect.Order)) { f.order = callback }
func (f *fakeTicker) SetReconnectMaxRetries(int)                     {}
func (f *fakeTicker) ServeWithContext(context.Context)               {}
func (f *fakeTicker) Stop()                                          {}
func (f *fakeTicker) Subscribe(tokens []uint32) error {
	f.subscribed = append(f.subscribed, append([]uint32(nil), tokens...))
	return f.subscribeErr
}
func (f *fakeTicker) Unsubscribe([]uint32) error { return nil }
func (f *fakeTicker) SetMode(_ kiteticker.Mode, tokens []uint32) error {
	f.modes = append(f.modes, append([]uint32(nil), tokens...))
	return nil
}

func TestKiteShardHandleConnectMarksDegradedOnSyncFailure(t *testing.T) {
	shard := NewKiteShard(1, "api-key", 5, nil, nil, nil, nil)
	shard.desired = OwnerSubscriptions{101: ModeLTP}
	shard.ticker = &fakeTicker{subscribeErr: errors.New("subscribe failed")}
	shard.handleConnect(shard.ctx)
	if shard.status != "degraded" {
		t.Fatalf("expected degraded status, got %s", shard.status)
	}
	if shard.connected {
		t.Fatal("expected shard to remain disconnected after sync failure")
	}
}

func TestApplySubscriptionsOnlySubscribesChanges(t *testing.T) {
	shard := NewKiteShard(1, "api-key", 5, nil, nil, nil, nil)
	ticker := &fakeTicker{}
	shard.ticker = ticker
	shard.connected = true

	if err := shard.ApplySubscriptions(OwnerSubscriptions{101: ModeLTP, 102: ModeFull}); err != nil {
		t.Fatal(err)
	}
	if len(ticker.subscribed) != 1 || len(ticker.subscribed[0]) != 2 {
		t.Fatalf("first apply should subscribe both tokens, got %v", ticker.subscribed)
	}

	// The same set again: no subscribe, no mode change (no snapshot flood).
	if err := shard.ApplySubscriptions(OwnerSubscriptions{101: ModeLTP, 102: ModeFull}); err != nil {
		t.Fatal(err)
	}
	if len(ticker.subscribed) != 1 || len(ticker.modes) != 2 {
		t.Fatalf("unchanged apply must not resubscribe, got subs=%v modes=%v", ticker.subscribed, ticker.modes)
	}

	// One added token and one mode change: only those are touched.
	if err := shard.ApplySubscriptions(OwnerSubscriptions{101: ModeFull, 102: ModeFull, 103: ModeLTP}); err != nil {
		t.Fatal(err)
	}
	last := ticker.subscribed[len(ticker.subscribed)-1]
	if len(last) != 1 || last[0] != 103 {
		t.Fatalf("expected only 103 subscribed, got %v", last)
	}
}

func TestReconnectResubscribesEverything(t *testing.T) {
	shard := NewKiteShard(1, "api-key", 5, nil, nil, nil, nil)
	ticker := &fakeTicker{}
	shard.ticker = ticker
	shard.desired = OwnerSubscriptions{101: ModeLTP, 102: ModeFull}
	shard.handleConnect(shard.ctx)
	if len(ticker.subscribed) != 1 || len(ticker.subscribed[0]) != 2 {
		t.Fatalf("reconnect must subscribe all tokens, got %v", ticker.subscribed)
	}
}

func TestIngressSequenceSpansInstrumentsAndRestartsOnReconnect(t *testing.T) {
	var ticks []NormalizedTick
	shard := NewKiteShard(2, "", 1, nil, func(tick NormalizedTick) {
		ticks = append(ticks, tick)
	}, nil, nil)
	shard.ticker = &fakeTicker{}
	shard.handleConnect(shard.ctx)
	shard.receiveTick(context.Background(), shard.feed.Load(), kitemodels.Tick{InstrumentToken: 101})
	shard.receiveTick(context.Background(), shard.feed.Load(), kitemodels.Tick{InstrumentToken: 202})
	before := shard.Snapshot()
	shard.handleClose(shard.ctx, 1006, "")
	if closed := shard.Snapshot(); closed.Connected || closed.LastDisconnectAt == nil {
		t.Fatal("disconnect must be observable even if no further ticks arrive")
	}
	shard.handleConnect(shard.ctx)
	cancelled, cancel := context.WithCancel(context.Background())
	cancel()
	shard.receiveTick(cancelled, shard.feed.Load(), kitemodels.Tick{InstrumentToken: 101})
	shard.receiveTick(context.Background(), shard.feed.Load(), kitemodels.Tick{InstrumentToken: 303})
	after := shard.Snapshot()
	if len(ticks) != 3 || ticks[0].Sequence != 1 || ticks[1].Sequence != 2 || ticks[2].Sequence != 1 ||
		ticks[0].FeedEpoch == "" || ticks[0].FeedEpoch != ticks[1].FeedEpoch || ticks[0].ShardID != 2 ||
		before.FeedEpoch != ticks[1].FeedEpoch || before.Sequence != 2 || ticks[2].FeedEpoch == before.FeedEpoch ||
		after.FeedEpoch != ticks[2].FeedEpoch || after.Sequence != 1 {
		t.Fatalf("unexpected cursor chain: %+v", ticks)
	}
}

func TestReplacedTickerCannotChangeActiveShard(t *testing.T) {
	old, cancel := context.WithCancel(context.Background())
	s := NewKiteShard(1, "", 1, nil, nil, nil, nil)
	s.ctx = context.Background()
	s.ticker = &fakeTicker{}
	s.handleConnect(s.ctx)
	before := s.Snapshot()
	cancel()
	s.handleClose(old, 1006, "")
	s.handleError(old, errors.New("late"))
	s.handleReconnect(old, 2, time.Second)
	s.handleNoReconnect(old, 3)
	s.handleConnect(old)
	after := s.Snapshot()
	if after.Status != "connected" || !after.Connected || after.FeedEpoch != before.FeedEpoch || after.LastDisconnectAt != nil {
		t.Fatal("retired connection changed active feed state")
	}
}

func TestPublishFromPriorEpochCannotProveReconnect(t *testing.T) {
	s := NewKiteShard(1, "", 1, nil, nil, nil, nil)
	s.ticker = &fakeTicker{}
	s.handleConnect(s.ctx)
	prior := NormalizedTick{ReceivedAt: time.Now().UTC(), FeedEpoch: s.Snapshot().FeedEpoch}
	s.handleConnect(s.ctx)
	s.published(prior)
	if s.Snapshot().LastPublishedTickAt != nil {
		t.Fatal("stale epoch counted as fresh")
	}
	current := NormalizedTick{ReceivedAt: time.Now().UTC(), FeedEpoch: s.Snapshot().FeedEpoch}
	s.published(current)
	if got := s.Snapshot().LastPublishedTickAt; got == nil || !got.Equal(current.ReceivedAt) {
		t.Fatal("expected current receipt time")
	}
}

func TestRetiredConnectionCallbacksCannotPublishInReplacementEpoch(t *testing.T) {
	var ticks []NormalizedTick
	var orders []string
	s := NewKiteShard(1, "", 1, nil, func(tick NormalizedTick) {
		ticks = append(ticks, tick)
	}, func(order kiteconnect.Order, _ int) {
		orders = append(orders, order.OrderID)
	}, nil)
	ticker := &fakeTicker{}
	s.ctx, s.ticker = context.Background(), ticker
	s.handleConnect(s.ctx)
	oldTick, oldOrder := ticker.tick, ticker.order
	s.handleClose(s.ctx, 1006, "")
	oldTick(kitemodels.Tick{InstrumentToken: 1})
	oldOrder(kiteconnect.Order{OrderID: "closed"})
	s.handleConnect(s.ctx)
	// Rotation can also happen without a separate close callback.
	oldTick, oldOrder = ticker.tick, ticker.order
	s.handleConnect(s.ctx)
	oldTick(kitemodels.Tick{InstrumentToken: 2})
	oldOrder(kiteconnect.Order{OrderID: "retired"})
	ticker.tick(kitemodels.Tick{InstrumentToken: 3})
	ticker.order(kiteconnect.Order{OrderID: "current"})
	if len(ticks) != 1 || ticks[0].Sequence != 1 || ticks[0].FeedEpoch != s.Snapshot().FeedEpoch ||
		len(orders) != 1 || orders[0] != "current" {
		t.Fatalf("retired callback crossed reconnect: ticks=%+v orders=%v", ticks, orders)
	}
}
