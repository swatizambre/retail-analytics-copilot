# Retail analytics copilot

**[Try the live demo](https://swatizambre.github.io/retail-analytics-copilot/)**. It runs entirely in your browser.

**Open problem:** natural-language analytics tools give confident wrong numbers. The query runs, the chart looks right, and nobody knows part of the question was ignored.

**Approach:** every meaningful word in a question must be explained by the query plan. If one is not, the copilot asks instead of answering.

## Results

Test split: 40 questions, written after the rules were final and scored by comparing results with hand-written SQL.

| | Answered correctly | Rightly asked back | Asked needlessly | **Confident wrong answer** |
| --- | --- | --- | --- | --- |
| Without the word check | 21 | 5 | 1 | **13** |
| With the word check | 17 | 15 | 7 | **1** (95% interval 0.4–13%) |

- **The one error** had the right numbers with its two columns in the wrong order. It is fixed now, so the report in this repository shows 0.
- **What the check fixed:** "Revenue from repeat buyers" would otherwise return all revenue. Now it says that it does not know "repeat buyers".
- **What it cost:** six more needless questions, such as asking what "came" means in "orders came from the west".
- **Comparisons, exclusions and ranges work:** "Compare Pune and Mumbai", "except clothing", "from April to June 2026", "2025 vs 2026".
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
| Wrong metric, date, place, split or ranking | 321 of 321 |
| Ignored a word it did not know, and hid it | **6 of 19** |

The second row is the open part of the problem. If a model claims that "online" belongs to the metric, code cannot always tell.

**The same with a real model.** Qwen3 0.6B, a very small language model running on Ollama, planned all 40 test questions:

| | Answered correctly | Asked back | **Confident wrong answer** |
| --- | --- | --- | --- |
| Without the checks | 0 | 28 | **12** |
| With the checks | 0 | 40 | **0** |

This model is far too small for the task, and it invented filters nobody asked for. The checks stopped every one. That is why the rules answer first, and a model is asked only when they give up.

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

## Choose any language model

It works without one. To add one, name it as `provider/model`, on your computer or behind a hosted API:

```bash
retail-copilot llms                          # what is available, and what is missing
retail-copilot llms ollama/qwen3:8b          # test one model
retail-copilot ask "Sales income of grocery in Q3 2026" --llm ollama/qwen3:8b

export LLM=ollama/qwen3:8b,openai/MODEL       # for the service: the second is used if the first fails
retail-copilot eval --llm ollama/qwen3:8b   # accuracy, tokens and time, in reports/
```

Built in: Ollama, LM Studio, vLLM, OpenAI, Azure OpenAI, Anthropic, Gemini, Groq, Mistral, DeepSeek, OpenRouter, and any other chat-completions address. Callers may also pick a model for a single request from a list that you control. [docs/MODELS.md](docs/MODELS.md) explains settings, failures and what was tested live.

## Still unsolved here

- One error in 40 questions still allows a true rate of up to about 13%. A larger question set from real users is needed.
- The check catches ignored words, not misunderstood ones.
- Only a very small language model has been tested. A larger one should answer more, and `retail-copilot eval --llm` measures it.

See [docs/DESIGN.md](docs/DESIGN.md) for the security argument.
