from __future__ import annotations

import csv
import json
from pathlib import Path
import re
import sqlite3
from typing import Any

import openpyxl


def sanitize_identifier(name: str, fallback: str = "imported_table") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", name.strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        cleaned = fallback
    if cleaned[0].isdigit():
        cleaned = f"t_{cleaned}"
    return cleaned


def _infer_sqlite_type(values: list[Any]) -> str:
    non_null = [v for v in values if v is not None and str(v).strip() != ""]
    if not non_null:
        return "TEXT"

    all_int = True
    all_num = True
    for v in non_null:
        if isinstance(v, bool):
            all_int = False
            all_num = False
            break
        if isinstance(v, int):
            continue
        if isinstance(v, float):
            all_int = False
            continue
        s = str(v).strip().replace(",", "")
        try:
            int(s)
        except ValueError:
            all_int = False
            try:
                float(s)
            except ValueError:
                all_num = False
                break

    if all_int:
        return "INTEGER"
    if all_num:
        return "REAL"
    return "TEXT"


def _load_records_from_file(file_path: Path) -> tuple[list[str], list[list[Any]]]:
    ext = file_path.suffix.lower()

    if ext == ".csv":
        with open(file_path, "r", encoding="utf-8-sig", newline="") as f:
            reader = list(csv.reader(f))
        if not reader:
            return [], []
        headers = [sanitize_identifier(h, f"col_{i+1}") for i, h in enumerate(reader[0])]
        rows = [r for r in reader[1:] if any(cell.strip() != "" for cell in r)]
        return headers, rows

    if ext in {".xlsx", ".xlsm"}:
        wb = openpyxl.load_workbook(file_path, data_only=True)
        ws = wb.active
        all_rows = list(ws.iter_rows(values_only=True))
        if not all_rows:
            return [], []
        raw_headers = [str(h) if h is not None else f"col_{i+1}" for i, h in enumerate(all_rows[0])]
        headers = [sanitize_identifier(h, f"col_{i+1}") for i, h in enumerate(raw_headers)]
        rows = [list(r) for r in all_rows[1:] if any(cell is not None and str(cell).strip() != "" for cell in r)]
        return headers, rows

    if ext == ".json":
        data = json.loads(file_path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for key in ("data", "records", "rows", "items"):
                if isinstance(data.get(key), list):
                    data = data[key]
                    break
        if not isinstance(data, list) or not data:
            return [], []
        header_order: list[str] = []
        for item in data:
            if isinstance(item, dict):
                for k in item.keys():
                    sk = sanitize_identifier(str(k), f"col_{len(header_order)+1}")
                    if sk not in header_order:
                        header_order.append(sk)
        rows: list[list[Any]] = []
        for item in data:
            if isinstance(item, dict):
                normalized_map = {sanitize_identifier(str(k)): v for k, v in item.items()}
                rows.append([normalized_map.get(h) for h in header_order])
        return header_order, rows

    raise ValueError(f"Unsupported file format '{ext}'. Supported: .csv, .xlsx, .xlsm, .json")


def ingest_file_into_sqlite(
    db_path: str,
    source_file: str,
    table_name: str | None = None,
    replace_existing: bool = False,
) -> tuple[str, int]:
    src_path = Path(source_file)
    if not src_path.exists():
        raise FileNotFoundError(f"Source file not found: {source_file}")

    target_table = sanitize_identifier(table_name or src_path.stem)
    headers, rows = _load_records_from_file(src_path)
    if not headers:
        raise ValueError(f"No columns found in '{source_file}'.")

    col_types: list[str] = []
    for idx in range(len(headers)):
        col_vals = [r[idx] if idx < len(r) else None for r in rows]
        col_types.append(_infer_sqlite_type(col_vals))

    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    if replace_existing:
        cur.execute(f'DROP TABLE IF EXISTS "{target_table}"')

    col_defs = ", ".join(f'"{h}" {t}' for h, t in zip(headers, col_types))
    cur.execute(f'CREATE TABLE IF NOT EXISTS "{target_table}" ({col_defs})')

    if rows:
        placeholders = ", ".join("?" for _ in headers)
        col_list = ", ".join(f'"{h}"' for h in headers)
        insert_sql = f'INSERT INTO "{target_table}" ({col_list}) VALUES ({placeholders})'
        padded_rows = [
            [r[i] if i < len(r) and str(r[i]).strip() != "" else None for i in range(len(headers))]
            for r in rows
        ]
        cur.executemany(insert_sql, padded_rows)

    conn.commit()
    conn.close()
    return target_table, len(rows)


def query_across_databases(
    primary_db: str,
    secondary_db: str,
    sql_query: str,
    alias: str = "ext_db",
) -> tuple[list[str], list[tuple[Any, ...]]]:
    clean_alias = sanitize_identifier(alias, "ext_db")
    sec_path = Path(secondary_db)
    if not sec_path.exists():
        raise FileNotFoundError(f"Secondary database not found: {secondary_db}")

    uri = f"file:{Path(primary_db).resolve().as_posix()}?mode=ro"
    sec_uri = f"file:{sec_path.resolve().as_posix()}?mode=ro"

    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    cur = conn.cursor()
    cur.execute(f"ATTACH DATABASE ? AS {clean_alias}", (sec_uri,))
    try:
        cur.execute(sql_query)
        rows = cur.fetchall()
        cols = [d[0] for d in cur.description] if cur.description else []
        return cols, [tuple(r) for r in rows]
    finally:
        try:
            cur.execute(f"DETACH DATABASE {clean_alias}")
        except sqlite3.Error:
            pass
        conn.close()