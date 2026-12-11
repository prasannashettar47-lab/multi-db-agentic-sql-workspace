import csv
from datetime import date, datetime
from pathlib import Path

from openpyxl import load_workbook
import pytest

from bi_exporter import export_bi_bundle
from clarity_normalizer import NormalizationResult, normalize_query_results
from excel_exporter import export_excel_report
from models import ClientReportSpec, CodeMapping, ColumnClarityRule


def _sample_spec_and_result() -> tuple[ClientReportSpec, NormalizationResult]:
    spec = ClientReportSpec(
        report_title="Client Order & Revenue Report",
        client_context="Q4 client extract for Bengaluru and Mysuru accounts",
        excel_filename="client_orders.xlsx",
        bi_export_prefix="client_orders",
        include_data_quality_notes=True,
        columns=[
            ColumnClarityRule(
                source_column="order_date",
                display_name="Order Date",
                semantic_type="date",
                excel_number_format="DD-MMM-YYYY",
            ),
            ColumnClarityRule(
                source_column="city",
                display_name="Customer City",
                semantic_type="text",
                clean_text_case="title",
            ),
            ColumnClarityRule(
                source_column="status_code",
                display_name="Order Status",
                semantic_type="boolean_or_code",
                value_mappings=[
                    CodeMapping(raw_value="1", display_value="Delivered"),
                    CodeMapping(raw_value="0", display_value="Pending"),
                ],
            ),
            ColumnClarityRule(
                source_column="amount",
                display_name="Order Amount (INR)",
                semantic_type="currency",
                excel_number_format="#,##0.00",
                include_in_totals=True,
            ),
        ],
    )

    norm = normalize_query_results(
        raw_columns=["order_date", "city", "status_code", "amount"],
        raw_rows=[
            ("2026-12-01", "bengaluru", "1", 1200.0),
            (None, "mysuru", "0", 800.5),
            ("2026-12-05", "bengaluru", "99", None),
        ],
        report_spec=spec,
    )
    return spec, norm


def test_export_excel_report_sheets_types_and_sum_formula(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec, norm = _sample_spec_and_result()

    out_file = export_excel_report(norm, spec)
    out_path = Path(out_file)

    assert out_path.exists()
    assert out_path.name == "client_orders.xlsx"

    wb = load_workbook(out_path, data_only=False)
    assert wb.sheetnames == ["Executive Summary", "Report Data"]

    ws_data = wb["Report Data"]
    assert [cell.value for cell in ws_data[1]] == [
        "Order Date",
        "Customer City",
        "Order Status",
        "Order Amount (INR)",
    ]

    # Row 2: typed date (openpyxl reloads date cells as datetime at midnight), title-cased city, mapped status, float amount
    assert isinstance(ws_data["A2"].value, (date, datetime))
    assert ws_data["A2"].value == datetime(2026, 12, 1, 0, 0)
    assert ws_data["A2"].number_format == "DD-MMM-YYYY"
    assert ws_data["B2"].value == "Bengaluru"
    assert ws_data["C2"].value == "Delivered"
    assert ws_data["D2"].value == 1200.0
    assert ws_data["D2"].number_format == "#,##0.00"

    # Row 3: null date replaced with 'Not Recorded', mapped status 'Pending'
    assert ws_data["A3"].value == "Not Recorded"
    assert ws_data["C3"].value == "Pending"

    # Row 4: unmapped code '99' preserved, null amount replaced with 'Not Recorded'
    assert ws_data["C4"].value == "99"
    assert ws_data["D4"].value == "Not Recorded"

    # Totals row (row 5 for 3 data rows starting at row 2) uses live SUM formula
    assert ws_data["A5"].value == "Total"
    assert ws_data["D5"].value == "=SUM(D2:D4)"
    assert ws_data["D5"].number_format == "#,##0.00"

    # Executive Summary links KPI total back to Report Data totals cell
    ws_summary = wb["Executive Summary"]
    assert ws_summary["A1"].value == "Client Order & Revenue Report"
    summary_values = [cell.value for row in ws_summary.iter_rows() for cell in row if cell.value is not None]
    assert "='Report Data'!D5" in summary_values


def test_export_bi_bundle_csv_rows_and_markdown_spec(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec, norm = _sample_spec_and_result()

    csv_file, spec_file = export_bi_bundle(norm, spec)
    csv_path = Path(csv_file)
    spec_path = Path(spec_file)

    assert csv_path.exists()
    assert spec_path.exists()
    assert csv_path.name == "client_orders_bi_data.csv"
    assert spec_path.name == "client_orders_bi_spec.md"

    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))

    assert rows[0] == ["Order Date", "Customer City", "Order Status", "Order Amount (INR)"]
    assert len(rows) == 4  # 1 header + 3 normalized rows
    assert rows[1] == ["2026-12-01", "Bengaluru", "Delivered", "1200.0"]
    assert rows[2] == ["Not Recorded", "Mysuru", "Pending", "800.5"]
    assert rows[3] == ["2026-12-05", "Bengaluru", "99", "Not Recorded"]

    md_text = spec_path.read_text(encoding="utf-8")
    assert "# BI Handoff Specification: Client Order & Revenue Report" in md_text
    assert "**Row Count:** 3" in md_text
    assert "| Order Amount (INR) | `amount` | `currency` | Yes | `Not Recorded` |" in md_text
    assert "SUM('client_orders_bi_data'[Order Amount (INR)])" in md_text
    assert "SUM([Order Amount (INR)])" in md_text
    assert "## Data Clarity & Audit Notes" in md_text
    assert "Replaced 1 missing value(s) in 'Order Date' (order_date) with 'Not Recorded'." in md_text
    assert "Found unmapped code value(s) in 'Order Status' (status_code): 99." in md_text


def test_export_excel_permission_error_on_locked_file(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    spec, norm = _sample_spec_and_result()

    def _raise_perm(*args, **kwargs):
        raise PermissionError("Access is denied")

    monkeypatch.setattr("excel_exporter.Workbook.save", _raise_perm)

    with pytest.raises(PermissionError) as exc_info:
        export_excel_report(norm, spec)

    assert "open in another program" in str(exc_info.value)