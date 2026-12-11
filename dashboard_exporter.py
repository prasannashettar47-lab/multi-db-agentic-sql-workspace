from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime
from html import escape
import json
from pathlib import Path
from typing import Any, Optional

from clarity_normalizer import NormalizationResult
from models import ClientReportSpec

DEFAULT_OUTPUT_DIR = Path("outputs")


def resolve_output_path(
    filename_or_path: str,
    default_dir: Path = DEFAULT_OUTPUT_DIR,
    expected_ext: Optional[str] = None,
) -> Path:
    default_dir.mkdir(parents=True, exist_ok=True)
    raw = Path(filename_or_path.strip())
    if expected_ext:
        ext = expected_ext if expected_ext.startswith(".") else f".{expected_ext}"
        if raw.suffix.lower() != ext.lower():
            raw = raw.with_suffix(ext)
    if raw.parent == Path("."):
        return default_dir / raw.name
    return raw


def _default_dashboard_filename(report_spec: Optional[ClientReportSpec]) -> str:
    if report_spec and report_spec.dashboard_filename:
        name = report_spec.dashboard_filename.strip()
        return name if name.lower().endswith(".html") else f"{name}.html"
    if report_spec and report_spec.bi_export_prefix:
        prefix = report_spec.bi_export_prefix.strip()
        return f"{prefix}_dashboard.html"
    if report_spec and report_spec.excel_filename:
        stem = Path(report_spec.excel_filename.strip()).stem
        return f"{stem}_dashboard.html"
    return "analytics_dashboard.html"


def _format_cell_for_display(val: Any) -> str:
    if val is None:
        return "Not Recorded"
    if isinstance(val, datetime):
        return val.strftime("%Y-%m-%d %H:%M:%S")
    if isinstance(val, date):
        return val.strftime("%Y-%m-%d")
    if isinstance(val, float):
        return f"{val:,.2f}"
    return str(val)


def _to_float_or_none(val: Any) -> Optional[float]:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    return None


def export_html_dashboard(
    norm: NormalizationResult,
    report_spec: Optional[ClientReportSpec] = None,
    output_path: Optional[str] = None,
) -> str:
    out_file = resolve_output_path(
        output_path or _default_dashboard_filename(report_spec),
        default_dir=DEFAULT_OUTPUT_DIR,
        expected_ext=".html",
    )

    title = report_spec.report_title if report_spec and report_spec.report_title else "Data Analysis Dashboard"
    context = (report_spec.client_context if report_spec else "") or ""
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    headers = list(norm.headers)
    raw_rows = list(norm.rows)
    rules = list(norm.column_rules)

    numeric_col_indices: list[int] = []
    category_col_indices: list[int] = []

    for idx in range(len(headers)):
        rule = rules[idx] if idx < len(rules) else None
        sem = (rule.semantic_type if rule else "text").lower()
        col_name_lower = headers[idx].lower()
        is_id_col = col_name_lower in {"id", "order_id", "customer_id"} or col_name_lower.endswith(" id")

        if sem in {"currency", "integer"} and not is_id_col:
            numeric_col_indices.append(idx)
        elif sem == "text" and not is_id_col:
            category_col_indices.append(idx)

    if not numeric_col_indices:
        for idx in range(len(headers)):
            col_name_lower = headers[idx].lower()
            if "id" in col_name_lower:
                continue
            if any(_to_float_or_none(r[idx] if idx < len(r) else None) is not None for r in raw_rows):
                numeric_col_indices.append(idx)
                break

    kpis: list[dict[str, str]] = [
        {"label": "Total Records", "value": f"{len(raw_rows):,}"},
        {"label": "Columns", "value": f"{len(headers):,}"},
    ]

    for n_idx in numeric_col_indices[:3]:
        total_val = 0.0
        for r in raw_rows:
            v = _to_float_or_none(r[n_idx] if n_idx < len(r) else None)
            if v is not None:
                total_val += v
        kpis.append({"label": f"Total {headers[n_idx]}", "value": f"{total_val:,.2f}"})

    kpis.append({"label": "Clarity Notes", "value": f"{len(norm.clarity_notes):,}"})

    charts_payload: list[dict[str, Any]] = []
    primary_metric_idx = numeric_col_indices[0] if numeric_col_indices else None

    if primary_metric_idx is not None and category_col_indices:
        metric_label = headers[primary_metric_idx]
        for c_idx in category_col_indices[:2]:
            grouped: dict[str, float] = defaultdict(float)
            for r in raw_rows:
                cat_raw = r[c_idx] if c_idx < len(r) else "Not Recorded"
                cat_key = _format_cell_for_display(cat_raw) or "Not Recorded"
                num_val = _to_float_or_none(r[primary_metric_idx] if primary_metric_idx < len(r) else None)
                if num_val is not None:
                    grouped[cat_key] += num_val

            sorted_items = sorted(grouped.items(), key=lambda kv: kv[1], reverse=True)[:10]
            if sorted_items:
                charts_payload.append({
                    "id": f"chart_{c_idx}",
                    "title": f"{metric_label} by {headers[c_idx]}",
                    "metric": metric_label,
                    "labels": [k for k, _ in sorted_items],
                    "values": [round(v, 2) for _, v in sorted_items],
                })

    table_rows_str = [
        [_format_cell_for_display(r[i] if i < len(r) else None) for i in range(len(headers))]
        for r in raw_rows
    ]

    notes_list = list(norm.clarity_notes) if (not report_spec or report_spec.include_data_quality_notes) else []
    if not notes_list:
        notes_list = ["No missing values, formatting issues, or unmapped codes detected."]

    kpi_html = "\n".join(
        f"""      <div class="kpi-card">
        <div class="kpi-label">{escape(k['label'])}</div>
        <div class="kpi-value">{escape(k['value'])}</div>
      </div>"""
        for k in kpis
    )

    notes_html = "\n".join(f"        <li>{escape(note)}</li>" for note in notes_list)

    chart_cards_html = "\n".join(
        f"""      <div class="panel chart-panel">
        <h3>{escape(ch['title'])}</h3>
        <canvas id="{escape(ch['id'])}" height="180"></canvas>
      </div>"""
        for ch in charts_payload
    )

    th_html = "".join(f"<th>{escape(h)}</th>" for h in headers)
    tbody_rows_html = []
    for row_vals in table_rows_str:
        tds = "".join(f"<td>{escape(cell)}</td>" for cell in row_vals)
        tbody_rows_html.append(f"            <tr>{tds}</tr>")
    tbody_html = "\n".join(tbody_rows_html)

    html_doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>{escape(title)}</title>
  <script src="https://cdn.jsdelivr.net/npm/chart.js"></script>
  <style>
    :root {{
      --bg: #f4f6f9;
      --card: #ffffff;
      --text: #182230;
      --muted: #5c6b7f;
      --accent: #1d4ed8;
      --border: #e2e8f0;
    }}
    * {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: var(--bg);
      color: var(--text);
      padding: 28px;
      line-height: 1.5;
    }}
    .container {{ max-width: 1200px; margin: 0 auto; }}
    .header {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 20px 24px;
      margin-bottom: 20px;
    }}
    .header h1 {{ font-size: 1.5rem; margin-bottom: 6px; }}
    .header p {{ color: var(--muted); font-size: 0.95rem; }}
    .meta {{ margin-top: 8px; font-size: 0.8rem; color: var(--muted); }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(190px, 1fr));
      gap: 14px;
      margin-bottom: 20px;
    }}
    .kpi-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 16px 20px;
    }}
    .kpi-label {{ font-size: 0.8rem; color: var(--muted); text-transform: uppercase; letter-spacing: 0.04em; }}
    .kpi-value {{ font-size: 1.45rem; font-weight: 700; color: var(--accent); margin-top: 4px; }}
    .charts-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(360px, 1fr));
      gap: 16px;
      margin-bottom: 20px;
    }}
    .panel {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 12px;
      padding: 20px;
      margin-bottom: 20px;
    }}
    .panel h3 {{ font-size: 1.05rem; margin-bottom: 12px; }}
    .notes-list {{ padding-left: 20px; color: var(--text); font-size: 0.92rem; }}
    .notes-list li {{ margin-bottom: 6px; }}
    .table-toolbar {{
      display: flex;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      margin-bottom: 12px;
      flex-wrap: wrap;
    }}
    .search-input {{
      padding: 8px 12px;
      border: 1px solid var(--border);
      border-radius: 8px;
      font-size: 0.9rem;
      min-width: 260px;
    }}
    .table-wrap {{ overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.9rem; }}
    th, td {{
      text-align: left;
      padding: 10px 12px;
      border-bottom: 1px solid var(--border);
      white-space: nowrap;
    }}
    th {{ background: #f8fafc; font-weight: 600; }}
    tr:hover td {{ background: #f8fafc; }}
  </style>
</head>
<body>
  <div class="container">
    <div class="header">
      <h1>{escape(title)}</h1>
      <p>{escape(context)}</p>
      <div class="meta">Generated on {escape(generated_at)}</div>
    </div>

    <div class="kpi-grid">
{kpi_html}
    </div>

    <div class="charts-grid">
{chart_cards_html}
    </div>

    <div class="panel">
      <h3>Data Clarity &amp; Audit Notes</h3>
      <ul class="notes-list">
{notes_html}
      </ul>
    </div>

    <div class="panel">
      <div class="table-toolbar">
        <h3>Normalized Data Table</h3>
        <input id="tableSearch" class="search-input" type="text" placeholder="Filter rows..." oninput="filterTable()" />
      </div>
      <div class="table-wrap">
        <table id="dataTable">
          <thead>
            <tr>{th_html}</tr>
          </thead>
          <tbody>
{tbody_html}
          </tbody>
        </table>
      </div>
    </div>
  </div>

  <script>
    const CHARTS_DATA = {json.dumps(charts_payload)};
    const PALETTE = [
      "#1d4ed8", "#0ea5e9", "#10b981", "#f59e0b", "#8b5cf6",
      "#ec4899", "#14b8a6", "#f97316", "#6366f1", "#64748b"
    ];
    for (const ch of CHARTS_DATA) {{
      const ctx = document.getElementById(ch.id);
      if (!ctx) continue;
      new Chart(ctx, {{
        type: "bar",
        data: {{
          labels: ch.labels,
          datasets: [{{
            label: ch.metric,
            data: ch.values,
            backgroundColor: PALETTE.slice(0, ch.labels.length),
            borderRadius: 6
          }}]
        }},
        options: {{
          responsive: true,
          plugins: {{ legend: {{ display: false }} }},
          scales: {{ y: {{ beginAtZero: true }} }}
        }}
      }});
    }}

    function filterTable() {{
      const q = document.getElementById("tableSearch").value.toLowerCase();
      const rows = document.querySelectorAll("#dataTable tbody tr");
      for (const row of rows) {{
        const txt = row.textContent.toLowerCase();
        row.style.display = txt.includes(q) ? "" : "none";
      }}
    }}
  </script>
</body>
</html>
"""

    out_file.write_text(html_doc, encoding="utf-8")
    return str(out_file)