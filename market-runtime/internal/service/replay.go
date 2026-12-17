package service

import (
	"context"
	"fmt"
	"sync"
	"sync/atomic"
	"time"

	"github.com/redis/go-redis/v9"
)

const (
	replayRetention = 4096
	replayQueueSize = 256
)

// Replay is optional. Slow storage sheds replay work first, never a live
// publication. Per-shard queues keep bulk traffic off the priority writer.
type replayWriter struct {
	queues  []chan redis.XAddArgs
	client  *redis.Client
	cancel  context.CancelFunc
	workers sync.WaitGroup
	dropped atomic.Uint64
}

func newReplayWriter(parent context.Context, publisher *redis.Client, shards int) *replayWriter {
	ctx, cancel := context.WithCancel(parent)
	opts := *publisher.Options()
	opts.PoolSize, opts.MinIdleConns, opts.MaxRetries = shards, 0, -1
	opts.ContextTimeoutEnabled = true
	w := &replayWriter{client: redis.NewClient(&opts), cancel: cancel, queues: make([]chan redis.XAddArgs, shards)}
	for i := range w.queues {
		queue := make(chan redis.XAddArgs, replayQueueSize)
		w.queues[i] = queue
		w.workers.Add(1)
		go w.run(ctx, queue)
	}
	return w
}

func (w *replayWriter) enqueue(tick NormalizedTick, payload []byte) {
	entry := redis.XAddArgs{
		Stream: fmt.Sprintf("market:ordered:%d", tick.ShardID),
		ID:     fmt.Sprintf("%s-%d", tick.FeedEpoch, tick.Sequence),
		MaxLen: replayRetention,
		Values: []interface{}{"tick", payload},
	}
	select {
	case w.queues[tick.ShardID-1] <- entry:
	default:
		w.dropped.Add(1)
	}
}

func (w *replayWriter) run(ctx context.Context, queue <-chan redis.XAddArgs) {
	defer w.workers.Done()
	for {
		select {
		case <-ctx.Done():
			return
		case entry := <-queue:
			writeCtx, cancel := context.WithTimeout(ctx, 500*time.Millisecond)
			err := w.client.XAdd(writeCtx, &entry).Err()
			cancel()
			if err != nil {
				w.dropped.Add(1)
			}
		}
	}
}

func (w *replayWriter) close() {
	w.cancel()
	w.workers.Wait()
	_ = w.client.Close()
}
