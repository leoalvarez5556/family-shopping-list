"""The phone shows changes before Home Assistant has them, so both must agree."""

from copy import deepcopy
import json
from pathlib import Path
import random
import shutil
import subprocess

import pytest

from custom_components.family_shopping_list.household import (
    OPS,
    InvalidOp,
    apply,
    new_household,
)

MODEL = Path(__file__).parents[1] / "custom_components/family_shopping_list/app/model.js"
SCRIPT = """
import { readFileSync } from "node:fs";
const { apply, Refused } = await import(process.argv[1]);
const [household, ops] = JSON.parse(readFileSync(0));
const steps = ops.map((op) => {
  let refused = "";
  try { apply(household, op, "Leo", "now"); } catch (e) {
    if (!(e instanceof Refused)) throw e;
    refused = e.message;
  }
  return [refused, structuredClone(household)];
});
console.log(JSON.stringify(steps));
"""


def random_ops(rng: random.Random, count: int):
    """Make changes with few names and ids, so that they collide a lot."""
    made = {"i": [], "c": [], "s": [], "l": ["l0"]}
    names = ["Milk", "milk ", "Leo’s Tea", "leo's  tea", "Éclair", "Rice", " ", "Oat Bars"]

    def pick(kind):
        return rng.choice(made[kind] or ["gone"])

    def some(kind):
        return [pick(kind) for _ in range(rng.randrange(4))]

    for n in range(count):
        kind = rng.choice([*sorted(OPS), "add", "add", "want", "check", "edit", "edit", "category_add"])
        letter = {"category": "c", "store": "s", "list": "l"}.get(kind.split("_")[0], "i")
        if letter != "i" and "_" not in kind:
            letter = "i"
        op = {"type": kind, "id": pick(letter), "name": rng.choice(names)}
        if kind == "add" or kind.endswith("_add"):
            op["id"] = f"{letter}{n + 1}"
            made[letter].append(op["id"])
        if kind in ("add", "want") and rng.random() < 0.5:
            op["list"] = pick("l")
        if kind == "check":
            op["checked"] = rng.random() < 0.7
        if kind == "complete":
            op["ids"] = some("i")
        if kind == "store_add":
            op["lists"] = some("l")
        if kind == "store_edit":
            op |= {"lists": some("l"), "order": some("c")}
        if kind == "edit":
            details = {
                "name": op.pop("name"),
                "brand": " Acme ",
                "notes": "a\nb ",
                "quantity": " 2",
                "category": rng.choice([None, pick("c")]),
                "lists": some("l"),
                "places": {pick("s"): rng.choice([None, pick("c")])},
            }
            for detail in rng.sample(sorted(details), rng.randrange(1, 5)):
                op[detail] = details[detail]
        yield op


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
@pytest.mark.parametrize("seed", range(12))
def test_phone_and_home_assistant_agree(seed):
    household = new_household("Home")
    household["lists"][0]["id"] = "l0"
    ops = list(random_ops(random.Random(seed), 250))
    answer = subprocess.run(
        ["node", "--input-type=module", "-e", SCRIPT, MODEL.as_uri()],
        input=json.dumps([household, ops]),
        capture_output=True,
        text=True,
        check=False,
    )
    assert answer.returncode == 0, answer.stderr
    seen = set()
    for op, (refused, phone) in zip(ops, json.loads(answer.stdout), strict=True):
        before = deepcopy(household)
        try:
            apply(household, op, "Leo", "now")
            reason = ""
            seen.add(op["type"])
        except InvalidOp as err:
            reason = str(err)
            assert household == before, op
        assert (refused, phone) == (reason, household), op
    assert len(seen) > 10
