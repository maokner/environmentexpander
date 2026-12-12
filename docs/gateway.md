# Optional model gateway

Programmatic generation and exported tool calls work without a model key.
For recommendations, text, joint model-generated fields, or teacher rollouts, configure an HTTPS Chat Completions gateway.

```sh
cp .env.example .env
chmod 600 .env
```

Set `EXPANDER_GATEWAY_API_KEY`, `EXPANDER_GATEWAY_BASE_URL`, and `EXPANDER_GATEWAY_MODEL` in the local `.env`.
The example URL/model are operator defaults, not a requirement to use that provider.
The gateway must support `response_format` with `json_object`; the schema is supplied in the system message and checked locally.
Explicit process variables override repository-local file values.
Values are loaded without interpolation and are excluded from recipes, logs, and cache keys where credentials would otherwise leak.
Do not commit the real `.env`.

```sh
.venv/bin/expander recommend runs/source runs/recommended.json \
  --backend gateway --add-rows 100
.venv/bin/expander build runs/source runs/recommended.json \
  --output runs/builds --cache runs/model-cache
```

Inspect suggested generators and rules before the build.
The saved recipe selects the backend; `--no-model` prohibits model generation.
There is no automatic provider fallback.
You can also pass `--key-file`, `--base-url`, and `--model` to `recommend` or `build` for explicit overrides.

`EXPANDER_GATEWAY_MAX_TOKENS` bounds requested output tokens.
`EXPANDER_GATEWAY_STREAM=1` collects structured content from server-sent events, discards reasoning deltas, and preserves reported usage.
`EXPANDER_GATEWAY_RPM` spaces request starts in one process for keys with a requests-per-minute quota.
An HTTP 429 refusal waits for the server's `Retry-After`, else one pacing interval or a minute, and retries at most `EXPANDER_GATEWAY_RATE_RETRIES` times (default 5).
Other failures are never retried.
`EXPANDER_GATEWAY_THINKING` optionally accepts `enabled` or `disabled` when supported by the provider.
Incomplete, truncated, malformed, oversized, redirected, or failed responses do not publish accepted generation output.
Gateway error bodies are not echoed because they can contain sensitive request details.

With `--cache`, only schema-validated responses are reused, and all row acceptance checks run again.
Cached generation is a recovery mechanism, not evidence of a fresh model rollout.
Actual usage is recorded when the provider returns it; missing usage stays unknown.
Returned-response logs are not a complete billing statement after interrupted requests.
See [generation behavior and caching](generation-pipeline.md) and [teacher versus learner data](../training/README.md).
