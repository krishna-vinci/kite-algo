# Strategy → Setup → Run: design (16 Dec 2026, for owner approval)

Owner: "the name we give a strategy isn't the strategy name. A straddle (NIFTY or BANKNIFTY) with a time exit, an index
stop, or indicator entry should all link to Straddle, so the journal is good. The strategies page has misleading content
and too many words." Facts: documents/research/strategy-setup-run-map-2026-12-16.md.

## Model

| Level | Meaning | Today | Example |
|---|---|---|---|
| **Strategy** | The idea. Named by the owner once. | missing | Short Straddle |
| **Setup** | One configured way to run it: underlying, entry trigger, exits, size, schedule, real/practice. | `hosted_strategies` + `strategies` (same id) | Straddle · NIFTY · 09:20 · time exit 15:10 |
| **Run** | One trade, entry to exit. | `option_run_states` / code position episode (journal v3 trade) | 16 Dec 09:20–15:10, +₹412, exit: time |

## Data change (additive, online)
- New table `strategy_ideas(id, owner_id, name, kind code|options, structure, underlying NULL, notes, status, created_at,
  updated_at)`, `UNIQUE(owner_id, name)`.
- `strategies.idea_id` nullable FK → backfill → NOT NULL. Setup ids, bindings, projections, option runs, journal ids,
  `template_key` stay exactly as they are; idea rollups are joins.
- Backfill: builder setups grouped by (structure, underlying-agnostic) → "Bull Call Spread", "Iron Condor"; code setups by
  source hash + name; ambiguous → own idea. Owner can rename/merge ideas later.

## Builder flow
- Launch asks **Strategy**: pick existing (default: last used for this structure) or "New strategy" (name prefilled from
  structure, e.g. "Short Straddle").
- **Setup**: reuse an existing setup when underlying + entry + exits + size match (a new Run on it), else create one named
  by its differences ("NIFTY · time exit 15:10"). No more one strategy per trade.
- Code composer: same two pickers.

## Pages (few words)
- **Strategies**: one row per strategy: name · setups · open runs · P&L today · total · win rate · state dot. Tabs: Active
  / All / Archived. No sentences.
- **Strategy**: setups as rows: underlying · entry · exits · mode · P&L · win rate · open run or next run; one
  performance strip for the strategy (all setups); compare setups table.
- **Setup**: open run (legs, exit rules with distances, Exit now / Edit exits), run history, Edit setup, Pause.
- **Run**: drawer from anywhere (journal, setup, dock).
- Dock: one row per open run with strategy · setup label.
- Text rules: state = one word; outcome = "Target +₹331"; explanations behind ⓘ; raw codes only in the run drawer.

## Journal and analytics
- Every trade carries strategy + setup. Day view groups by strategy. Analytics `group=idea` (new) next to template.
- Performance at all three levels: strategy (all setups), setup, run.

## Order (after approval)
1. Backend: table + FK + backfill + overview/journal/analytics/performance by idea (Codex/DeepSeek). 2. Builder + composer
pickers (Sonnet). 3. Pages (Sonnet, from an approved mock). 4. Release; rename/merge ideas in the UI.
