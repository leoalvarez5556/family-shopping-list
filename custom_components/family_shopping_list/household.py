"""One household's lists, items, categories and stores, and how changes apply.

app/model.js applies the same changes on the phone, so it can show them before
Home Assistant has them. tests/test_same_rules.py checks that the two agree.
"""

import re
from typing import Any
from uuid import uuid4

from .const import (
    FIRST_LIST,
    MAX_ALIASES,
    MAX_CATEGORIES,
    MAX_ID_LENGTH,
    MAX_ITEMS,
    MAX_LISTS,
    MAX_NAME_LENGTH,
    MAX_NOTES_LENGTH,
    MAX_STORES,
)

type Household = dict[str, Any]


class InvalidOp(Exception):
    """A change that can never be applied, so the phone should drop it.

    The message is shown to the person who made the change.
    """


def new_id() -> str:
    """Return an id like the ones phones make."""
    return uuid4().hex


def new_household(name: str, lists: list[str] | None = None) -> Household:
    """Return an empty household."""
    return {
        "id": new_id(),
        "name": name,
        "members": [],
        "alexa": False,
        "lists": [{"id": new_id(), "name": n} for n in lists or [FIRST_LIST]],
        "categories": [],
        "stores": [],
        "items": {},
        "aliases": {},
    }


def new_item(item_id: str, name: str, lists: list[str]) -> dict[str, Any]:
    """Return an item that is not on the list."""
    return {
        "id": item_id,
        "name": name,
        "category": None,
        "lists": lists,
        "brand": "",
        "notes": "",
        "places": {},
        "wanted": None,
    }


def key(name: str) -> str:
    """Return what makes two names the same."""
    return name.replace("’", "'").lower()


def _loose_key(name: str) -> str:
    """Return a key that ignores punctuation and plurals, for spoken names."""
    words = re.sub(r"[^\w\s]", " ", key(name).replace("'", "")).split()
    return " ".join(_singular(word) for word in words)


def _singular(word: str) -> str:
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith(("oes", "ches", "shes", "sses", "xes")):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]
    return word


def find_by_name(entries: Any, name: str) -> dict[str, Any] | None:
    """Return the entry with this name."""
    wanted = key(name)
    return next((e for e in entries if key(e["name"]) == wanted), None)


def find_spoken(household: Household, name: str) -> dict[str, Any] | None:
    """Return the item someone most likely meant when speaking to Alexa."""
    items = household["items"].values()
    if exact := find_by_name(items, name):
        return exact
    wanted = _loose_key(name)
    matches = [item for item in items if _loose_key(item["name"]) == wanted]
    # With two candidates, guessing could put the wrong thing on the list.
    return matches[0] if len(matches) == 1 else None


def _id(value: Any) -> str:
    if not isinstance(value, str) or not 0 < len(value) <= MAX_ID_LENGTH:
        raise InvalidOp("That change was not understood.")
    return value


def _text(value: Any, limit: int) -> str:
    if not isinstance(value, str):
        raise InvalidOp("That change was not understood.")
    if len(value := value.strip()) > limit:
        raise InvalidOp("That text is too long.")
    return value


def clean_name(value: Any) -> str:
    """Return a tidy name."""
    name = " ".join(_text(value, MAX_NAME_LENGTH).split())
    if not name:
        raise InvalidOp("A name is needed.")
    return name


def _ids(value: Any) -> list[str]:
    if not isinstance(value, list) or len(value) > MAX_ITEMS:
        raise InvalidOp("That change was not understood.")
    return [_id(entry) for entry in value]


def _by_id(entries: list[dict[str, Any]], entry_id: str) -> dict[str, Any] | None:
    return next((entry for entry in entries if entry["id"] == entry_id), None)


class _Change:
    """Applies one change to a household."""

    def __init__(self, household: Household, op: dict[str, Any], user: str, now: str):
        self.h = household
        self.op = op
        self.user = user
        self.now = now

    # ---- Helpers ----
    def real(self, value: Any) -> str:
        """Return the id in use, if two phones made the same thing."""
        value = _id(value)
        return self.h["aliases"].get(value, value)

    def item(self) -> dict[str, Any] | None:
        """Return the item, or None if someone deleted it. Deleting wins."""
        return self.h["items"].get(self.real(self.op.get("id")))

    def known(self, kind: str, value: Any) -> list[str]:
        """Return the ids that still exist, without repeats."""
        existing = {entry["id"] for entry in self.h[kind]}
        ids = [self.h["aliases"].get(v, v) for v in _ids(value)]
        return [v for v in dict.fromkeys(ids) if v in existing]

    def given_list(self) -> list[str]:
        """Return the list the person was looking at, if any."""
        value = self.op.get("list")
        return [] if value is None else self.known("lists", [value])

    def want(self, item: dict[str, Any]) -> None:
        for value in self.given_list():
            if value not in item["lists"]:
                item["lists"].append(value)
        if item["wanted"] is None:
            item["wanted"] = {"quantity": ""}
        elif not item["wanted"]["checked"]:
            return
        item["wanted"] |= {
            "checked": False,
            "by": self.user,
            "at": self.now,
            "checked_at": None,
        }

    def add_named(self, kind: str, limit: int, extra: dict[str, Any]) -> None:
        """Add a list, category or store."""
        entry_id, name = _id(self.op.get("id")), clean_name(self.op.get("name"))
        if self.taken(entry_id):
            raise InvalidOp("That change was not understood.")
        if existing := find_by_name(self.h[kind], name):
            self.alias(entry_id, existing["id"])
            return
        if len(self.h[kind]) >= limit:
            raise InvalidOp(f"There can't be more than {limit} {kind}.")
        self.h[kind].append({"id": entry_id, "name": name, **extra})

    def taken(self, new: str) -> bool:
        return (
            new in self.h["items"]
            or new in self.h["aliases"]
            or any(_by_id(self.h[k], new) for k in ("lists", "categories", "stores"))
        )

    def alias(self, new: str, existing: str) -> None:
        self.h["aliases"][new] = existing
        while len(self.h["aliases"]) > MAX_ALIASES:
            del self.h["aliases"][next(iter(self.h["aliases"]))]

    def rename(self, entries: Any, entry: dict[str, Any]) -> None:
        name = clean_name(self.op.get("name"))
        other = find_by_name((e for e in entries if e is not entry), name)
        if other:
            raise InvalidOp(f"There is already one called {other['name']}.")
        entry["name"] = name

    # ---- Items ----
    def add(self) -> None:
        """Put an item on the list, making it if its name is new."""
        item_id, name = _id(self.op.get("id")), clean_name(self.op.get("name"))
        if self.taken(item_id):
            raise InvalidOp("That change was not understood.")
        lists = self.given_list() or [self.h["lists"][0]["id"]]
        items = self.h["items"]
        if existing := find_by_name(items.values(), name):
            self.alias(item_id, existing["id"])
            self.want(existing)
            return
        if len(items) >= MAX_ITEMS:
            raise InvalidOp("There are too many items.")
        items[item_id] = item = new_item(item_id, name, lists)
        self.want(item)

    def want_item(self) -> None:
        if item := self.item():
            self.want(item)

    def unwant(self) -> None:
        if item := self.item():
            item["wanted"] = None

    def check(self) -> None:
        if not isinstance(checked := self.op.get("checked"), bool):
            raise InvalidOp("That change was not understood.")
        if (item := self.item()) and item["wanted"]:
            if item["wanted"]["checked"] != checked:
                item["wanted"]["checked"] = checked
                item["wanted"]["checked_at"] = self.now if checked else None

    def complete(self) -> None:
        # Only the items this phone saw as checked, and only if they still are.
        for value in _ids(self.op.get("ids")):
            item = self.h["items"].get(self.real(value))
            if item and item["wanted"] and item["wanted"]["checked"]:
                item["wanted"] = None

    def edit(self) -> None:
        """Change only the details given, so two people's edits both count."""
        op = self.op
        if (item := self.item()) is None:
            return
        # Check everything first, so a refused change leaves nothing behind.
        new: dict[str, Any] = {}
        if "brand" in op:
            new["brand"] = _text(op["brand"], MAX_NAME_LENGTH)
        if "notes" in op:
            new["notes"] = _text(op["notes"], MAX_NOTES_LENGTH)
        if "category" in op:
            new["category"] = self.category(op["category"])
        if "lists" in op:
            new["lists"] = self.known("lists", op["lists"]) or item["lists"]
        if "places" in op:
            if not isinstance(op["places"], dict):
                raise InvalidOp("That change was not understood.")
            places = dict(item["places"])
            for store, value in op["places"].items():
                category = self.category(value)
                for store_id in self.known("stores", [store]):
                    places.pop(store_id, None)
                    if category:
                        places[store_id] = category
            new["places"] = places
        quantity = _text(op.get("quantity", ""), MAX_NAME_LENGTH)
        if "name" in op:
            self.rename(self.h["items"].values(), item)
        item.update(new)
        if "quantity" in op and item["wanted"]:
            item["wanted"]["quantity"] = quantity

    def category(self, value: Any) -> str | None:
        """Return the category id, or None if there is none or it is gone."""
        return next(iter(self.known("categories", [value])), None) if value else None

    def delete(self) -> None:
        self.h["items"].pop(self.real(self.op.get("id")), None)

    # ---- Categories, stores and lists ----
    def entry(self, kind: str) -> dict[str, Any] | None:
        return _by_id(self.h[kind], self.real(self.op.get("id")))

    def category_add(self) -> None:
        self.add_named("categories", MAX_CATEGORIES, {})

    def category_rename(self) -> None:
        if entry := self.entry("categories"):
            self.rename(self.h["categories"], entry)

    def category_delete(self) -> None:
        if entry := self.entry("categories"):
            gone = entry["id"]
            self.h["categories"].remove(entry)
            for store in self.h["stores"]:
                store["order"] = [c for c in store["order"] if c != gone]
            for item in self.h["items"].values():
                if item["category"] == gone:
                    item["category"] = None
                item["places"] = {s: c for s, c in item["places"].items() if c != gone}

    def store_add(self) -> None:
        lists = self.known("lists", self.op.get("lists"))
        self.add_named("stores", MAX_STORES, {"lists": lists, "order": []})

    def store_edit(self) -> None:
        if (entry := self.entry("stores")) is None:
            return
        new = {}
        if "lists" in self.op:
            new["lists"] = self.known("lists", self.op["lists"])
        if "order" in self.op:
            new["order"] = self.known("categories", self.op["order"])
        if "name" in self.op:
            self.rename(self.h["stores"], entry)
        entry.update(new)

    def store_delete(self) -> None:
        if entry := self.entry("stores"):
            self.h["stores"].remove(entry)
            for item in self.h["items"].values():
                item["places"].pop(entry["id"], None)

    def list_add(self) -> None:
        self.add_named("lists", MAX_LISTS, {})

    def list_rename(self) -> None:
        if entry := self.entry("lists"):
            self.rename(self.h["lists"], entry)

    def list_delete(self) -> None:
        if (entry := self.entry("lists")) is None:
            return
        if len(self.h["lists"]) == 1:
            raise InvalidOp("There has to be at least one list.")
        gone = entry["id"]
        self.h["lists"].remove(entry)
        first = self.h["lists"][0]["id"]
        for store in self.h["stores"]:
            store["lists"] = [v for v in store["lists"] if v != gone]
        for item in self.h["items"].values():
            # An item always stays on some list, or nobody could find it.
            item["lists"] = [v for v in item["lists"] if v != gone] or [first]


OPS = {
    "add": _Change.add,
    "want": _Change.want_item,
    "unwant": _Change.unwant,
    "check": _Change.check,
    "complete": _Change.complete,
    "edit": _Change.edit,
    "delete": _Change.delete,
    "category_add": _Change.category_add,
    "category_rename": _Change.category_rename,
    "category_delete": _Change.category_delete,
    "store_add": _Change.store_add,
    "store_edit": _Change.store_edit,
    "store_delete": _Change.store_delete,
    "list_add": _Change.list_add,
    "list_rename": _Change.list_rename,
    "list_delete": _Change.list_delete,
}


def apply(household: Household, op: dict[str, Any], user: str, now: str) -> None:
    """Apply one change. A refused change leaves the household as it was."""
    kind = op.get("type")
    if not isinstance(kind, str) or kind not in OPS:
        raise InvalidOp("That change was not understood.")
    OPS[kind](_Change(household, op, user, now))


def clear_checked(household: Household, before: str) -> bool:
    """Clear items checked before a time. Times are UTC, so they sort as text."""
    changed = False
    for item in household["items"].values():
        wanted = item["wanted"]
        if wanted and wanted["checked"] and (wanted["checked_at"] or "") < before:
            item["wanted"] = None
            changed = True
    return changed
