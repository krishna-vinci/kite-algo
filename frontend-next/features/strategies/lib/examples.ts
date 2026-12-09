/**
 * Ready-made strategies offered on the New strategy page.
 *
 * The code is a copy of the tested file under `examples/hosted_platform/`;
 * `examples.test.ts` fails if the two ever differ.
 */

export type StrategyExample = {
  id: string;
  name: string;
  title: string;
  summary: string;
  source: string;
  schema: Record<string, unknown>;
  params: Record<string, unknown>;
  /** How it is meant to run: once a day, then stop. */
  jobKind: string;
  maxDuration: string;
  progressDeadline: string;
  atTime: string;
};

export const NIFTY_TREND: StrategyExample = {
  id: "nifty_trend",
  name: "Nifty trend",
  title: "Nifty trend, delivery",
  summary:
    "Looks once a day. Holds a Nifty fund while Nifty is above its 50-day average, and holds cash when it is below.",
  source: "\"\"\"Hold one delivery instrument, or nothing. Run once per market day.\n\nsignal \"trend\":     hold while the index closed above its moving average.\nsignal \"alternate\": buy one day, sell on the next run. Used to prove the app.\n\nThe strategy reads only its own attributed book, so units the owner already\nholds are never counted or sold. A date key allows at most one order per day.\n\"\"\"\n\nimport time\nfrom datetime import datetime, timedelta, timezone\n\nIST = timezone(timedelta(hours=5, minutes=30))\nFINISHED = {\"executed\", \"refused\", \"rejected\", \"dispatch_unresolved\"}\n\n\ndef ema(closes, period):\n    value = sum(closes[:period]) / period\n    for close in closes[period:]:\n        value += (close - value) * 2 / (period + 1)\n    return value\n\n\ndef trend_is_up(candles, today, period):\n    \"\"\"Use completed sessions only. Returns None when the history is unusable.\"\"\"\n    rows = []\n    for row in candles:\n        day = datetime.fromisoformat(str(row[\"ts\"]).replace(\"Z\", \"+00:00\"))\n        day = (day.astimezone(IST) if day.tzinfo else day).date()\n        if day < today and row.get(\"is_complete\", True):\n            rows.append((day, float(row[\"close\"])))\n    rows.sort()\n    if len(rows) < period * 3 or (today - rows[-1][0]).days > 5:\n        return None\n    closes = [close for _day, close in rows]\n    return closes[-1] > ema(closes, period)\n\n\ndef target_quantity(params, held, quantity, today, candles):\n    final_date = params.get(\"final_date\")\n    if final_date and today.isoformat() >= final_date:\n        return 0\n    if params.get(\"signal\", \"trend\") == \"alternate\":\n        return 0 if held else quantity\n    up = trend_is_up(candles, today, int(params.get(\"period\") or 50))\n    return None if up is None else quantity if up else 0\n\n\ndef own_book(ctx, symbol):\n    \"\"\"(quantity, settled). Unknown coverage or pending work is not settled.\"\"\"\n    work = ctx.run.owned_work()\n    quantity = sum(int(row.get(\"net_quantity\") or 0) for row in work.get(\"positions\") or []\n                   if str(row.get(\"tradingsymbol\") or \"\").upper() == symbol)\n    return quantity, work.get(\"coverage\") == \"known\" and not work.get(\"pending\")\n\n\ndef wait_for(ctx, check, note, seconds):\n    deadline = time.monotonic() + seconds\n    while time.monotonic() < deadline:\n        result = check()\n        if result:\n            return result\n        ctx.progress(note)\n        time.sleep(3)\n    return None\n\n\ndef say(text):\n    print(f\"[nifty-trend] {text}\", flush=True)\n\n\ndef main(ctx):\n    params = dict(ctx.params or {})\n    symbol = str(params[\"symbol\"]).upper()\n    quantity = int(params[\"quantity\"])\n    today = datetime.now(IST).date()\n    identity = ctx.run.attribution()\n    if not identity.get(\"attributed\"):\n        say(\"stopped: this run is not linked to a strategy\")\n        return 1\n\n    held, settled = own_book(ctx, symbol)\n    if not settled:\n        say(\"no order: the strategy's own position is not known or an order is pending\")\n        return 1\n    candles = []\n    target = target_quantity(params, held, quantity, today, candles)\n    if target is None:\n        index = str(params.get(\"index\") or \"NSE:NIFTY 50\")\n        history = ctx.client.get_historical_candles(index, timeframe=\"day\", lookback_days=600, passthrough=True)\n        candles = history.get(\"candles\") or []\n        target = target_quantity(params, held, quantity, today, candles)\n    if target is None:\n        say(\"no order: the index history is missing or old\")\n        return 0\n    if target == held:\n        say(f\"no order needed: holding {held}\")\n        return 0\n\n    coordinate = f\"NSE:{symbol}\"\n    resolved = ctx.client.resolve_ticker(coordinate)\n    instrument = dict(resolved.get(\"instrument\") or resolved)\n    quotes = ctx.client.get_quotes([coordinate], mode=\"quote\") if target > held else {}\n    rows = quotes.get(\"quotes\") or quotes.get(\"data\") or []\n    price = next((row.get(\"last_price\") or row.get(\"ltp\") for row in rows\n                  if str(row.get(\"tradingsymbol\") or row.get(\"symbol\") or \"\").split(\":\")[-1].upper() == symbol), None)\n    if str(instrument.get(\"tradingsymbol\") or \"\").upper() != symbol or (target > held and not price):\n        say(\"no order: the instrument or its price is unavailable\")\n        return 0\n\n    say(f\"holding {held}, target {target}, price {price}\")\n    key = f\"nifty-trend-{identity['strategy_id']}-{today}{params.get('run_key') or ''}\"\n    # A scheduled run must answer the occurrence it was started for.\n    occurrence = ctx.occurrence or {}\n    submitted = ctx.run.submit_and_request_execution(\n        {\n            \"evaluation_id\": occurrence.get(\"evaluation_id\") or key,\n            \"evaluation_kind\": occurrence.get(\"evaluation_kind\") or \"run_now\",\n            \"strategy_id\": identity[\"strategy_id\"],\n            \"strategy_run_id\": ctx.run_id,\n            \"account_scope\": identity[\"account_id\"],\n            \"target_kind\": \"single_instrument\",\n            \"payload\": {\n                \"instrument_token\": int(instrument[\"instrument_token\"]),\n                \"exchange\": \"NSE\",\n                \"tradingsymbol\": symbol,\n                \"product\": \"CNC\",\n                \"target_quantity\": target,\n                \"reference_price\": float(price) if price else None,\n            },\n        },\n        idempotency_key=key,\n    )\n    request_id = str((submitted.get(\"execution_request\") or {}).get(\"request_id\") or \"\")\n    if not request_id:\n        say(f\"no order: the app refused the plan: {submitted.get('refusal') or submitted}\")\n        return 0\n\n    def finished():\n        row = ctx.run.execution_request(request_id)\n        return row if row.get(\"status\") in FINISHED else None\n\n    final = wait_for(ctx, finished, \"waiting for the order decision\", 120) or {\"status\": \"timeout\"}\n    if final[\"status\"] in {\"refused\", \"rejected\"}:\n        say(f\"no order: refused with {final.get('refusal_code')}\")\n        return 0\n    if final[\"status\"] != \"executed\" or not wait_for(\n        ctx, lambda: own_book(ctx, symbol) == (target, True), \"waiting for the fill\", 240\n    ):\n        say(f\"NEEDS CHECKING: request {request_id} is {final['status']} and the position is not {target}\")\n        return 2\n    say(f\"done: holding {target}\")\n    return 0\n",
  schema: {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Nifty trend (delivery)",
    "type": "object",
    "additionalProperties": false,
    "required": [
      "symbol",
      "quantity"
    ],
    "properties": {
      "symbol": {
        "type": "string",
        "minLength": 1,
        "description": "NSE share or fund to hold, for example NIFTYBEES."
      },
      "quantity": {
        "type": "integer",
        "minimum": 1,
        "description": "Units to hold when the signal is on."
      },
      "signal": {
        "type": "string",
        "enum": [
          "trend",
          "alternate"
        ],
        "default": "trend",
        "description": "trend: hold above the moving average. alternate: buy one run, sell the next."
      },
      "index": {
        "type": "string",
        "default": "NSE:NIFTY 50",
        "description": "Index used by the trend signal."
      },
      "period": {
        "type": "integer",
        "minimum": 5,
        "maximum": 100,
        "default": 50,
        "description": "Moving-average length in market days."
      },
      "final_date": {
        "type": "string",
        "format": "date",
        "description": "From this date the strategy only sells."
      },
      "run_key": {
        "type": "string",
        "maxLength": 20,
        "description": "Testing only: allows another run on the same day."
      }
    }
  },
  params: { symbol: "NIFTYBEES", quantity: 1 },
  jobKind: "finite",
  maxDuration: "900",
  progressDeadline: "300",
  atTime: "09:30",
};

export const OPTIONS_READY_MADE: StrategyExample = {
  "id": "options_ready_made",
  "name": "Ready-made options",
  "title": "Ready-made options, paper",
  "summary": "Selects strikes from the current chain, with an app-enforced stop and optional target.",
  "source": "\"\"\"Run once per evaluation on paper. Enter one structure per expiry and close it near expiry.\"\"\"\n\nimport time\nfrom datetime import date, datetime, timedelta, timezone\n\nIST = timezone(timedelta(hours=5, minutes=30))\nCLOSED = {\"exited\", \"settled\"}\nFINISHED = {\"executed\", \"refused\", \"rejected\", \"dispatch_unresolved\"}\n\n\ndef say(message):\n    print(f\"[options-ready-made] {message}\", flush=True)\n\n\ndef expiry_for(run):\n    expiries = {leg[\"expiry_key\"] for leg in run[\"legs\"]}\n    expiry, = expiries\n    return date.fromisoformat(expiry)\n\n\ndef closing_payload(ctx, run, expiry):\n    legs = []\n    for leg in run[\"legs\"]:\n        exchange, symbol = leg[\"exchange\"], leg[\"tradingsymbol\"]\n        resolved = ctx.client.resolve_ticker(f\"{exchange}:{symbol}\")\n        instrument = resolved.get(\"instrument\") or resolved\n        quantity, remainder = divmod(int(leg[\"quantity\"]), int(leg[\"lot_size\"]))\n        if remainder or not quantity or instrument.get(\"tradingsymbol\") != symbol:\n            raise ValueError(f\"Cannot size the close for {symbol}\")\n        legs.append({\n            \"exchange\": exchange,\n            \"tradingsymbol\": symbol,\n            \"instrument_token\": int(instrument[\"instrument_token\"]),\n            \"side\": \"BUY\" if leg[\"transaction_type\"] == \"SELL\" else \"SELL\",\n            \"ratio\": quantity,\n        })\n    return {\n        \"phase\": \"exit\",\n        \"option_run_id\": run[\"option_run_id\"],\n        \"underlying\": run[\"underlying\"],\n        \"expiry\": expiry.isoformat(),\n        \"product\": run[\"product\"],\n        \"legs\": legs,\n    }\n\n\ndef main(ctx):\n    if ctx.execution_mode != \"paper\":\n        say(\"Start this example in paper mode.\")\n        return 1\n    identity = ctx.run.attribution()\n    if not identity.get(\"attributed\"):\n        say(\"This run has no strategy binding.\")\n        return 1\n\n    params = dict(ctx.params or {})\n    exit_days = int(params.pop(\"exit_days_before_expiry\", 1))\n    today = datetime.now(IST).date()\n    work = ctx.run.owned_work()\n    if (work.get(\"option_runs_coverage\") or {}).get(\"coverage\") != \"known\" or work.get(\"pending\"):\n        say(\"The strategy's option book is unreadable or has pending work.\")\n        return 1\n\n    active = [row for row in work.get(\"option_runs\") or [] if row.get(\"status\") not in CLOSED]\n    if active:\n        if len(active) != 1 or active[0].get(\"status\") != \"entered\":\n            say(\"The option run has unsettled work.\")\n            return 0\n        held = active[0]\n        expiry = expiry_for(held)\n        if (expiry - today).days > exit_days:\n            say(f\"Holding the protected structure through the next evaluation. Expiry {expiry}.\")\n            return 0\n        payload = closing_payload(ctx, held, expiry)\n    else:\n        if work.get(\"coverage\") != \"known\" or any(\n            row.get(\"net_quantity\") for row in work.get(\"positions\") or []\n        ):\n            say(\"The strategy's positions must be known and flat before entry.\")\n            return 1\n        preview = ctx.client.options.preview_strategy(params)\n        if (date.fromisoformat(preview[\"expiry\"]) - today).days <= exit_days:\n            say(\"The chosen expiry is already within the exit window.\")\n            return 0\n        if any(row.get(\"expiry\") == preview[\"expiry\"] for row in work.get(\"option_runs\") or []):\n            say(f\"Already traded expiry {preview['expiry']}. Waiting for the next one.\")\n            return 0\n        payload = preview[\"payload\"]\n\n    occurrence = ctx.occurrence or {}\n    evaluation_id = occurrence.get(\"evaluation_id\") or f\"options-ready-made-{ctx.run_id}\"\n    submitted = ctx.run.submit_and_request_execution(\n        {\n            \"evaluation_id\": evaluation_id,\n            \"evaluation_kind\": occurrence.get(\"evaluation_kind\") or \"run_now\",\n            \"strategy_id\": identity[\"strategy_id\"],\n            \"strategy_run_id\": ctx.run_id,\n            \"account_scope\": identity[\"account_id\"],\n            \"target_kind\": \"option_structure\",\n            \"payload\": payload,\n        },\n        idempotency_key=evaluation_id,\n    )\n    request_id = (submitted.get(\"execution_request\") or {}).get(\"request_id\")\n    if not request_id:\n        say(f\"Plan refused: {submitted.get('refusal') or submitted}\")\n        return 1\n\n    deadline = time.monotonic() + 120\n    while time.monotonic() < deadline:\n        outcome = ctx.run.execution_request(request_id)\n        status = outcome.get(\"status\")\n        if status in FINISHED:\n            say(f\"Request {request_id}: {status}. {outcome.get('refusal_code') or ''}\")\n            return 0 if status == \"executed\" else 1\n        ctx.progress(f\"Waiting for paper request {request_id}\")\n        time.sleep(2)\n    say(f\"Request {request_id} still needs checking.\")\n    return 2\n",
  "schema": {
    "$schema": "https://json-schema.org/draft/2020-12/schema",
    "title": "Ready-made options",
    "type": "object",
    "additionalProperties": false,
    "required": [
      "structure"
    ],
    "properties": {
      "structure": {
        "type": "string",
        "enum": [
          "long_straddle",
          "short_straddle",
          "long_strangle",
          "short_strangle",
          "iron_condor",
          "bull_call_spread",
          "bear_put_spread",
          "buy_call",
          "buy_put"
        ]
      },
      "underlying": {
        "type": "string",
        "minLength": 1,
        "default": "NIFTY"
      },
      "expiry": {
        "type": "string",
        "minLength": 1,
        "default": "nearest",
        "description": "Use nearest, current_week, next_week, current_month, next_month, or YYYY-MM-DD."
      },
      "distance_strikes": {
        "type": "integer",
        "minimum": 0,
        "description": "Number of strikes away from ATM. Straddles use ATM. Use this or delta."
      },
      "delta": {
        "type": "number",
        "exclusiveMinimum": 0,
        "exclusiveMaximum": 1,
        "description": "Absolute delta of the selected contract. Use this or strike distance."
      },
      "wing_width": {
        "type": "integer",
        "minimum": 1,
        "default": 2,
        "description": "Number of strikes farther out for each condor or spread wing."
      },
      "lots": {
        "type": "integer",
        "minimum": 1,
        "default": 1
      },
      "stop_inr": {
        "type": "number",
        "minimum": 0.01,
        "description": "Maximum MTM loss in rupees to trigger an exit. Defaults from the quoted premium."
      },
      "target_inr": {
        "type": "number",
        "minimum": 0.01,
        "description": "MTM profit in rupees to trigger an exit."
      },
      "exit_days_before_expiry": {
        "type": "integer",
        "minimum": 0,
        "default": 1,
        "description": "Close on a scheduled evaluation within this many calendar days of expiry."
      }
    },
    "allOf": [
      {
        "not": {
          "required": [
            "distance_strikes",
            "delta"
          ]
        }
      },
      {
        "if": {
          "properties": {
            "structure": {
              "enum": [
                "long_straddle",
                "short_straddle"
              ]
            }
          }
        },
        "then": {
          "not": {
            "required": [
              "delta"
            ]
          },
          "properties": {
            "distance_strikes": {
              "const": 0
            }
          }
        }
      }
    ]
  },
  "params": {
    "structure": "iron_condor"
  },
  "jobKind": "finite",
  "maxDuration": "180",
  "progressDeadline": "60",
  "atTime": "10:00"
};
