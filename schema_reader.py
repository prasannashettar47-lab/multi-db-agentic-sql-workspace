import os
import re
import sqlite3

def sanitize_db_name(db_name: str) -> str:
    """Ensures db_name is a safe local .db filename with no directory traversal."""
    base = os.path.basename(db_name.strip())
    if not base.endswith(".db"):
        base += ".db"
    if not re.match(r"^[a-zA-Z0-9_\-]+\.db$", base):
        raise ValueError(f"Invalid database filename: {db_name}")
    return base

def list_available_databases() -> list[str]:
    """Lists all .db files in the current project folder."""
    return sorted([f for f in os.listdir(".") if f.endswith(".db")])

def create_database_file(db_path: str) -> None:
    """Creates a new empty SQLite database file."""
    conn = sqlite3.connect(db_path)
    conn.close()

def rename_database_file(old_path: str, new_path: str) -> None:
    """Renames a local .db file safely."""
    os.rename(old_path, new_path)

def delete_database_file(db_path: str) -> None:
    """Deletes a local .db file."""
    os.remove(db_path)

def get_database_schema(db_path: str | None) -> str:
    """Connects in read-only mode and extracts all CREATE TABLE definitions."""
    if not db_path:
        return "-- No database connected yet."
    if not os.path.exists(db_path):
        return "-- Database file does not exist yet."

    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        cursor = conn.cursor()
        cursor.execute("""
            SELECT name, sql 
            FROM sqlite_master 
            WHERE type='table' AND name NOT LIKE 'sqlite_%';
        """)
        tables = cursor.fetchall()
        if not tables:
            return "-- Connected to empty database (no tables created yet)."
        
        schema_parts = []
        for table_name, create_sql in tables:
            schema_parts.append(f"-- Table: {table_name}\n{create_sql};")
        return "\n\n".join(schema_parts)
    finally:
        conn.close()

def execute_read_only_query(sql_query: str, db_path: str) -> list[dict]:
    """Executes a SELECT/WITH/PRAGMA query safely in read-only mode."""
    uri = f"file:{db_path}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    try:
        cursor = conn.cursor()
        cursor.execute(sql_query)
        rows = cursor.fetchall()
        return [dict(row) for row in rows]
    finally:
        conn.close()

def execute_write_query(sql_query: str, db_path: str) -> int:
    """Executes an INSERT, UPDATE, or DELETE query inside a transaction."""
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute("PRAGMA foreign_keys = ON;")
            cursor.execute(sql_query)
            return cursor.rowcount
    finally:
        conn.close()

def execute_ddl_query(sql_query: str, db_path: str) -> None:
    """Executes CREATE, DROP, or ALTER statements."""
    conn = sqlite3.connect(db_path)
    try:
        with conn:
            cursor = conn.cursor()
            cursor.execute(sql_query)
    finally:
        conn.close()