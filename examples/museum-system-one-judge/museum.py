"""Qualify the instrument, then use it to assess desk replies in four run modes."""

import os
from itertools import count
from pathlib import Path

from baseltest.declarative import Bindings, explore, optimize, run

HERE = Path(__file__).resolve().parent


def main():
    records = Path(os.environ["MUSEUM_RECORDS"])
    bindings = Bindings()

    @bindings.binding_factory("fixture-desk")
    def desk(precision: float = 0.0):
        tickets = count()

        def reply(question):
            ordinal = next(tickets) % 10
            if ordinal == 1:
                return "Every Monday."
            if ordinal == 2:
                return "Check at reception."
            return "Heute um sechs." if question.startswith("Wann") else "Closed on Mondays."

        return reply

    options = {"bindings": bindings, "emit": False}
    qualified = run(
        HERE / "qualify-reference-checker.yaml",
        mode="measure",
        samples=2,
        baseline_dir=records / "qualification",
        **options,
    )
    assert qualified.overall_successes == 2
    contract = HERE / "museum-hours.yaml"
    run(contract, mode="measure", samples=10, baseline_dir=records / "measure", **options)
    explore(contract, samples_per_config=10, explorations_dir=records / "explore", **options)
    optimize(contract, samples_per_iteration=10, optimizations_dir=records / "optimize", **options)
    run(contract, mode="test", samples=10, verdict_dir=records / "verdict", **options)


if __name__ == "__main__":
    main()
