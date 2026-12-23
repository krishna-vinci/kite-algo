package service

import (
	"context"
	"encoding/json"
	"fmt"
	"sync/atomic"
	"time"

	"github.com/redis/go-redis/v9"
)

const (
	statusKey           = "market:status"
	statusEventsChan    = "market:status:events"
	ticksChannel        = "market:ticks"
	orderUpdatesChannel = "market:order_updates"
)

type nonceStore interface {
	SetNX(context.Context, string, interface{}, time.Duration) *redis.BoolCmd
	Close() error
}

type RedisPublisher struct {
	replay     *replayWriter
	nonces     nonceStore
	client     *redis.Client
	tickKeyTTL time.Duration

	ticksPublished   atomic.Uint64
	lastTickUnixNano atomic.Int64
}

func NewRedisPublisher(redisURL string, tickKeyTTL time.Duration, signed bool) (*RedisPublisher, error) {
	options, err := redis.ParseURL(redisURL)
	if err != nil {
		return nil, err
	}
	p := &RedisPublisher{tickKeyTTL: tickKeyTTL}
	if signed {
		// Copy before NewClient initializes the publisher's options. A lost
		// SET reply must never trigger an automatic retry, while publication
		// keeps its normal retry policy.
		nonceOptions := *options
		nonceOptions.MaxRetries = -1
		nonceOptions.ContextTimeoutEnabled = true
		nonceOptions.DialTimeout = nonceTimeout
		nonceOptions.ReadTimeout = nonceTimeout
		nonceOptions.WriteTimeout = nonceTimeout
		nonceOptions.PoolTimeout = nonceTimeout
		nonceOptions.MinIdleConns = 0
		p.nonces = redis.NewClient(&nonceOptions)
	}
	p.client = redis.NewClient(options)
	return p, nil
}

func (p *RedisPublisher) Ping(ctx context.Context) error {
	return p.client.Ping(ctx).Err()
}

func (p *RedisPublisher) PublishTick(ctx context.Context, tick NormalizedTick) error {
	payload, err := json.Marshal(tick)
	if err != nil {
		return err
	}
	pipe := p.client.Pipeline()
	pipe.Set(ctx, fmt.Sprintf("market:tick:%d", tick.InstrumentToken), payload, p.tickKeyTTL)
	pipe.Publish(ctx, ticksChannel, payload)
	_, err = pipe.Exec(ctx)
	if p.replay != nil {
		p.replay.enqueue(tick, payload)
	}
	if err != nil {
		return err
	}
	p.ticksPublished.Add(1)
	p.lastTickUnixNano.Store(time.Now().UnixNano())
	return nil
}

// TickStats reports how many ticks were successfully published to the
// ``market:ticks`` channel and the wall-clock time of the latest one. Both are
// atomics, so callers need no lock.
func (p *RedisPublisher) TickStats() (uint64, time.Time) {
	var last time.Time
	if nano := p.lastTickUnixNano.Load(); nano != 0 {
		last = time.Unix(0, nano).UTC()
	}
	return p.ticksPublished.Load(), last
}

func (p *RedisPublisher) PublishOrderUpdate(ctx context.Context, update OrderUpdateEnvelope) error {
	payload, err := json.Marshal(update)
	if err != nil {
		return err
	}
	listeners, err := p.client.Publish(ctx, orderUpdatesChannel, payload).Result()
	if err == nil && listeners == 0 {
		return fmt.Errorf("order update had no Redis subscribers")
	}
	return err
}

func (p *RedisPublisher) PublishStatus(ctx context.Context, status RuntimeStatus) error {
	payload, err := json.Marshal(status)
	if err != nil {
		return err
	}
	pipe := p.client.Pipeline()
	pipe.Set(ctx, statusKey, payload, 0)
	pipe.Publish(ctx, statusEventsChan, payload)
	_, err = pipe.Exec(ctx)
	return err
}

func (p *RedisPublisher) Close() error {
	if p.replay != nil {
		p.replay.close()
	}
	if p.nonces != nil {
		_ = p.nonces.Close()
	}
	return p.client.Close()
}
