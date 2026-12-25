# Design

## Silent errors come from ignored words

A planner that recognises "revenue" and "2026" will happily answer "revenue from loyalty members in 2026". The number is real but answers another question. Treating unexplained words as a stop condition turns this silent failure into a visible one. The ablation in `reports/results.json` measures exactly that change.

## Security argument for the SQL guard

The guard works on the parsed syntax tree, with lists of what is allowed. Anything unknown is refused.

**Row-level access.** Each table is replaced by a filtered copy of itself, so an `OR` or a join cannot reach other regions. Adding a condition to the outer `WHERE` would not give that guarantee.

**Property test.** For randomly generated queries, the filtered result must equal the result of the original query on a database where other regions were physically deleted. This checks behaviour without needing the right answer in advance.

**A bug this review found.** An alias named after a hidden column, as in `SELECT 1 AS customer_id, customer_id FROM sales`, was first accepted because the name looked like a known alias. Hidden names are now refused everywhere, and the query is part of the attack set.

**Second layer.** Queries run on a read-only connection with a time limit, so a missed case cannot write or run forever.

## Decisions

**A plan, not SQL.** A model returns a small typed plan that code compiles. The space of possible mistakes is far smaller than with free SQL.

**The reading is shown.** Each answer states its metric, dates and filters, so a user can spot a wrong one.

## What I would change at scale

1. Apply the word check to model-written plans, by asking the model which words support each field.
2. Move row filters into the database's own row-level security, and keep the guard as a second layer.
3. Log questions that were sent back. They are the best list of missing metrics.
