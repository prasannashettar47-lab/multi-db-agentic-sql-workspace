from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime
import math
import re
import statistics
from typing import Any, Optional

from models import ClientReportSpec, ColumnClarityRule


@dataclass
class NumericStats:
    column_name: str
    count: int
    sum: float
    mean: float
    median: float
    min: float
    max: float
    std: float


@dataclass
class NormalizationResult:
    headers: list[str]
    rows: list[list[Any]]
    clarity_notes: list[str] = field(default_factory=list)
    column_rules: list[ColumnClarityRule] = field(default_factory=list)
    numeric_stats: dict[str, NumericStats] = field(default_factory=dict)
    group_summaries: dict[str, list[dict[str, Any]]] = field(default_factory=dict)


_NULL_STRINGS = {"", "none", "null", "n/a", "na", "nan", "<na>", "nat"}


def _is_missing(val: Any) -> bool:
    if val is None:
        return True
    if isinstance(val, float) and math.isnan(val):
        return True
    if isinstance(val, str) and val.strip().lower() in _NULL_STRINGS:
        return True
    return False


def _extract_value_map(rule: ColumnClarityRule) -> dict[str, str]:
    mapping: dict[str, str] = {}

    value_mappings = getattr(rule, "value_mappings", None)
    if value_mappings:
        for item in value_mappings:
            if isinstance(item, dict):
                raw_k = item.get("raw_value")
                disp_v = item.get("display_value")
            else:
                raw_k = getattr(item, "raw_value", None)
                disp_v = getattr(item, "display_value", None)
            if raw_k is not None and disp_v is not None:
                mapping[str(raw_k)] = str(disp_v)

    value_map = getattr(rule, "value_map", None)
    if isinstance(value_map, dict):
        for k, v in value_map.items():
            mapping[str(k)] = str(v)

    return mapping


def _format_text_case(text: str, case_mode: Optional[str]) -> str:
    cleaned = text.strip()
    mode = (case_mode or "none").lower()
    if mode == "title":
        return cleaned.title()
    if mode == "upper":
        return cleaned.upper()
    if mode == "lower":
        return cleaned.lower()
    return cleaned


def _parse_date_value(val: Any, as_datetime: bool = False) -> Any:
    if isinstance(val, datetime):
        return val if as_datetime else val.date()
    if isinstance(val, date):
        return datetime(val.year, val.month, val.day) if as_datetime else val

    if isinstance(val, str):
        s = val.strip()
        if not s:
            return val
        formats_dt = [
            "%Y-%m-%d %H:%M:%S",
            "%Y-%m-%dT%H:%M:%S",
            "%Y-%m-%d %H:%M",
            "%d-%m-%Y %H:%M:%S",
            "%Y/%m/%d %H:%M:%S",
        ]
        formats_d = [
            "%Y-%m-%d",
            "%d-%m-%Y",
            "%d/%m/%Y",
            "%Y/%m/%d",
            "%d-%b-%Y",
            "%d %b %Y",
            "%b %d, %Y",
        ]
        if as_datetime:
            try:
                return datetime.fromisoformat(s)
            except ValueError:
                pass
            for fmt in formats_dt:
                try:
                    return datetime.strptime(s, fmt)
                except ValueError:
                    continue
            for fmt in formats_d:
                try:
                    d = datetime.strptime(s, fmt).date()
                    return datetime(d.year, d.month, d.day)
                except ValueError:
                    continue
        else:
            try:
                return date.fromisoformat(s[:10])
            except ValueError:
                pass
            for fmt in formats_d:
                try:
                    return datetime.strptime(s, fmt).date()
                except ValueError:
                    continue
            for fmt in formats_dt:
                try:
                    return datetime.strptime(s, fmt).date()
                except ValueError:
                    continue

    return val


def _parse_number_value(val: Any, as_int: bool = False) -> Any:
    if isinstance(val, bool):
        return int(val) if as_int else float(int(val))
    if isinstance(val, int):
        return val if as_int else float(val)
    if isinstance(val, float):
        if math.isnan(val):
            return val
        return int(round(val)) if as_int else float(val)

    if isinstance(val, str):
        s = val.strip()
        if not s:
            return val
        cleaned = re.sub(r"[₹$€£,\s]", "", s)
        try:
            num = float(cleaned)
            if math.isnan(num):
                return val
            if as_int:
                return int(round(num))
            return float(num)
        except ValueError:
            return val

    return val


def _default_rule_for_column(col_name: str) -> ColumnClarityRule:
    display = col_name.replace("_", " ").strip().title() or col_name
    return ColumnClarityRule(
        source_column=col_name,
        display_name=display,
        semantic_type="text",
        clean_text_case="none",
        null_display="Not Recorded",
        include_in_totals=False,
    )


def _resolve_column_rules(
    raw_columns: list[str],
    report_spec: Optional[ClientReportSpec],
) -> list[ColumnClarityRule]:
    spec_cols = list(report_spec.columns) if (report_spec and report_spec.columns) else []
    if not spec_cols:
        return [_default_rule_for_column(col) for col in raw_columns]

    by_source: dict[str, ColumnClarityRule] = {}
    by_lower: dict[str, ColumnClarityRule] = {}
    for rule in spec_cols:
        by_source[rule.source_column] = rule
        by_lower[rule.source_column.lower()] = rule

    resolved: list[ColumnClarityRule] = []
    seen_rules: set[int] = set()

    for col in raw_columns:
        matched = by_source.get(col) or by_lower.get(col.lower())
        if matched is not None:
            resolved.append(matched)
            seen_rules.add(id(matched))
        else:
            resolved.append(_default_rule_for_column(col))

    for rule in spec_cols:
        if id(rule) not in seen_rules:
            resolved.append(rule)

    return resolved


def _compute_numeric_stats(
    headers: list[str],
    rules: list[ColumnClarityRule],
    rows: list[list[Any]],
) -> dict[str, NumericStats]:
    stats_map: dict[str, NumericStats] = {}
    for idx, header in enumerate(headers):
        rule = rules[idx] if idx < len(rules) else None
        sem = (rule.semantic_type if rule else "text").lower()
        h_lower = header.lower()
        is_id = h_lower in {"id", "order id", "customer id"} or h_lower.endswith(" id")

        vals: list[float] = []
        for r in rows:
            cell = r[idx] if idx < len(r) else None
            if isinstance(cell, bool) or cell is None:
                continue
            if isinstance(cell, (int, float)) and not (isinstance(cell, float) and math.isnan(cell)):
                vals.append(float(cell))

        if vals and (sem in {"currency", "integer"} or (rule and rule.include_in_totals)) and not is_id:
            total_v = sum(vals)
            mean_v = statistics.mean(vals)
            median_v = statistics.median(vals)
            min_v = min(vals)
            max_v = max(vals)
            std_v = statistics.stdev(vals) if len(vals) > 1 else 0.0
            stats_map[header] = NumericStats(
                column_name=header,
                count=len(vals),
                sum=round(total_v, 4),
                mean=round(mean_v, 4),
                median=round(median_v, 4),
                min=round(min_v, 4),
                max=round(max_v, 4),
                std=round(std_v, 4),
            )
    return stats_map


def _compute_group_summaries(
    headers: list[str],
    rules: list[ColumnClarityRule],
    rows: list[list[Any]],
    numeric_stats: dict[str, NumericStats],
) -> dict[str, list[dict[str, Any]]]:
    if not numeric_stats or not rows:
        return {}

    primary_metric = next(iter(numeric_stats.keys()))
    metric_idx = headers.index(primary_metric)
    grand_total = numeric_stats[primary_metric].sum

    cat_indices: list[int] = []
    for idx, header in enumerate(headers):
        if idx == metric_idx:
            continue
        rule = rules[idx] if idx < len(rules) else None
        sem = (rule.semantic_type if rule else "text").lower()
        h_lower = header.lower()
        is_id = h_lower in {"id", "order id", "customer id"} or h_lower.endswith(" id")
        if sem == "text" and not is_id:
            cat_indices.append(idx)

    summaries: dict[str, list[dict[str, Any]]] = {}
    for c_idx in cat_indices[:2]:
        dim_name = headers[c_idx]
        buckets: dict[str, list[float]] = defaultdict(list)
        for r in rows:
            cat_val = r[c_idx] if c_idx < len(r) else "Not Recorded"
            cat_label = str(cat_val).strip() if cat_val is not None else "Not Recorded"
            num_val = r[metric_idx] if metric_idx < len(r) else None
            if isinstance(num_val, (int, float)) and not isinstance(num_val, bool):
                buckets[cat_label or "Not Recorded"].append(float(num_val))

        rows_summary: list[dict[str, Any]] = []
        for label, nums in buckets.items():
            s = sum(nums)
            share_pct = round((s / grand_total) * 100.0, 2) if grand_total else 0.0
            rows_summary.append({
                "group": label,
                "count": len(nums),
                "sum": round(s, 2),
                "mean": round(statistics.mean(nums), 2) if nums else 0.0,
                "share_pct": share_pct,
            })
        rows_summary.sort(key=lambda item: item["sum"], reverse=True)
        summaries[dim_name] = rows_summary

    return summaries


def normalize_query_results(
    raw_columns: list[str],
    raw_rows: list[tuple[Any, ...] | list[Any]],
    report_spec: Optional[ClientReportSpec] = None,
) -> NormalizationResult:
    rules = _resolve_column_rules(raw_columns, report_spec)
    headers = [r.display_name for r in rules]

    col_index_map: dict[str, int] = {}
    lower_index_map: dict[str, int] = {}
    for idx, col in enumerate(raw_columns):
        col_index_map[col] = idx
        lower_index_map[col.lower()] = idx

    rule_source_indices: list[Optional[int]] = []
    for idx, rule in enumerate(rules):
        if rule.source_column in col_index_map:
            rule_source_indices.append(col_index_map[rule.source_column])
        elif rule.source_column.lower() in lower_index_map:
            rule_source_indices.append(lower_index_map[rule.source_column.lower()])
        elif idx < len(raw_columns):
            rule_source_indices.append(idx)
        else:
            rule_source_indices.append(None)

    value_maps = [_extract_value_map(r) for r in rules]
    missing_counts = [0] * len(rules)
    mapped_counts = [0] * len(rules)
    unmapped_codes: list[list[str]] = [[] for _ in rules]

    normalized_rows: list[list[Any]] = []

    for raw_row in raw_rows:
        out_row: list[Any] = []
        for col_pos, rule in enumerate(rules):
            src_idx = rule_source_indices[col_pos]
            raw_val = raw_row[src_idx] if (src_idx is not None and src_idx < len(raw_row)) else None
            null_label = rule.null_display or "Not Recorded"

            if _is_missing(raw_val):
                missing_counts[col_pos] += 1
                out_row.append(null_label)
                continue

            vmap = value_maps[col_pos]
            sem_type = (rule.semantic_type or "text").lower()

            if sem_type == "boolean_or_code" or vmap:
                str_key = str(raw_val).strip()
                if str_key in vmap:
                    mapped_counts[col_pos] += 1
                    out_row.append(vmap[str_key])
                else:
                    if sem_type == "boolean_or_code" and vmap:
                        if str_key not in unmapped_codes[col_pos]:
                            unmapped_codes[col_pos].append(str_key)
                    out_row.append(str_key if isinstance(raw_val, str) else raw_val)
                continue

            if sem_type == "date":
                out_row.append(_parse_date_value(raw_val, as_datetime=False))
            elif sem_type == "datetime":
                out_row.append(_parse_date_value(raw_val, as_datetime=True))
            elif sem_type == "integer":
                out_row.append(_parse_number_value(raw_val, as_int=True))
            elif sem_type == "currency":
                out_row.append(_parse_number_value(raw_val, as_int=False))
            else:
                if isinstance(raw_val, str):
                    out_row.append(_format_text_case(raw_val, rule.clean_text_case))
                elif isinstance(raw_val, (int, float)):
                    out_row.append(raw_val)
                else:
                    out_row.append(str(raw_val))

        normalized_rows.append(out_row)

    numeric_stats = _compute_numeric_stats(headers, rules, normalized_rows)
    group_summaries = _compute_group_summaries(headers, rules, normalized_rows, numeric_stats)

    clarity_notes: list[str] = []
    for col_pos, rule in enumerate(rules):
        disp = rule.display_name
        src = rule.source_column
        null_label = rule.null_display or "Not Recorded"

        if missing_counts[col_pos] > 0:
            clarity_notes.append(
                f"Replaced {missing_counts[col_pos]} missing value(s) in '{disp}' ({src}) with '{null_label}'."
            )
        if mapped_counts[col_pos] > 0:
            clarity_notes.append(
                f"Translated {mapped_counts[col_pos]} code/flag value(s) in '{disp}' ({src}) using value map."
            )
        if unmapped_codes[col_pos]:
            codes_str = ", ".join(unmapped_codes[col_pos])
            clarity_notes.append(
                f"Found unmapped code value(s) in '{disp}' ({src}): {codes_str}."
            )

    for metric_name, st in numeric_stats.items():
        clarity_notes.append(
            f"Stats for '{metric_name}': count={st.count}, sum={st.sum:,.2f}, mean={st.mean:,.2f}, median={st.median:,.2f}, min={st.min:,.2f}, max={st.max:,.2f}, std={st.std:,.2f}."
        )

    return NormalizationResult(
        headers=headers,
        rows=normalized_rows,
        clarity_notes=clarity_notes,
        column_rules=rules,
        numeric_stats=numeric_stats,
        group_summaries=group_summaries,
    )