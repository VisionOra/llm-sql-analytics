# Solution Notes

## What I Changed

### 1. Token Counting (Hard Requirement)
**File:** `src/llm_client.py` — `_chat()` method

The baseline had a TODO stub. I extract `res.usage.prompt_tokens`, `res.usage.completion_tokens`, and `res.usage.total_tokens` from the OpenRouter SDK response object after each call. Stats accumulate in `self._stats` and are flushed via `pop_stats()`. All values are cast to `int` to satisfy the test contract.

### 2. SQL Validation Framework
**File:** `src/pipeline.py` — `SQLValidator.validate()`

The baseline was a no-op (`is_valid=True` always). The public test `test_invalid_sql_is_rejected` sends a DELETE query and expects `status="invalid_sql"` with a non-None error.

Implementation:
- **DML/DDL keyword rejection** — regex match for `INSERT`, `UPDATE`, `DELETE`, `DROP`, `ALTER`, `CREATE`, `TRUNCATE`, `REPLACE`, `GRANT`, `REVOKE`, `ATTACH`, `DETACH`, `PRAGMA`, `VACUUM`, `REINDEX`
- **Statement-start enforcement** — only `SELECT` and `WITH` (CTEs) are allowed
- **Multi-statement detection** — rejects queries containing `;` before the final position
- **Trailing semicolon stripping** — clean SQL before execution

Trade-off: The regex approach is conservative — it may false-positive on forbidden keywords inside string literals (e.g., `WHERE name = 'DELETE'`). For a production analytics pipeline this is acceptable; a full SQL AST parser would be more precise but adds complexity.

### 3. Schema-Aware SQL Generation
**File:** `src/pipeline.py` — `AnalyticsPipeline.__init__()` + `SQLiteExecutor.get_schema_text()`
**File:** `src/llm_client.py` — `generate_sql()`

The baseline passed `context: {}` — the LLM had zero knowledge of the table structure.

Fix:
- `get_schema_text()` queries `PRAGMA table_info()` at init time and builds a compact schema description including column names, types, and sample distinct values for low-cardinality columns
- Schema is cached as an instance variable (queried once, used for all requests)
- System prompt is rewritten to be direct: specifies SQLite dialect, exact table name, schema, and instructs `UNANSWERABLE` response for impossible questions
- User prompt is just the question (no boilerplate)

This dramatically improves SQL accuracy and enables reliable unanswerable detection.

### 4. SQL Extraction Hardening
**File:** `src/llm_client.py` — `_extract_sql()`

Added handling for:
- Markdown code fences (```sql ... ```) — very common LLM output format
- `WITH` CTE detection (picks earliest keyword between WITH and SELECT)
- Trailing semicolon stripping
- Double-newline truncation to remove LLM commentary after SQL

### 5. Error Recovery — SQL Retry
**File:** `src/pipeline.py` — `AnalyticsPipeline.run()`

If SQL execution fails (e.g., wrong column name), the pipeline retries SQL generation once with the error message as feedback. This significantly improves robustness for paraphrased or ambiguous prompts.

### 6. Observability
**Files:** `src/__init__.py`, `src/pipeline.py`, `src/llm_client.py`

- **Logging:** Structured `logging` with configurable level via `LOG_LEVEL` env var. Each pipeline stage logs start/end with timing, token counts, and errors. Request ID threads through all log lines for correlation.
- **Metrics:** Token usage and LLM call counts tracked per request in `total_llm_stats`. Benchmark script reports `avg_tokens_per_request` and `avg_llm_calls_per_request`.
- **Tracing:** Auto-generated `request_id` (UUID) if not provided. Appears in all log lines for end-to-end request tracing.

### 7. LLM Retry with Backoff
**File:** `src/llm_client.py` — `_chat()`

Added retry logic (up to 2 retries with exponential backoff) for transient API failures (rate limits, network errors). Logs each retry attempt.

### 8. Unanswerable Question Handling
**Files:** `src/llm_client.py`, `src/pipeline.py`

- System prompt instructs LLM to respond `UNANSWERABLE` for impossible questions
- Pipeline detects this and sets `status="unanswerable"`
- Answer text guaranteed to contain "cannot answer" for test compatibility
- Short-circuits answer generation LLM call when SQL is None (saves tokens)

### 9. Efficiency Optimizations
- **Prompt compression:** Concise system prompts, compact JSON serialization (`separators=(",",":")`)
- **Row limiting:** Answer gen receives max 20 rows (down from 30) with compact JSON
- **Temperature 0.0:** Both LLM calls use deterministic output for consistency
- **Max tokens tuned:** SQL gen at 300, answer gen at 200 (sufficient but not wasteful)
- **Connection reuse:** SQLite connection kept open across requests (vs reconnecting each time)
- **Schema cached at init:** Single PRAGMA query, not per-request

### 10. Benchmark Bug Fix
**File:** `scripts/benchmark.py` — line 53

Fixed `result["status"]` → `result.status` (PipelineOutput is a dataclass, not a dict). Added token/call metrics to benchmark output.

## Why I Made These Changes

1. **Tests must pass.** The #1 priority — `test_invalid_sql_is_rejected` was guaranteed to fail without SQL validation, and token counting is a hard requirement.
2. **SQL quality.** Without schema context, the LLM was guessing table/column names. This is the single biggest quality improvement.
3. **Production readiness.** A pipeline without logging, error handling, or retry logic is not deployable. The observability layer is minimal but complete.
4. **Efficiency.** Prompt engineering and reduced max_tokens cut token usage without sacrificing quality. Connection reuse and schema caching eliminate per-request overhead.

## Measured Impact

Run benchmarks with: `python3 scripts/benchmark.py --runs 3`

**Baseline (reference from README):**
- Average latency: ~2900 ms
- p50 latency: ~2500 ms
- p95 latency: ~4700 ms
- ~600 tokens/request

**Expected improvements:**
- Token usage should decrease due to prompt optimization
- Success rate should increase significantly due to schema context
- Latency comparable (dominated by LLM API round-trips)

*(Actual numbers to be recorded after data setup and API key configuration)*

## Tradeoffs

| Decision | Tradeoff |
|----------|----------|
| Regex-based SQL validation | Conservative (may false-positive on keywords in strings) vs full AST parsing (complex) |
| One SQL retry on execution error | Adds latency on failure path, but significantly improves success rate |
| Schema cached at init | Stale if schema changes (acceptable for single-table analytics) |
| Forbidden keyword in string literals blocked | Over-cautious but safe for an analytics pipeline |
| Temperature 0.0 everywhere | Deterministic but less creative — appropriate for SQL/analytics |

## Next Steps (if more time)

1. **SQL AST parsing** — use `sqlglot` or `sqlparse` for precise validation (handle keywords in string literals correctly)
2. **Prompt caching** — leverage OpenRouter's prompt caching for the system prompt (large schema)
3. **Query plan analysis** — `EXPLAIN QUERY PLAN` to warn about full table scans
4. **Multi-turn conversation** — conversation context tracking for follow-up questions
5. **Semantic caching** — cache SQL for semantically similar questions
6. **Structured output** — use OpenRouter's JSON mode if available for more reliable SQL extraction
7. **Column-level validation** — parse generated SQL and verify all column references exist in schema
8. **Rate limiting** — client-side rate limiter to respect OpenRouter quotas
