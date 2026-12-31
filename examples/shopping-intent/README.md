# Compare two shopping intent classifiers

Which handler should receive the shopper's request? The three choices are a basket update, a recipe request and an account-status enquiry. “Add the chickpeas from that recipe to my basket” and “What can I cook with the chickpeas in my basket?” share vocabulary and need different handlers. The nine development inputs cover all three intents in English, German and French. Each expected label stays in the contract. The adapter sends only the model identifier, shopper's text and the service's choice question.

From the repository root, install the released tools once. The local scenario is the shopping fixture from mavai-mock-lm 0.2.0.

```sh
cargo install --locked --version '=0.2.0' mavai-mock-lm
python3 -m venv .shopping-venv
.shopping-venv/bin/python -m pip install 'baseltest[declarative]==0.31.0'
```

Run the rehearsal with a fresh output directory. After setup the command works offline.

```sh
.shopping-venv/bin/python examples/shopping-intent/rehearse.py "$(command -v mavai-mock-lm)" \
    examples/shopping-intent/shopping-system-one-v1.yaml shopping-results
.shopping-venv/bin/mavai compare shopping-results/comparison.json -o shopping-results/comparison.html
```

The script starts a loopback server on an ephemeral port and supplies the public deployment name and pinned fixture revisions through `BASELTEST_SYSTEM_ONE_PROFILES` for that process. It explores both models on the nine development requests, then freezes the higher-scoring candidate for comparison with the incumbent on six separate requests. It writes the two ordinary baselines, their outcome-only evidence, the comparison manifest and the paired report. A changed deadline must refuse the candidate before another request reaches the server.

The held-out comparison has five correct classifications on each side. The candidate fixes the request to double the rice and misses the German question about redeeming reward points. The mock scripts those outcomes so the example can verify the comparison. They provide no accuracy estimate for Laya Multilingual or any other deployed model. The measured invocation latency belongs to the local server. Fixture token counts are synthetic and monetary cost is unavailable in the report.
