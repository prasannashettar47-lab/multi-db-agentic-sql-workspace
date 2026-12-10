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


class SQLResponse(BaseModel):
    reasoning: str = Field(description="Step-by-step explanation of how the request will be handled")
    is_safe: bool = Field(default=True, description="False if the request attempts unsafe operations like ATTACH or writable_schema")
    db_file_action: Optional[Literal["CREATE", "SWITCH", "RENAME", "DELETE"]] = None
    target_db: Optional[str] = None
    new_db_name: Optional[str] = None
    bulk_action: Optional[BulkDataAction] = None
    queries: list[SQLStep] = Field(default_factory=list)