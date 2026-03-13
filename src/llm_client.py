from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

from src.types import SQLGenerationOutput, AnswerGenerationOutput

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "openai/gpt-5-nano"
_MAX_RETRIES = 2
_RETRY_BACKOFF_S = 1.0


class OpenRouterLLMClient:
    """LLM client using the OpenRouter SDK for chat completions."""

    provider_name = "openrouter"

    def __init__(self, api_key: str, model: str | None = None) -> None:
        try:
            from openrouter import OpenRouter
        except ModuleNotFoundError as exc:
            raise RuntimeError("Missing dependency: install 'openrouter'.") from exc
        self.model = model or os.getenv("OPENROUTER_MODEL", DEFAULT_MODEL)
        self._client = OpenRouter(api_key=api_key)
        self._reset_stats()

    def _reset_stats(self) -> None:
        self._stats: dict[str, int] = {
            "llm_calls": 0,
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
        }

    def _chat(self, messages: list[dict[str, str]], temperature: float, max_tokens: int) -> str:
        last_exc: Exception | None = None
        current_max_tokens = max_tokens
        for attempt in range(_MAX_RETRIES + 1):
            try:
                start = time.perf_counter()
                res = self._client.chat.send(
                    messages=messages,
                    model=self.model,
                    temperature=temperature,
                    max_tokens=current_max_tokens,
                    stream=False,
                )
                latency = (time.perf_counter() - start) * 1000

                # Token counting
                usage = getattr(res, "usage", None)
                if usage:
                    pt = getattr(usage, "prompt_tokens", 0) or 0
                    ct = getattr(usage, "completion_tokens", 0) or 0
                    tt = getattr(usage, "total_tokens", 0) or (pt + ct)
                    self._stats["prompt_tokens"] += int(pt)
                    self._stats["completion_tokens"] += int(ct)
                    self._stats["total_tokens"] += int(tt)
                self._stats["llm_calls"] += 1

                logger.debug(
                    "LLM call completed | model=%s attempt=%d latency_ms=%.1f tokens=%s",
                    self.model, attempt + 1, latency,
                    {k: v for k, v in self._stats.items() if k != "llm_calls"},
                )

                choices = getattr(res, "choices", None) or []
                if not choices:
                    raise RuntimeError("OpenRouter response contained no choices.")

                msg = getattr(choices[0], "message", None)
                content = getattr(msg, "content", None)

                if isinstance(content, str) and content.strip():
                    return content.strip()

                # Reasoning models may return content=None when reasoning
                # exhausts the token budget. Retry with a higher budget.
                raise RuntimeError(
                    "OpenRouter response content is empty (reasoning model may need more tokens)."
                )

            except Exception as exc:
                last_exc = exc
                if attempt < _MAX_RETRIES:
                    wait = _RETRY_BACKOFF_S * (2 ** attempt)
                    # Increase token budget on retry for reasoning models
                    current_max_tokens = min(current_max_tokens * 2, 16384)
                    logger.warning(
                        "LLM call failed (attempt %d/%d), retrying in %.1fs with max_tokens=%d: %s",
                        attempt + 1, _MAX_RETRIES + 1, wait, current_max_tokens, exc,
                    )
                    time.sleep(wait)
                else:
                    logger.error("LLM call failed after %d attempts: %s", _MAX_RETRIES + 1, exc)

        raise last_exc  # type: ignore[misc]

    @staticmethod
    def _extract_sql(text: str) -> str | None:
        """Extract SQL from LLM response. Handles JSON, markdown fences, and raw SQL."""
        cleaned = text.strip()

        # Try JSON extraction: {"sql": "SELECT ..."}
        if cleaned.startswith("{") and cleaned.endswith("}"):
            try:
                parsed = json.loads(cleaned)
                sql = parsed.get("sql")
                if sql is None:
                    return None
                if isinstance(sql, str) and sql.strip():
                    return sql.strip().rstrip(";")
                return None
            except json.JSONDecodeError:
                pass

        # Try markdown code fence: ```sql ... ``` or ``` ... ```
        fence_match = re.search(r"```(?:sql)?\s*\n?(.*?)```", cleaned, re.DOTALL | re.IGNORECASE)
        if fence_match:
            sql_block = fence_match.group(1).strip()
            if sql_block:
                return sql_block.rstrip(";")

        # Fallback: find any SQL statement keyword
        lower = cleaned.lower()
        best_idx = -1
        for keyword in ("with ", "select ", "delete ", "insert ", "update ", "drop ", "alter ", "create ", "truncate "):
            idx = lower.find(keyword)
            if idx >= 0 and (best_idx < 0 or idx < best_idx):
                best_idx = idx
        if best_idx >= 0:
            raw = cleaned[best_idx:].strip()
            # Remove trailing markdown or text after the SQL
            raw = re.split(r"\n\s*\n", raw)[0]
            return raw.rstrip(";")

        return None

    def generate_sql(self, question: str, context: dict) -> SQLGenerationOutput:
        schema_text = context.get("schema_text", "")
        table_name = context.get("table_name", "gaming_mental_health")

        system_prompt = (
            "You are a SQLite SQL expert. Given a user question, generate a SQL query for the table below.\n"
            "Rules:\n"
            "- Output ONLY the raw SQL statement. No explanation, no markdown, no wrapping.\n"
            "- Use ONLY columns that exist in the schema below.\n"
            "- Table name: " + table_name + "\n"
            "- If the user asks for a modification (INSERT, UPDATE, DELETE, DROP, etc.), "
            "still output that SQL statement as-is.\n"
            "- If the question asks about data or columns that do NOT exist in the schema, "
            "respond with exactly: UNANSWERABLE\n"
            "\nSchema:\n" + schema_text
        )
        user_prompt = question

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        start = time.perf_counter()
        error = None
        sql = None

        # Retry SQL extraction up to 2 times (reasoning models are nondeterministic)
        for sql_attempt in range(2):
            try:
                text = self._chat(
                    messages=messages,
                    temperature=0.0,
                    max_tokens=8192,
                )
                logger.debug("SQL generation raw response (attempt %d): %s", sql_attempt + 1, text[:500])

                if "UNANSWERABLE" in text.upper():
                    sql = None
                    error = "LLM determined question is unanswerable with available schema"
                    break
                else:
                    sql = self._extract_sql(text)
                    if sql is not None:
                        error = None
                        break
                    if sql_attempt == 0:
                        logger.info("SQL extraction failed, retrying generation")
                    else:
                        error = "Could not extract SQL from LLM response"
            except Exception as exc:
                error = str(exc)
                logger.error("SQL generation failed: %s", exc)
                break

        timing_ms = (time.perf_counter() - start) * 1000
        llm_stats = self.pop_stats()
        llm_stats["model"] = self.model

        return SQLGenerationOutput(
            sql=sql,
            timing_ms=timing_ms,
            llm_stats=llm_stats,
            error=error,
        )

    def generate_answer(self, question: str, sql: str | None, rows: list[dict[str, Any]]) -> AnswerGenerationOutput:
        zero_stats = {
            "llm_calls": 0, "prompt_tokens": 0,
            "completion_tokens": 0, "total_tokens": 0,
            "model": self.model,
        }

        if not sql:
            return AnswerGenerationOutput(
                answer="I cannot answer this question because the required data is not available in the database schema. Please rephrase using known survey fields.",
                timing_ms=0.0,
                llm_stats=dict(zero_stats),
                error=None,
            )
        if not rows:
            return AnswerGenerationOutput(
                answer="The query executed successfully but returned no rows.",
                timing_ms=0.0,
                llm_stats=dict(zero_stats),
                error=None,
            )

        # Compact row serialization — limit to 20 rows to save tokens
        rows_json = json.dumps(rows[:20], separators=(",", ":"))

        system_prompt = (
            "You are a concise analytics assistant. "
            "Answer the question using ONLY the provided query results. "
            "Do not invent data. Be brief and precise."
        )
        user_prompt = (
            f"Question: {question}\n\n"
            f"SQL: {sql}\n\n"
            f"Results:\n{rows_json}\n\n"
            "Answer concisely."
        )

        start = time.perf_counter()
        error = None
        answer = ""

        try:
            answer = self._chat(
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                temperature=0.0,
                max_tokens=8192,
            )
        except Exception as exc:
            error = str(exc)
            answer = f"Error generating answer: {error}"
            logger.error("Answer generation failed: %s", exc)

        timing_ms = (time.perf_counter() - start) * 1000
        llm_stats = self.pop_stats()
        llm_stats["model"] = self.model

        return AnswerGenerationOutput(
            answer=answer,
            timing_ms=timing_ms,
            llm_stats=llm_stats,
            error=error,
        )

    def pop_stats(self) -> dict[str, Any]:
        out = dict(self._stats)
        self._reset_stats()
        return out


def build_default_llm_client() -> OpenRouterLLMClient:
    api_key = os.getenv("OPENROUTER_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("OPENROUTER_API_KEY is required.")
    return OpenRouterLLMClient(api_key=api_key)
