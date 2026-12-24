package service

import (
	"fmt"
	"sort"
	"sync"
)

type Allocation struct {
	ByShard     map[int]OwnerSubscriptions
	Assignments map[uint32]int
	Exhausted   bool
}

type ShardAllocator struct {
	mu          sync.Mutex
	softLimit   int
	maxShards   int
	assignments map[uint32]int
	// priorityShard is the shard id of the small priority connection (0 = disabled).
	// Bulk tokens use the remaining shards in order; a token is on exactly one shard.
	priorityShard int
	priorityLimit int
}

func NewShardAllocator(softLimit, maxShards int) *ShardAllocator {
	return &ShardAllocator{
		softLimit:   softLimit,
		maxShards:   maxShards,
		assignments: map[uint32]int{},
	}
}

// NewPriorityShardAllocator reserves one of the maxShards connections for priority tokens.
// With maxShards < 2 or a non-positive limit it behaves like NewShardAllocator.
func NewPriorityShardAllocator(softLimit, maxShards, priorityLimit int) *ShardAllocator {
	a := NewShardAllocator(softLimit, maxShards)
	if maxShards >= 2 && priorityLimit > 0 {
		a.priorityShard = PriorityShardID
		a.priorityLimit = priorityLimit
	}
	return a
}

// PriorityShardID is the shard (Kite connection) carrying index, position and protection ticks.
const PriorityShardID = 2

// Reconcile assigns every effective token to one shard. The optional priority set names
// tokens that belong on the priority shard (up to its limit; the overflow stays on bulk).
func (a *ShardAllocator) Reconcile(effective OwnerSubscriptions, priority ...map[uint32]struct{}) (Allocation, error) {
	a.mu.Lock()
	defer a.mu.Unlock()
	eligible := map[uint32]struct{}{}
	if a.priorityShard > 0 && len(priority) > 0 {
		candidates := make([]uint32, 0, len(priority[0]))
		for token := range priority[0] {
			if _, ok := effective[token]; ok {
				candidates = append(candidates, token)
			}
		}
		// Tokens already on the priority shard keep their place first, then ascending ids.
		sort.Slice(candidates, func(i, j int) bool {
			ci, cj := a.assignments[candidates[i]] == a.priorityShard, a.assignments[candidates[j]] == a.priorityShard
			if ci != cj {
				return ci
			}
			return candidates[i] < candidates[j]
		})
		for _, token := range candidates {
			if len(eligible) >= a.priorityLimit {
				break
			}
			eligible[token] = struct{}{}
		}
	}
	working := make(map[uint32]int, len(a.assignments))
	for token, shardID := range a.assignments {
		working[token] = shardID
	}

	for token, shardID := range working {
		if _, ok := effective[token]; !ok {
			delete(working, token)
			continue
		}
		_, wantsPriority := eligible[token]
		if wantsPriority != (a.priorityShard > 0 && shardID == a.priorityShard) {
			delete(working, token) // moves between the priority and bulk connections
		}
	}

	counts := map[int]int{}
	for token := range effective {
		if shardID, ok := working[token]; ok {
			counts[shardID]++
		}
	}

	unassigned := make([]uint32, 0)
	for token := range effective {
		if _, ok := working[token]; !ok {
			unassigned = append(unassigned, token)
		}
	}
	sort.Slice(unassigned, func(i, j int) bool { return unassigned[i] < unassigned[j] })

	for _, token := range unassigned {
		placed := false
		if _, ok := eligible[token]; ok {
			working[token] = a.priorityShard
			counts[a.priorityShard]++
			continue
		}
		for shardID := 1; shardID <= a.maxShards; shardID++ {
			if shardID == a.priorityShard {
				continue
			}
			if counts[shardID] < a.softLimit {
				working[token] = shardID
				counts[shardID]++
				placed = true
				break
			}
		}
		if !placed {
			return Allocation{Exhausted: true}, fmt.Errorf("soft shard capacity exhausted for token %d", token)
		}
	}

	byShard := map[int]OwnerSubscriptions{}
	for token, mode := range effective {
		shardID := working[token]
		if byShard[shardID] == nil {
			byShard[shardID] = OwnerSubscriptions{}
		}
		byShard[shardID][token] = mode
	}

	a.assignments = working
	assignments := make(map[uint32]int, len(a.assignments))
	for token, shardID := range a.assignments {
		assignments[token] = shardID
	}

	return Allocation{ByShard: byShard, Assignments: assignments}, nil
}
