# Langfuse for slice 3: research notes

Researched 2026-12-08 against primary sources: langfuse.com docs, the `langfuse-python` source on GitHub (`main`), Pydantic AI docs, the Pydantic AI 2.73.0 source installed in this repo's `.venv`, and OpenTelemetry Python docs and source.

Versions at the time of writing:

- `langfuse` 5.3.0 is the latest release. The SDK docs call v5 the current major version. ([PyPI JSON](https://pypi.org/pypi/langfuse/json), [SDK overview](https://langfuse.com/docs/observability/sdk/overview))
- This repo locks `pydantic-ai-slim` 2.73.0 and `opentelemetry-api` 1.45.2 (`uv.lock`). `opentelemetry-sdk` is not installed yet; `langfuse` would bring it in.

Source-code claims below cite the file on GitHub `main`, or the installed Pydantic AI module path. Line numbers may drift between versions.

---

## 1. Langfuse Cloud Hobby plan, and self-hosting for comparison

### Hobby (free) plan

([pricing](https://langfuse.com/pricing))

| Item | Hobby |
|---|---|
| Price | Free, no credit card required |
| Included usage | 50k units per month. The page lists no overage price for Hobby, so going past the limit seems not to be possible (inferred, not stated). |
| Data access | 30 days. Retention management is not available on Hobby. |
| Users | 2 |
| Projects | Unlimited |
| Support | Community, via GitHub |
| Regions | US, EU, Japan |

- **What a unit is:** each trace, observation, score and facet result counts as one unit. ([pricing](https://langfuse.com/pricing))
- **Cost of one CLI run for us:** about 1 trace plus one observation per span: the agent run, each model request and each tool call. A run with 2 model calls and 1 tool call costs about 5 units. This is an estimate, not a documented figure.
- **Spans from other libraries count too.** Any extra OTel span that reaches Langfuse is a billable observation, so filter out spans we don't want. ([Pydantic AI integration, troubleshooting](https://langfuse.com/integrations/frameworks/pydantic-ai))
- **Base URLs:** EU is the default, `https://cloud.langfuse.com`. The docs also list US, Japan and HIPAA URLs. ([integration page](https://langfuse.com/integrations/frameworks/pydantic-ai), [SDK overview](https://langfuse.com/docs/observability/sdk/overview))

### Self-hosting (comparison only)

- **The current self-hosted server is Langfuse v4, not v3.** Python SDK v5 needs Langfuse Cloud or self-hosted v4.59.0 or later. Self-hosted v3 only works with Python SDK v4. ([SDK overview](https://langfuse.com/docs/observability/sdk/overview), [v4 to v5 upgrade guide](https://langfuse.com/docs/observability/sdk/upgrade-path/python-v4-to-v5.md))
- **Required components:** the Langfuse Web container, the Langfuse Worker container, PostgreSQL, Redis or Valkey, ClickHouse, and S3-compatible blob storage. ([self-hosting](https://langfuse.com/self-hosting))
- **Docker Compose:**
  - It starts 7 containers: web, worker, ai-gateway, ClickHouse, MinIO, Redis and Postgres.
  - Minimum VM: 4 cores, 16 GiB RAM, 100 GiB disk.
  - It runs on a single VM with no high availability, scaling or backups. ([docker compose](https://langfuse.com/self-hosting/deployment/docker-compose), [self-hosting](https://langfuse.com/self-hosting))
- **No v3-specific sizing page was checked.** Resource figures for v3 specifically are not verified.

---

## 2. Pydantic AI and Langfuse through OpenTelemetry

### Recommended setup

([Langfuse Pydantic AI integration](https://langfuse.com/integrations/frameworks/pydantic-ai))

1. Install `langfuse`.
2. Set `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` and `LANGFUSE_BASE_URL`.
3. Call `langfuse = get_client()`. `langfuse.auth_check()` is optional.
4. Call `Agent.instrument_all()`.
5. Run the agent.
6. Call `langfuse.flush()` before exit. The docs say short-lived processes must do this.

**How the pieces connect.** Langfuse attaches its exporter to the global OTel TracerProvider:

- If no global provider is registered yet, Langfuse creates a `TracerProvider` and calls `set_tracer_provider`. ([`resource_manager.py` `_init_tracer_provider`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/resource_manager.py))
- Langfuse adds a `LangfuseSpanProcessor` to that provider. This processor is a `BatchSpanProcessor` that wraps an `OTLPSpanExporter`, which posts to `{base_url}/api/public/otel/v1/traces`. ([`span_processor.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/span_processor.py))
- If no provider is passed, Pydantic AI's `InstrumentationSettings` uses the global one. It gets its tracer under the instrumentation scope `pydantic-ai`. (`pydantic_ai/models/instrumented.py`, installed 2.73.0)

**Gotcha: `instrument=True` no longer exists.** The Langfuse page shows per-agent `Agent(..., instrument=True)`, but Pydantic AI 2.73.0 has no `instrument` constructor parameter (checked with `inspect.signature(Agent.__init__)`). The current options are:

- `Agent.instrument_all(settings)`
- the `agent.instrument = settings` property
- `Agent(..., capabilities=[Instrumentation(settings=InstrumentationSettings(...))])`

([Pydantic AI Logfire / OTel docs](https://pydantic.dev/docs/ai/integrations/logfire/), `pydantic_ai/agent/__init__.py`, `pydantic_ai/capabilities/instrumentation.py`)

For this repo, a per-agent `Instrumentation` capability with an explicit `tracer_provider` avoids global state. That makes it easier to test (see section 4).

### Environment variables

From [`client.py` `Langfuse.__init__`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/client.py):

- **Credentials:** `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY`.
- **Host:** resolved in this order, first match wins:
  1. the `base_url` argument
  2. `LANGFUSE_BASE_URL`
  3. the `host` argument (deprecated)
  4. `LANGFUSE_HOST`
  5. the default, `https://cloud.langfuse.com`

  So `LANGFUSE_HOST` still works, but `LANGFUSE_BASE_URL` is the documented name.
- **Other settings:**
  - `LANGFUSE_TRACING_ENABLED`: the string `false` disables tracing.
  - `LANGFUSE_DEBUG`
  - `LANGFUSE_SAMPLE_RATE`
  - `LANGFUSE_TIMEOUT`: defaults to 5 seconds.
  - `LANGFUSE_TRACING_ENVIRONMENT`
  - `LANGFUSE_RELEASE`
- **Standard OTel:** if `OTEL_SDK_DISABLED=true`, the SDK warns that tracing is disabled.

### Spans and attributes

Pydantic AI's default data format is `version=5`. Sources: [Pydantic AI docs](https://pydantic.dev/docs/ai/integrations/logfire/) and `pydantic_ai/_instrumentation.py` / `capabilities/instrumentation.py`.

| Span | Name | Key attributes |
|---|---|---|
| Agent run (root) | `invoke_agent {agent_name}` | Token usage aggregated over the run as `gen_ai.aggregated_usage.input_tokens` / `output_tokens` / `details.*`, so totals are not double-counted. Messages are in `pydantic_ai.all_messages`. |
| Model request | `chat {model_name}` | `gen_ai.operation.name=chat`, `gen_ai.request.model`, `gen_ai.usage.input_tokens` / `output_tokens`, `gen_ai.input.messages` / `gen_ai.output.messages`, `gen_ai.system_instructions`. A failed request sets the span status to ERROR and records the exception. |
| Tool call | `execute_tool {tool_name}` | `gen_ai.tool.name`, `gen_ai.tool.call.arguments`, `gen_ai.tool.call.result` |
| Retries | (set on the tool or output span) | `pydantic_ai.tool.retry.cause` / `.attempt` / `.max_retries`, and the matching `pydantic_ai.output.retry.*` |

**How Langfuse classifies these spans.** Langfuse treats a span with a model attribute (for example `gen_ai.request.model`) as a **generation**, as a fallback when no explicit type is set. Usage and cost fields apply to generations only. ([Langfuse OTel mapping](https://langfuse.com/integrations/native/opentelemetry.md))

**Which spans get exported.** Since SDK v4, Langfuse exports only:

- spans created by the Langfuse SDK itself
- spans with any `gen_ai.*` attribute
- spans from a known LLM instrumentation scope

The scope allow-list explicitly contains `pydantic-ai`, so all Pydantic AI spans are exported. HTTP-client spans from other libraries are not exported. ([`span_filter.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/span_filter.py), [v3 to v4 upgrade guide](https://langfuse.com/docs/observability/sdk/upgrade-path/python-v3-to-v4.md))

### `include_content`

`InstrumentationSettings(include_content=False)` drops prompts, completions, and tool arguments and results. Other related options:

- `include_binary_content`
- `include_model_request_parameters`
- `version`, which can be 2 to 6. 5 is the default, 6 is opt-in, and 2 to 4 are deprecated.
- `use_aggregated_usage_attribute_names`

The docs I checked do not mention an `event_mode` option. ([Pydantic AI docs](https://pydantic.dev/docs/ai/integrations/logfire/), `pydantic_ai/models/instrumented.py`)

### Flush and shutdown in a CLI

- **`flush()`:** calls `tracer_provider.force_flush()` and drains the score and media queues. It returns `None`. It does not report whether the export succeeded.
- **`shutdown()`:** flushes and then stops the background threads.
- **`atexit`:** the SDK registers `shutdown` with `atexit` when the client is created, so an explicit call is optional. The docs still recommend `flush()` for short-lived processes. ([`client.py` flush/shutdown](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/client.py), [`resource_manager.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/resource_manager.py), [SDK overview](https://langfuse.com/docs/observability/sdk/overview))
- **Flushed data is not readable right away.** Server-side ingestion is asynchronous, and data can take 15 to 30 seconds to appear (`flush` docstring).

### Missing keys or an unreachable host

- **Missing public or secret key:** logs the warning "Authentication error: Langfuse client initialized without public_key. Client will be disabled." No exception is raised. The client then uses an OTel `NoOpTracer`, and `_resources` stays `None`. Because of that, `flush()` does nothing, and **`get_prompt()` raises `Error("SDK is not correctly initialized...")`, even when a `fallback` is passed** (see section 3). ([`client.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/client.py))
  - **Partly inferred:** in this disabled case, Langfuse never sets a global TracerProvider. So if we call `Agent.instrument_all()` without a provider, Pydantic AI's spans go to OTel's default proxy provider and are dropped.
- **Host unreachable or export fails:** the docs say SDK errors are caught and logged, not raised. ([SDK overview](https://langfuse.com/docs/observability/sdk/overview)) In the source:
  - `OTLPSpanExporter.export` returns `SpanExportResult.FAILURE` and logs through the OTel logger. It does not raise. ([OTLP HTTP exporter](https://github.com/open-telemetry/opentelemetry-python/blob/main/exporter/opentelemetry-exporter-otlp-proto-http/src/opentelemetry/exporter/otlp/proto/http/trace_exporter/__init__.py))
  - The batch processor's export timeout is set from the Langfuse `timeout`, 5 seconds by default ([`span_processor.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/span_processor.py)). So `flush()` against a dead host can block for several seconds.
  - **Not verified:** the exact retry count and backoff of the OTLP HTTP client.
- **Design consequence for "warn on stderr".** `flush()` swallows the result, so the CLI cannot get a success flag from it. Options:
  - Wrap or replace the exporter: `Langfuse(span_exporter=...)` accepts any `SpanExporter`, and the wrapper sees `SpanExportResult`.
  - Call `tracer_provider.force_flush()` ourselves. It returns a bool, but that bool only reports a timeout, not an export failure. This is inferred from the OTel SDK and not verified.
  - Attach a logging handler to the `langfuse` and `opentelemetry` loggers.

### Trace-level attributes

Use the module-level `from langfuse import propagate_attributes`. Since SDK v4 this replaces `update_current_trace`. ([integration page](https://langfuse.com/integrations/frameworks/pydantic-ai), [v3 to v4 upgrade guide](https://langfuse.com/docs/observability/sdk/upgrade-path/python-v3-to-v4.md), [`propagation.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/propagation.py))

```python
with propagate_attributes(
    trace_name="stock-agent",
    session_id=...,
    user_id=...,
    tags=[...],
    metadata={...},
    version=...,
    prompt=prompt,
):
    result = await agent.run(question)
```

- **How it works:** it sets the attributes on the current span and stores them in the OTel context. `LangfuseSpanProcessor.on_start` then copies them onto every span created inside the block. Spans that already exist are not updated, so wrap `agent.run` so that the root `invoke_agent` span gets them too.
- **Limits:**
  - `user_id`, `session_id` and `trace_name`: US-ASCII, at most 200 characters.
  - Metadata values: JSON-encoded since v5, and the encoded value is limited to 200 characters.
- **Session ID:** use `session_id` to group the traces of one conversation. That fits future multi-turn chats: one session ID per conversation, with each CLI turn as its own trace. The OTel mapping also accepts `session.id` or `gen_ai.conversation.id`, and `langfuse.session.id` takes precedence. ([OTel mapping](https://langfuse.com/integrations/native/opentelemetry.md))
- **Trace name:** if `trace_name` is not set, the trace name is the root span's name, here `invoke_agent {agent_name}`. ([OTel mapping](https://langfuse.com/integrations/native/opentelemetry.md))
- **Trace input and output:** since v5 these come from the root observation. `set_current_trace_io` was removed. ([v4 to v5 upgrade guide](https://langfuse.com/docs/observability/sdk/upgrade-path/python-v4-to-v5.md))

---

## 3. Prompt management in the Python SDK

### `create_prompt`

Signature (keyword-only):

```python
create_prompt(
    name, prompt, labels=[], tags=None, type="text" | "chat", config=None, commit_message=None
)
```

- A `text` prompt is a string. A `chat` prompt is a list of messages.
- Calling it with an existing `name` **adds a new version**; it does not overwrite.
- Add the `production` label to make a version the one served by default.
- The `latest` label is "reserved and managed by Langfuse", according to the `update_prompt` docstring.
- `tags` apply to all versions of the prompt.

Sources: [`client.py` `create_prompt`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/client.py), [get started](https://langfuse.com/docs/prompt-management/get-started.md).

**Immutability.** The docs imply versions are immutable, since a new call creates a new version. No page I read states it explicitly. **Not verified.**

**Creating a version with identical content.** No source I read says whether this is deduplicated or creates a new version. **Not verified.** Our push command should compare against the current version before calling `create_prompt`, so it doesn't create a version on every push.

### `get_prompt`

Signature:

```python
get_prompt(name, *, version=None, label=None, type="text", cache_ttl_seconds=None,
           fallback=None, max_retries=None, fetch_timeout_seconds=None)
```

([`client.py` `get_prompt`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/client.py))

- **Defaults:**
  - With no `version` and no `label`, the `production` label is fetched. ([get started](https://langfuse.com/docs/prompt-management/get-started.md))
  - Passing both `version` and `label` raises `ValueError`.
  - `max_retries` defaults to 2, with an upper bound of 4.
  - `fetch_timeout_seconds` defaults to the SDK timeout of 5 seconds.
- **Cache:**
  - In-memory, per process. The default TTL is 60 seconds.
  - When an entry has expired, the cached copy is returned immediately and refreshed in a background thread (stale-while-revalidate).
  - `cache_ttl_seconds=0` disables the cache.

  ([caching](https://langfuse.com/docs/prompt-management/features/caching.md))
- **Fetch failure:**
  - **No cache entry, or cache disabled:** if `fallback` is set, the SDK logs a warning and returns a `TextPromptClient` or `ChatPromptClient` with `is_fallback=True` and `version=0`. Without a fallback, the exception is re-raised.
  - **Expired cache entry:** the stale prompt is returned. ([`client.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/client.py))
- **Disabled client (missing keys):** it raises before the fallback logic runs (section 2). So our code must decide "no keys, so use the repo copy" itself, not rely on `fallback=`.
- **Latency:**
  - With no cache, 1,000 sequential fetches from Langfuse Cloud averaged 0.039 seconds (median 0.037). ([caching](https://langfuse.com/docs/prompt-management/features/caching.md))
  - A CLI run is a fresh process, so **the cache never helps: every run fetches over the network** (inference).
  - When the host is down, the worst case is roughly the timeout times the retries before the fallback is returned. Set `fetch_timeout_seconds` and `max_retries` low for the CLI.

### `compile()`

- Variables are written `{{variable}}` and filled with `prompt.compile(var="value")`.
- For a chat prompt, `compile()` returns a list of message dicts. ([get started](https://langfuse.com/docs/prompt-management/get-started.md))
- `prompt.version`, `prompt.name` and `prompt.is_fallback` are available on the returned client.
- **Not verified:** how `compile()` treats a stray `{{...}}` with no matching variable.

### Linking a prompt version when Pydantic AI makes the LLM calls

- **Documented way for third-party instrumentation:** wrap the calls in `with propagate_attributes(prompt=prompt):`. This needs SDK 4.14.0 or later. ([link to traces](https://langfuse.com/docs/prompt-management/features/link-to-traces.md))
  - `prompt` can be a `PromptClient`, or any mapping or object with `name` (str) and `version` (int), such as `{"name": "stock-agent-system", "version": 3}`.
  - **Fallback prompts are never linked.**
  - A prompt set explicitly on a span takes precedence over the propagated one. ([`propagation.py` docstring](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/propagation.py))
- **How it works:** the span processor writes `langfuse.observation.prompt.name` and `langfuse.observation.prompt.version` onto each new span. ([`attributes.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/attributes.py), [`span_processor.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/span_processor.py))
  - The OTel mapping also accepts the shorter `langfuse.prompt.name` / `langfuse.prompt.version`. ([OTel mapping](https://langfuse.com/integrations/native/opentelemetry.md))
  - Setting these attributes by hand on a span would also work according to the mapping table. I did not test this.
- **`update_current_generation(prompt=...)`:** this only applies to generations created with Langfuse's own `@observe` or `start_observation`. It does not fit spans created by Pydantic AI. ([link to traces](https://langfuse.com/docs/prompt-management/features/link-to-traces.md))
- **Trace level vs. generation level:** **only generations are linked.** The docs say "Only generation observations are linked to the prompt." The trace-level view comes from the generations inside it. Pydantic AI's `chat ...` spans carry `gen_ai.request.model`, so Langfuse should infer them as generations and link them. This is inferred from the mapping table and not tested end-to-end. ([link to traces](https://langfuse.com/docs/prompt-management/features/link-to-traces.md), [OTel mapping](https://langfuse.com/integrations/native/opentelemetry.md))

---

## 4. Testing without calling Langfuse

- **OTel in-memory exporter:** `opentelemetry.sdk.trace.export.in_memory_span_exporter.InMemorySpanExporter` has `get_finished_spans()` and `clear()`. Its docstring says it is meant for testing. ([source](https://github.com/open-telemetry/opentelemetry-python/blob/main/opentelemetry-sdk/src/opentelemetry/sdk/trace/export/in_memory_span_exporter.py)) Pair it with `SimpleSpanProcessor`, which exports each span synchronously as it ends, so there is no batching delay in tests. ([OTel SDK export docs](https://opentelemetry-python.readthedocs.io/en/latest/sdk/trace.export.html))
- **Pydantic AI hook:** `InstrumentationSettings(tracer_provider=...)` sends spans to a given provider instead of the global one. ([Pydantic AI docs](https://pydantic.dev/docs/ai/integrations/logfire/), `models/instrumented.py`) The pattern, per test:

  ```python
  exporter = InMemorySpanExporter()
  provider = TracerProvider()
  provider.add_span_processor(SimpleSpanProcessor(exporter))
  agent = build_agent(
      ..., capabilities=[Instrumentation(settings=InstrumentationSettings(tracer_provider=provider))]
  )
  # run with pydantic_ai TestModel / FunctionModel, then:
  names = [s.name for s in exporter.get_finished_spans()]
  ```

  Pydantic AI's docs give no `InMemorySpanExporter` example. This pattern is assembled from the documented `tracer_provider` hook.
- **Langfuse SDK hooks:** none of the pages I read describe a dedicated test mode. The constructor offers:
  - `span_exporter=`: replaces the OTLP exporter, so an `InMemorySpanExporter` captures exactly what would be sent to Langfuse, including `langfuse.*` attributes and filtering.
  - `tracer_provider=`: avoids touching the global provider.
  - `tracing_enabled=False`

  ([`client.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/client.py))
- **Global state leaks to watch for:**
  1. **`set_tracer_provider` can only be called once per process.** Later calls log "Overriding of current TracerProvider is not allowed" and are ignored. ([OTel API docs](https://opentelemetry-python.readthedocs.io/en/latest/api/trace.html), [source](https://github.com/open-telemetry/opentelemetry-python/blob/main/opentelemetry-api/src/opentelemetry/trace/__init__.py)) Langfuse sets it implicitly the first time a client is created without `tracer_provider=`. So: pass providers explicitly, and never let tests build a default `Langfuse()`.
  2. **`Agent.instrument_all()` sets a class-level default (`Agent._instrument_default`)** that persists across tests (`agent/__init__.py`). Prefer per-agent capabilities.
  3. **Langfuse clients are singletons per public key**, held in `LangfuseResourceManager._instances`. Each one also registers an `atexit` handler. `LangfuseResourceManager.reset()` shuts down and clears all instances, but it is a private module (`langfuse._client.resource_manager`). ([`resource_manager.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/resource_manager.py), [`get_client.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/get_client.py))
  4. **Environment variables:** tests should `monkeypatch.delenv` the `LANGFUSE_*` variables so a developer's local keys never cause real exports.

---

## 5. Gotchas

- **Python 3.14:** `langfuse` 5.3.0 needs Python 3.11 or later and lists classifiers for 3.11 through 3.15, including 3.14. ([PyPI JSON](https://pypi.org/pypi/langfuse/json))
- **OTel dependency:** it requires `opentelemetry-api`, `opentelemetry-sdk` and `opentelemetry-exporter-otlp-proto-http`, each `>=1.45.0,<2`, plus `httpx<1` and `pydantic>=2,<3`. The repo already locks `opentelemetry-api` 1.45.2, which is compatible. ([PyPI JSON](https://pypi.org/pypi/langfuse/json))
- **SDK major version:** v5 is current. Most blog posts and older examples use v2 or v3 APIs such as `update_current_trace` and `langfuse_context`, which no longer apply. v4 and v5 changes that matter here:
  - span filtering
  - `propagate_attributes`
  - JSON-encoded metadata
  - gzip span export, which can be turned off with `LANGFUSE_OTEL_COMPRESSION=none`

  ([upgrade path](https://langfuse.com/docs/observability/sdk/upgrade-path), [v3 to v4](https://langfuse.com/docs/observability/sdk/upgrade-path/python-v3-to-v4.md), [v4 to v5](https://langfuse.com/docs/observability/sdk/upgrade-path/python-v4-to-v5.md))
- **Existing global TracerProvider:** if one is already registered, Langfuse attaches its processor to it rather than replacing it, and ignores `id_generator`. Pass `Langfuse(tracer_provider=my_provider)` to keep Langfuse isolated. ([`resource_manager.py` `_init_tracer_provider`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/resource_manager.py))
- **Langfuse docs lag behind Pydantic AI:** the integration page's `instrument=True` example does not match Pydantic AI 2.73's API (section 2).
- **`auth_check()` is described inconsistently:** some docs say it raises, others say it returns a bool ([SDK overview](https://langfuse.com/docs/observability/sdk/overview)). In the source it returns `True`, returns `False` when the client is not initialized, and raises on API errors. It is blocking and "discouraged" in production code. ([`client.py`](https://github.com/langfuse/langfuse-python/blob/main/langfuse/_client/client.py))
- **Prompt fetch latency:** about 40 ms per fetch on Cloud, paid on every CLI run because the cache is per process. A dead host can add seconds, so set `fetch_timeout_seconds` and `max_retries` low (section 3).
- **Flush time on exit:** a dead host can make `flush()` block for about the export timeout, 5 seconds by default. Consider lowering `LANGFUSE_TIMEOUT` for the CLI.

---

## Open questions / unverified

- Whether `create_prompt` with content identical to the latest version creates a new version or is deduplicated. Also, explicit documentation that versions are immutable.
- Retry count and backoff of the OTLP HTTP exporter when the host is unreachable, and so the real worst-case `flush()` duration.
- Whether `tracer_provider.force_flush()` returning `True` means the export succeeded, or only that it did not time out. This matters for the "warn on stderr" requirement; an exporter wrapper is the reliable option.
- End-to-end check that Pydantic AI `chat ...` spans show up as generations in Langfuse, with tokens and the linked prompt version. This needs one real-model run.
- Whether Langfuse maps `gen_ai.input.messages` / `gen_ai.output.messages` (Pydantic AI format version 5) to generation input and output. The mapping page lists `gen_ai.prompt` and `gen_ai.completion` but does not mention these.
- Whether Pydantic AI's MCP client propagates trace context to the MCP server. Not needed for slice 3, since tracing is agent-side only.
- How `compile()` behaves with missing or extra variables.
- Self-hosted v3 (as opposed to v4) minimum resources.
- The exact Hobby behaviour when the 50k units per month are exceeded.
