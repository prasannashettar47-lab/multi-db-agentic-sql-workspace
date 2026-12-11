from typing import Literal, Optional
from pydantic import BaseModel, Field


class SQLStep(BaseModel):
    label: str = Field(description="Short human-readable description of this SQL step")
    action_type: Literal["READ", "WRITE", "ADMIN_DDL"]
    sql_query: str = Field(description="Valid SQLite query for this step")


class BulkDataAction(BaseModel):
    action: Literal["BULK_SEED", "EXPORT_CSV"]
    table_name: str = Field(description="Target table name in the active database")
    row_count: int = Field(default=1000, ge=1, le=100_000)
    output_path: str = Field(default="export.csv", description="Destination CSV filename for EXPORT_CSV")


class ColumnClarityRule(BaseModel):
    source_column: str = Field(
        description="Exact column name returned by the SQL query or dataset"
    )
    display_name: str = Field(
        description="Human-readable client column header including explicit units when applicable"
    )
    semantic_type: Literal[
        "date",
        "datetime",
        "currency",
        "number",
        "integer",
        "percent",
        "boolean_or_code",
        "text",
    ] = Field(
        description="How the value should be parsed, formatted, and exported"
    )
    excel_number_format: Optional[str] = Field(
        default=None,
        description="Excel format code such as 'DD-MMM-YYYY', '#,##0.00', '#,##0', or '0.0%'",
    )
    value_map: dict[str, str] = Field(
        default_factory=dict,
        description="Map raw codes or flags to plain-English labels, e.g. {'1': 'Active', '0': 'Inactive'}",
    )
    null_display: str = Field(
        default="Not Recorded",
        description="Client-friendly replacement for NULL, None, NaN, or empty values",
    )
    clean_text_case: Literal["none", "title", "sentence", "upper"] = Field(
        default="none",
        description="Optional text casing normalization for non-code text fields",
    )
    include_in_totals: bool = Field(
        default=False,
        description="True when a summary row should sum or aggregate this numeric column",
    )


class ClientReportSpec(BaseModel):
    report_title: str = Field(
        description="Clear client-facing title for the report"
    )
    client_context: str = Field(
        description="Plain-English summary of scope, filters, time period, and metric meaning"
    )
    excel_filename: Optional[str] = Field(
        default=None,
        description="Output .xlsx filename when an Excel report is requested (e.g. 'sales_summary.xlsx')",
    )
    bi_export_prefix: Optional[str] = Field(
        default=None,
        description="Base filename prefix for BI-ready CSV and metric dictionary exports (e.g. 'sales_bi')",
    )
    columns: list[ColumnClarityRule] = Field(
        default_factory=list,
        description="Clarity and formatting rules for every column in the report",
    )
    include_data_quality_notes: bool = Field(
        default=True,
        description="Include a data-clarity and missing-value audit note alongside the report",
    )


class SQLResponse(BaseModel):
    reasoning: str = Field(description="Step-by-step explanation of how the request will be handled")
    is_safe: bool = Field(default=True, description="False if the request attempts unsafe operations like ATTACH or writable_schema")
    db_file_action: Optional[Literal["CREATE", "SWITCH", "RENAME", "DELETE"]] = None
    target_db: Optional[str] = None
    new_db_name: Optional[str] = None
    bulk_action: Optional[BulkDataAction] = None
    queries: list[SQLStep] = Field(default_factory=list)
    report_spec: Optional[ClientReportSpec] = Field(
        default=None,
        description="Optional client deliverable and data-clarity specification when generating reports or BI exports",
    )