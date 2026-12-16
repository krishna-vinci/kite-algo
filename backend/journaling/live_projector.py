from __future__ import annotations

import logging
from datetime import datetime
from decimal import Decimal
from typing import Any, Dict, Optional

from backend.execution_accounting.contracts import ChargesStatus, ExecutionCostContract, signed_cash_flow

from .models import JournalExecutionFact, SourceType
from .repository import JournalRepository
from .service import JournalService


logger = logging.getLogger(__name__)


def _parse_fill_timestamp(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _decimal(value: Any) -> Decimal:
    return Decimal(str(value or "0"))


def _cost_contract(value: Any) -> ExecutionCostContract:
    if isinstance(value, ExecutionCostContract):
        return value
    if isinstance(value, dict) and value:
        return ExecutionCostContract.model_validate(value)
    return ExecutionCostContract(charges_status=ChargesStatus.UNAVAILABLE)


def resolve_external_fill_run(*, repository: JournalRepository, fill: Dict[str, Any]) -> Dict[str, str]:
    """Every untagged fill is broker-imported truth, never a guessed strategy exit.

    This used to attach an untagged reducing fill to the *only* matching open run
    — a unique-candidate heuristic. That rule is deliberately gone: "exactly one
    open run happens to hold this instrument" is not evidence of ownership, and
    guessing here silently credits (or debits) a strategy with a human's trade.
    An untagged fill is unattributed; it becomes manual/imported exposure and is
    surfaced by reconciliation, where the account owner can reclassify it with an
    audited, append-only adjustment (R3 §17).
    """
    _ = (repository, fill)
    return {"resolution": "broker_import", "run_id": ""}


class LiveJournalProjector:
    def __init__(self, repository: Optional[JournalRepository] = None, journal_service: Optional[JournalService] = None) -> None:
        self.repository = repository or JournalRepository()
        self.journal_service = journal_service or JournalService(repository=self.repository)

    def project(self, *, batch_size: int = 100) -> Dict[str, int]:
        projected = 0
        imported = 0
        external_exit = 0
        for fill in self.repository.list_unprojected_live_fills(batch_size=batch_size):
            intent = self.repository.find_live_order_intent(account_id=str(fill["account_id"]), order_id=str(fill["order_id"]))
            correction = fill.pop("reassignment", None)
            original_contract = (intent or {}).get("cost_contract_json")
            if correction:
                intent = {
                    "account_id": fill["account_id"], "strategy_run_id": correction["to_worker_run_id"],
                    "cost_contract_json": original_contract,
                }
            if not intent and fill.get("owner_run_id"):
                intent = {"account_id": fill["account_id"], "strategy_run_id": fill["owner_run_id"]}
            resolution = "audited_reassignment" if correction else "live_intent"
            if intent:
                run_id = self.repository.ensure_live_strategy_run_for_intent(intent=intent)
                source_type = SourceType.LIVE_FILL
                contract = _cost_contract(intent.get("cost_contract_json"))
                projected += 1
            else:
                # Untagged: imported broker activity, never a guessed strategy exit.
                resolved = resolve_external_fill_run(repository=self.repository, fill=fill)
                run_id = self.repository.ensure_imported_broker_run(account_id=str(fill["account_id"]))
                source_type = SourceType.BROKER_IMPORT
                contract = _cost_contract(None)
                resolution = resolved["resolution"]
                imported += 1

            fees = contract.brokerage + contract.exchange_txn_charge
            taxes = contract.stt + contract.stamp_duty + contract.sebi_charge + contract.gst
            price = _decimal(fill["price"])
            quantity = int(fill["quantity"])
            side = str(fill["transaction_type"])
            source_key = f"{fill['account_id']}:{fill['trade_id']}"
            cost_contract_payload = contract.model_dump(mode="json")

            self.repository.insert_execution_fact(
                JournalExecutionFact(
                    run_id=run_id,
                    source_type=source_type,
                    source_fact_key=source_key,
                    order_id=str(fill["order_id"]),
                    trade_id=str(fill["trade_id"]),
                    fill_timestamp=_parse_fill_timestamp(fill["fill_timestamp"]),
                    side=side,
                    quantity=quantity,
                    price=price,
                    gross_cash_flow=signed_cash_flow(side=side, price=price, quantity=quantity),
                    fees_amount=fees,
                    taxes_amount=taxes,
                    brokerage=contract.brokerage,
                    exchange_txn_charge=contract.exchange_txn_charge,
                    stt=contract.stt,
                    stamp_duty=contract.stamp_duty,
                    sebi_charge=contract.sebi_charge,
                    gst=contract.gst,
                    margin_required=contract.margin_required,
                    charges_status=str(contract.charges_status.value),
                    payload={"broker_fill": fill, "cost_contract": cost_contract_payload, "resolution": resolution},
                )
            )
            try:
                attribution: Dict[str, Any] = dict(intent.get("attribution_json") or {}) if intent else {}
                if fill.get("product") is not None:
                    attribution.setdefault("product", fill.get("product"))
                if fill.get("instrument_token") is not None:
                    attribution.setdefault("instrument_token", fill.get("instrument_token"))
                strategy_run_id = (intent or {}).get("strategy_run_id") or attribution.get("strategy_run_id")
                external_run_id = str(strategy_run_id or run_id)
                self.journal_service.record_v2_execution_fill(
                    mode="live",
                    account_scope=str(fill.get("account_id") or ""),
                    source_system=str(attribution.get("source_system") or attribution.get("source") or "live_projector"),
                    external_run_id=external_run_id,
                    source_type=source_type,
                    source_fact_key=source_key,
                    side=side,
                    quantity=quantity,
                    price=price,
                    fill_timestamp=_parse_fill_timestamp(fill["fill_timestamp"]),
                    gross_cash_flow=signed_cash_flow(side=side, price=price, quantity=quantity),
                    fees_amount=fees,
                    taxes_amount=taxes,
                    slippage_amount=Decimal("0"),
                    cost_contract=contract,
                    run_id=str(run_id),
                    order_id=str(fill["order_id"]),
                    trade_id=str(fill["trade_id"]),
                    attribution=attribution,
                    payload={"broker_fill": fill, "cost_contract": cost_contract_payload, "resolution": resolution},
                )
            except Exception:
                logger.warning("Could not project live fill %s to the Journal", source_key, exc_info=True)
            if resolution == "external_exit":
                self.repository.mark_run_externally_closed_if_flat(run_id=run_id)
        self.repository.repair_fill_episodes()
        return {"projected": projected, "imported": imported, "external_exit": external_exit}
