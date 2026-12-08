"""
Tests for how a fresh E*TRADE orders download is written over the existing file.

E*TRADE only serves order history from the oldest year in its Year filter, and
that year moves forward. A download must therefore keep the orders it can no
longer fetch instead of replacing the whole file with the current window.
"""

from datetime import date
from pathlib import Path

import pandas as pd

from tax_engine.cli_main import load_orders_from_excel
from tax_engine.etrade_orders_file import PREVIOUS_FILE_NAME, save_orders


def _order(
    order_date: str, qty: str, status: str = "Settled", time: str = "10:00:00 AM ET"
) -> dict:
    return {
        "Execution Date": f"{order_date} {time}",
        "Order Date": order_date,
        "Sold Qty.": qty,
        "Execution Price": "$50.00",
        "Benefit Type": "Restricted Stock",
        "Commission": "4.95",
        "SEC Fees": "0.02",
        "Brokerage Assist Fee": "0.00",
        "Status": status,
    }


def _orders_file(tmp_path: Path, rows: list[dict]) -> Path:
    path = tmp_path / "orders" / "orders.xlsx"
    path.parent.mkdir(parents=True)
    pd.DataFrame(rows).to_excel(path, index=False)
    return path


def _saved(path: Path) -> list[tuple[str, str, str]]:
    df = pd.read_excel(path, dtype=str)
    return list(zip(df["Order Date"], df["Sold Qty."], df["Status"], strict=True))


class TestOrdersOlderThanTheWindowAreKept:
    def test_an_order_the_site_no_longer_serves_stays_in_the_file(self, tmp_path):
        path = _orders_file(tmp_path, [_order("03/10/2024", "20"), _order("06/15/2023", "10")])

        result = save_orders(
            pd.DataFrame([_order("09/05/2025", "30"), _order("03/10/2024", "20")]),
            window_start=date(2024, 1, 1),
            output_file=path,
        )

        assert _saved(path) == [
            ("09/05/2025", "30", "Settled"),
            ("03/10/2024", "20", "Settled"),
            ("06/15/2023", "10", "Settled"),
        ]
        assert result.kept_before_window == 1

    def test_kept_orders_still_load_as_sales(self, tmp_path):
        path = _orders_file(tmp_path, [_order("06/15/2023", "10")])

        save_orders(
            pd.DataFrame([_order("09/05/2025", "30")]),
            window_start=date(2024, 1, 1),
            output_file=path,
        )

        events = load_orders_from_excel(tmp_path)
        assert sorted((e.event_date, int(e.shares)) for e in events) == [
            (date(2023, 6, 15), 10),
            (date(2025, 9, 5), 30),
        ]

    def test_an_order_with_an_unreadable_date_is_kept(self, tmp_path):
        path = _orders_file(tmp_path, [_order("not a date", "10")])

        save_orders(
            pd.DataFrame([_order("09/05/2025", "30")]),
            window_start=date(2024, 1, 1),
            output_file=path,
        )

        assert ("not a date", "10", "Settled") in _saved(path)


class TestOrdersInsideTheWindowComeFromTheDownload:
    def test_an_order_that_settled_since_is_updated_not_duplicated(self, tmp_path):
        path = _orders_file(tmp_path, [_order("09/05/2025", "30", status="Executed")])

        result = save_orders(
            pd.DataFrame([_order("09/05/2025", "30", status="Settled")]),
            window_start=date(2023, 1, 1),
            output_file=path,
        )

        assert _saved(path) == [("09/05/2025", "30", "Settled")]
        assert result.kept_before_window == 0

    def test_an_old_order_the_site_still_returned_is_not_duplicated(self, tmp_path):
        # Placed before the window but served anyway (e.g. executed inside it).
        path = _orders_file(tmp_path, [_order("12/30/2023", "10"), _order("06/15/2023", "5")])

        save_orders(
            pd.DataFrame([_order("09/05/2025", "30"), _order("12/30/2023", "10")]),
            window_start=date(2024, 1, 1),
            output_file=path,
        )

        assert _saved(path) == [
            ("09/05/2025", "30", "Settled"),
            ("12/30/2023", "10", "Settled"),
            ("06/15/2023", "5", "Settled"),
        ]


class TestADownloadThatReturnsLessThanTheFileHad:
    def test_orders_missing_inside_the_window_are_counted(self, tmp_path):
        path = _orders_file(
            tmp_path,
            [_order("09/05/2025", "30"), _order("03/10/2024", "20"), _order("02/01/2024", "7")],
        )

        result = save_orders(
            pd.DataFrame([_order("09/05/2025", "30")]),
            window_start=date(2024, 1, 1),
            output_file=path,
        )

        assert result.missing_in_window == 2

    def test_a_complete_download_reports_nothing_missing(self, tmp_path):
        path = _orders_file(tmp_path, [_order("03/10/2024", "20")])

        result = save_orders(
            pd.DataFrame([_order("09/05/2025", "30"), _order("03/10/2024", "20")]),
            window_start=date(2024, 1, 1),
            output_file=path,
        )

        assert result.missing_in_window == 0

    def test_the_file_being_replaced_is_left_next_to_the_new_one(self, tmp_path):
        path = _orders_file(tmp_path, [_order("03/10/2024", "20"), _order("02/01/2024", "7")])

        save_orders(
            pd.DataFrame([_order("03/10/2024", "20")]),
            window_start=date(2024, 1, 1),
            output_file=path,
        )

        assert _saved(path.parent / PREVIOUS_FILE_NAME) == [
            ("03/10/2024", "20", "Settled"),
            ("02/01/2024", "7", "Settled"),
        ]


class TestFirstDownload:
    def test_without_a_previous_file_the_download_is_saved_as_is(self, tmp_path):
        path = tmp_path / "orders" / "orders.xlsx"

        result = save_orders(
            pd.DataFrame([_order("09/05/2025", "30")]),
            window_start=date(2023, 1, 1),
            output_file=path,
        )

        assert _saved(path) == [("09/05/2025", "30", "Settled")]
        assert (result.kept_before_window, result.missing_in_window) == (0, 0)
        assert not (path.parent / PREVIOUS_FILE_NAME).exists()
