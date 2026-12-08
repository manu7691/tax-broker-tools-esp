"""Writing a fresh E*TRADE orders download without losing older orders.

E*TRADE only serves order history from the oldest year in its Year filter, and
that year moves forward over time. The acquisition cost of shares still held
depends on every past sale, so a download merges into the existing file: orders
older than what the site returned are kept, everything newer comes from the
download.
"""

import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import pandas as pd

PREVIOUS_FILE_NAME = "orders.previous.xlsx"


@dataclass(frozen=True)
class OrdersMerge:
    orders: pd.DataFrame
    # Orders from the previous file that the site no longer serves.
    kept_before_window: int
    # Orders the previous file had inside the window, beyond what was downloaded.
    missing_in_window: int


def _order_dates(orders: pd.DataFrame) -> pd.Series:
    return pd.to_datetime(orders["Order Date"], format="%m/%d/%Y", errors="coerce")


def merge_orders(
    previous: pd.DataFrame, downloaded: pd.DataFrame, window_start: date
) -> OrdersMerge:
    """Keep the previous orders older than the download, take the rest from it.

    Orders are matched by date range, not one by one: a row has no order id, and
    its status and execution time change after it is first downloaded.
    """
    # The site may return an order placed before the window (e.g. executed inside
    # it); anything from that order on must come from the download alone.
    cutoff = min([pd.Timestamp(window_start), *_order_dates(downloaded).dropna()])
    inside = _order_dates(previous) >= cutoff
    kept = previous[~inside]
    return OrdersMerge(
        orders=pd.concat([downloaded, kept], ignore_index=True),
        kept_before_window=len(kept),
        missing_in_window=max(int(inside.sum()) - len(downloaded), 0),
    )


def save_orders(downloaded: pd.DataFrame, window_start: date, output_file: Path) -> OrdersMerge:
    """Merge ``downloaded`` into ``output_file``, leaving a copy of the file it replaces."""
    if output_file.exists():
        # Read as text, exactly as the download wrote it, so kept rows are untouched.
        merge = merge_orders(pd.read_excel(output_file, dtype=str), downloaded, window_start)
        shutil.copy2(output_file, output_file.with_name(PREVIOUS_FILE_NAME))
    else:
        merge = OrdersMerge(orders=downloaded, kept_before_window=0, missing_in_window=0)
        output_file.parent.mkdir(parents=True, exist_ok=True)
    merge.orders.to_excel(output_file, index=False)
    return merge
