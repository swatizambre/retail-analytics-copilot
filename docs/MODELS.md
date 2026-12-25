# Choosing a language model

The project works without any model. You can add one that runs on your computer or one behind a hosted API, and change it without touching the code. A model is written as `provider/model`.

| Provider | Runs where | What to set |
| --- | --- | --- |
| `ollama` | Your computer | Nothing. Get a model with `ollama pull qwen3:8b` |
| `lmstudio`, `vllm` | Your computer or server | Nothing, or `VLLM_API_KEY` if your server wants one |
| `ollama-cloud` | Hosted | `OLLAMA_API_KEY` |
| `openai` | Hosted | `OPENAI_API_KEY` |
| `azure` | Hosted | `AZURE_OPENAI_API_KEY`, and `AZURE_BASE_URL=https://NAME.openai.azure.com/openai/v1` |
| `anthropic` | Hosted | `ANTHROPIC_API_KEY` |
| `gemini` | Hosted | `GEMINI_API_KEY` |
| `groq`, `mistral`, `deepseek`, `openrouter` | Hosted | `GROQ_API_KEY`, `MISTRAL_API_KEY`, `DEEPSEEK_API_KEY`, `OPENROUTER_API_KEY` |
| `custom` | Anywhere | `CUSTOM_BASE_URL`, and `CUSTOM_API_KEY` if needed. For any service with a chat-completions endpoint |

Keys belong in environment variables. They are never accepted in a request and never logged.

## See what is there

```bash
retail-copilot llms                    # every provider, and what is still missing
retail-copilot llms ollama             # the models of one provider
retail-copilot llms ollama/qwen3:8b    # a short test: does it answer, how fast, in the right format?
```

## Settings

| Variable | Meaning |
| --- | --- |
| `LLM` | The model to use. Add more after commas, and each is tried if the one before fails: `ollama/qwen3:8b,openai/MODEL` |
| `LLM_CHOICES` | More models that a caller may pick by name |
| `LLM_TIMEOUT` | Seconds to wait for a reply |
| `LLM_MAX_TOKENS` | Longest reply, 4096 by default. This also limits the cost of a runaway reply |
| `LLM_REASONING` | How much a thinking model should think, such as `none` or `low`. On a small local model, `none` cut a short reply from 6.5 to 0.7 seconds. Less thinking can also mean worse answers, so measure both |
| `OLLAMA_BASE_URL` | Ollama on another computer, such as `http://10.0.0.5:11434/v1`. Every provider has such a variable |

## Pick a model for one request

```bash
export LLM=ollama/qwen3:8b LLM_CHOICES=openai/MODEL
DEMO_MODE=1 uvicorn retail_copilot.api:create_app --factory

curl -X POST localhost:8000/ask -H "X-Demo-User: asha" -H 'X-Demo-Claims: {"regions": ["North"]}' \
  -H "Content-Type: application/json" -d '{"question": "Sales income of grocery in Q3 2026", "llm": "openai/MODEL"}'
```

- `GET /models` lists the names that a caller may use, and says which of them keep the text on this computer.
- **A named model is used alone.** Whoever picks a local model may not want the text to go anywhere else, so no other model takes over.
- `"llm": "off"` uses no model. Only the rules read questions.
- Callers can never add a model or an address. Any other name is refused.
- `planned_by` in each answer names the model, or "rules".

## What happens when something goes wrong

| Problem | Behaviour |
| --- | --- |
| Unknown provider, missing key or missing address | The service does not start and says what to set |
| Timeout, overload or server error | Tried again after a short pause, then the next model |
| The service asks for a wait of more than 10 seconds | The next model at once |
| Three failures in a row | The model is left alone for 30 seconds, then one request tests it |
| Wrong key or unknown model name | A clear message, then the next model |
| The reply is cut off, empty, declined or not in the right format | Counted as a failure. Half an answer is never used |
| Every model fails | The user is asked to rephrase, as without a model |

Error messages never repeat the prompt, the reply or a key.

## How a fixed reply format is kept

Services differ in how they force a model to reply in a given format, and some accept the option without obeying it. The first request therefore tries each way on a tiny example and keeps the first one that works. If none works, the model is only told the format. Code checks the reply in every case.

## Before you use a local model

- **From Docker,** `localhost` is the container itself. Set `OLLAMA_BASE_URL=http://host.docker.internal:11434/v1`.
- **The first request is slow,** because Ollama loads the model. Raise `LLM_TIMEOUT`, or send one request after the start.
- **Long texts:** a prompt that is longer than Ollama's context setting is refused, or cut by older versions. Raise `OLLAMA_CONTEXT_LENGTH` on the Ollama server.
- **Some Ollama models are not local.** Names that end in `cloud` run on Ollama's servers. `GET /models` marks them.

## What was tested

- **Live:** a real Ollama server (0.40.15) with Qwen3 0.6B, and a llama.cpp server.
- **Simulated:** every other provider in the table. The address, key header and request format follow each provider's documentation, but no paid account was used. Run `retail-copilot llms PROVIDER/MODEL` with your own key before you rely on one.
