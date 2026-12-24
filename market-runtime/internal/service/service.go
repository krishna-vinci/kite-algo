package service

import (
	"context"
	"fmt"
	"log"
	"os"
	"sort"
	"strings"
	"sync"
	"time"

	"kitealgo/market-runtime/internal/config"
	"kitealgo/market-runtime/internal/instruments"

	kiteconnect "github.com/zerodha/gokiteconnect/v4"
)

type Service struct {
	config              config.Config
	registry            *SubscriptionRegistry
	allocator           *ShardAllocator
	publisher           *RedisPublisher
	tokenStore          *TokenStore
	mu                  sync.Mutex
	shards              map[int]*KiteShard
	currentToken        string
	sessionVersion      string
	lastRotateAt        *time.Time
	exhausted           bool
	tokenStoreHealthy   bool
	lastTokenStoreError string
	closed              bool
	closeOnce           sync.Once
	cancel              context.CancelFunc
	statusSignals       chan struct{}
	instruments         *instruments.Store
	instrumentsMu       sync.RWMutex
	orderSeenMu         sync.Mutex
	orderSeen           map[string]*orderPublication
}

func New(ctx context.Context, cfg config.Config) (*Service, error) {
	ctx, cancel := context.WithCancel(ctx)
	publisher, err := NewRedisPublisher(cfg.RedisURL, cfg.TickKeyTTL, cfg.HTTPAuth != nil)
	if err != nil {
		cancel()
		return nil, fmt.Errorf("redis publisher: %T", err)
	}
	if err := publisher.Ping(ctx); err != nil {
		cancel()
		_ = publisher.Close()
		return nil, fmt.Errorf("redis ping: %T", err)
	}
	tokenStore, err := NewTokenStore(ctx, cfg.PostgresDSN, cfg.SystemSessionID)
	if err != nil {
		cancel()
		_ = publisher.Close()
		return nil, fmt.Errorf("token store: %T", err)
	}
	token, version, err := tokenStore.CurrentToken(ctx)
	if err != nil {
		log.Printf("market-runtime initial token read failed: %T", err)
	}

	// Load instrument metadata for tick enrichment (best-effort; graceful
	// degradation). The initial load retries with backoff because the API
	// container may still be running migrations when this service starts.
	var instrumentsStore *instruments.Store
	for attempt := 1; attempt <= 5; attempt++ {
		instStore, err := instruments.LoadFromPostgres(ctx, cfg.PostgresDSN)
		if err == nil {
			instrumentsStore = instStore
			break
		}
		log.Printf("instrument store load attempt %d/5 failed: %T", attempt, err)
		if attempt < 5 {
			select {
			case <-ctx.Done():
			case <-time.After(time.Duration(attempt) * 3 * time.Second):
			}
		} else {
			log.Printf("instrument store unavailable (tick enrichment disabled); recover via /internal/market-runtime/instruments/refresh")
		}
	}

	if os.Getenv("MARKET_RUNTIME_ORDERED_FEED") == "1" {
		publisher.replay = newReplayWriter(ctx, publisher.client, cfg.MaxShards)
	}
	s := &Service{
		config:              cfg,
		registry:            NewSubscriptionRegistry(),
		allocator:           NewPriorityShardAllocator(cfg.ShardSoftLimit, cfg.MaxShards, cfg.PriorityShardLimit),
		publisher:           publisher,
		tokenStore:          tokenStore,
		shards:              map[int]*KiteShard{},
		currentToken:        strings.TrimSpace(token),
		sessionVersion:      version,
		tokenStoreHealthy:   err == nil,
		lastTokenStoreError: errorString(err),
		cancel:              cancel,
		statusSignals:       make(chan struct{}, 10),
		instruments:         instrumentsStore,
	}
	if s.currentToken != "" {
		s.ensureShardLocked(1)
		s.shards[1].Start(s.currentToken)
	}
	go s.tokenWatcher(ctx)
	go s.statusPublisher(ctx)
	go s.ownerJanitor(ctx)
	return s, nil
}

func (s *Service) Close() {
	s.closeOnce.Do(func() {
		s.mu.Lock()
		s.closed = true
		s.mu.Unlock()
		s.cancel()
		s.mu.Lock()
		for _, shard := range s.shards {
			shard.Stop()
		}
		s.mu.Unlock()
		if s.instruments != nil {
			s.instruments.Close()
		}
		s.tokenStore.Close()
		_ = s.publisher.Close()
	})
}

func (s *Service) SetOwnerSubscriptions(owner string, subscriptions OwnerSubscriptions) error {
	if strings.TrimSpace(owner) == "" {
		return fmt.Errorf("owner is required")
	}
	previous := s.registry.GetOwner(owner)
	s.registry.SetOwner(owner, subscriptions)
	if err := s.reconcile(); err != nil {
		s.registry.SetOwner(owner, previous)
		_ = s.reconcile()
		return err
	}
	return nil
}

func (s *Service) DeleteOwner(owner string) error {
	previous := s.registry.GetOwner(owner)
	s.registry.DeleteOwner(owner)
	if err := s.reconcile(); err != nil {
		s.registry.SetOwner(owner, previous)
		_ = s.reconcile()
		return err
	}
	return nil
}

func (s *Service) TouchOwner(owner string) bool {
	return s.registry.TouchOwner(owner)
}

func (s *Service) GetOwner(owner string) OwnerSubscriptions {
	return s.registry.GetOwner(owner)
}

func (s *Service) Status() RuntimeStatus {
	s.mu.Lock()
	defer s.mu.Unlock()
	shardIDs := make([]int, 0, len(s.shards))
	for shardID := range s.shards {
		shardIDs = append(shardIDs, shardID)
	}
	sort.Ints(shardIDs)
	shards := make([]ShardRuntimeStatus, 0, len(shardIDs))
	active := 0
	overall := "healthy"
	for _, shardID := range shardIDs {
		snapshot := s.shards[shardID].Snapshot()
		shards = append(shards, snapshot)
		if snapshot.Tokens > 0 || snapshot.Connected || snapshot.Status == "connecting" || snapshot.Status == "waiting_for_token" {
			active++
		}
		if strings.HasPrefix(snapshot.Status, "degraded") || strings.HasPrefix(snapshot.Status, "no_reconnect") {
			overall = "degraded"
		}
	}
	if s.currentToken == "" {
		overall = "waiting_for_token"
	}
	if !s.tokenStoreHealthy && overall == "healthy" {
		overall = "degraded"
	}
	if s.exhausted {
		overall = "exhausted"
	}
	ticksPublished, lastTickAt := s.publisher.TickStats()
	var lastTickAtPtr *time.Time
	if !lastTickAt.IsZero() {
		lastTickAtPtr = &lastTickAt
	}
	var replayDropped uint64
	if s.publisher.replay != nil {
		replayDropped = s.publisher.replay.dropped.Load()
	}
	return RuntimeStatus{
		ReplayEnabled:       s.publisher.replay != nil,
		ReplayDropped:       replayDropped,
		Status:              overall,
		SystemSessionID:     s.config.SystemSessionID,
		ActiveShards:        active,
		SoftLimitPerShard:   s.config.ShardSoftLimit,
		HardLimitPerShard:   3000,
		Owners:              s.registry.OwnerCount(),
		EffectiveTokens:     len(s.registry.Effective()),
		TokenStoreAvailable: s.tokenStoreHealthy,
		SessionVersion:      s.sessionVersion,
		LastTokenRotateAt:   s.lastRotateAt,
		Shards:              shards,
		Exhausted:           s.exhausted,
		TicksPublished:      ticksPublished,
		LastTickAt:          lastTickAtPtr,
		UpdatedAt:           time.Now().UTC(),
	}
}

func (s *Service) reconcile() error {
	effective := s.registry.Effective()
	allocation, err := s.allocator.Reconcile(effective, s.priorityTokens(effective))
	s.mu.Lock()
	defer s.mu.Unlock()
	s.exhausted = allocation.Exhausted
	if err != nil {
		return err
	}
	for shardID := 1; shardID <= s.config.MaxShards; shardID++ {
		desired := allocation.ByShard[shardID]
		if desired == nil {
			desired = OwnerSubscriptions{}
		}
		if len(desired) > 0 || shardID == 1 || s.shards[shardID] != nil {
			shard := s.ensureShardLocked(shardID)
			if s.currentToken != "" {
				shard.Start(s.currentToken)
			}
			if applyErr := shard.ApplySubscriptions(desired); applyErr != nil && err == nil {
				err = applyErr
			}
			if len(desired) == 0 && shardID > 1 {
				shard.Stop()
				delete(s.shards, shardID)
			}
		}
	}
	return err
}

// priorityTokens are the tokens that belong on the priority connection: everything held by a
// configured priority owner (exact id or prefix) plus every index instrument.
func (s *Service) priorityTokens(effective OwnerSubscriptions) map[uint32]struct{} {
	owners := s.config.PriorityOwners
	held := s.registry.TokensHeldBy(func(owner string) bool {
		for _, want := range owners {
			if owner == want || strings.HasPrefix(owner, strings.TrimSuffix(want, ":")+":") {
				return true
			}
		}
		return false
	})
	s.instrumentsMu.RLock()
	store := s.instruments
	s.instrumentsMu.RUnlock()
	if store != nil {
		for token := range effective {
			if meta := store.ByToken(token); meta != nil && meta.Segment == "INDICES" {
				held[token] = struct{}{}
			}
		}
	}
	return held
}

func (s *Service) ensureShardLocked(shardID int) *KiteShard {
	if shard := s.shards[shardID]; shard != nil {
		return shard
	}
	var shard *KiteShard
	shard = NewKiteShard(
		shardID,
		s.config.KiteAPIKey,
		s.config.TickerReconnectMaxRetries,
		nil,
		func(tick NormalizedTick) {
			if s.handleTick(tick) {
				shard.published(tick)
			}
		},
		s.handleOrderUpdate,
		s.triggerStatusSignal,
	)
	s.shards[shardID] = shard
	return shard
}

func (s *Service) handleTick(normalized NormalizedTick) bool {

	// Enrich with instrument metadata (best-effort, no allocation on miss).
	s.instrumentsMu.RLock()
	store := s.instruments
	s.instrumentsMu.RUnlock()
	if store != nil {
		if meta := store.ByToken(normalized.InstrumentToken); meta != nil {
			normalized.InstrumentID = meta.InstrumentID
			normalized.Tradingsymbol = meta.Tradingsymbol
			normalized.Exchange = meta.Exchange
			normalized.Segment = meta.Segment
			normalized.InstrumentType = meta.InstrumentType
			normalized.OptionType = meta.OptionType
			normalized.LotSize = meta.LotSize
			normalized.TickSize = meta.TickSize
			normalized.Strike = meta.Strike
			normalized.Expiry = meta.Expiry
			normalized.Underlying = meta.Underlying
			normalized.CatalogGeneration = meta.Generation
		}
	}

	if err := s.publisher.PublishTick(context.Background(), normalized); err != nil {
		log.Printf("publish tick shard=%d token=%d: %T", normalized.ShardID, normalized.InstrumentToken, err)
		return false
	}
	return true
}

// Identical postbacks arrive on every connection. Keep one spare while Redis
// is busy so a failing publication cannot discard the other shard's copy.
type orderPublication struct {
	sentAt time.Time
	spare  *OrderUpdateEnvelope
}

func (s *Service) handleOrderUpdate(order kiteconnect.Order, shardID int) {
	update := OrderUpdateEnvelope{ShardID: shardID, ReceivedAt: time.Now().UTC(), Order: order}
	key := fmt.Sprintf("%s|%s|%s|%v|%d|%v|%v|%v|%v", order.AccountID, order.OrderID,
		order.Status, order.FilledQuantity, order.ExchangeUpdateTimestamp.Time.UnixNano(),
		order.Quantity, order.Price, order.TriggerPrice, order.AveragePrice)
	s.orderSeenMu.Lock()
	if s.orderSeen == nil {
		s.orderSeen = make(map[string]*orderPublication)
	}
	for k, entry := range s.orderSeen {
		if !entry.sentAt.IsZero() && update.ReceivedAt.Sub(entry.sentAt) > 30*time.Second {
			delete(s.orderSeen, k)
		}
	}
	if existing := s.orderSeen[key]; existing != nil {
		if existing.sentAt.IsZero() {
			existing.spare = &update
		}
		s.orderSeenMu.Unlock()
		return
	}
	entry := &orderPublication{}
	s.orderSeen[key] = entry
	s.orderSeenMu.Unlock()

	for {
		err := s.publisher.PublishOrderUpdate(context.Background(), update)
		s.orderSeenMu.Lock()
		if err == nil {
			entry.sentAt, entry.spare = time.Now(), nil
			s.orderSeenMu.Unlock()
			log.Printf("published order update shard=%d order=%s status=%s", update.ShardID, order.OrderID, order.Status)
			return
		}
		spare := entry.spare
		entry.spare = nil
		if spare == nil {
			delete(s.orderSeen, key)
		}
		s.orderSeenMu.Unlock()
		log.Printf("publish order update shard=%d order=%s status=%s: %T", update.ShardID, order.OrderID, order.Status, err)
		if spare == nil {
			return
		}
		update = *spare
	}
}

func (s *Service) tokenWatcher(ctx context.Context) {
	ticker := time.NewTicker(s.config.TokenPollInterval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			token, version, err := s.tokenStore.CurrentToken(ctx)
			if err != nil {
				s.mu.Lock()
				s.tokenStoreHealthy = false
				s.lastTokenStoreError = err.Error()
				s.mu.Unlock()
				log.Printf("token watcher read failed: %T", err)
				s.triggerStatusSignal()
				continue
			}
			token = strings.TrimSpace(token)
			s.mu.Lock()
			s.tokenStoreHealthy = true
			s.lastTokenStoreError = ""
			s.sessionVersion = version
			if token == s.currentToken {
				s.mu.Unlock()
				continue
			}
			s.currentToken = token
			now := time.Now().UTC()
			s.lastRotateAt = &now
			for _, shard := range s.shards {
				shard.Rotate(token)
			}
			if token != "" && s.shards[1] == nil {
				shard := s.ensureShardLocked(1)
				shard.Start(token)
			}
			s.mu.Unlock()
			s.triggerStatusSignal()
		}
	}
}

func (s *Service) statusPublisher(ctx context.Context) {
	ticker := time.NewTicker(s.config.StatusPublishInterval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-s.statusSignals:
			s.triggerStatusPublish()
		case <-ticker.C:
			s.triggerStatusPublish()
		}
	}
}

func (s *Service) ownerJanitor(ctx context.Context) {
	ticker := time.NewTicker(s.config.OwnerCleanupInterval)
	defer ticker.Stop()
	for {
		select {
		case <-ctx.Done():
			return
		case <-ticker.C:
			deleted := s.registry.DeleteExpired(s.config.OwnerLeaseTTL)
			if len(deleted) == 0 {
				continue
			}
			log.Printf("market-runtime owner lease cleanup removed %d owners", len(deleted))
			if err := s.reconcile(); err != nil {
				log.Printf("owner janitor reconcile failed: %T", err)
			}
			s.triggerStatusSignal()
		}
	}
}

func (s *Service) triggerStatusSignal() {
	select {
	case s.statusSignals <- struct{}{}:
	default:
	}
}

func (s *Service) triggerStatusPublish() {
	status := s.Status()
	if err := s.publisher.PublishStatus(context.Background(), status); err != nil {
		log.Printf("publish status: %T", err)
	}
}

func errorString(err error) string {
	if err == nil {
		return ""
	}
	return err.Error()
}
