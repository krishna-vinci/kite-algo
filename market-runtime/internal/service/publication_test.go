package service

import (
	"context"
	"encoding/json"
	"errors"
	"testing"
	"time"

	"github.com/redis/go-redis/v9"
	kite "github.com/zerodha/gokiteconnect/v4"
)

// Substitute Redis replies at the client boundary, without a socket or broker.
type publicationHook struct {
	publish redis.ProcessHook
}

func (h publicationHook) DialHook(next redis.DialHook) redis.DialHook     { return next }
func (h publicationHook) ProcessHook(redis.ProcessHook) redis.ProcessHook { return h.publish }
func (h publicationHook) ProcessPipelineHook(next redis.ProcessPipelineHook) redis.ProcessPipelineHook {
	return next
}

func testPublisher(t *testing.T, h publicationHook) *RedisPublisher {
	t.Helper()
	p, err := NewRedisPublisher("redis://localhost:1", time.Minute, false)
	if err != nil {
		t.Fatal(err)
	}
	p.client.AddHook(h)
	t.Cleanup(func() { p.Close() })
	return p
}

func TestConcurrentOrderCopySurvivesFailedPublish(t *testing.T) {
	started, release, done := make(chan struct{}), make(chan struct{}), make(chan struct{})
	var shards []int
	s := &Service{publisher: testPublisher(t, publicationHook{publish: func(_ context.Context, cmd redis.Cmder) error {
		var update struct {
			ShardID int `json:"shard_id"`
		}
		if err := json.Unmarshal(cmd.Args()[2].([]byte), &update); err != nil {
			t.Error(err)
		}
		shards = append(shards, update.ShardID)
		if len(shards) == 1 {
			close(started)
			<-release
			return context.DeadlineExceeded
		}
		cmd.(*redis.IntCmd).SetVal(1)
		return nil
	}})}
	order := kite.Order{OrderID: "fixture", Status: "OPEN"}
	go func() { defer close(done); s.handleOrderUpdate(order, 1) }()
	<-started
	s.handleOrderUpdate(order, 2)
	close(release)
	<-done
	s.handleOrderUpdate(order, 3)
	if len(shards) != 2 || shards[0] != 1 || shards[1] != 2 {
		t.Fatalf("published by %v", shards)
	}
	order.Price = 150
	s.handleOrderUpdate(order, 1)
	if len(shards) != 3 {
		t.Fatal("suppressed a same-time modification")
	}
}

func TestOrderUpdateOnlyDeduplicatesAfterSuccess(t *testing.T) {
	calls := 0
	s := &Service{publisher: testPublisher(t, publicationHook{publish: func(_ context.Context, cmd redis.Cmder) error {
		calls++
		if calls == 1 {
			return errors.New("connection unavailable")
		}
		if calls > 2 {
			cmd.(*redis.IntCmd).SetVal(1)
		}
		return nil
	}})}
	for i := 0; i < 4; i++ {
		s.handleOrderUpdate(kite.Order{OrderID: "fixture", Status: "COMPLETE"}, 1)
	}
	if calls != 3 {
		t.Fatalf("failure, zero subscribers, success then duplicate: %d publishes", calls)
	}
}
