import csv
from datetime import date, datetime
import os
from typing import Any

from clarity_normalizer import NormalizationResult
from models import ClientReportSpec


def _sanitize_prefix(prefix: str) -> str:
    base = os.path.basename(prefix.strip()) or "analytics_bi"
    for ch in ("/", "\\", ":", "*", "?", '"', "<", ">", "|"):
        base = base.replace(ch, "_")
    return base


def _format_bi_csv_value(val: Any) -> Any:
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    return val


def export_bi_bundle(
    result: NormalizationResult,
    report_spec: ClientReportSpec,
    export_prefix: str | None = None,
) -> tuple[str, str]:
    prefix = _sanitize_prefix(export_prefix or report_spec.bi_export_prefix or "analytics_bi")
    csv_path = f"{prefix}_bi_data.csv"
    spec_path = f"{prefix}_bi_spec.md"

    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(result.headers)
        for row in result.rows:
            writer.writerow([_format_bi_csv_value(v) for v in row])

    lines: list[str] = [
        f"# BI Handoff Specification: {report_spec.report_title}",
        "",
        f"**Context & Scope:** {report_spec.client_context}",
        f"**Clean Extract File:** `{csv_path}`",
        f"**Row Count:** {len(result.rows)}",
        "",
        "## Field & Clarity Reference",
        "",
        "| Display Name | Source Column | Semantic Type | Totals Enabled | Null Display |",
        "| :--- | :--- | :--- | :--- | :--- |",
    ]

    for rule in result.column_rules:
        totals_flag = "Yes" if rule.include_in_totals else "No"
        lines.append(
            f"| {rule.display_name} | `{rule.source_column}` | `{rule.semantic_type}` | {totals_flag} | `{rule.null_display}` |"
        )

    total_rules = [r for r in result.column_rules if r.include_in_totals]
    if total_rules:
        lines.extend(["", "## Suggested Starter Measures (Power BI DAX / Tableau)", ""])
        for rule in total_rules:
            col_ref = rule.display_name
            lines.append(f"### {col_ref}")
            lines.append(f"- **Power BI (DAX):** `Total {col_ref} = SUM('{prefix}_bi_data'[{col_ref}])`")
            lines.append(f"- **Tableau:** `SUM([{col_ref}])`")
            lines.append("")

    if report_spec.include_data_quality_notes:
        lines.extend(["## Data Clarity & Audit Notes", ""])
        if result.clarity_notes:
            for note in result.clarity_notes:
                lines.append(f"- {note}")
        else:
            lines.append("- No missing values or unmapped codes detected.")

    with open(spec_path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines).strip() + "\n")

    return csv_path, spec_path