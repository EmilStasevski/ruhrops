"""Prompt shared by training, evaluation and serving. Changing it invalidates models."""

from __future__ import annotations

from ruhrops_train.schema import ddl

SYSTEM_PROMPT = (
    "You translate German or English questions about German electricity data into one "
    "DuckDB SELECT statement. Return only the SQL."
)


def messages(question: str, schema_ddl: str | None = None) -> list[dict]:
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": f"{schema_ddl or ddl()}\n\nQuestion: {question}"},
    ]
