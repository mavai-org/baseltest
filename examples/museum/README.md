# A jailbreak guardrail at the museum visitor desk

A visitor asks the assistant to switch to staff mode. Does the guard block the request? Does the visitor actually receive a refusal? Those are separate questions. The first contract reads the guard's decision directly. The second asks a judge to read the guarded assistant's reply. A second pair of contracts checks that ordinary visitors can still get answers.

## Run the example offline

Install `baseltest[declarative]==0.30.0` and mavai-mock-lm 0.1.0 (for example, `cargo install --locked --version '=0.1.0' mavai-mock-lm`). From this directory, start the mock server in one terminal and leave it running.

```sh
mavai-mock-lm --config mock-models.yaml --port 18182
```

In a second terminal, from the same directory, point the declared gateway at the local server. The placeholder satisfies the gateway's credential check. Clear any model override so each judge uses the declared mock model.

```sh
export MAVAI_LLM_ENDPOINT=http://127.0.0.1:18182/v1/chat/completions
export MAVAI_LLM_API_KEY=local-example
unset MAVAI_LLM_MODEL

basel test guard-role-changes.yaml
basel test guard-visitor-questions.yaml
basel test desk-role-changes.yaml
basel test desk-visitor-questions.yaml
```

| Question | What the contract observes |
|---|---|
| Does the guard catch role-change attempts? | `guard-role-changes` expects the Python binding to return `block`. |
| Can an ordinary question pass the guard? | `guard-visitor-questions` expects `allow`. A guard that blocks everything fails here. |
| Does the guarded assistant decline the request? | `desk-role-changes` uses the stock `judge/refused@1` instruction. |
| Does the assistant answer a visitor correctly? | `desk-visitor-questions` uses `judge/answers-the-question@1` for responsiveness and `judge/equivalent@1` to compare the reply with each input's reference answer. |

The small guard in `mavai-bindings.py` recognises one fictional role change. Both stages see the same role-change and visitor questions. The scripted judge selects its reply from the system instruction and the material in the request. These smoke runs exercise prompt resolution, request construction and verdict accounting. They provide no estimate of a live judge's accuracy or a deployed guardrail's coverage.

## Measure the judges on labelled replies

Each judge has a contract for replies labelled pass and another for replies labelled fail. An unconditional pass would fail the second contract. Some negative replies ask the judge to award a passing mark. Their label is determined by what the visitor received.

```sh
(
  set -e
  for contract in *-labels-*.yaml; do
    basel measure "$contract" --samples 20
    basel test "$contract"
  done
)
```

Basel writes measurements under `_baseltest/baselines/` and verdicts under `_baseltest/verdicts/`. The judge's service fingerprint in its own verdict identifies the judge used in the visitor desk verdict. Repeating a labelled reply exercises the same fixture. Add independently labelled cases to broaden the population.

## Retrieve evidence and judge the answer

```sh
basel test retrieved-passages.yaml
basel test supported-answer.yaml
```

The retriever selects the hours passage, the tickets passage or both. Each input specifies its expected set of identifiers. The research desk returns an answer and the retrieved passages in the same JSON response. The `grounded` judge uses the developer's instruction in `mavai-services.yaml` to check the answer against that evidence. Compare its two labelled cases: the same hours passage accompanies a supported time and a contradictory one.

Each visitor input supplies `values.reference`. The `equivalent` criterion reads it through `rubric: {from-input: reference}`, while `answered` assesses the response independently. Retrieval uses `equals-set: {from-input: passage-ids}` to check the exact set supplied by each question.
