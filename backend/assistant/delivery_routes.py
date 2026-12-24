"""Signed-in delivery settings and inbox. Only server-saved previews can be confirmed."""

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field

from backend.assistant import delivery, store


class Confirmation(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preview_id: str = Field(pattern="^[0-9a-f]{32}$")


class Read(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    event_id: str = Field(pattern="^[0-9a-f]{32}$")
    revision: int = Field(ge=1, le=2_000_000_000)


def build_router(active, factory):
    router = APIRouter(prefix="/delivery")

    def owner(user=Depends(active)):
        if not delivery.enabled():
            raise HTTPException(404)
        return user

    @router.get("")
    def listing(user=Depends(owner), db=Depends(factory)):
        return delivery.listing(db, user, store.now())

    @router.post("/preview")
    def preview(body: delivery.Settings, user=Depends(owner), db=Depends(factory)):
        try:
            return delivery.preview(db, user, body, store.now())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @router.post("/confirm")
    def confirm(body: Confirmation, user=Depends(owner), db=Depends(factory)):
        try:
            return delivery.confirm(db, user, body.preview_id, store.now())
        except delivery.Stale:
            raise HTTPException(
                409, "The preview expired or the settings changed. Preview again."
            ) from None

    @router.post("/read")
    def read(body: Read, user=Depends(owner), db=Depends(factory)):
        if not delivery.mark_read(db, user, body.event_id, body.revision):
            raise HTTPException(404)
        return Response(status_code=204)

    @router.delete("")
    def disable(user=Depends(owner), db=Depends(factory)):
        delivery.disable(db, user)
        return Response(status_code=204)

    return router
