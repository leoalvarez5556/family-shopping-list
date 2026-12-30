"""Every household's list, saved in Home Assistant, and syncing with phones.

Phones can be offline, so each change ("op") carries an id made by the phone.
A phone resends a change until it hears back, and the id lets us apply it once.
"""

import asyncio
from collections.abc import Callable
from copy import deepcopy
from datetime import datetime, timedelta
from hashlib import sha256
import json
from typing import Any

from homeassistant.auth.models import User
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CLEAR_HOUR,
    FIRST_HOUSEHOLD,
    MAX_ITEMS,
    MAX_REMEMBERED_OPS,
    STORAGE_KEY,
    STORAGE_VERSION,
)
from .household import (
    Household,
    InvalidOp,
    apply,
    clean_name,
    clear_checked,
    find_by_name,
    find_spoken,
    new_household,
    new_id,
    new_item,
)

type Data = dict[str, Any]


class ShoppingStore(Store[Data]):
    """Storage that can read the trial version's list."""

    async def _async_migrate_func(
        self, old_major_version: int, old_minor_version: int, old_data: Any
    ) -> Data:
        """Move the trial's single list into a household."""
        household = new_household(FIRST_HOUSEHOLD)
        household["alexa"] = True
        items = household["items"]
        first = household["lists"][0]["id"]
        # Open items first: if a name is there twice, it is still needed.
        for old in sorted(old_data["items"], key=lambda item: item["checked"]):
            if find_by_name(items.values(), old["name"]):
                continue
            items[old["id"]] = item = new_item(old["id"], old["name"], [first])
            item["wanted"] = {
                "quantity": "",
                "checked": old["checked"],
                "by": old["added_by"],
                "at": old["added_at"],
                "checked_at": old["added_at"] if old["checked"] else None,
            }
        return {
            "households": {household["id"]: household},
            "done": old_data["done"],
        }


def _is_person(user: User) -> bool:
    return user.is_active and not user.system_generated


class ShoppingData:
    """Holds every household and saves them."""

    def __init__(self, hass: HomeAssistant) -> None:
        """Initialize."""
        self._hass = hass
        self._store = ShoppingStore(hass, STORAGE_VERSION, STORAGE_KEY)
        self._lock = asyncio.Lock()
        self._households: dict[str, Household] = {}
        self._done: dict[str, None] = {}

    async def async_load(self) -> None:
        """Load what was saved, or start the first household."""
        if data := await self._store.async_load():
            self._households = data["households"]
            self._done = dict.fromkeys(data["done"])
        else:
            first = new_household(FIRST_HOUSEHOLD)
            first["alexa"] = True
            self._households = {first["id"]: first}
        if not any(h["members"] for h in self._households.values()):
            admins = [
                user.id
                for user in await self._hass.auth.async_get_users()
                if _is_person(user) and user.is_admin
            ]
            for household in self._households.values():
                household["members"] = list(admins)

    @property
    def households(self) -> list[Household]:
        """Return the households. Do not change them."""
        return list(self._households.values())

    # ---- Changing and saving ----
    async def async_change[T](
        self, change: Callable[[dict[str, Household], dict[str, None]], tuple[bool, T]]
    ) -> T:
        """Run a function on a copy, and keep the copy once it is saved.

        The function says whether it changed anything, and returns a result.
        """
        async with self._lock:
            households = deepcopy(self._households)
            done = dict(self._done)
            changed, result = change(households, done)
            if changed:
                while len(done) > MAX_REMEMBERED_OPS:
                    del done[next(iter(done))]
                data = {"households": households, "done": list(done)}
                await self._store.async_save(data)
                # The store only logs a failed write, so look.
                if await self._store.async_load() != data:
                    raise HomeAssistantError("The shopping list could not be saved")
                self._households = households
                self._done = done
            return result

    # ---- Phones ----
    async def async_sync(
        self, ops: list[Any], user: User, tag: str | None = None
    ) -> dict[str, Any]:
        """Apply a phone's changes in order, and return what it should show.

        The lists are left out if the phone already has them, going by tag.
        """
        for op in ops:
            # Without a usable id the phone could not match our answer.
            if not isinstance(value := op.get("op_id"), str) or not 0 < len(value) < 65:
                raise InvalidOp("invalid op_id")
        name = user.name or "Someone"
        acked: list[str] = []
        rejected: list[dict[str, str]] = []

        def change(
            households: dict[str, Household], done: dict[str, None]
        ) -> tuple[bool, None]:
            changed = False
            for op in ops:
                op_id = op["op_id"]
                if op_id not in done:
                    try:
                        self._apply(households, op, user, name)
                    except InvalidOp as err:
                        rejected.append({"op_id": op_id, "reason": str(err)})
                        continue
                    done[op_id] = None
                    changed = True
                acked.append(op_id)
            return changed, None

        if ops:
            await self.async_change(change)

        state = await self._async_state(user)
        new_tag = sha256(json.dumps(state).encode()).hexdigest()[:32]
        result = {"user": name, "tag": new_tag, "acked": acked, "rejected": rejected}
        if new_tag != tag:
            result["state"] = state
        return result

    def _apply(
        self,
        households: dict[str, Household],
        op: dict[str, Any],
        user: User,
        name: str,
    ) -> None:
        household_id = op.get("household")
        if op.get("type") == "household_edit":
            self._household_edit(households, op, user)
            return
        mine = [h for h in households.values() if user.id in h["members"]]
        # The trial version of the app did not know about households.
        household = next(
            (h for h in mine if household_id in (None, h["id"])),
            None,
        )
        if household is None:
            raise InvalidOp("You are not in that household any more.")
        apply(household, op, name, dt_util.utcnow().isoformat())

    def _household_edit(
        self, households: dict[str, Household], op: dict[str, Any], user: User
    ) -> None:
        if not user.is_admin:
            raise InvalidOp("Only an administrator can change households.")
        household = next(
            (h for h in households.values() if h["id"] == op.get("household")), None
        )
        if household is None:
            raise InvalidOp("That household does not exist.")
        members = op.get("members", household["members"])
        if not isinstance(members, list) or not all(
            isinstance(m, str) and len(m) < 65 for m in members
        ):
            raise InvalidOp("That change was not understood.")
        if "name" in op:
            name = clean_name(op["name"])
            others = [h for h in households.values() if h is not household]
            if find_by_name(others, name):
                raise InvalidOp(f"There is already a household called {name}.")
            household["name"] = name
        household["members"] = list(dict.fromkeys(members))

    async def _async_state(self, user: User) -> dict[str, Any]:
        """Return everything this person may see."""
        state: dict[str, Any] = {
            "households": [
                {k: v for k, v in h.items() if k not in ("members", "alexa")}
                for h in self._households.values()
                if user.id in h["members"]
            ]
        }
        if user.is_admin:
            state["manage"] = {
                "people": sorted(
                    (
                        {"id": u.id, "name": u.name or "No name"}
                        for u in await self._hass.auth.async_get_users()
                        if _is_person(u)
                    ),
                    key=lambda person: person["name"].lower(),
                ),
                "households": [
                    {k: h[k] for k in ("id", "name", "members")}
                    for h in self._households.values()
                ],
            }
        return state

    # ---- Alexa ----
    def alexa_feeds(self, name: str | None) -> bool:
        """Return whether a list made in Alexa has a list here to feed."""
        household = next((h for h in self._households.values() if h["alexa"]), None)
        return bool(name and household and _fed_list(household, name))

    async def async_hear(
        self, heard: list[dict[str, str]], source: str, list_name: str | None = None
    ) -> dict:
        """Add spoken items to the household that uses Alexa.

        Without a list name, known items go to their usual lists and new ones to
        the first list. With one, the item goes on that list as well.
        """
        acked: list[str] = []
        rejected: list[dict[str, str]] = []

        def change(
            households: dict[str, Household], done: dict[str, None]
        ) -> tuple[bool, None]:
            changed = False
            household = next((h for h in households.values() if h["alexa"]), None)
            if household is None:
                return False, None
            given = {}
            if list_name is not None:
                if (fed := _fed_list(household, list_name)) is None:
                    return False, None
                given = {"list": fed["id"]}
            for item in heard:
                op_id = item["op_id"]
                if op_id not in done:
                    try:
                        name = clean_name(item["name"])
                        op = {"type": "add", "id": op_id, "name": name, **given}
                        if known := find_spoken(household, name):
                            op = {"type": "want", "id": known["id"], **given}
                        apply(household, op, source, dt_util.utcnow().isoformat())
                    except InvalidOp as err:
                        rejected.append({"op_id": op_id, "reason": str(err)})
                        continue
                    done[op_id] = None
                    changed = True
                acked.append(op_id)
            return changed, None

        await self.async_change(change)
        return {"acked": acked, "rejected": rejected}

    # ---- Every night ----
    async def async_clear_checked(self, _now: datetime | None = None) -> None:
        """Clear what was checked off before the last clearing time.

        This also runs at start, in case Home Assistant was off at that time.
        """
        now = dt_util.now()
        cutoff = now.replace(hour=CLEAR_HOUR, minute=0, second=0, microsecond=0)
        if cutoff > now:
            cutoff -= timedelta(days=1)
        before = dt_util.as_utc(cutoff).isoformat()

        def change(
            households: dict[str, Household], _done: dict[str, None]
        ) -> tuple[bool, None]:
            return any(
                [clear_checked(household, before) for household in households.values()]
            ), None

        await self.async_change(change)

    # ---- Loading a whole catalog, for administrators ----
    async def async_import(self, call: dict[str, Any]) -> dict[str, Any]:
        """Add lists, categories, items and stores to a household by name.

        Running it again changes nothing. Items people already filed keep their
        category. A store's order is replaced if one is given.
        """

        def change(
            households: dict[str, Household], _done: dict[str, None]
        ) -> tuple[bool, dict[str, Any]]:
            household = find_by_name(households.values(), call["household"])
            if household is None:
                household = new_household(clean_name(call["household"]), call["lists"])
                households[household["id"]] = household
            _import(household, call)
            return True, _summary(household)

        return await self.async_change(change)

    async def async_copy(self, call: dict[str, Any]) -> dict[str, Any]:
        """Start a new household with another one's lists, categories and items."""
        leave_out = {name.lower() for name in call["leave_out"]}

        def change(
            households: dict[str, Household], _done: dict[str, None]
        ) -> tuple[bool, dict[str, Any]]:
            source = find_by_name(households.values(), call["household"])
            if source is None:
                raise HomeAssistantError("There is no household with that name")
            if find_by_name(households.values(), call["new_household"]):
                raise HomeAssistantError("There is already a household with that name")
            copy = new_household(clean_name(call["new_household"]))
            copy["lists"] = deepcopy(source["lists"])
            copy["categories"] = [
                dict(c) for c in source["categories"] if c["name"].lower() not in leave_out
            ]
            kept = {c["id"] for c in copy["categories"]}
            for item in source["items"].values():
                if item["name"].lower() in leave_out:
                    continue
                new = deepcopy(item) | {"places": {}, "wanted": None}
                if new["category"] not in kept:
                    new["category"] = None
                copy["items"][new["id"]] = new
            households[copy["id"]] = copy
            return True, _summary(copy)

        return await self.async_change(change)


def _fed_list(household: Household, name: str) -> dict[str, Any] | None:
    """Return the list with this name. The first one has the shopping list."""
    return find_by_name(household["lists"][1:], " ".join(name.split()))


def _import(household: Household, call: dict[str, Any]) -> None:
    now = dt_util.utcnow().isoformat()

    def ids(kind: str, names: list[str]) -> list[str]:
        """Return ids for names, adding the ones that are missing."""
        found = []
        for name in names:
            name = clean_name(name)
            if not (entry := find_by_name(household[kind], name)):
                op = {"type": ADD[kind], "id": new_id(), "name": name, "lists": []}
                apply(household, op, "", now)
                entry = household[kind][-1]
            found.append(entry["id"])
        return found

    default = ids("lists", call["lists"])[:1] or [household["lists"][0]["id"]]
    by_name = {item["name"].lower(): item for item in household["items"].values()}
    for category, entries in call["items"].items():
        [category_id] = ids("categories", [category])
        for entry in entries:
            entry = {"name": entry} if isinstance(entry, str) else entry
            name = clean_name(entry["name"])
            lists = ids("lists", entry.get("lists", [])) or default
            item = by_name.get(name.lower())
            if item is None:
                if len(by_name) >= MAX_ITEMS:
                    raise HomeAssistantError("There are too many items")
                item = new_item(new_id(), name, lists)
                household["items"][item["id"]] = by_name[name.lower()] = item
            elif item["category"] is not None:
                continue
            item["category"] = category_id
            item["lists"] = list(dict.fromkeys([*item["lists"], *lists]))
            item["brand"] = item["brand"] or entry.get("brand", "")
            item["notes"] = item["notes"] or entry.get("notes", "")
    for name, details in call["stores"].items():
        [store_id] = ids("stores", [name])
        store = next(s for s in household["stores"] if s["id"] == store_id)
        if "lists" in details:
            store["lists"] = ids("lists", details["lists"])
        if "order" in details:
            store["order"] = list(dict.fromkeys(ids("categories", details["order"])))


ADD = {"lists": "list_add", "categories": "category_add", "stores": "store_add"}


def _summary(household: Household) -> dict[str, Any]:
    names = {
        kind: {e["id"]: e["name"] for e in household[kind]}
        for kind in ("lists", "categories")
    }
    items = household["items"].values()
    return {
        "household": household["name"],
        "members": len(household["members"]),
        "items": len(items),
        "categories": len(household["categories"]),
        "uncategorized": [i["name"] for i in items if i["category"] is None],
        "on_the_list": sum(i["wanted"] is not None for i in items),
        "lists": {
            name: sum(list_id in i["lists"] for i in items)
            for list_id, name in names["lists"].items()
        },
        "stores": {
            s["name"]: {
                "lists": [names["lists"][v] for v in s["lists"]],
                "order": [names["categories"][v] for v in s["order"]],
            }
            for s in household["stores"]
        },
    }
