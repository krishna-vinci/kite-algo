"""Bounded parameter grids and walk-forward splits. Every trial is recorded."""
from __future__ import annotations

from itertools import product

from .runner import backtest


def _combinations(grid, base, max_trials):
    if not grid or not all(isinstance(v, (list, tuple)) and v for v in grid.values()):
        raise ValueError("grid needs a non-empty list of values per parameter")
    count = 1
    for values in grid.values():
        count *= len(values)
    if count > max_trials:
        raise ValueError(f"{count} trials exceed max_trials={max_trials}")
    return [{**(base or {}), **dict(zip(grid, values))} for values in product(*grid.values())]


def _score(result):
    metrics = result["metrics"]
    return metrics["gross_return"] if result["gross_only"] else metrics["net_return"]


def _trial(result):
    return dict(params=result["reproducibility"]["params"], score=_score(result),
                max_drawdown=result["metrics"]["max_drawdown"],
                start=result["sessions"][0], end=result["sessions"][-1])


def grid_search(rows, targets, grid, *, params=None, max_trials=50, **kwargs):
    """Run every combination in order. Reports trials; does not claim out-of-sample skill."""
    rows = list(rows)
    trials = [_trial(backtest(rows, targets, params=p, **kwargs))
              for p in _combinations(grid, params, max_trials)]
    return dict(trials=trials, trial_count=len(trials), best=max(trials, key=lambda t: t["score"]),
                score_basis="gross_return" if kwargs.get("fees") is None else "net_return",
                warning="In-sample selection: the best trial is biased upward.")


def walk_forward(rows, targets, grid, *, train, test, params=None, max_trials=50,
                 used_holdouts=(), **kwargs):
    """Select on ``train`` sessions, evaluate on the next ``test`` sessions, then roll by ``test``.

    Each window starts with fresh capital and state; earlier rows are warm-up only.
    ``used_holdouts`` is [(start, end), ...] already inspected by the researcher.
    """
    if type(train) is not int or type(test) is not int or train < 2 or test < 2:
        raise ValueError("train and test must each be at least 2 sessions")
    if "start" in kwargs:
        raise ValueError("walk_forward sets start itself")
    rows = list(rows)
    combinations = _combinations(grid, params, max_trials)
    sessions = sorted({row["session"] for row in rows})
    folds, total = [], 0
    for begin in range(0, len(sessions) - train - test + 1, test):
        learn, hold = sessions[begin:begin + train], sessions[begin + train:begin + train + test]
        history = [row for row in rows if row["session"] <= learn[-1]]
        trials = [_trial(backtest(history, targets, params=p, start=learn[0], **kwargs))
                  for p in combinations]
        chosen = max(trials, key=lambda t: t["score"])["params"]
        outcome = backtest([row for row in rows if row["session"] <= hold[-1]], targets,
                           params=chosen, start=hold[0], **kwargs)
        total += len(trials) + 1
        folds.append(dict(
            train=[learn[0], learn[-1]], trials=trials, test=_trial(outcome),
            contaminated=any(a <= hold[-1] and hold[0] <= b for a, b in used_holdouts),
        ))
    if not folds:
        raise ValueError("Not enough sessions for one train and test window")
    return dict(folds=folds, trial_count=total,
                contaminated=any(fold["contaminated"] for fold in folds),
                score_basis="gross_return" if kwargs.get("fees") is None else "net_return")
