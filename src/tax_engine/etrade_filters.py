"""Shared helpers for the filter bar of the E*TRADE stock-plan pages."""

from datetime import date

from playwright.sync_api import Locator, Page

# Data rows of the orders table: the current layout (a plain table inside the
# ``orders.odrtbl`` box) and the previous one (``<table role="table">``).
ORDER_ROWS_SELECTOR = '[data-test-id="orders.odrtbl"] tbody tr, table[role="table"] tbody tr'


def choose_filter_option(container: Locator, value: str) -> None:
    """Choose ``value`` in the dropdown inside ``container`` (its data-test-id box).

    E*TRADE has shipped these filters both as a native ``<select>`` and as a
    custom listbox (a ``role="combobox"`` button that opens ``role="option"``
    items). The option values are the same in both, so callers only name the
    value. The container is addressed by its ``data-test-id`` rather than by
    label: in the custom widget the button and the list share the label, and a
    label lookup matches both.
    """
    native = container.locator("select")
    if native.count() > 0:
        native.first.select_option(value)
        return

    container.get_by_role("combobox").click()
    container.locator(f'[role="option"][data-dropdown-option-value="{value}"]').click()


def set_filter_start_date(page: Page, start: date) -> None:
    """Type ``start`` into the "Custom" date range's start field.

    The field is "Date Range Start" (MM/DD/YYYY) on the current pages and was
    "Start date (format: MM/DD/YY)" before the redesign. Whichever is present
    is filled in its own format.
    """
    current = page.locator('input[name="Date Range Start"]')
    if current.count() > 0:
        field, text = current.first, start.strftime("%m/%d/%Y")
    else:
        field = page.get_by_role("textbox", name="Start date (format: MM/DD/YY)")
        text = start.strftime("%m/%d/%y")

    field.click()
    field.dblclick()  # select the existing text so the fill replaces it
    field.fill(text)


def earliest_offered_year(container: Locator, default: int = 2019) -> int:
    """Oldest year the Year filter inside ``container`` lists, else ``default``.

    The custom date range refuses a start date before that year ("Please enter
    valid date", with Apply disabled), so a full-history download must start on
    1 January of exactly this year rather than on a fixed early date.
    """
    values = container.locator("[data-dropdown-option-value], option").evaluate_all(
        "nodes => nodes.map(n => n.dataset.dropdownOptionValue || n.value || '')"
    )
    years = [int(v) for v in values if len(v) == 4 and v.isdigit()]
    return min(years) if years else default


def executed_timestamps(order_history: Locator) -> list[str]:
    """Date-and-time text of every "Order Executed" entry in an order's history.

    Each entry is a row whose first cell names the transaction and whose next
    cell holds the timestamp. Cells are matched as plain ``td``: they carried
    ``role="cell"`` before the redesign and carry no role now.
    """
    stamps = []
    for cell in order_history.locator("td").filter(has_text="Order Executed").all():
        text = cell.locator("xpath=following-sibling::td[1]").inner_text().strip()
        if text:
            stamps.append(text)
    return stamps
