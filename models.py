from typing import Literal, Optional
from pydantic import BaseModel, Field

class SQLStep(BaseModel):
    label: str = Field(
        ...,
        description="Short title describing what this query does."
    )
    action_type: Literal["READ", "WRITE", "ADMIN_DDL"] = Field(
        ...,
        description="'READ' for SELECT/WITH/PRAGMA. 'WRITE' for INSERT/UPDATE/DELETE. 'ADMIN_DDL' for CREATE TABLE, DROP TABLE, or ALTER TABLE."
    )
    sql_query: str = Field(
        ...,
        description="A single valid SQLite statement."
    )

class SQLResponse(BaseModel):
    reasoning: str = Field(
        ...,
        description="Step-by-step plan breaking down all parts of the user's request."
    )
    db_file_action: Optional[Literal["CREATE", "SWITCH", "RENAME", "DELETE"]] = Field(
        default=None,
        description="File-level database operation if requested: 'CREATE', 'SWITCH', 'RENAME', or 'DELETE'. Otherwise None."
    )
    target_db: Optional[str] = Field(
        default=None,
        description="The .db filename to create, switch to, rename, or delete (e.g., 'prasanna.db')."
    )
    new_db_name: Optional[str] = Field(
        default=None,
        description="Used ONLY when db_file_action='RENAME': the new .db filename (e.g., 'company.db')."
    )
    queries: list[SQLStep] = Field(
        default_factory=list,
        description="Zero or more independent SQLite queries to run AFTER any database file action."
    )
    is_safe: bool = Field(
        ...,
        description="True for valid operations. False for ATTACH, PRAGMA writable_schema, or path traversal."
    )