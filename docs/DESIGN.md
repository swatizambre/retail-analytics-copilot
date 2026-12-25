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

**Check a model's plan, never repair it.** A repair would hide the mistake. Code finds dates, places, categories, counts, splits and measures in the question by itself, and any disagreement becomes a question to the user. Words such as "excluding" or "growth" stop the plan at once, because it has no way to express them.

**An empty result is a silent error too.** "Delhi and south" became "in Delhi and in the south", which matches nothing, and the empty total looked like an answer. Plans that contradict themselves or fall outside the data are now questions.

**Rules first, a model second.** Rules are fast, free and predictable, so they answer what they fully understand. If they give up, a configured model may try, and its plan passes the same checks. If that fails too, the user sees the question from the rules, because it names the word that was not understood.

**Test what a server really supports.** Some model servers answer "500" to an unknown way of asking for structured output, and others accept it and ignore it. The client tries each way on a tiny schema and uses the first whose reply obeys. Evaluations stop without a score if any call failed. An early run looked normal although every call had failed.

**Limit of the corruption test.** The correct plans come from the rule-based planner, and the checks share its vocabulary. The test therefore covers familiar wording. Only a live model on real questions can show how the checks handle the rest.

**A demo without a server.** The page loads Python in the browser and runs the same package that the tests cover. Nothing has to be hosted, paid for or kept secret.

**The reading is shown.** Each answer states its metric, dates and filters, so a user can spot a wrong one.

## What I would change at scale

1. Close the gap for hidden words, for example by asking a second model which words the plan leaves out.
2. Move row filters into the database's own row-level security, and keep the guard as a second layer.
3. Log questions that were sent back. They are the best list of missing metrics.

**The model is a setting, the checks are not.** Any provider can write the plan, because nothing relies on it being right. Access rules are added after planning and do not depend on the model either.
