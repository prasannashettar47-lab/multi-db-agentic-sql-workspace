from typing import Literal, Optional
from pydantic import BaseModel, Field


class CodeMapping(BaseModel):
    raw_value: str = Field(..., description="Raw database code or flag, e.g. '1', '0', 'Y', 'N'")
    display_value: str = Field(..., description="Human-readable label, e.g. 'Delivered', 'Paid'")


class ColumnClarityRule(BaseModel):
    source_column: str = Field(..., description="Exact column name from SQL result")
    display_name: str = Field(..., description="Clear human-readable column header for reports/BI")
    semantic_type: Literal["text", "integer", "currency", "date", "datetime", "boolean_or_code"] = "text"
    excel_number_format: Optional[str] = Field(
        default=None,
        description="Optional Excel number format like DD-MMM-YYYY, #,##0.00, or 0.0%",
    )
    clean_text_case: Optional[Literal["title", "upper", "lower", "none"]] = Field(
        default="none",
        description="Optional casing cleanup for text columns",
    )
    value_mappings: list[CodeMapping] = Field(
        default_factory=list,
        description="Optional list of code/flag to plain-English mappings",
    )
    null_display: str = Field(
        default="Not Recorded",
        description="Replacement string for NULL or blank values",
    )
    include_in_totals: bool = Field(
        default=False,
        description="Whether to include this column in summary/total rows",
    )


class ClientReportSpec(BaseModel):
    report_title: str = Field(..., description="Title shown on the report, dashboard, and BI handoff spec")
    client_context: str = Field(default="", description="Business context or scope for the report")
    excel_filename: Optional[str] = Field(
        default=None,
        description="Output .xlsx filename, e.g. 'shop_report.xlsx'",
    )
    bi_export_prefix: Optional[str] = Field(
        default=None,
        description="Prefix for BI CSV and Markdown spec files, e.g. 'shop_orders'",
    )
    dashboard_filename: Optional[str] = Field(
        default=None,
        description="Output interactive HTML dashboard filename, e.g. 'shop_dashboard.html'",
    )
    include_data_quality_notes: bool = Field(
        default=True,
        description="Whether to include data clarity and audit notes in outputs",
    )
    columns: list[ColumnClarityRule] = Field(
        default_factory=list,
        description="Per-column clarity and formatting rules",
    )


class QueryStep(BaseModel):
    label: str = Field(..., description="Short human-readable step description")
    action_type: Literal["READ", "WRITE", "ADMIN_DDL"] = Field(
        ...,
        description="SQL category: READ, WRITE, or ADMIN_DDL",
    )
    sql_query: str = Field(..., description="Valid SQLite SQL statement")


class BulkDataAction(BaseModel):
    action: Literal["BULK_SEED", "EXPORT_CSV"] = Field(
        ...,
        description="High-volume bulk action: BULK_SEED or EXPORT_CSV",
    )
    table_name: str = Field(..., description="Target table name in the active database")
    row_count: int = Field(default=50, description="Number of synthetic rows to generate for BULK_SEED")
    output_path: str = Field(default="export.csv", description="Output CSV filename for EXPORT_CSV")


class DbFileAction(BaseModel):
    action: Literal["CREATE", "SWITCH", "RENAME", "DELETE"] = Field(
        ...,
        description="SQLite database file operation",
    )
    target_db: Optional[str] = Field(
        default=None,
        description="Target .db filename for CREATE, SWITCH, RENAME, or DELETE",
    )
    new_db_name: Optional[str] = Field(
        default=None,
        description="New .db filename when action is RENAME",
    )


class FileIngestAction(BaseModel):
    source_file: str = Field(..., description="Path to local .csv, .xlsx, or .json file")
    table_name: Optional[str] = Field(default=None, description="Destination table name in SQLite")
    replace_existing: bool = Field(default=False, description="Drop and replace table if it already exists")


class CrossDbQuery(BaseModel):
    secondary_db: str = Field(..., description="Second SQLite .db file to attach in read-only mode")
    alias: str = Field(default="ext_db", description="Schema alias for secondary_db in SQL, e.g. 'ext_db'")
    sql_query: str = Field(..., description="Read-only SELECT query joining active DB and <alias>.<table>")


class SQLResponse(BaseModel):
    reasoning: str = Field(..., description="Concise explanation of the plan and SQL/file choices")
    is_safe: bool = Field(default=True, description="False if request attempts unsafe SQL or blocked operations")
    db_file_action: Optional[Literal["CREATE", "SWITCH", "RENAME", "DELETE"]] = Field(
        default=None,
        description="Optional single SQLite database file action",
    )
    target_db: Optional[str] = Field(
        default=None,
        description="Target .db filename for single db_file_action",
    )
    new_db_name: Optional[str] = Field(
        default=None,
        description="New .db filename when single db_file_action is RENAME",
    )
    db_file_actions: list[DbFileAction] = Field(
        default_factory=list,
        description="Ordered list of SQLite database file actions to execute sequentially",
    )
    file_ingest: Optional[FileIngestAction] = Field(
        default=None,
        description="Optional flat-file (.csv, .xlsx, .json) ingestion into active SQLite database",
    )
    cross_db_query: Optional[CrossDbQuery] = Field(
        default=None,
        description="Optional read-only query joining active DB with a second SQLite .db file",
    )
    queries: list[QueryStep] = Field(
        default_factory=list,
        description="Ordered SQL steps to run on the active database",
    )
    bulk_action: Optional[BulkDataAction] = Field(
        default=None,
        description="Optional bulk seed or streaming CSV export action",
    )
    report_spec: Optional[ClientReportSpec] = Field(
        default=None,
        description="Optional client Excel report, HTML dashboard, and/or BI export specification",
    )