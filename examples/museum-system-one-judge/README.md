# Qualify a System One judge and score museum visitor-desk replies

In this baseltest example the visitor desk answers questions about museum hours. A separate choice model assesses whether each reply conveys the reference answer. Both the desk and the judge are scripted so the walkthrough is reproducible on loopback.

## Follow one exchange

1. Open the [judge qualification contract](qualify-reference-checker.yaml). The judge receives the visitor’s question, the desk’s reply and a reference. Its selected label must match the held-back `values.gold`. When the desk says “Every Monday.” and the reference says “Closed on Mondays.”, selecting `fail` earns the **judge** a successful qualification observation. Both labelled exchanges must pass.
2. Open the [desk contract](museum-hours.yaml). The subject is now the desk. The `agrees` criterion invokes the same `reference-checker`, using `rubric: {from-input: reference}`. The same Monday exchange now earns the **desk** a failed observation. The [services declaration](mavai-services.yaml) defines the meanings of `pass`, `fail` and `cannot-judge`.
3. Inspect the [mock scenario](mock.yaml). For “Check at reception.” it assigns 0.45 each to pass and fail. A tied maximum is undecided even when the mock nominates a label. The [Python binding and runner](museum.py) supplies the desk responses.

## Run locally

Use Python 3.11 or later. From this directory, prepare dependencies once in an activated Python environment.

```sh
cargo install --locked --version '=0.2.0' mavai-mock-lm
python3 -m pip install 'baseltest[declarative]==0.33.0'
```

Run the rehearsal with a **new** output directory. The script starts and stops its own loopback server, checks its version, checks the qualification requests against the labelled exchanges, and verifies the producer’s saved records.

```sh
python3 rehearse.py --records /tmp/museum-baseltest-records
```

| Run mode | What to inspect |
|---|---|
| Measure | Ten replies yield eight passes, one failure and one undecided tie for `agrees`. The recorded pass rate is 0.8. |
| Explore | The default precision 0 and the declared precision 1 each produce the same ten observations. This fixture holds the replies constant across configurations. |
| Optimize | The two-step sweep records the same counts at both precision settings. |
| Probabilistic test | With threshold 0.5 and 95% confidence the exact test needs nine successes out of ten. The tie leaves eight definite successes and nine possible, giving **INCONCLUSIVE**. |

The YAML records contain the per-criterion counts and bounded choice evidence. The XML verdict records how the undecided observation affected the test.
