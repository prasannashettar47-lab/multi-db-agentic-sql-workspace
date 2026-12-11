import os
import csv
import sqlite3
import getpass
from dotenv import load_dotenv
from faker import Faker
from google import genai
from google.genai import types
from pydantic import ValidationError

from models import SQLResponse, BulkDataAction
from schema_reader import (
    sanitize_db_name,
    list_available_databases,
    create_database_file,
    rename_database_file,
    delete_database_file,
    get_database_schema,
    execute_read_only_query,
    execute_write_query,
    execute_ddl_query,
)
from clarity_normalizer import normalize_query_results
from excel_exporter import export_excel_report
from bi_exporter import export_bi_bundle

load_dotenv()

fake = Faker("en_IN")

# 25s timeout per attempt so structured report_spec payloads have room to complete
client = genai.Client(
    api_key=os.getenv("GEMINI_API_KEY"),
    http_options=types.HttpOptions(
        timeout=25_000,  # 25 seconds in milliseconds
        retry_options=types.HttpRetryOptions(attempts=1),
    ),
)

ADMIN_USER = os.getenv("ADMIN_USERNAME")
ADMIN_PASS = os.getenv("ADMIN_PASSWORD")

READ_PREFIXES = ("SELECT", "WITH", "PRAGMA")
WRITE_PREFIXES = ("INSERT", "UPDATE", "DELETE")
DDL_PREFIXES = ("CREATE", "DROP", "ALTER")

FALLBACK_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.5-flash",
]

CURRENT_DB: str | None = None
NEW_SESSION_DBS: set[str] = set()
ADMIN_SESSION_AUTHENTICATED = False


def _generate_fake_value(col_name: str, col_type: str):
    """Maps any column name/type dynamically to realistic Faker values."""
    name = col_name.lower()
    ctype = col_type.upper()

    if "email" in name:
        return fake.unique.email()
    if "phone" in name or "mobile" in name:
        return fake.phone_number()
    if "city" in name or "location" in name:
        return fake.city()
    if "name" in name:
        return fake.name()
    if "branch" in name or "dept" in name or "department" in name:
        return fake.random_element(["CSE", "ECE", "AI&ML", "EEE", "MECH"])
    if "cgpa" in name or "gpa" in name:
        return round(fake.pyfloat(min_value=6.0, max_value=9.9), 2)
    if "price" in name or "salary" in name or "amount" in name or "REAL" in ctype or "FLOAT" in ctype:
        return round(fake.pyfloat(min_value=10.0, max_value=9999.0), 2)
    if "INT" in ctype:
        return fake.random_int(min=1, max=100)
    return fake.word().capitalize()


def execute_bulk_action(db_path: str, plan: BulkDataAction) -> str:
    """Executes high-volume seeding or streaming CSV exports safely in Python."""
    with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
        valid_tables = {
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        if plan.table_name not in valid_tables:
            raise ValueError(f"Table '{plan.table_name}' does not exist in {db_path}.")

        col_info = conn.execute(f"PRAGMA table_info({plan.table_name})").fetchall()

    if plan.action == "BULK_SEED":
        fake.unique.clear()
        insert_cols = [
            (col[1], col[2])
            for col in col_info
            if not (col[5] == 1 and "INT" in col[2].upper())
        ]
        if not insert_cols:
            raise ValueError(f"No insertable columns found in '{plan.table_name}'.")

        col_names = ", ".join(c[0] for c in insert_cols)
        placeholders = ", ".join("?" for _ in insert_cols)
        rows = [
            tuple(_generate_fake_value(cname, ctype) for cname, ctype in insert_cols)
            for _ in range(plan.row_count)
        ]

        with sqlite3.connect(db_path) as conn:
            conn.executemany(
                f"INSERT INTO {plan.table_name} ({col_names}) VALUES ({placeholders})",
                rows,
            )
        return f"Inserted {len(rows)} validated rows into '{plan.table_name}'."

    elif plan.action == "EXPORT_CSV":
        safe_csv_name = os.path.basename(plan.output_path) or "export.csv"
        if not safe_csv_name.lower().endswith(".csv"):
            safe_csv_name += ".csv"

        with sqlite3.connect(f"file:{db_path}?mode=ro", uri=True) as conn:
            cursor = conn.execute(f"SELECT * FROM {plan.table_name}")
            headers = [desc[0] for desc in cursor.description]
            with open(safe_csv_name, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow(headers)
                while chunk := cursor.fetchmany(1000):
                    writer.writerows(chunk)
        return f"Streamed '{plan.table_name}' to {safe_csv_name} safely."

    raise ValueError(f"Unsupported bulk action: {plan.action}")


def execute_atomic_batch(db_path: str, queries: list[dict]) -> bool:
    """Executes mutating queries inside a single atomic transaction with rollback on failure."""
    if not queries:
        return True

    print(f"\n--- Proposed Batch ({len(queries)} action(s) on {db_path}) ---")
    for idx, q in enumerate(queries, start=1):
        print(f"  {idx}. [{q['action_type']}] {q['description']}")
        print(f"     SQL: {q['sql']}")

    confirm = input(f"\nApprove executing all {len(queries)} action(s) as an atomic batch? (yes/no): ").strip().lower()
    if confirm != "yes":
        print("Batch cancelled. No changes were made.")
        return False

    conn = None
    try:
        conn = sqlite3.connect(db_path, isolation_level=None)
        cursor = conn.cursor()

        cursor.execute("BEGIN TRANSACTION;")
        for q in queries:
            cursor.execute(q["sql"])

        cursor.execute("COMMIT;")
        print(f"Batch committed! All {len(queries)} action(s) succeeded.")
        return True

    except (sqlite3.Error, Exception) as err:
        if conn:
            conn.execute("ROLLBACK;")
        print(f"[ROLLBACK] Batch failed ({err}). All partial changes were undone.")
        return False

    finally:
        if conn:
            conn.close()


def show_startup_databases() -> None:
    """Displays existing .db files on launch without connecting to any of them."""
    dbs = list_available_databases()
    print("\n==========================================")
    print("  MULTI-DATABASE AGENTIC SQL WORKSPACE")
    print("==========================================")
    if not dbs:
        print("Status: No .db files found in this folder.")
        print("Tip: Tell me to create one (e.g., 'Create one.db and connect to it').")
    else:
        print(f"Found {len(dbs)} existing database(s) in folder:")
        for idx, db in enumerate(dbs, 1):
            print(f"  {idx}. {db}")
        print("\nStatus: Not connected to any database yet.")
        print("Tip: Say 'Connect to sales.db', 'switch the database', or 'Create one.db'.")
    print("==========================================")


def interactive_switch_database() -> None:
    """Shows available .db files and lets the user switch by number or filename."""
    global CURRENT_DB
    dbs = list_available_databases()

    if not dbs:
        print("No .db files found in this folder. Say 'Create <name>.db' to make one.")
        return

    print("\nAvailable databases in folder:")
    for idx, db in enumerate(dbs, 1):
        active_tag = " (currently active)" if db == CURRENT_DB else ""
        print(f"  {idx}. {db}{active_tag}")

    choice = input("Enter database number or filename to switch (or 'cancel'): ").strip()
    if choice.lower() == "cancel" or not choice:
        print("Switch cancelled.")
        return

    if choice.isdigit():
        idx = int(choice) - 1
        if 0 <= idx < len(dbs):
            CURRENT_DB = dbs[idx]
            print(f"Switched active database to: {CURRENT_DB}")
        else:
            print("Invalid selection number.")
    else:
        try:
            target = sanitize_db_name(choice)
            if os.path.exists(target):
                CURRENT_DB = target
                print(f"Switched active database to: {CURRENT_DB}")
            else:
                print(f"Database '{target}' does not exist.")
        except ValueError as err:
            print(f"Invalid name: {err}")


def generate_with_fallback(prompt: str):
    """Tries active Gemini models in order if one hits 503 traffic, 429 quota, or timeout."""
    last_error = None
    for model_name in FALLBACK_MODELS:
        try:
            print(f"Querying {model_name}...")
            return client.models.generate_content(
                model=model_name,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=SQLResponse,
                    temperature=0.0,
                ),
            )
        except Exception as e:
            print(f"Model {model_name} unavailable ({type(e).__name__}: {e}). Switching to backup model...")
            last_error = e
    raise last_error


def authenticate_head_user(reason: str) -> bool:
    """Verifies Head User credentials before protected schema or file operations."""
    global ADMIN_SESSION_AUTHENTICATED
    if ADMIN_SESSION_AUTHENTICATED:
        return True

    print(f"\nADMIN AUTHENTICATION REQUIRED: {reason}")
    username = input("Username: ").strip()
    password = getpass.getpass("Password (hidden): ").strip()

    if ADMIN_USER and ADMIN_PASS and username == ADMIN_USER and password == ADMIN_PASS:
        ADMIN_SESSION_AUTHENTICATED = True
        return True
    return False


def _run_report_deliverables(report_spec, raw_columns: list[str], raw_rows: list[tuple]) -> None:
    """Applies data-clarity rules and exports Excel and/or BI deliverables."""
    if not report_spec:
        return
    if not raw_columns or not raw_rows:
        print("  Report skipped: no rows returned to format.")
        return

    norm = normalize_query_results(raw_columns, raw_rows, report_spec)

    if report_spec.excel_filename:
        try:
            xlsx_path = export_excel_report(norm, report_spec)
            print(f"  Exported Excel report: {xlsx_path}")
        except PermissionError as err:
            print(f"  Excel export warning: {err}")

    if report_spec.bi_export_prefix:
        csv_path, spec_path = export_bi_bundle(norm, report_spec)
        print(f"  Exported BI bundle: {csv_path} and {spec_path}")

    if report_spec.include_data_quality_notes and norm.clarity_notes:
        print("  Data Clarity Notes:")
        for note in norm.clarity_notes:
            print(f"    - {note}")


def ask_database(user_question: str, max_retries: int = 3) -> None:
    global CURRENT_DB
    available_dbs = list_available_databases()
    schema = get_database_schema(CURRENT_DB)

    conversation_prompt = f"""
You are an expert SQLite Data Analyst and Multi-Database Workspace Assistant.

Current Active Database: {CURRENT_DB if CURRENT_DB else "NONE (Disconnected)"}
Existing .db files in folder: {available_dbs if available_dbs else "None"}

Active Database Schema:
{schema}

Rules:
1. Compound Single-Prompt Requests: A single user prompt may combine creating/switching a .db file, creating tables (`ADMIN_DDL`), inserting/querying data (`WRITE`/`READ`), AND/OR running a bulk action (`bulk_action`). Populate ALL relevant fields in one response—they will execute in strict order: (1) db_file_action -> (2) queries -> (3) bulk_action -> (4) report_spec.
2. Database File Operations:
  - CREATE a new .db file: set `db_file_action="CREATE"`, `target_db="<name>.db"`. (Never generate SQL `CREATE DATABASE`).
  - CONNECT/SWITCH to an existing .db file: set `db_file_action="SWITCH"`, `target_db="<name>.db"`.
  - RENAME a .db file: set `db_file_action="RENAME"`, `target_db="<old>.db"`, `new_db_name="<new>.db"`.
  - DELETE a .db file: set `db_file_action="DELETE"`, `target_db="<name>.db"`.
3. If Current Active Database is NONE and the user did NOT ask for a database file action, leave `db_file_action=None`, `queries=[]`, and explain in `reasoning` that they must connect to or create a .db file first.
4. Use ONLY valid SQLite syntax. (SQLite has no TRUNCATE; use DELETE FROM table_name; as WRITE).
5. Categorize action_type accurately in `queries`:
  - "READ" for SELECT, WITH, or PRAGMA.
  - "WRITE" for INSERT, UPDATE, or DELETE.
  - "ADMIN_DDL" for CREATE TABLE, DROP TABLE, or ALTER TABLE (always place CREATE TABLE before any INSERT in `queries`).
6. Never generate ATTACH or PRAGMA writable_schema. If requested, set is_safe=False.
7. If a FOREIGN KEY constraint fails, do NOT invent dummy parent records. Return empty `queries` and explain which parent ID is missing.
8. Bulk Operations (`bulk_action`):
  - Use `BULK_SEED` ONLY when the user explicitly asks to generate synthetic, fake, dummy, or random test records (e.g., "generate 1000 random records").
  - NEVER use `BULK_SEED` when the user provides explicit values (e.g., "(dlcd 34), (cn 26)")—use normal `WRITE` SQL `INSERT` statements in `queries` instead.
  - Use `EXPORT_CSV` ONLY when the user explicitly asks to export or save a table to a `.csv` file.
9. Client Reports & BI Exports (`report_spec`):
  - Populate `report_spec` when the user asks for a client report, formatted Excel workbook (`.xlsx`), or BI export (Power BI / Tableau / CSV + metric spec).
  - Include a `READ` query in `queries` to retrieve the data, and define `ColumnClarityRule` items with human-readable `display_name` (including units), `semantic_type`, `excel_number_format` (such as `DD-MMM-YYYY`, `#,##0.00`, `0.0%`), `value_map` for raw codes/flags, `null_display`, and `include_in_totals`.
10. User Request: {user_question}
"""

    for attempt in range(1, max_retries + 1):
        print(f"\n--- Attempt {attempt} ---")

        try:
            response = generate_with_fallback(conversation_prompt)
        except Exception as exc:
            print(f"All Gemini servers are temporarily busy or failed ({type(exc).__name__}: {exc}).")
            return

        try:
            parsed = SQLResponse.model_validate_json(response.text)
        except ValidationError as e:
            print(f"Pydantic Validation Error: {e}")
            return

        print(f"Reasoning: {parsed.reasoning}")

        if not parsed.is_safe:
            print("Blocked: Request was flagged as unsafe.")
            return

        # Step 1: Handle Database File Actions (CREATE, SWITCH, RENAME, DELETE)
        if parsed.db_file_action and parsed.target_db:
            try:
                target = sanitize_db_name(parsed.target_db)
            except ValueError as err:
                print(f"Blocked: {err}")
                return

            if parsed.db_file_action == "CREATE":
                if os.path.exists(target):
                    print(f"Database '{target}' already exists. Connecting to it...")
                    CURRENT_DB = target
                else:
                    create_database_file(target)
                    NEW_SESSION_DBS.add(target)
                    CURRENT_DB = target
                    print(f"Created and connected to new database: {CURRENT_DB}")

            elif parsed.db_file_action == "SWITCH":
                if not os.path.exists(target):
                    print(f"Database '{target}' does not exist. Available: {available_dbs}")
                    return
                CURRENT_DB = target
                print(f"Connected to database: {CURRENT_DB}")

            elif parsed.db_file_action == "RENAME":
                if not parsed.new_db_name:
                    print("Error: Please specify the new database filename.")
                    return
                try:
                    new_target = sanitize_db_name(parsed.new_db_name)
                except ValueError as err:
                    print(f"Blocked: {err}")
                    return

                if not os.path.exists(target):
                    print(f"Database '{target}' does not exist. Available: {available_dbs}")
                    return
                if os.path.exists(new_target):
                    print(f"Cannot rename: '{new_target}' already exists.")
                    return

                if target not in NEW_SESSION_DBS:
                    if not authenticate_head_user(f"Rename '{target}' to '{new_target}'"):
                        print("Access Denied: Only headuser can rename existing databases.")
                        return

                confirm = input(f"Confirm renaming '{target}' -> '{new_target}'? (yes/no): ")
                if confirm.strip().lower() == "yes":
                    rename_database_file(target, new_target)
                    if target in NEW_SESSION_DBS:
                        NEW_SESSION_DBS.remove(target)
                        NEW_SESSION_DBS.add(new_target)
                    if CURRENT_DB == target:
                        CURRENT_DB = new_target
                    print(f"Renamed '{target}' to '{new_target}'.")
                else:
                    print("Rename cancelled.")

            elif parsed.db_file_action == "DELETE":
                if not os.path.exists(target):
                    print(f"Database '{target}' does not exist. Available: {available_dbs}")
                    return

                if target not in NEW_SESSION_DBS:
                    if not authenticate_head_user(f"Delete '{target}' permanently"):
                        print("Access Denied: Only headuser can delete existing databases.")
                        return

                confirm = input(f"WARNING: Permanently delete '{target}'? This cannot be undone (yes/no): ")
                if confirm.strip().lower() == "yes":
                    delete_database_file(target)
                    NEW_SESSION_DBS.discard(target)
                    if CURRENT_DB == target:
                        CURRENT_DB = None
                        print(f"Deleted '{target}'. Status is now DISCONNECTED.")
                    else:
                        print(f"Deleted '{target}'.")
                else:
                    print("Deletion cancelled.")

        if not CURRENT_DB:
            if not parsed.db_file_action:
                print("Action needed: No database is connected. Specify which .db file to connect to or create.")
            return

        if not parsed.queries and not parsed.bulk_action:
            return

        last_read_columns: list[str] = []
        last_read_rows: list[tuple] = []

        # Step 2: Pre-validate & Execute SQL Queries (DDL first, then WRITE/READ)
        if parsed.queries:
            for step in parsed.queries:
                cleaned_sql = step.sql_query.strip().upper()
                if step.action_type == "READ" and not cleaned_sql.startswith(READ_PREFIXES):
                    print(f"Blocked invalid READ query: {step.sql_query}")
                    return
                if step.action_type == "WRITE" and not cleaned_sql.startswith(WRITE_PREFIXES):
                    print(f"Blocked invalid WRITE query: {step.sql_query}")
                    return
                if step.action_type == "ADMIN_DDL" and not cleaned_sql.startswith(DDL_PREFIXES):
                    print(f"Blocked invalid ADMIN_DDL query: {step.sql_query}")
                    return

            try:
                for step in parsed.queries:
                    print(f"\n[{step.label}] ({step.action_type} on {CURRENT_DB})")
                    print(f"SQL: {step.sql_query}")

                    if step.action_type == "READ":
                        rows = execute_read_only_query(step.sql_query, CURRENT_DB)
                        if not rows:
                            print("  (No rows found — table is empty)")
                            last_read_columns = []
                            last_read_rows = []
                        else:
                            if isinstance(rows[0], dict):
                                last_read_columns = list(rows[0].keys())
                                last_read_rows = [tuple(r.values()) for r in rows]
                            elif hasattr(rows[0], "keys"):
                                last_read_columns = list(rows[0].keys())
                                last_read_rows = [tuple(r) for r in rows]
                            else:
                                last_read_columns = []
                                last_read_rows = [tuple(r) if not isinstance(r, tuple) else r for r in rows]

                            for row in rows[:50]:
                                print(f"  {row}")
                            if len(rows) > 50:
                                print(f"  ... ({len(rows) - 50} more rows hidden. Say 'export table to CSV' to save all {len(rows)} rows.)")

                    elif step.action_type == "WRITE":
                        approval = input("Approve executing this data modification? (yes/no): ")
                        if approval.strip().lower() == "yes":
                            affected = execute_write_query(step.sql_query, CURRENT_DB)
                            print(f"  Committed! Rows affected: {affected}")
                        else:
                            print("  Skipped by user.")

                    elif step.action_type == "ADMIN_DDL":
                        if CURRENT_DB not in NEW_SESSION_DBS:
                            if not authenticate_head_user(f"Modify schema of '{CURRENT_DB}'"):
                                print("Access Denied: Only headuser can modify existing databases.")
                                return

                        final_check = input(f"Confirm schema change [{step.sql_query}] on {CURRENT_DB}? (yes/no): ")
                        if final_check.strip().lower() == "yes":
                            execute_ddl_query(step.sql_query, CURRENT_DB)
                            print("  Schema updated successfully!")
                        else:
                            print("  Cancelled.")
                            return

            except sqlite3.Error as db_error:
                print(f"SQLite Error caught on {CURRENT_DB}: {db_error}")
                conversation_prompt += f"""

Previous attempt failed on {CURRENT_DB}!
SQLite Error Message: {db_error}
Fix the broken query in `queries` based on this error and the schema.
"""
                continue

        # Step 3: Execute High-Volume Bulk Actions AFTER tables exist
        if parsed.bulk_action:
            if parsed.bulk_action.action == "BULK_SEED":
                if CURRENT_DB not in NEW_SESSION_DBS:
                    if not authenticate_head_user(f"Bulk seed {parsed.bulk_action.row_count} rows into '{CURRENT_DB}'"):
                        print("Access Denied: Only headuser can bulk-write to existing databases.")
                        return
                confirm = input(
                    f"Approve bulk inserting {parsed.bulk_action.row_count} synthetic rows into '{parsed.bulk_action.table_name}' on {CURRENT_DB}? (yes/no): "
                )
                if confirm.strip().lower() != "yes":
                    print("Bulk seed cancelled.")
                    return

            try:
                result_msg = execute_bulk_action(CURRENT_DB, parsed.bulk_action)
                print(f"  {result_msg}")
            except (sqlite3.Error, ValueError) as err:
                print(f"Bulk operation failed: {err}")

        # Step 4: Client Report & Clarity Deliverables
        if parsed.report_spec:
            _run_report_deliverables(parsed.report_spec, last_read_columns, last_read_rows)

        return

    print("\nFailed to generate valid queries after maximum retries.")


if __name__ == "__main__":
    show_startup_databases()
    SWITCH_TRIGGERS = {
        "switch the database",
        "switch database",
        "switch the data base",
        "switch data base",
        "switch db",
        "change database",
        "change the database",
    }
    try:
        while True:
            status_label = CURRENT_DB if CURRENT_DB else "DISCONNECTED"
            question = input(f"\n[{status_label}] Enter command (or 'exit'): ")
            cleaned = question.strip().lower()
            if cleaned == "exit":
                print("Session closed.")
                break
            if cleaned in SWITCH_TRIGGERS:
                interactive_switch_database()
                continue
            if question.strip():
                ask_database(question)
    except KeyboardInterrupt:
        print("\nSession closed.")