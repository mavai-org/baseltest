"""Score the worked basket contract against fixed responses without a provider."""

import json
import runpy
from pathlib import Path
from shutil import copyfile

from baseltest.declarative import run

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/language-model"
# The last two orders have different quantity rules: only the sponge is
# counted, and the pasta order accepts any positive quantity.
ORDERS = {
    "Two Bottles of MILK": [("milk", 2)],
    "add three cans of CHOPPED TOMATOES": [("chopped tomato", 3)],
    "a dozen eggs, please": [("egg", 12)],
    "a couple of lemons": [("lemon", 2)],
    "500g of butter": [("butter", 1)],
    "add 250g of parmesan": [("parmesan", 1)],
    "add a loaf of bread": [("bread", 1)],
    "I need coffee for the office - enough for a week": [("coffee", 1)],
    "olive oil and a sponge": [("olive oil", 4), ("sponge", 1)],
    "ingredients for a simple tomato pasta: pasta, tomatoes, garlic": [("garlic", 7)],
}


def test_basket_builder_scores_each_instruction(tmp_path: Path) -> None:
    # Retain the real contract and its derived uniqueness view. Register a
    # local basket-builder in place of the example's language-model service.
    contract = tmp_path / "basket-builder.yaml"
    copyfile(EXAMPLE / contract.name, contract)
    bindings = runpy.run_path(str(EXAMPLE / "mavai-bindings.py"))["bindings"]
    baskets = dict(ORDERS)

    @bindings.binding("basket-builder")
    def replay(instruction: str) -> str:
        return json.dumps(
            {
                "items": [
                    {"name": name, "quantity": quantity} for name, quantity in baskets[instruction]
                ]
            }
        )

    def observations():
        result = run(
            contract,
            mode="measure",
            samples=10,
            emit=False,
            bindings=bindings,
            baseline_dir=tmp_path,
        )
        assert [sample.input_index for sample in result.samples] == list(range(10))
        return result.samples

    assert all(sample.passed for sample in observations())

    # Extra names fail before item-specific quantities, even when both are wrong.
    for instruction, items in ORDERS.items():
        baskets[instruction] = [(name, 99) for name, _ in items] + [("invented", 1)]
    for sample in observations():
        assert not sample.passed
        assert sample.failure_reasons == (
            ("response-is-a-valid-basket", "postconditions[3].one-of"),
        )

    for instruction, items in ORDERS.items():
        baskets[instruction] = [(name, 99) for name, _ in items]
    samples = observations()
    assert [sample.passed for sample in samples] == [False] * 9 + [True]
    for sample in samples[:9]:
        assert ".quantity" in sample.failure_reasons[0][1]

    baskets.update(ORDERS)
    baskets["olive oil and a sponge"] = [("olive oil", 1)]
    assert not observations()[8].passed
    baskets["olive oil and a sponge"] = [("sponge", 1)]
    assert observations()[8].passed

    for instruction, items in ORDERS.items():
        baskets[instruction] = items + [items[0]]
    for sample in observations():
        assert not sample.passed
        assert "namesUnique" in sample.failure_reasons[0][1]
