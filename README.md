# Retail analytics copilot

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

## Run it

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
retail-copilot ask "Top 3 cities by revenue in 2026"
retail-copilot eval
uvicorn retail_copilot.api:create_app --factory
pytest -q
```

## Still unsolved here

- Zero errors in 27 questions still allows a true rate of up to about 12%. A larger question set from real users is needed.
- The check catches ignored words, not misunderstood ones.
- `ModelPlanner` can use a language model for freer wording, but it does not have the word check yet and has only been tested with a mock.

See [docs/DESIGN.md](docs/DESIGN.md) for the security argument.
