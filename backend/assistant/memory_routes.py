"""Local approvals only. No chat tool can mutate these records."""

import asyncio
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from backend.assistant import memory_learning as learning


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    text: str = Field(min_length=1, max_length=500)
    approved: bool


class New(Edit):
    kind: Literal["lesson", "principle"]
    scope: str = Field(default="ALL", min_length=1, max_length=80)
    source_id: str | None = Field(default=None, max_length=160)


def build_router(memory_owner, factory):
    router = APIRouter(prefix="/memory")

    @router.get("")
    def listing(user=Depends(memory_owner), db=Depends(factory)):
        return learning.listing(db, user)

    @router.post("")
    async def save(body: New, user=Depends(memory_owner), db=Depends(factory)):
        if not body.approved:
            raise HTTPException(422, "Confirm before saving")
        return await learning.change(db, user, "save", None, body)

    @router.post("/reflect")
    async def reflect(user=Depends(memory_owner), db=Depends(factory)):
        await learning.run_once(db, user, learning.reflect, interactive=True)
        return await asyncio.to_thread(learning.listing, db, user)

    @router.post("/{ident}/{action}")
    async def change(
        ident: str,
        action: Literal["approve", "reject", "edit", "revoke", "forget"],
        body: dict,
        user=Depends(memory_owner),
        db=Depends(factory),
    ):
        try:
            values = None
            if action == "edit":
                values = Edit.model_validate(body)
                if not values.approved:
                    raise HTTPException(422, "Confirm changes before saving")
            elif body:
                raise HTTPException(422, "Unexpected fields")
            return await learning.change(db, user, action, ident, values)
        except LookupError:
            raise HTTPException(404) from None
        except ValueError:
            raise HTTPException(
                422, "Check the text and refresh the memory list"
            ) from None

    return router
