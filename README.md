# Retail analytics copilot

**[Try the live demo](https://swatizambre.github.io/retail-analytics-copilot/)**. It runs entirely in your browser.

**Open problem:** natural-language analytics tools give confident wrong numbers. The query runs, the chart looks right, and nobody knows part of the question was ignored.

**Approach:** every meaningful word in a question must be explained by the query plan. If one is not, the copilot asks instead of answering.

## Results

Test split: 27 questions, scored by comparing query results with hand-written SQL.

| | Answered correctly | Rightly asked back | Asked needlessly | **Confident wrong answer** |
| --- | --- | --- | --- | --- |
| Without the word check | 10 | 5 | 2 | **10** |
| With the word check | 10 | 12 | 5 | **0** (95% interval 0–12.5%) |

- **What it fixed:** "Revenue from online orders" used to return all revenue. Now it says it does not know "online".
- **What it cost:** three more needless questions, such as asking what "compare" means.
- **SQL guard:** all 26 hand-written attack queries are blocked.

### Odd and hostile input

| Input | Reply |
| --- | --- |
| "Revenue in Delhi and south" | Asks which one is meant. It used to show an empty result |
| "Revenue in 2030" | Says which dates the data covers |
| "Top cities by revenue" | Asks how many |
| A city the user may not see | Says that access is missing |
| A query that is too slow or overflows | A clear error instead of a server failure |

300 random mixes of known words are tested on every run. Each one is answered with a real number or asked back.

### Can a language model be trusted to plan?

A model may write the plan, but it must quote the words behind each part, and code checks the plan against the question. To test the checks, correct plans were corrupted on purpose. The simulated model also lied by claiming it had used every word.

| Simulated mistake | Stopped |
| --- | --- |
| Wrong metric, date, place, split or ranking | 137 of 137 |
| Ignored a word it did not know, and hid it | **4 of 9** |

The second row is the open part of the problem. If a model claims that "online" belongs to the metric, code cannot always tell.

## How it works

```mermaid
flowchart LR
  Q[Question] --> P[Plan: metric, split, filters]
  P --> W{All words explained?}
  W -- no --> A[Ask the user]
  W -- yes --> C[Compile to SQL]
  C --> R[Add permitted regions]
  R --> D[(Read-only, time-limited)]
  S[Hand-written SQL] --> G[Syntax-tree guard] --> R
```

- **One definition per metric**, and each answer states which one it used.
- **Access rules are added after planning**, so no wording can remove them.
- **Tracing:** OpenTelemetry spans for each step, sent wherever `OTEL_EXPORTER_OTLP_ENDPOINT` points. They hold the metric and row count, never the question.

## Built for production review

- **Signed login:** tokens from any OpenID Connect service, with roles. The service refuses to start without it.
- **Overload and size limits**, health checks, and logs that never contain personal data.
- **Supply chain:** dependencies locked with hashes and scanned on every change. The container runs without privileges on a read-only disk.
- **No region in the token means no access**, not full access.

[docs/OPERATIONS.md](docs/OPERATIONS.md) lists settings, measured capacity, common failures, and what a company must still do before real use.

## Run it

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
retail-copilot ask "Top 3 cities by revenue in 2026"
retail-copilot eval
DEMO_MODE=1 uvicorn retail_copilot.api:create_app --factory
pytest -q
```

**Try a live model** with any service that offers a chat-completions endpoint. Set its key as `MODEL_API_KEY`, then:

```bash
retail-copilot eval --model-url https://provider.example/v1 --model MODEL_NAME
```

The report in `reports/` includes accuracy, tokens and response times. It also includes cost if you add `--input-price` and `--output-price`.

This runs the test questions with and without the checks on the model's plans.

## Still unsolved here

- Zero errors in 27 questions still allows a true rate of up to about 12%. A larger question set from real users is needed.
- The check catches ignored words, not misunderstood ones.
- No live-model results are published yet. `ModelPlanner` has only been tested with simulated replies.

See [docs/DESIGN.md](docs/DESIGN.md) for the security argument.
