from dataclasses import dataclass, field
from datetime import date, datetime
import math
import re
from typing import Any

from models import ClientReportSpec, ColumnClarityRule


@dataclass
class NormalizationResult:
    headers: list[str]
    rows: list[list[Any]]
    column_rules: list[ColumnClarityRule]
    clarity_notes: list[str] = field(default_factory=list)


_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%Y/%m/%d",
    "%d-%b-%Y",
    "%d %b %Y",
)

_DATETIME_FORMATS = (
    "%Y-%m-%d %H:%M:%S",
    "%Y-%m-%dT%H:%M:%S",
    "%Y-%m-%d %H:%M:%S.%f",
    "%d-%m-%Y %H:%M:%S",
)


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned == "" or cleaned.upper() in {"NULL", "NONE", "N/A", "NA", "NAN"}:
            return True
    return False


def _parse_date_value(value: Any) -> date | Any:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        text = value.strip()
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
        for fmt in _DATETIME_FORMATS:
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
    return value


def _parse_datetime_value(value: Any) -> datetime | Any:
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if isinstance(value, str):
        text = value.strip()
        for fmt in _DATETIME_FORMATS:
            try:
                return datetime.strptime(text, fmt)
            except ValueError:
                continue
        for fmt in _DATE_FORMATS:
            try:
                parsed_d = datetime.strptime(text, fmt).date()
                return datetime(parsed_d.year, parsed_d.month, parsed_d.day)
            except ValueError:
                continue
    return value


def _parse_number_value(value: Any, as_int: bool = False) -> int | float | Any:
    if isinstance(value, bool):
        return int(value) if as_int else float(int(value))
    if isinstance(value, (int, float)):
        return int(round(value)) if as_int else float(value)
    if isinstance(value, str):
        cleaned = re.sub(r"[₹$€£,\s]", "", value.strip())
        if not cleaned:
            return value
        try:
            num = float(cleaned)
            return int(round(num)) if as_int else num
        except ValueError:
            return value
    return value


def _apply_text_case(text: str, mode: str) -> str:
    if mode == "title":
        return text.title()
    if mode == "upper":
        return text.upper()
    if mode == "sentence":
        return text[:1].upper() + text[1:] if text else text
    return text


def normalize_query_results(
    raw_columns: list[str],
    raw_rows: list[tuple[Any, ...]],
    report_spec: ClientReportSpec,
) -> NormalizationResult:
    resolved_rules: list[tuple[int, ColumnClarityRule]] = []
    seen_indices: set[int] = set()

    for rule in report_spec.columns:
        if rule.source_column in raw_columns:
            idx = raw_columns.index(rule.source_column)
            resolved_rules.append((idx, rule))
            seen_indices.add(idx)

    for idx, col_name in enumerate(raw_columns):
        if idx not in seen_indices:
            fallback_rule = ColumnClarityRule(
                source_column=col_name,
                display_name=col_name.replace("_", " ").strip().title(),
                semantic_type="text",
            )
            resolved_rules.append((idx, fallback_rule))

    headers = [rule.display_name for _, rule in resolved_rules]
    final_rules = [rule for _, rule in resolved_rules]

    null_counts = {rule.source_column: 0 for rule in final_rules}
    mapped_counts = {rule.source_column: 0 for rule in final_rules}
    unmapped_samples: dict[str, set[str]] = {rule.source_column: set() for rule in final_rules}

    normalized_rows: list[list[Any]] = []

    for raw_row in raw_rows:
        out_row: list[Any] = []
        for col_idx, rule in resolved_rules:
            val = raw_row[col_idx] if col_idx < len(raw_row) else None

            if _is_missing(val):
                null_counts[rule.source_column] += 1
                out_row.append(rule.null_display)
                continue

            if rule.value_map:
                lookup_key = str(val).strip()
                if lookup_key in rule.value_map:
                    mapped_counts[rule.source_column] += 1
                    val = rule.value_map[lookup_key]
                elif rule.semantic_type == "boolean_or_code":
                    unmapped_samples[rule.source_column].add(lookup_key)

            stype = rule.semantic_type
            if stype == "date":
                val = _parse_date_value(val)
            elif stype == "datetime":
                val = _parse_datetime_value(val)
            elif stype == "integer":
                val = _parse_number_value(val, as_int=True)
            elif stype in {"currency", "number", "percent"}:
                val = _parse_number_value(val, as_int=False)
            elif stype == "text":
                if isinstance(val, str):
                    val = _apply_text_case(val.strip(), rule.clean_text_case)
            elif stype == "boolean_or_code":
                if isinstance(val, str):
                    val = val.strip()

            out_row.append(val)

        normalized_rows.append(out_row)

    notes: list[str] = []
    for rule in final_rules:
        src = rule.source_column
        disp = rule.display_name
        if null_counts[src] > 0:
            notes.append(
                f"Replaced {null_counts[src]} missing value(s) in '{disp}' ({src}) with '{rule.null_display}'."
            )
        if mapped_counts[src] > 0:
            notes.append(
                f"Translated {mapped_counts[src]} code/flag value(s) in '{disp}' ({src}) using value map."
            )
        if unmapped_samples[src]:
            samples = ", ".join(sorted(unmapped_samples[src])[:5])
            notes.append(
                f"Found unmapped code value(s) in '{disp}' ({src}): {samples}."
            )

    return NormalizationResult(
        headers=headers,
        rows=normalized_rows,
        column_rules=final_rules,
        clarity_notes=notes,
    )