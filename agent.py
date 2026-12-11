from __future__ import annotations

import csv
from datetime import datetime
import json
import os
from pathlib import Path
import random
import re
import sqlite3
import time
from typing import Any, Optional

from dotenv import load_dotenv
from faker import Faker
from google import genai
from google.genai import types
from google.genai.errors import APIError, ServerError

from bi_exporter import export_bi_bundle
from clarity_normalizer import normalize_query_results
from dashboard_exporter import DEFAULT_OUTPUT_DIR, export_html_dashboard, resolve_output_path
from excel_exporter import export_excel_report
from file_ingestor import ingest_file_into_sqlite, query_across_databases
from models import BulkDataAction, ClientReportSpec, CrossDbQuery, DbFileAction, FileIngestAction, SQLResponse

load_dotenv()

PRIMARY_MODEL = "gemini-3.5-flash-lite"
BACKUP_MODEL = "gemini-3.5-flash"
MODEL_CHAIN = [PRIMARY_MODEL, BACKUP_MODEL]

BLOCKED_SQL_PATTERNS = [
    r"\bATTACH\b",
    r"\bDETACH\b",
    r"\bPRAGMA\s+WRITABLE_SCHEMA\b",
    r"\bDROP\s+DATABASE\b",
    r"\bLOAD_EXTENSION\b",
]


def create_gemini_client() -> genai.Client:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GEMINI_API_KEY is not set in environment or .env file.")
    return genai.Client(api_key=api_key)


def _is_non_retryable_error(exc: Exception) -> bool:
    msg = str(exc)
    non_retryable_markers = (
        "additionalProperties",
        "API_KEY_INVALID",
        "INVALID_ARGUMENT",
        "PERMISSION_DENIED",
    )
    return any(marker in msg for marker in non_retryable_markers)


def generate_with_fallback(
    client: genai.Client,
    contents: str,
    response_schema: Any = SQLResponse,
    max_rounds: int = 3,
    timeout_ms: int = 60_000,
):
    last_error: Optional[Exception] = None

    for round_idx in range(1, max_rounds + 1):
        for model_name in MODEL_CHAIN:
            try:
                print(f"--- Attempt {round_idx} ({model_name}) ---")
                print(f"Querying {model_name}...")
                response = client.models.generate_content(
                    model=model_name,
                    contents=contents,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=response_schema,
                        temperature=0.1,
                        http_options=types.HttpOptions(timeout=timeout_ms),
                    ),
                )
                return response
            except Exception as exc:
                last_error = exc
                if _is_non_retryable_error(exc):
                    raise
                if isinstance(exc, ServerError):
                    print(f"Model {model_name} unavailable ({exc}). Switching to backup model...")
                elif isinstance(exc, APIError):
                    print(f"Model {model_name} API error ({exc}). Switching to backup model...")
                else:
                    print(f"Model {model_name} failed ({type(exc).__name__}: {exc}). Switching to backup model...")

        if round_idx < max_rounds:
            sleep_s = (2 ** round_idx) + random.uniform(0.25, 1.0)
            print(f"All Gemini models busy or timed out in round {round_idx}. Retrying in {sleep_s:.1f}s...")
            time.sleep(sleep_s)

    raise RuntimeError(f"All Gemini servers are temporarily busy or failed: {last_error}")


def _sanitize_db_filename(name: str) -> str:
    cleaned = Path(name.strip()).name
    if not cleaned:
        raise ValueError("Database filename cannot be empty.")
    if not cleaned.lower().endswith(".db"):
        cleaned = f"{cleaned}.db"
    return cleaned


def _sql_has_blocked_pattern(sql_query: str) -> Optional[str]:
    for pattern in BLOCKED_SQL_PATTERNS:
        if re.search(pattern, sql_query, flags=re.IGNORECASE):
            return pattern
    return None


def _confirm_action(prompt_text: str) -> bool:
    ans = input(f"{prompt_text} (yes/no): ").strip().lower()
    return ans in {"y", "yes"}


def _inspect_schema(db_path: str) -> str:
    path = Path(db_path)
    if not path.exists():
        return f"Database file '{db_path}' does not exist."

    uri = f"file:{path.resolve().as_posix()}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True)
        conn.row_factory = sqlite3.Row
        cur = conn.cursor()
        tables = cur.execute(
            "SELECT name, sql FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        ).fetchall()
        if not tables:
            conn.close()
            return f"Database '{db_path}' has no user tables."

        lines: list[str] = []
        for tbl in tables:
            tname = tbl["name"]
            cols = cur.execute(f'PRAGMA table_info("{tname}")').fetchall()
            row_cnt = cur.execute(f'SELECT COUNT(*) AS cnt FROM "{tname}"').fetchone()["cnt"]
            col_desc = ", ".join(f"{c['name']} {c['type']}" for c in cols)
            lines.append(f"- {tname} ({col_desc}) [rows={row_cnt}]")
        conn.close()
        return "\n".join(lines)
    except sqlite3.Error as exc:
        return f"Schema inspection error on '{db_path}': {exc}"


def _collect_db_file_actions(parsed: SQLResponse) -> list[DbFileAction]:
    actions: list[DbFileAction] = []
    if parsed.db_file_actions:
        actions.extend(parsed.db_file_actions)
    if parsed.db_file_action:
        single = DbFileAction(
            action=parsed.db_file_action,
            target_db=parsed.target_db,
            new_db_name=parsed.new_db_name,
        )
        if not actions or (
            actions[0].action != single.action
            or actions[0].target_db != single.target_db
            or actions[0].new_db_name != single.new_db_name
        ):
            actions.insert(0, single)
    return actions


def _handle_db_file_actions(parsed: SQLResponse, current_db: Optional[str], run_events: list[str]) -> Optional[str]:
    actions = _collect_db_file_actions(parsed)
    if not actions:
        return current_db

    for item in actions:
        action = item.action
        target = _sanitize_db_filename(item.target_db) if item.target_db else None

        if action == "CREATE":
            if not target:
                print("No target_db specified for CREATE.")
                continue
            target_path = Path(target)
            if target_path.exists():
                print(f"Database '{target}' already exists. Connecting to it.")
            else:
                conn = sqlite3.connect(str(target_path))
                conn.close()
                print(f"Created and connected to new database: {target}")
            current_db = target
            run_events.append(f"DB CREATE/CONNECT: {target}")

        elif action == "SWITCH":
            if not target:
                print("No target_db specified for SWITCH.")
                continue
            if not Path(target).exists():
                print(f"Database '{target}' does not exist.")
                continue
            print(f"Connected to database: {target}")
            current_db = target
            run_events.append(f"DB SWITCH: {target}")

        elif action == "RENAME":
            source_db = target or current_db
            if not source_db or not item.new_db_name:
                print("RENAME requires a source database and new_db_name.")
                continue
            new_name = _sanitize_db_filename(item.new_db_name)
            if not Path(source_db).exists():
                print(f"Source database '{source_db}' does not exist.")
                continue
            if not _confirm_action(f"Confirm renaming database '{source_db}' to '{new_name}'?"):
                print("Rename cancelled.")
                continue
            if Path(new_name).exists():
                Path(new_name).unlink()
            Path(source_db).rename(new_name)
            print(f"Renamed '{source_db}' to '{new_name}'.")
            run_events.append(f"DB RENAME: {source_db} -> {new_name}")
            if current_db == source_db:
                current_db = new_name

        elif action == "DELETE":
            db_to_delete = target or current_db
            if not db_to_delete:
                print("No database specified to DELETE.")
                continue
            if not Path(db_to_delete).exists():
                print(f"Database '{db_to_delete}' does not exist.")
                if current_db == db_to_delete:
                    current_db = None
                continue
            if not _confirm_action(f"Confirm deleting database '{db_to_delete}'?"):
                print("Delete cancelled.")
                continue
            Path(db_to_delete).unlink()
            print(f"Deleted database: {db_to_delete}")
            run_events.append(f"DB DELETE: {db_to_delete}")
            if current_db == db_to_delete:
                current_db = None

    return current_db


def _handle_file_ingest(ingest: Optional[FileIngestAction], active_db: Optional[str], run_events: list[str]) -> None:
    if not ingest:
        return
    if not active_db:
        print("Cannot ingest file without an active database.")
        return
    if not _confirm_action(f"Ingest '{ingest.source_file}' into '{active_db}'?"):
        print("File ingestion cancelled.")
        return
    try:
        tbl, cnt = ingest_file_into_sqlite(
            db_path=active_db,
            source_file=ingest.source_file,
            table_name=ingest.table_name,
            replace_existing=ingest.replace_existing,
        )
        print(f"Ingested {cnt} row(s) from '{ingest.source_file}' into table '{tbl}'.")
        run_events.append(f"FILE INGEST: {ingest.source_file} -> {active_db}.{tbl} ({cnt} rows)")
    except Exception as exc:
        print(f"File ingestion error: {exc}")


def _handle_cross_db_query(
    cross: Optional[CrossDbQuery],
    active_db: Optional[str],
    run_events: list[str],
) -> tuple[list[str], list[tuple[Any, ...]]]:
    if not cross:
        return [], []
    if not active_db:
        print("Cannot run cross-DB query without an active database.")
        return [], []
    if not cross.sql_query.strip().lower().startswith(("select", "with")):
        print("Cross-DB query must be a read-only SELECT or WITH query.")
        return [], []

    try:
        cols, rows = query_across_databases(
            primary_db=active_db,
            secondary_db=cross.secondary_db,
            sql_query=cross.sql_query,
            alias=cross.alias,
        )
        print(f"[CROSS-DB READ] ({active_db} + {cross.secondary_db} as {cross.alias})")
        for r in rows:
            print(" ", dict(zip(cols, r)))
        run_events.append(f"CROSS-DB QUERY: {active_db} + {cross.secondary_db} -> {len(rows)} rows")
        return cols, rows
    except Exception as exc:
        print(f"Cross-DB query error: {exc}")
        return [], []


def _repair_failed_sql(
    client: genai.Client,
    active_db: str,
    failed_sql: str,
    sqlite_err: str,
    user_question: str,
) -> Optional[str]:
    schema_txt = _inspect_schema(active_db)
    repair_prompt = f"""Fix this failing SQLite query for database '{active_db}'.
Schema:
{schema_txt}

Original user goal:
{user_question}

Failed SQL:
{failed_sql}

SQLite error:
{sqlite_err}

Return JSON matching SQLResponse with a corrected READ query in queries[0].sql_query."""
    try:
        resp = generate_with_fallback(
            client=client,
            contents=repair_prompt,
            response_schema=SQLResponse,
            max_rounds=2,
            timeout_ms=45_000,
        )
        fixed = SQLResponse.model_validate_json(resp.text)
        if fixed.queries:
            return fixed.queries[0].sql_query
    except Exception as exc:
        print(f"  Self-heal repair attempt failed: {exc}")
    return None


def _execute_sql_steps(
    client: genai.Client,
    parsed: SQLResponse,
    active_db: Optional[str],
    user_question: str,
    run_events: list[str],
    max_heal_attempts: int = 2,
) -> tuple[list[str], list[tuple[Any, ...]]]:
    last_columns: list[str] = []
    last_rows: list[tuple[Any, ...]] = []

    if not parsed.queries:
        return last_columns, last_rows

    if not active_db:
        print("No active database connected. Connect or CREATE a .db file first.")
        return last_columns, last_rows

    for step in parsed.queries:
        blocked = _sql_has_blocked_pattern(step.sql_query)
        if blocked:
            print(f"[BLOCKED] Step '{step.label}' matched blocked SQL rule ({blocked}). Skipping.")
            run_events.append(f"BLOCKED SQL: {step.label} ({blocked})")
            continue

        action_type = step.action_type
        if action_type in {"WRITE", "ADMIN_DDL"}:
            if not _confirm_action(f"Approve {action_type} step '{step.label}' on '{active_db}'?"):
                print(f"Skipped '{step.label}'.")
                continue

        current_sql = step.sql_query
        heal_count = 0

        while True:
            print(f"[{step.label}] ({action_type} on {active_db})")
            print(f"SQL: {current_sql}")

            try:
                if action_type == "READ":
                    uri = f"file:{Path(active_db).resolve().as_posix()}?mode=ro"
                    conn = sqlite3.connect(uri, uri=True)
                    conn.row_factory = sqlite3.Row
                    cur = conn.cursor()
                    cur.execute(current_sql)
                    rows = cur.fetchall()
                    cols = [d[0] for d in cur.description] if cur.description else []
                    last_columns = cols
                    last_rows = [tuple(r) for r in rows]
                    for r in rows:
                        print(" ", dict(r))
                    conn.close()
                    run_events.append(f"SQL READ '{step.label}': {len(rows)} row(s)")
                else:
                    conn = sqlite3.connect(active_db)
                    cur = conn.cursor()
                    if ";" in current_sql.strip().rstrip(";"):
                        cur.executescript(current_sql)
                    else:
                        cur.execute(current_sql)
                    conn.commit()
                    print(f"  Completed {action_type} step ({cur.rowcount} row(s) affected).")
                    conn.close()
                    run_events.append(f"SQL {action_type} '{step.label}': completed")
                break
            except sqlite3.Error as exc:
                print(f"  SQLite error: {exc}")
                if action_type == "READ" and heal_count < max_heal_attempts:
                    heal_count += 1
                    print(f"  Attempting self-healing SQL repair ({heal_count}/{max_heal_attempts})...")
                    repaired_sql = _repair_failed_sql(
                        client=client,
                        active_db=active_db,
                        failed_sql=current_sql,
                        sqlite_err=str(exc),
                        user_question=user_question,
                    )
                    if repaired_sql and repaired_sql.strip():
                        current_sql = repaired_sql.strip()
                        run_events.append(f"SQL SELF-HEALED '{step.label}' (attempt {heal_count})")
                        continue
                run_events.append(f"SQL ERROR '{step.label}': {exc}")
                break

    return last_columns, last_rows


def _execute_bulk_action(bulk: Optional[BulkDataAction], active_db: Optional[str], run_events: list[str]) -> None:
    if not bulk:
        return
    if not active_db:
        print("Cannot run bulk_action without an active database.")
        return

    table = bulk.table_name
    if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", table):
        print(f"Invalid table name '{table}' for bulk action.")
        return

    if bulk.action == "EXPORT_CSV":
        out_path = resolve_output_path(
            bulk.output_path or f"{table}_export.csv",
            default_dir=DEFAULT_OUTPUT_DIR,
            expected_ext=".csv",
        )
        try:
            uri = f"file:{Path(active_db).resolve().as_posix()}?mode=ro"
            conn = sqlite3.connect(uri, uri=True)
            cur = conn.cursor()
            cur.execute(f'SELECT * FROM "{table}"')
            headers = [d[0] for d in cur.description] if cur.description else []
            with open(out_path, "w", encoding="utf-8", newline="") as f:
                writer = csv.writer(f)
                if headers:
                    writer.writerow(headers)
                count = 0
                while True:
                    batch = cur.fetchmany(500)
                    if not batch:
                        break
                    writer.writerows(batch)
                    count += len(batch)
            conn.close()
            print(f"Exported {count} row(s) from '{table}' to '{out_path}'.")
            run_events.append(f"EXPORT_CSV: {table} -> {out_path} ({count} rows)")
        except sqlite3.Error as exc:
            print(f"CSV export error: {exc}")
        return

    if bulk.action == "BULK_SEED":
        row_count = max(1, min(int(bulk.row_count or 20), 1000))
        if not _confirm_action(f"Confirm seeding {row_count} synthetic rows into '{table}' on '{active_db}'?"):
            print("BULK_SEED cancelled.")
            return

        fake = Faker()
        try:
            conn = sqlite3.connect(active_db)
            cur = conn.cursor()
            cols_info = cur.execute(f'PRAGMA table_info("{table}")').fetchall()
            if not cols_info:
                print(f"Table '{table}' does not exist in '{active_db}'.")
                conn.close()
                return

            insert_cols: list[str] = []
            for c in cols_info:
                cname = c[1]
                ctype = (c[2] or "").upper()
                is_pk = c[5] > 0
                if is_pk and "INT" in ctype:
                    continue
                insert_cols.append(cname)

            if not insert_cols:
                print(f"No insertable non-PK columns found in '{table}'.")
                conn.close()
                return

            placeholders = ", ".join("?" for _ in insert_cols)
            col_sql = ", ".join(f'"{c}"' for c in insert_cols)
            sql = f'INSERT INTO "{table}" ({col_sql}) VALUES ({placeholders})'

            payload: list[list[Any]] = []
            for _ in range(row_count):
                row_vals: list[Any] = []
                for c in insert_cols:
                    cl = c.lower()
                    if "name" in cl:
                        row_vals.append(fake.name())
                    elif "city" in cl:
                        row_vals.append(fake.city())
                    elif "email" in cl:
                        row_vals.append(fake.email())
                    elif "amount" in cl or "price" in cl or "total" in cl:
                        row_vals.append(round(random.uniform(100.0, 5000.0), 2))
                    elif "status" in cl or "flag" in cl:
                        row_vals.append(random.choice(["1", "0", "Y", "N"]))
                    elif "date" in cl:
                        row_vals.append(fake.date_this_year().isoformat())
                    else:
                        row_vals.append(fake.word().capitalize())
                payload.append(row_vals)

            cur.executemany(sql, payload)
            conn.commit()
            conn.close()
            print(f"Inserted {len(payload)} synthetic row(s) into '{table}'.")
            run_events.append(f"BULK_SEED: {len(payload)} rows -> {table}")
        except sqlite3.Error as exc:
            print(f"BULK_SEED error: {exc}")


def _run_report_deliverables(
    report_spec: Optional[ClientReportSpec],
    raw_columns: list[str],
    raw_rows: list[tuple[Any, ...]],
    run_events: list[str],
) -> None:
    if not report_spec:
        return
    if not raw_columns:
        print("Skipping report export: no query result columns available from a READ step.")
        return

    norm = normalize_query_results(raw_columns, raw_rows, report_spec)

    if report_spec.excel_filename:
        excel_target = str(
            resolve_output_path(
                report_spec.excel_filename,
                default_dir=DEFAULT_OUTPUT_DIR,
                expected_ext=".xlsx",
            )
        )
        excel_path = export_excel_report(norm, report_spec, output_filename=excel_target)
        print(f"Exported Excel report: {excel_path}")
        run_events.append(f"EXPORT EXCEL: {excel_path}")

    if report_spec.bi_export_prefix:
        prefix_target = str(
            resolve_output_path(
                report_spec.bi_export_prefix,
                default_dir=DEFAULT_OUTPUT_DIR,
                expected_ext=None,
            )
        )
        csv_path, spec_path = export_bi_bundle(norm, report_spec, export_prefix=prefix_target)
        print(f"Exported BI bundle: {csv_path} and {spec_path}")
        run_events.append(f"EXPORT BI: {csv_path}, {spec_path}")

    if report_spec.dashboard_filename:
        dash_target = str(
            resolve_output_path(
                report_spec.dashboard_filename,
                default_dir=DEFAULT_OUTPUT_DIR,
                expected_ext=".html",
            )
        )
        dash_path = export_html_dashboard(norm, report_spec, output_path=dash_target)
        print(f"Exported HTML dashboard: {dash_path}")
        run_events.append(f"EXPORT DASHBOARD: {dash_path}")


def _write_run_audit_summary(active_db: Optional[str], prompt_text: str, run_events: list[str]) -> None:
    DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    audit_entry = {
        "timestamp": datetime.now().isoformat(timespec="seconds"),
        "active_db": active_db,
        "prompt": prompt_text,
        "events": run_events,
    }
    log_path = DEFAULT_OUTPUT_DIR / "run_audit_log.json"
    existing: list[dict[str, Any]] = []
    if log_path.exists():
        try:
            loaded = json.loads(log_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                existing = loaded
        except Exception:
            existing = []
    existing.append(audit_entry)
    log_path.write_text(json.dumps(existing, indent=2), encoding="utf-8")

    md_lines = [
        "# Workspace Run Audit Summary",
        f"- **Last Updated:** {audit_entry['timestamp']}",
        f"- **Active DB:** {active_db or 'None'}",
        f"- **Latest Prompt:** {prompt_text}",
        "## Recent Events",
    ] + [f"- {ev}" for ev in run_events]
    (DEFAULT_OUTPUT_DIR / "run_audit_summary.md").write_text("\n".join(md_lines) + "\n", encoding="utf-8")


def run_cli() -> None:
    DEFAULT_OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    client = create_gemini_client()
    active_db: Optional[str] = None
    history: list[str] = []
    last_read_columns: list[str] = []
    last_read_rows: list[tuple[Any, ...]] = []

    print("Multi-Database Agentic SQLite Workspace (All-in-One Analytics Mode)")
    print(f"Generated files spawn in: {DEFAULT_OUTPUT_DIR.resolve()}")
    print("Type 'exit' or 'quit' to stop.\n")

    while True:
        prefix = f"[{active_db}]" if active_db else "[DISCONNECTED]"
        try:
            question = input(f"{prefix} Enter command (or 'exit'): ").strip()
        except (KeyboardInterrupt, EOFError):
            print("\nExiting.")
            break

        if not question:
            continue
        if question.lower() in {"exit", "quit"}:
            print("Goodbye.")
            break

        schema_context = _inspect_schema(active_db) if active_db else "No active database connected."
        recent_history = "\n".join(history[-6:]) if history else "None"

        prompt = f"""You are an agentic SQLite data analysis, dashboarding, and reporting assistant.
Active database: {active_db or "None"}
Active database schema:
{schema_context}

Recent conversation history:
{recent_history}

User request:
{question}

Return structured JSON matching SQLResponse.
- For multiple DB file actions (CREATE, SWITCH, RENAME, DELETE), populate db_file_actions in exact execution order.
- To load a .csv, .xlsx, or .json file into SQLite, populate file_ingest.
- To join the active DB with another .db file, populate cross_db_query.
- For dashboards, Excel reports, or BI bundles, populate report_spec (dashboard_filename, excel_filename, bi_export_prefix, columns with value_mappings).
- Use only safe SQLite SQL (SELECT, INSERT, UPDATE, DELETE, CREATE TABLE, ALTER TABLE, INDEX). Never use raw ATTACH/DETACH/DROP DATABASE/PRAGMA WRITABLE_SCHEMA."""

        run_events: list[str] = []
        try:
            response = generate_with_fallback(
                client=client,
                contents=prompt,
                response_schema=SQLResponse,
                max_rounds=3,
                timeout_ms=60_000,
            )
            parsed = SQLResponse.model_validate_json(response.text)
        except Exception as exc:
            print(f"Request failed: {exc}\n")
            _write_run_audit_summary(active_db, question, [f"FAILED: {exc}"])
            continue

        print(f"Reasoning: {parsed.reasoning}")
        if not parsed.is_safe:
            print("Request flagged as unsafe and blocked.\n")
            _write_run_audit_summary(active_db, question, ["BLOCKED: is_safe=False"])
            continue

        active_db = _handle_db_file_actions(parsed, active_db, run_events)
        _handle_file_ingest(parsed.file_ingest, active_db, run_events)

        cross_cols, cross_rows = _handle_cross_db_query(parsed.cross_db_query, active_db, run_events)
        if cross_cols:
            last_read_columns = cross_cols
            last_read_rows = cross_rows

        cols, rows = _execute_sql_steps(client, parsed, active_db, question, run_events)
        if cols:
            last_read_columns = cols
            last_read_rows = rows

        _execute_bulk_action(parsed.bulk_action, active_db, run_events)
        _run_report_deliverables(parsed.report_spec, last_read_columns, last_read_rows, run_events)
        _write_run_audit_summary(active_db, question, run_events)

        history.append(f"User: {question}")
        history.append(f"Assistant: {parsed.reasoning}")
        print()


if __name__ == "__main__":
    run_cli()