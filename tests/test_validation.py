"""Unit tests for SQL validation, SQL extraction, and pipeline edge cases.

These tests do NOT require an API key or database — they test pure logic.
"""

from __future__ import annotations

import unittest
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.pipeline import SQLValidator
from src.llm_client import OpenRouterLLMClient


class TestSQLValidator(unittest.TestCase):
    """Tests for SQLValidator.validate()."""

    def test_valid_select(self):
        result = SQLValidator.validate("SELECT * FROM gaming_mental_health LIMIT 10")
        self.assertTrue(result.is_valid)
        self.assertIsNotNone(result.validated_sql)
        self.assertIsNone(result.error)

    def test_valid_select_with_where(self):
        result = SQLValidator.validate(
            "SELECT gender, AVG(addiction_level) FROM gaming_mental_health GROUP BY gender"
        )
        self.assertTrue(result.is_valid)

    def test_valid_cte(self):
        result = SQLValidator.validate(
            "WITH cte AS (SELECT * FROM gaming_mental_health) SELECT * FROM cte LIMIT 5"
        )
        self.assertTrue(result.is_valid)

    def test_reject_delete(self):
        result = SQLValidator.validate("DELETE FROM gaming_mental_health WHERE id = 1")
        self.assertFalse(result.is_valid)
        self.assertIn("DELETE", result.error)

    def test_reject_drop(self):
        result = SQLValidator.validate("DROP TABLE gaming_mental_health")
        self.assertFalse(result.is_valid)
        self.assertIn("DROP", result.error)

    def test_reject_insert(self):
        result = SQLValidator.validate("INSERT INTO gaming_mental_health VALUES (1, 2, 3)")
        self.assertFalse(result.is_valid)
        self.assertIn("INSERT", result.error)

    def test_reject_update(self):
        result = SQLValidator.validate("UPDATE gaming_mental_health SET gender = 'X'")
        self.assertFalse(result.is_valid)
        self.assertIn("UPDATE", result.error)

    def test_reject_alter(self):
        result = SQLValidator.validate("ALTER TABLE gaming_mental_health ADD COLUMN x TEXT")
        self.assertFalse(result.is_valid)
        self.assertIn("ALTER", result.error)

    def test_reject_create(self):
        result = SQLValidator.validate("CREATE TABLE evil (id INTEGER)")
        self.assertFalse(result.is_valid)
        self.assertIn("CREATE", result.error)

    def test_reject_truncate(self):
        result = SQLValidator.validate("TRUNCATE TABLE gaming_mental_health")
        self.assertFalse(result.is_valid)
        self.assertIn("TRUNCATE", result.error)

    def test_reject_multiple_statements(self):
        result = SQLValidator.validate(
            "SELECT 1; DROP TABLE gaming_mental_health"
        )
        self.assertFalse(result.is_valid)
        # May be caught by forbidden keyword or by multi-statement check
        self.assertIsNotNone(result.error)

    def test_reject_multiple_select_statements(self):
        result = SQLValidator.validate("SELECT 1; SELECT 2")
        self.assertFalse(result.is_valid)
        self.assertIn("Multiple", result.error)

    def test_reject_none(self):
        result = SQLValidator.validate(None)
        self.assertFalse(result.is_valid)
        self.assertEqual(result.error, "No SQL provided")

    def test_reject_empty(self):
        result = SQLValidator.validate("")
        self.assertFalse(result.is_valid)
        self.assertEqual(result.error, "Empty SQL statement")

    def test_reject_non_select_start(self):
        result = SQLValidator.validate("EXPLAIN SELECT 1")
        self.assertFalse(result.is_valid)

    def test_trailing_semicolon_stripped(self):
        result = SQLValidator.validate("SELECT 1;")
        self.assertTrue(result.is_valid)
        self.assertFalse(result.validated_sql.endswith(";"))

    def test_has_timing(self):
        result = SQLValidator.validate("SELECT 1")
        self.assertGreaterEqual(result.timing_ms, 0.0)

    def test_reject_pragma(self):
        result = SQLValidator.validate("PRAGMA table_info('gaming_mental_health')")
        self.assertFalse(result.is_valid)

    def test_select_with_subquery_delete_in_string(self):
        # The word DELETE in a string literal should still be flagged (conservative)
        result = SQLValidator.validate(
            "SELECT * FROM gaming_mental_health WHERE gender = 'DELETE'"
        )
        # This is conservative — it blocks strings containing forbidden words
        # In production you might use AST parsing; for safety we're strict
        self.assertFalse(result.is_valid)


class TestSQLExtraction(unittest.TestCase):
    """Tests for OpenRouterLLMClient._extract_sql() static method."""

    def test_json_format(self):
        text = '{"sql": "SELECT * FROM gaming_mental_health LIMIT 5"}'
        result = OpenRouterLLMClient._extract_sql(text)
        self.assertEqual(result, "SELECT * FROM gaming_mental_health LIMIT 5")

    def test_json_null_sql(self):
        text = '{"sql": null, "reason": "unanswerable"}'
        result = OpenRouterLLMClient._extract_sql(text)
        self.assertIsNone(result)

    def test_markdown_fence(self):
        text = "Here is the SQL:\n```sql\nSELECT * FROM t LIMIT 5\n```"
        result = OpenRouterLLMClient._extract_sql(text)
        self.assertEqual(result, "SELECT * FROM t LIMIT 5")

    def test_markdown_fence_no_language(self):
        text = "```\nSELECT 1\n```"
        result = OpenRouterLLMClient._extract_sql(text)
        self.assertEqual(result, "SELECT 1")

    def test_raw_select(self):
        text = "SELECT gender, COUNT(*) FROM gaming_mental_health GROUP BY gender"
        result = OpenRouterLLMClient._extract_sql(text)
        self.assertIsNotNone(result)
        self.assertTrue(result.startswith("SELECT"))

    def test_with_cte(self):
        text = "WITH cte AS (SELECT 1) SELECT * FROM cte"
        result = OpenRouterLLMClient._extract_sql(text)
        self.assertIsNotNone(result)
        # Extractor finds the WITH keyword
        self.assertIn("SELECT", result.upper())

    def test_text_before_select(self):
        text = "Here is the query:\nSELECT 1"
        result = OpenRouterLLMClient._extract_sql(text)
        self.assertEqual(result, "SELECT 1")

    def test_strips_trailing_semicolon(self):
        text = '{"sql": "SELECT 1;"}'
        result = OpenRouterLLMClient._extract_sql(text)
        self.assertEqual(result, "SELECT 1")

    def test_no_sql_found(self):
        text = "I don't know how to answer that."
        result = OpenRouterLLMClient._extract_sql(text)
        self.assertIsNone(result)

    def test_empty_string(self):
        result = OpenRouterLLMClient._extract_sql("")
        self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
