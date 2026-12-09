import os
import sqlite3
import getpass
from dotenv import load_dotenv
from google import genai
from google.genai import types
from google.genai.errors import ServerError, ClientError
from pydantic import ValidationError
from models import SQLResponse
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

load_dotenv()

# Fail fast (10s timeout, max 1 attempt per model) so fallback switches immediately
client = genai.Client(
    api_key=os.getenv("GEMINI_API_KEY"),
    http_options=types.HttpOptions(
        timeout=10_000,  # 10 seconds in milliseconds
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

import sqlite3


def execute_atomic_batch(db_path: str, queries: list[dict]) -> bool:
    """
    Displays all proposed mutating queries, asks for ONE batch yes/no confirmation,
    and executes all queries inside a single atomic transaction.
    If ANY query or runtime step fails, rolls back the entire batch.
    """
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
        # isolation_level=None lets us control BEGIN / COMMIT / ROLLBACK explicitly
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
            print(f"Model {model_name} unavailable ({type(e).__name__}). Switching to backup model...")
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
1. Database File Operations ALWAYS take priority—even if a database is already connected:
   - CREATE a new .db file: set `db_file_action="CREATE"`, `target_db="<name>.db"`. (Never generate SQL `CREATE DATABASE`).
   - CONNECT/SWITCH to an existing .db file: set `db_file_action="SWITCH"`, `target_db="<name>.db"`.
   - RENAME a .db file: set `db_file_action="RENAME"`, `target_db="<old>.db"`, `new_db_name="<new>.db"`.
   - DELETE a .db file: set `db_file_action="DELETE"`, `target_db="<name>.db"`.
2. If Current Active Database is NONE and the user did NOT ask for a database file action, leave `db_file_action=None`, `queries=[]`, and explain in `reasoning` that they must connect to or create a .db file first.
3. If the user ALSO asks to create tables or run queries in that same prompt, include them in `queries`.
4. Use ONLY valid SQLite syntax. (SQLite has no TRUNCATE; use DELETE FROM table_name; as WRITE).
5. Categorize action_type accurately:
   - "READ" for SELECT, WITH, or PRAGMA.
   - "WRITE" for INSERT, UPDATE, or DELETE.
   - "ADMIN_DDL" for CREATE TABLE, DROP TABLE, or ALTER TABLE.
6. Never generate ATTACH or PRAGMA writable_schema. If requested, set is_safe=False.
7. If a FOREIGN KEY constraint fails, do NOT invent dummy parent records. Return empty `queries` and explain which parent ID is missing.
8. User Request: {user_question}
"""

    for attempt in range(1, max_retries + 1):
        print(f"\n--- Attempt {attempt} ---")

        try:
            response = generate_with_fallback(conversation_prompt)
        except Exception:
            print("All Gemini servers are temporarily busy or timed out. Wait 15 seconds and try again.")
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

        # Step A: Handle Database File Actions (CREATE, SWITCH, RENAME, DELETE)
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

        # Ensure a database is active before running any SQL queries
        if not CURRENT_DB:
            if not parsed.db_file_action:
                print("Action needed: No database is connected. Specify which .db file to connect to or create.")
            return

        if not parsed.queries:
            return

        # Step B: Pre-validate SQL prefixes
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

        # Step C: Execute queries against CURRENT_DB
        try:
            for step in parsed.queries:
                print(f"\n[{step.label}] ({step.action_type} on {CURRENT_DB})")
                print(f"SQL: {step.sql_query}")

                if step.action_type == "READ":
                    rows = execute_read_only_query(step.sql_query, CURRENT_DB)
                    if not rows:
                        print("  (No rows found — table is empty)")
                    else:
                        for row in rows:
                            print(f"  {row}")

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