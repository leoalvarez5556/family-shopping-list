"""The shared list, and the rules for applying changes sent by phones.

Phones can be offline, so each change ("op") carries an id made by the phone.
A phone resends a change until it hears back, and the id lets us apply it once.
"""

import asyncio
from copy import deepcopy
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    MAX_ID_LENGTH,
    MAX_ITEMS,
    MAX_NAME_LENGTH,
    MAX_REMEMBERED_OPS,
    STORAGE_KEY,
    STORAGE_VERSION,
)


class InvalidOp(Exception):
    """A change that can never be applied, so the phone should drop it."""


def _id(value: Any) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= MAX_ID_LENGTH:
        raise InvalidOp("invalid id")
    return value


def _apply(items: dict[str, dict[str, Any]], op: dict[str, Any], user: str) -> None:
    """Apply one change to items."""
    match op.get("type"):
        case "add":
            item_id = _id(op.get("id"))
            name = op.get("name")
            if not isinstance(name, str) or not (name := " ".join(name.split())):
                raise InvalidOp("invalid name")
            if len(name) > MAX_NAME_LENGTH:
                raise InvalidOp("name too long")
            if item_id in items:
                raise InvalidOp("id already used")
            if op.get("if_missing") is True and any(
                not item["checked"] and item["name"].casefold() == name.casefold()
                for item in items.values()
            ):
                return
            if len(items) >= MAX_ITEMS:
                raise InvalidOp("list is full")
            items[item_id] = {
                "id": item_id,
                "name": name,
                "checked": False,
                "added_by": user,
                "added_at": dt_util.utcnow().isoformat(),
            }
        case "check":
            item_id = _id(op.get("id"))
            if not isinstance(checked := op.get("checked"), bool):
                raise InvalidOp("invalid checked")
            # Someone else may have removed the item. Removal wins.
            if item_id in items:
                items[item_id]["checked"] = checked
        case "complete":
            # Only the items this phone saw as checked, and only if they still
            # are. An item someone checked or unchecked since then is left alone.
            if not isinstance(ids := op.get("ids"), list) or len(ids) > MAX_ITEMS:
                raise InvalidOp("invalid ids")
            for item_id in [_id(value) for value in ids]:
                if item_id in items and items[item_id]["checked"]:
                    del items[item_id]
        case _:
            raise InvalidOp("unknown change")


class ShoppingData:
    """Holds the list and saves it."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize."""
        self._store: Store[dict[str, Any]] = Store(hass, STORAGE_VERSION, STORAGE_KEY)
        self._lock = asyncio.Lock()
        self._items: dict[str, dict[str, Any]] = {}
        self._done: dict[str, None] = {}

    async def async_load(self) -> None:
        """Load the saved list."""
        if data := await self._store.async_load():
            self._items = {item["id"]: item for item in data["items"]}
            self._done = dict.fromkeys(data["done"])

    @property
    def items(self) -> list[dict[str, Any]]:
        """Return the items."""
        return list(self._items.values())

    async def _async_save(self, data: dict[str, Any]) -> None:
        """Save, and make sure of it. The store only logs a failed write."""
        await self._store.async_save(data)
        if await self._store.async_load() != data:
            raise HomeAssistantError("The shopping list could not be saved")

    async def async_sync(self, ops: list[Any], user: str) -> dict[str, Any]:
        """Apply changes in order, save, and return the resulting list."""
        async with self._lock:
            items = deepcopy(self._items)
            done = dict(self._done)
            acked: list[str] = []
            rejected: list[dict[str, str]] = []
            changed = False
            for op in ops:
                # Without a usable id the phone could not match our answer.
                op_id = _id(op.get("op_id"))
                if op_id not in done:
                    try:
                        _apply(items, op, user)
                    except InvalidOp as err:
                        rejected.append({"op_id": op_id, "reason": str(err)})
                        continue
                    done[op_id] = None
                    changed = True
                acked.append(op_id)
            if changed:
                while len(done) > MAX_REMEMBERED_OPS:
                    del done[next(iter(done))]
                # Save before answering: the phone forgets a change once acked.
                await self._async_save(
                    {"items": list(items.values()), "done": list(done)}
                )
                self._items = items
                self._done = done
            return {"items": self.items, "acked": acked, "rejected": rejected}
