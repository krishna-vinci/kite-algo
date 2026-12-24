package service

import (
	"testing"

	"kitealgo/market-runtime/internal/config"
	"kitealgo/market-runtime/internal/instruments"
)

func set(tokens ...uint32) map[uint32]struct{} {
	out := map[uint32]struct{}{}
	for _, t := range tokens {
		out[t] = struct{}{}
	}
	return out
}

func TestPriorityAllocatorSeparatesPriorityAndBulk(t *testing.T) {
	a := NewPriorityShardAllocator(2800, 3, 100)
	effective := OwnerSubscriptions{1: ModeFull, 2: ModeFull, 3: ModeLTP, 4: ModeFull}
	alloc, err := a.Reconcile(effective, set(1, 3))
	if err != nil {
		t.Fatal(err)
	}
	if alloc.Assignments[1] != PriorityShardID || alloc.Assignments[3] != PriorityShardID {
		t.Fatalf("priority tokens must ride shard %d: %#v", PriorityShardID, alloc.Assignments)
	}
	if alloc.Assignments[2] != 1 || alloc.Assignments[4] != 1 {
		t.Fatalf("bulk tokens must stay on shard 1: %#v", alloc.Assignments)
	}
	if alloc.ByShard[PriorityShardID][3] != ModeLTP || alloc.ByShard[1][2] != ModeFull {
		t.Fatalf("modes must follow the token: %#v", alloc.ByShard)
	}
}

func TestTokenMovesFromBulkToPriorityWithoutDuplicates(t *testing.T) {
	a := NewPriorityShardAllocator(2800, 3, 100)
	effective := OwnerSubscriptions{10: ModeFull, 11: ModeFull}
	first, _ := a.Reconcile(effective, set())
	if first.Assignments[10] != 1 {
		t.Fatalf("expected bulk first: %#v", first.Assignments)
	}
	moved, err := a.Reconcile(effective, set(10))
	if err != nil {
		t.Fatal(err)
	}
	if moved.Assignments[10] != PriorityShardID {
		t.Fatalf("token must move to priority: %#v", moved.Assignments)
	}
	if _, onBulk := moved.ByShard[1][10]; onBulk {
		t.Fatal("token subscribed on both shards")
	}
	seen := 0
	for _, sub := range moved.ByShard {
		if _, ok := sub[10]; ok {
			seen++
		}
	}
	if seen != 1 {
		t.Fatalf("token appears on %d shards", seen)
	}
	back, _ := a.Reconcile(effective, set())
	if back.Assignments[10] != 1 {
		t.Fatalf("released priority token returns to bulk: %#v", back.Assignments)
	}
}

func TestPriorityShardLimitSpillsToBulkAndTotalShardsStayBounded(t *testing.T) {
	a := NewPriorityShardAllocator(2800, 3, 2)
	effective := OwnerSubscriptions{1: ModeLTP, 2: ModeLTP, 3: ModeLTP}
	alloc, _ := a.Reconcile(effective, set(1, 2, 3))
	onPriority := 0
	for _, shard := range alloc.Assignments {
		if shard == PriorityShardID {
			onPriority++
		}
		if shard < 1 || shard > 3 {
			t.Fatalf("shard %d outside the 3-connection budget", shard)
		}
	}
	if onPriority != 2 || alloc.Assignments[3] != 1 {
		t.Fatalf("expected 2 priority + overflow on bulk: %#v", alloc.Assignments)
	}
}

func TestBulkOverflowSkipsThePriorityShard(t *testing.T) {
	a := NewPriorityShardAllocator(2, 3, 100)
	alloc, err := a.Reconcile(OwnerSubscriptions{1: ModeLTP, 2: ModeLTP, 3: ModeLTP, 4: ModeLTP}, set())
	if err != nil {
		t.Fatal(err)
	}
	if alloc.Assignments[3] != 3 || alloc.Assignments[4] != 3 {
		t.Fatalf("bulk overflow must use shard 3, not the priority shard: %#v", alloc.Assignments)
	}
}

func TestPriorityDisabledWithOneShard(t *testing.T) {
	a := NewPriorityShardAllocator(2800, 1, 100)
	alloc, _ := a.Reconcile(OwnerSubscriptions{1: ModeLTP}, set(1))
	if alloc.Assignments[1] != 1 {
		t.Fatalf("one shard must carry everything: %#v", alloc.Assignments)
	}
}

func newPriorityService() *Service {
	cfg := config.Config{
		PriorityOwners:     []string{"backend:realtime-positions", "backend:paper-runtime"},
		PriorityShardLimit: 100, ShardSoftLimit: 2800, MaxShards: 3,
	}
	return &Service{
		config:      cfg,
		registry:    NewSubscriptionRegistry(),
		allocator:   NewPriorityShardAllocator(cfg.ShardSoftLimit, cfg.MaxShards, cfg.PriorityShardLimit),
		shards:      map[int]*KiteShard{},
		instruments: instruments.NewStoreFromTokens(map[uint32]*instruments.InstrumentMeta{256265: {Token: 256265, Segment: "INDICES"}, 9: {Token: 9, Segment: "NFO-OPT"}}),
	}
}

func TestServiceRoutesIndexAndPriorityOwnersToThePriorityShard(t *testing.T) {
	s := newPriorityService()
	s.registry.SetOwner("backend:options-sessions", OwnerSubscriptions{256265: ModeFull, 9: ModeFull, 10: ModeFull})
	s.registry.SetOwner("backend:realtime-positions", OwnerSubscriptions{10: ModeLTP})
	s.registry.SetOwner("backend:paper-runtime:abc", OwnerSubscriptions{11: ModeFull})
	s.registry.SetOwner("alerts:hub", OwnerSubscriptions{12: ModeLTP})
	if err := s.reconcile(); err != nil {
		t.Fatal(err)
	}
	priority, bulk := s.shards[PriorityShardID].desired, s.shards[1].desired
	for _, token := range []uint32{256265, 10, 11} {
		if _, ok := priority[token]; !ok {
			t.Fatalf("token %d should be on the priority shard (%v)", token, priority)
		}
		if _, dup := bulk[token]; dup {
			t.Fatalf("token %d duplicated on bulk", token)
		}
	}
	if priority[10] != ModeFull {
		t.Fatalf("token 10 keeps its highest requested mode, got %s", priority[10])
	}
	if _, ok := bulk[9]; !ok || len(bulk) != 2 {
		t.Fatalf("chain and alerts tokens belong on bulk: %v", bulk)
	}
	// The position owner releases the token: it goes back to bulk and leaves priority.
	s.registry.DeleteOwner("backend:realtime-positions")
	if err := s.reconcile(); err != nil {
		t.Fatal(err)
	}
	if _, ok := s.shards[PriorityShardID].desired[10]; ok {
		t.Fatal("released token still on priority")
	}
	if _, ok := s.shards[1].desired[10]; !ok {
		t.Fatal("released token must return to bulk")
	}
}

func TestReconnectResubscribesEachShardOnItsOwn(t *testing.T) {
	prio := NewKiteShard(2, "k", 5, nil, nil, nil, nil)
	bulk := NewKiteShard(1, "k", 5, nil, nil, nil, nil)
	pt, bt := &fakeTicker{}, &fakeTicker{}
	prio.ticker, bulk.ticker = pt, bt
	prio.desired = OwnerSubscriptions{1: ModeFull}
	bulk.desired = OwnerSubscriptions{2: ModeFull, 3: ModeLTP}
	prio.handleConnect(prio.ctx) // only the priority connection drops and reconnects
	if len(pt.subscribed) != 1 || len(pt.subscribed[0]) != 1 || pt.subscribed[0][0] != 1 {
		t.Fatalf("priority shard must resubscribe only its own token: %v", pt.subscribed)
	}
	if len(bt.subscribed) != 0 {
		t.Fatalf("bulk shard must not resubscribe: %v", bt.subscribed)
	}
	bulk.handleConnect(bulk.ctx)
	if len(bt.subscribed) != 1 || len(bt.subscribed[0]) != 2 {
		t.Fatalf("bulk shard resubscribes its own two tokens: %v", bt.subscribed)
	}
	for _, tokens := range pt.subscribed {
		for _, token := range tokens {
			if token == 2 || token == 3 {
				t.Fatal("priority shard subscribed a bulk token")
			}
		}
	}
}

func TestOwnerPrefixMatchIsNotSubstring(t *testing.T) {
	s := newPriorityService()
	s.registry.SetOwner("x:backend:realtime-positions", OwnerSubscriptions{5: ModeLTP})
	s.registry.SetOwner("backend:realtime-positions-extra", OwnerSubscriptions{6: ModeFull})
	held := s.priorityTokens(OwnerSubscriptions{5: ModeLTP, 6: ModeFull})
	if len(held) != 0 {
		t.Fatal("only exact or prefix owner ids are priority owners")
	}
}
