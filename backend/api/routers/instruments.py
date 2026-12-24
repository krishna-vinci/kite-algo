from fastapi import APIRouter

from backend.broker_api import broker_api


router = APIRouter(tags=["Instruments"])

router.add_api_route("/instruments/resolve", broker_api.instruments_resolve, methods=["POST"])
