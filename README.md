# Multi-Database Agentic SQLite Workspace

A terminal-based SQLite data analyst and multi-database workspace assistant built with Python, Google Gemini (`google-genai`), and Pydantic. Enforces structured JSON query plans, read-only URI execution for analytics, human-in-the-loop approvals, and 3-tier Role-Based Access Control (RBAC).

## Key Engineering Features
- **Multi-Database Workspace Management:** Launches in a safe `[DISCONNECTED]` state, discovers local `.db` files, and supports natural-language database operations (`CREATE`, `SWITCH`, `RENAME`, `DELETE`) alongside an instant menu switcher (`switch the database`).
- **Structured Outputs & Self-Healing Loop:** Uses Pydantic (`SQLResponse` / `SQLStep`) to separate `READ`, `WRITE`, and `ADMIN_DDL` intents, automatically catching `sqlite3.Error` exceptions and feeding schema context back to self-correct queries.
- **Read-Only URI Isolation:** Executes all `SELECT`, `WITH`, and `PRAGMA` analytics over `file:<db>?mode=ro` SQLite connections so read queries can never mutate data.
- **3-Tier RBAC & Human-in-the-Loop Approvals:**
  - `READ`: Runs automatically with formatted output.
  - `WRITE` (`INSERT`/`UPDATE`/`DELETE`): Requires explicit `yes/no` confirmation before committing.
  - `ADMIN_DDL` (`CREATE`/`ALTER`/`DROP` & pre-existing file operations): Requires Head User credentials (`ADMIN_USERNAME` / `ADMIN_PASSWORD`) plus confirmation.
- **Prompt Injection Defense & Model Fallback:** Blocks dangerous SQLite directives (`ATTACH DATABASE`, `PRAGMA writable_schema`), sanitizes filenames against path traversal, and fails over automatically across Gemini models (`gemini-3.5-flash-lite` -> `gemini-3.5-flash`) with 10-second fast timeouts.

## Setup & Usage
1. Create a virtual environment and install dependencies:
   `python -m venv venv && venv\Scripts\activate.bat && pip install -r requirements.txt`
2. Copy `.env.example` to `.env` and add your `GEMINI_API_KEY`, `ADMIN_USERNAME`, and `ADMIN_PASSWORD`.
3. Run the agent:
   `python agent.py`
