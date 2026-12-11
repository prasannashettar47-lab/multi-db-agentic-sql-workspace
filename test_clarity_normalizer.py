from datetime import date, datetime

from clarity_normalizer import NormalizationResult, normalize_query_results
from models import ClientReportSpec, CodeMapping, ColumnClarityRule


def test_normalize_nulls_and_blank_strings():
    spec = ClientReportSpec(
        report_title="Null Handling Test",
        client_context="Verifies null and blank string replacement",
        columns=[
            ColumnClarityRule(
                source_column="customer_name",
                display_name="Customer Name",
                semantic_type="text",
                clean_text_case="title",
                null_display="Not Recorded",
            ),
            ColumnClarityRule(
                source_column="amount",
                display_name="Order Amount",
                semantic_type="currency",
                null_display="Missing Amount",
                include_in_totals=True,
            ),
        ],
    )

    result = normalize_query_results(
        raw_columns=["customer_name", "amount"],
        raw_rows=[
            (None, 250.0),
            ("", None),
            ("  none  ", float("nan")),
            ("prasanna", 100.0),
        ],
        report_spec=spec,
    )

    assert isinstance(result, NormalizationResult)
    assert result.headers == ["Customer Name", "Order Amount"]
    assert result.rows[0] == ["Not Recorded", 250.0]
    assert result.rows[1] == ["Not Recorded", "Missing Amount"]
    assert result.rows[2] == ["Not Recorded", "Missing Amount"]
    assert result.rows[3] == ["Prasanna", 100.0]

    assert any(
        "Replaced 3 missing value(s) in 'Customer Name' (customer_name) with 'Not Recorded'." in note
        for note in result.clarity_notes
    )
    assert any(
        "Replaced 2 missing value(s) in 'Order Amount' (amount) with 'Missing Amount'." in note
        for note in result.clarity_notes
    )


def test_normalize_value_map_and_unmapped_codes():
    spec = ClientReportSpec(
        report_title="Code Mapping Test",
        client_context="Verifies mapped codes and unmapped audit notes",
        columns=[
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
                source_column="paid_flag",
                display_name="Paid Status",
                semantic_type="boolean_or_code",
                value_mappings=[
                    CodeMapping(raw_value="Y", display_value="Paid"),
                    CodeMapping(raw_value="N", display_value="Unpaid"),
                ],
            ),
        ],
    )

    result = normalize_query_results(
        raw_columns=["status_code", "paid_flag"],
        raw_rows=[
            ("1", "Y"),
            ("0", "N"),
            ("1", "Y"),
            ("99", "N"),
        ],
        report_spec=spec,
    )

    assert result.rows == [
        ["Delivered", "Paid"],
        ["Pending", "Unpaid"],
        ["Delivered", "Paid"],
        ["99", "Unpaid"],
    ]

    assert any(
        "Translated 3 code/flag value(s) in 'Order Status' (status_code)" in note
        for note in result.clarity_notes
    )
    assert any(
        "Found unmapped code value(s) in 'Order Status' (status_code): 99." in note
        for note in result.clarity_notes
    )
    assert any(
        "Translated 4 code/flag value(s) in 'Paid Status' (paid_flag)" in note
        for note in result.clarity_notes
    )


def test_normalize_dates_and_numbers():
    spec = ClientReportSpec(
        report_title="Dates and Numbers Test",
        client_context="Verifies date parsing and numeric cleaning",
        columns=[
            ColumnClarityRule(
                source_column="order_date",
                display_name="Order Date",
                semantic_type="date",
                excel_number_format="DD-MMM-YYYY",
            ),
            ColumnClarityRule(
                source_column="created_at",
                display_name="Created Timestamp",
                semantic_type="datetime",
            ),
            ColumnClarityRule(
                source_column="qty",
                display_name="Quantity",
                semantic_type="integer",
                include_in_totals=True,
            ),
            ColumnClarityRule(
                source_column="total_inr",
                display_name="Total (INR)",
                semantic_type="currency",
                excel_number_format="#,##0.00",
                include_in_totals=True,
            ),
        ],
    )

    result = normalize_query_results(
        raw_columns=["order_date", "created_at", "qty", "total_inr"],
        raw_rows=[
            ("2026-12-11", "2026-12-11 20:55:00", "3", "₹1,250.50"),
            (date(2026, 12, 1), datetime(2026, 12, 1, 9, 30, 0), 2, "500"),
        ],
        report_spec=spec,
    )

    assert result.rows[0][0] == date(2026, 12, 11)
    assert result.rows[0][1] == datetime(2026, 12, 11, 20, 55, 0)
    assert result.rows[0][2] == 3 and isinstance(result.rows[0][2], int)
    assert result.rows[0][3] == 1250.5 and isinstance(result.rows[0][3], float)

    assert result.rows[1][0] == date(2026, 12, 1)
    assert result.rows[1][1] == datetime(2026, 12, 1, 9, 30, 0)
    assert result.rows[1][2] == 2 and isinstance(result.rows[1][2], int)
    assert result.rows[1][3] == 500.0 and isinstance(result.rows[1][3], float)


def test_fallback_columns_and_empty_rows():
    spec = ClientReportSpec(
        report_title="Fallback & Empty Test",
        client_context="Verifies unmapped extra columns and empty input rows",
        columns=[],
    )

    empty_res = normalize_query_results(["unit_price"], [], spec)
    assert empty_res.headers == ["Unit Price"]
    assert empty_res.rows == []
    assert empty_res.clarity_notes == []