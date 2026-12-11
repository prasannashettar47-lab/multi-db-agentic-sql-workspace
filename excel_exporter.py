from datetime import date, datetime
import os

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from clarity_normalizer import NormalizationResult
from models import ClientReportSpec


def _sanitize_xlsx_path(filename: str) -> str:
    base = os.path.basename(filename.strip()) or "client_report.xlsx"
    if not base.lower().endswith(".xlsx"):
        base += ".xlsx"
    return base


def _default_number_format(semantic_type: str, is_dt: bool = False) -> str | None:
    if semantic_type == "integer":
        return "#,##0"
    if semantic_type in {"currency", "number"}:
        return "#,##0.00"
    if semantic_type == "percent":
        return "0.0%"
    if semantic_type == "datetime" or (semantic_type == "date" and is_dt):
        return "DD-MMM-YYYY HH:MM"
    if semantic_type == "date":
        return "DD-MMM-YYYY"
    return None


def export_excel_report(
    result: NormalizationResult,
    report_spec: ClientReportSpec,
    output_filename: str | None = None,
) -> str:
    raw_name = output_filename or report_spec.excel_filename or "client_report.xlsx"
    out_path = _sanitize_xlsx_path(raw_name)

    wb = Workbook()

    # Sheet 1: Executive Summary
    ws_summary = wb.active
    ws_summary.title = "Executive Summary"

    title_font = Font(name="Calibri", size=14, bold=True, color="FFFFFF")
    title_fill = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    header_fill = PatternFill(start_color="2F5597", end_color="2F5597", fill_type="solid")
    label_font = Font(name="Calibri", size=10, bold=True)
    body_font = Font(name="Calibri", size=10)
    total_font = Font(name="Calibri", size=10, bold=True)
    total_fill = PatternFill(start_color="D9E1F2", end_color="D9E1F2", fill_type="solid")

    ws_summary["A1"] = report_spec.report_title
    ws_summary["A1"].font = title_font
    ws_summary["A1"].fill = title_fill
    ws_summary["A1"].alignment = Alignment(horizontal="left", vertical="center")
    ws_summary.merge_cells("A1:C1")

    ws_summary["A2"] = "Context & Scope"
    ws_summary["A2"].font = label_font
    ws_summary["B2"] = report_spec.client_context
    ws_summary["B2"].font = body_font
    ws_summary["B2"].alignment = Alignment(wrap_text=True, vertical="top")
    ws_summary.merge_cells("B2:C2")

    ws_summary["A3"] = "Generated On"
    ws_summary["A3"].font = label_font
    ws_summary["B3"] = datetime.now()
    ws_summary["B3"].number_format = "DD-MMM-YYYY HH:MM"
    ws_summary["B3"].font = body_font

    ws_summary["A4"] = "Total Records"
    ws_summary["A4"].font = label_font
    ws_summary["B4"] = len(result.rows)
    ws_summary["B4"].number_format = "#,##0"
    ws_summary["B4"].font = body_font

    # Sheet 2: Report Data
    ws_data = wb.create_sheet(title="Report Data")
    header_row = 1
    data_start_row = 2

    for col_idx, header_text in enumerate(result.headers, start=1):
        cell = ws_data.cell(row=header_row, column=col_idx, value=header_text)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(horizontal="center" if col_idx > 1 else "left", vertical="center")

    col_widths: dict[int, int] = {
        idx: len(str(h)) + 4 for idx, h in enumerate(result.headers, start=1)
    }

    for r_offset, row_vals in enumerate(result.rows):
        excel_row = data_start_row + r_offset
        for c_idx, val in enumerate(row_vals, start=1):
            rule = result.column_rules[c_idx - 1]
            cell = ws_data.cell(row=excel_row, column=c_idx, value=val)
            cell.font = body_font

            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cell.alignment = Alignment(horizontal="right", vertical="center")
                fmt = rule.excel_number_format or _default_number_format(rule.semantic_type)
                if fmt:
                    cell.number_format = fmt
            elif isinstance(val, (date, datetime)):
                cell.alignment = Alignment(horizontal="center", vertical="center")
                fmt = rule.excel_number_format or _default_number_format(
                    rule.semantic_type, is_dt=isinstance(val, datetime)
                )
                if fmt:
                    cell.number_format = fmt
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")

            display_len = len(str(val)) + 3
            if display_len > col_widths[c_idx]:
                col_widths[c_idx] = min(display_len, 45)

    data_end_row = data_start_row + len(result.rows) - 1
    has_totals = bool(result.rows) and any(r.include_in_totals for r in result.column_rules)

    if has_totals:
        total_row = data_end_row + 1
        for c_idx, rule in enumerate(result.column_rules, start=1):
            col_letter = get_column_letter(c_idx)
            if c_idx == 1:
                t_cell = ws_data.cell(row=total_row, column=c_idx, value="Total")
            elif rule.include_in_totals:
                t_cell = ws_data.cell(
                    row=total_row,
                    column=c_idx,
                    value=f"=SUM({col_letter}{data_start_row}:{col_letter}{data_end_row})",
                )
                fmt = rule.excel_number_format or _default_number_format(rule.semantic_type) or "#,##0.00"
                t_cell.number_format = fmt
                t_cell.alignment = Alignment(horizontal="right", vertical="center")
            else:
                t_cell = ws_data.cell(row=total_row, column=c_idx, value="")
            t_cell.font = total_font
            t_cell.fill = total_fill

    ws_data.freeze_panes = "A2"
    last_col_letter = get_column_letter(max(len(result.headers), 1))
    ws_data.auto_filter.ref = f"A1:{last_col_letter}{max(data_end_row, 1)}"

    for c_idx, width in col_widths.items():
        ws_data.column_dimensions[get_column_letter(c_idx)].width = width

    # Key Totals & Clarity Notes on Executive Summary
    summary_row = 6
    if has_totals:
        ws_summary.cell(row=summary_row, column=1, value="Key Totals").font = header_font
        ws_summary.cell(row=summary_row, column=1).fill = header_fill
        ws_summary.cell(row=summary_row, column=2, value="Total Value").font = header_font
        ws_summary.cell(row=summary_row, column=2).fill = header_fill
        summary_row += 1

        for c_idx, rule in enumerate(result.column_rules, start=1):
            if rule.include_in_totals:
                col_letter = get_column_letter(c_idx)
                ws_summary.cell(row=summary_row, column=1, value=rule.display_name).font = label_font
                kpi_cell = ws_summary.cell(
                    row=summary_row,
                    column=2,
                    value=f"='Report Data'!{col_letter}{data_end_row + 1}",
                )
                kpi_cell.font = body_font
                kpi_cell.number_format = (
                    rule.excel_number_format or _default_number_format(rule.semantic_type) or "#,##0.00"
                )
                summary_row += 1
        summary_row += 1

    if report_spec.include_data_quality_notes:
        ws_summary.cell(row=summary_row, column=1, value="Data Clarity & Audit Notes").font = header_font
        ws_summary.cell(row=summary_row, column=1).fill = header_fill
        ws_summary.merge_cells(start_row=summary_row, start_column=1, end_row=summary_row, end_column=3)
        summary_row += 1

        notes_to_show = result.clarity_notes or ["No missing values or unmapped codes detected."]
        for note in notes_to_show:
            n_cell = ws_summary.cell(row=summary_row, column=1, value=note)
            n_cell.font = body_font
            n_cell.alignment = Alignment(wrap_text=True, vertical="center")
            ws_summary.merge_cells(start_row=summary_row, start_column=1, end_row=summary_row, end_column=3)
            summary_row += 1

    ws_summary.column_dimensions["A"].width = 30
    ws_summary.column_dimensions["B"].width = 48
    ws_summary.column_dimensions["C"].width = 24

    try:
        wb.save(out_path)
    except PermissionError as exc:
        raise PermissionError(
            f"Cannot write '{out_path}' because it is currently open in another program (such as Excel). Close it and try again."
        ) from exc

    return out_path