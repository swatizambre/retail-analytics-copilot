# Operating the retail analytics copilot

## Settings

| Variable | Meaning |
| --- | --- |
| `AUTH_JWKS_URL`, `AUTH_ISSUER`, `AUTH_AUDIENCE` | Your sign-in service (OpenID Connect). Without them the service does not start |
| `DEMO_MODE=1` | Accepts unsigned identities in `X-Demo-User`, `X-Demo-Roles` and `X-Demo-Claims`. Only for one computer |
| `RETAIL_DB` | SQLite file with the tables from `database.py`. Without it, demo data is used |
| `LLM`, `LLM_CHOICES`, and a key such as `OPENAI_API_KEY` | Optional language models, see [MODELS.md](MODELS.md) |
| `MAX_IN_FLIGHT` | Requests at the same time in one process. More get "503, try again" at once |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | Where to send traces |

`/healthz` says that the process is alive. `/readyz` says that it can work. Restart on the first, and stop sending traffic on the second.

## Capacity

Measured on a shared two-core machine, one process, with the load generator on the same machine. Real hardware will differ, so measure again.

| Request | Callers | Per second | Median | 95th percentile |
| --- | --- | --- | --- | --- |
| Question | 1 | 176 | 6 ms | 9 ms |
| Question | 16 | 211 | 72 ms | 127 ms |

Memory stayed between 76 and 78 MB over 16,000 requests.

## What to watch

- **Share of 503 replies:** a rising share means that more processes are needed.
- **95th percentile response time**, from traces or from the access log.
- **Share of questions sent back:** the best list of missing measures and words.
- **Accounts without valid regions (403):** usually a mistake in the sign-in service.


## When something goes wrong

| What you see | Likely cause | What to do |
| --- | --- | --- |
| Replies are correct but the model is never used | It is down or misconfigured, and the fallback works | Search the log for "model", and run `retail-copilot llms PROVIDER/MODEL` |
| Everyone gets 403 | The token has no `regions` claim | Add it in the sign-in service |
| "query took too long" | A heavy SQL query | Add an index or a summary table. Do not raise the limit first |
| A number looks wrong | The definition may differ from the reader's | Compare the sentence above the result with the definition in `semantic.py` |

## Before real use

This project is a tested foundation, not a finished product. These steps need a company and cannot be done in a repository:

- [ ] Agree each definition in `semantic.py` with finance
- [ ] Connect the real warehouse, with its own row-level security as a second barrier
- [ ] Test at least 300 real questions, which is enough to show an error rate below about 1%
- [ ] Measure a live model before turning on model-written plans
- [ ] An independent security test, and a review by the legal and data protection teams
- [ ] Backups that have been restored at least once
- [ ] Alerts, a person on call, and a way to switch the service off
