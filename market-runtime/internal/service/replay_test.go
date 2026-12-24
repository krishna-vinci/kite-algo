package service

import (
	"testing"

	"github.com/redis/go-redis/v9"
)

func TestReplayQueueOverflowIsBoundedAndShardLocal(t *testing.T) {
	w := &replayWriter{queues: []chan redis.XAddArgs{make(chan redis.XAddArgs, 1), make(chan redis.XAddArgs, 1)}}
	tick := NormalizedTick{ShardID: 1, FeedEpoch: "123", Sequence: 4}
	w.enqueue(tick, []byte("a"))
	tick.Sequence++
	w.enqueue(tick, []byte("b"))
	tick.ShardID = 2
	w.enqueue(tick, []byte("c"))
	if len(w.queues[0]) != 1 || len(w.queues[1]) != 1 || w.dropped.Load() != 1 {
		t.Fatal("overflow must not evict the oldest entry or block the priority shard")
	}
	first, priority := <-w.queues[0], <-w.queues[1]
	if first.Stream != "market:ordered:1" || first.ID != "123-4" || priority.Stream != "market:ordered:2" ||
		priority.ID != "123-5" || first.MaxLen != 4096 || first.Approx {
		t.Fatalf("unexpected replay writes: %+v %+v", first, priority)
	}
}
