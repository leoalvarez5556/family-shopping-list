"""Saving, syncing with phones, households, and the nightly clearing."""

from datetime import datetime, timedelta
from unittest.mock import patch

import pytest

from custom_components.family_shopping_list import shopping_data
from custom_components.family_shopping_list.shopping_data import InvalidOp
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .helpers import add, check, on_list, restart, run


def test_changes_survive_a_restart(tmp_path):
    async def scenario(hass, data, leo, sam):
        await data.async_sync([add("1", "a", "  Whole   milk ")], leo)
        again = await restart(hass)
        [item] = again.households[0]["items"].values()
        assert (item["name"], item["wanted"]["by"]) == ("Whole milk", "Leo")
        # The memory of finished changes survives too.
        result = await again.async_sync([add("1", "a")], leo)
        assert result["acked"] == ["1"]
        assert len(again.households[0]["items"]) == 1

    run(tmp_path, scenario)


def test_resent_add_does_not_bring_back_a_cleared_item(tmp_path):
    async def scenario(hass, data, leo, sam):
        await data.async_sync([add("1", "a"), check("2", "a")], leo)
        await data.async_sync([{"op_id": "3", "type": "complete", "ids": ["a"]}], leo)
        result = await data.async_sync([add("1", "a"), check("2", "a")], leo)
        assert on_list(data.households[0]) == []
        assert result["acked"] == ["1", "2"]

    run(tmp_path, scenario)


def test_complete_leaves_items_the_phone_did_not_see_as_checked(tmp_path):
    async def scenario(hass, data, leo, sam):
        await data.async_sync(
            [add("1", "a", "A"), add("2", "b", "B"), add("3", "c", "C")]
            + [check("4", "a"), check("5", "b"), check("6", "b", False), check("7", "c")],
            leo,
        )
        # The phone was offline: it saw a and b as checked, and never saw c.
        await data.async_sync([{"op_id": "8", "type": "complete", "ids": ["a", "b"]}], leo)
        assert on_list(data.households[0]) == ["B", "x C"]
        assert len(data.households[0]["items"]) == 3

    run(tmp_path, scenario)


@pytest.mark.parametrize(
    "bad",
    [
        {"type": "add", "id": "x", "name": "   "},
        {"type": "add", "id": "x", "name": "n" * 201},
        {"type": "add", "id": "", "name": "Eggs"},
        {"type": "add", "id": "a", "name": "Same id as another item"},
        {"type": "add", "id": "x", "name": "Eggs", "list": 5},
        {"type": "check", "id": "a", "checked": "yes"},
        {"type": "complete", "ids": "a"},
        {"type": "complete", "ids": [1]},
        {"type": "edit", "id": "a", "name": "New name", "notes": 3},
        {"type": "edit", "id": "a", "name": "New name", "places": []},
        {"type": "edit", "id": "a", "brand": "ok", "name": ""},
        {"type": "store_add", "id": "s", "name": "Shop"},
        {"type": "list_delete", "id": "ONLY_LIST"},
        {"type": "household_edit", "members": "a"},
        {"type": "check", "household": "nope", "id": "a", "checked": True},
        {"type": "__init__"},
        {"type": ["add"]},
        {},
    ],
)
def test_bad_change_is_rejected_whole_without_blocking_others(tmp_path, bad):
    async def scenario(hass, data, leo, sam):
        await data.async_sync([add("1", "a")], leo)
        before = dict(data.households[0]["items"]["a"])
        op = {"op_id": "2", **bad}
        if op.get("id") == "ONLY_LIST":
            op["id"] = data.households[0]["lists"][0]["id"]
        result = await data.async_sync([op, add("3", "b", "Tea")], leo)
        assert [r["op_id"] for r in result["rejected"]] == ["2"]
        assert result["acked"] == ["3"]
        assert data.households[0]["items"]["a"] == before
        assert on_list(data.households[0]) == ["Milk", "Tea"]

    run(tmp_path, scenario)


def test_change_without_an_id_applies_nothing(tmp_path):
    async def scenario(hass, data, leo, sam):
        with pytest.raises(InvalidOp):
            await data.async_sync([add("1", "a"), {"type": "add"}], leo)
        assert data.households[0]["items"] == {}

    run(tmp_path, scenario)


def test_memory_of_finished_changes_is_limited(tmp_path, monkeypatch):
    monkeypatch.setattr(shopping_data, "MAX_REMEMBERED_OPS", 2)

    async def scenario(hass, data, leo, sam):
        await data.async_sync([add(str(n), f"i{n}", f"n{n}") for n in range(5)], leo)
        assert list(data._done) == ["3", "4"]

    run(tmp_path, scenario)


def test_two_phones_making_the_same_item_offline_share_one(tmp_path):
    async def scenario(hass, data, leo, sam):
        await data.async_sync([add("1", "a", "Dragonfruit")], leo)
        ops = [
            add("2", "b", "dragonfruit"),
            {"op_id": "3", "type": "category_add", "id": "c", "name": "Fruit"},
            {"op_id": "4", "type": "edit", "id": "b", "category": "c", "quantity": "2"},
        ]
        await data.async_sync(ops, leo)
        [item] = data.households[0]["items"].values()
        assert (item["id"], item["category"]) == ("a", "c")
        assert item["wanted"]["quantity"] == "2"

    run(tmp_path, scenario)


def test_nothing_is_sent_again_until_it_changes(tmp_path):
    async def scenario(hass, data, leo, sam):
        first = await data.async_sync([], leo)
        assert "state" in first
        assert "state" not in await data.async_sync([], leo, first["tag"])
        assert "state" in await data.async_sync([add("1", "a")], leo, first["tag"])

    run(tmp_path, scenario)


def test_people_see_and_change_only_their_own_household(tmp_path):
    async def scenario(hass, data, leo, sam):
        [home] = data.households
        assert home["members"] == [leo.id]  # Only administrators at first.
        assert (await data.async_sync([], sam))["state"] == {"households": []}

        await data.async_copy({"household": "Home", "new_household": "Cabin", "leave_out": []})
        cabin = data.households[1]
        edit = {"op_id": "1", "type": "household_edit", "household": cabin["id"]}
        refused = await data.async_sync([{**edit, "members": [sam.id]}], sam)
        assert refused["rejected"]
        await data.async_sync([{**edit, "op_id": "2", "members": [sam.id]}], leo)

        await data.async_sync([add("3", "a", "Rope", household=cabin["id"])], sam)
        result = await data.async_sync([add("4", "b", "Mine", household=home["id"])], sam)
        assert result["rejected"]
        [seen] = result["state"]["households"]
        assert seen["name"] == "Cabin"
        assert "members" not in seen
        assert "manage" not in result["state"]
        assert on_list(data.households[0]) == []
        assert on_list(data.households[1]) == ["Rope"]

        # In both, then in neither.
        both = {**edit, "household": home["id"], "members": [leo.id, sam.id]}
        await data.async_sync([{**both, "op_id": "5"}], leo)
        assert len((await data.async_sync([], sam))["state"]["households"]) == 2
        for op_id, household in (("6", home["id"]), ("7", cabin["id"])):
            op = {**edit, "op_id": op_id, "household": household, "members": []}
            await data.async_sync([op], leo)
        assert (await data.async_sync([add("8", "z")], sam))["rejected"]

    run(tmp_path, scenario)


def test_the_trial_list_becomes_the_first_household(tmp_path):
    def item(item_id, name, checked=False):
        return {
            "id": item_id,
            "name": name,
            "checked": checked,
            "added_by": "Alexa",
            "added_at": dt_util.utcnow().isoformat(),
        }

    saved = {
        "version": 1,
        "minor_version": 1,
        "key": "family_shopping_list",
        "data": {
            "items": [item("1", "milk", True), item("2", "Milk"), item("3", "Eggs", True)],
            "done": ["x"],
        },
    }

    async def scenario(hass, data, leo, sam):
        [home] = data.households
        assert (home["name"], home["alexa"]) == ("Home", True)
        assert home["members"] == [leo.id]
        assert on_list(home) == ["Milk", "x Eggs"]
        # A phone still running the trial can send what it had waiting.
        result = await data.async_sync([add("x", "9"), check("y", "2")], leo)
        assert result["acked"] == ["x", "y"]
        assert on_list((await restart(hass)).households[0]) == ["x Eggs", "x Milk"]

    run(tmp_path, scenario, saved)


def test_checked_items_are_cleared_after_three_in_the_morning(tmp_path):
    async def scenario(hass, data, leo, sam):
        dt_util.set_default_time_zone(dt_util.get_time_zone("America/New_York"))

        def at(day, hour, minute):
            return datetime(2027, 1, day, hour, minute, tzinfo=dt_util.get_default_time_zone())

        try:
            with patch.object(dt_util, "utcnow", lambda: dt_util.as_utc(at(5, 22, 0))):
                await data.async_sync(
                    [add("1", "a", "Milk"), add("2", "b", "Eggs"), check("3", "a")], leo
                )
            with patch.object(dt_util, "now", lambda: at(6, 2, 59)):
                await data.async_clear_checked()
            assert on_list(data.households[0]) == ["Eggs", "x Milk"]
            with patch.object(dt_util, "utcnow", lambda: dt_util.as_utc(at(6, 3, 30))):
                await data.async_sync([check("4", "b")], leo)
            # Home Assistant was off at 3, and starts at 9.
            with patch.object(dt_util, "now", lambda: at(6, 9, 0)):
                await data.async_clear_checked()
            assert on_list(data.households[0]) == ["x Eggs"]
            assert len(data.households[0]["items"]) == 2
            with patch.object(
                dt_util, "now", lambda: at(7, 3, 0) + timedelta(milliseconds=5)
            ):
                await data.async_clear_checked()
            assert on_list(data.households[0]) == []
        finally:
            dt_util.set_default_time_zone(dt_util.UTC)

    run(tmp_path, scenario)


CATALOG = {
    "household": "Home",
    "lists": ["Grocery", "Garden"],
    "items": {
        "Produce": ["Apples", {"name": "Limes", "notes": "Small"}],
        "Seeds": [{"name": "Basil", "lists": ["Garden"], "brand": "Acme"}],
    },
    "stores": {
        "Corner": {"lists": ["Grocery"], "order": ["Seeds", "Produce"]},
        "Barn": {"lists": ["Garden"]},
    },
}


def test_importing_a_catalog_files_what_is_there_and_can_be_repeated(tmp_path):
    async def scenario(hass, data, leo, sam):
        await data.async_sync([add("1", "a", "limes")], leo)
        first = await data.async_import(CATALOG)
        assert first["items"] == 3
        assert first["lists"] == {"Grocery": 2, "Garden": 1}
        assert first["uncategorized"] == []
        assert first["stores"]["Corner"] == {"lists": ["Grocery"], "order": ["Seeds", "Produce"]}
        assert first["on_the_list"] == 1
        home = data.households[0]
        assert home["items"]["a"]["notes"] == "Small"
        # Someone moves an item. Importing again must not move it back.
        seeds = next(c["id"] for c in home["categories"] if c["name"] == "Seeds")
        await data.async_sync(
            [{"op_id": "2", "type": "edit", "id": "a", "category": seeds}], leo
        )
        assert await data.async_import(CATALOG) == first
        assert data.households[0]["items"]["a"]["category"] == seeds

    run(tmp_path, scenario)


def test_a_copied_household_is_independent(tmp_path):
    async def scenario(hass, data, leo, sam):
        await data.async_import(CATALOG)
        await data.async_sync([add("1", "x", "Apples")], leo)
        call = {
            "household": "home",
            "new_household": "Cabin",
            "leave_out": ["basil", "Seeds"],
        }
        summary = await data.async_copy(call)
        assert (summary["items"], summary["categories"]) == (2, 1)
        assert (summary["stores"], summary["on_the_list"], summary["members"]) == ({}, 0, 0)
        assert data.households[1]["alexa"] is False
        with pytest.raises(HomeAssistantError):
            await data.async_copy(call)
        lists = data.households[0]["lists"]
        op = {"op_id": "2", "type": "list_rename", "id": lists[0]["id"], "name": "Food"}
        await data.async_sync([op], leo)
        assert data.households[0]["lists"][0]["name"] == "Food"
        assert data.households[1]["lists"][0]["name"] == "Grocery"

    run(tmp_path, scenario)
