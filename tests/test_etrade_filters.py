"""
The E*TRADE filter dropdowns, driven in a real browser against captured markup.

E*TRADE replaced the native ``<select>`` filters (Year, Benefit Type) with a
custom listbox: a ``role="combobox"`` button plus ``role="option"`` items. Both
carry the filter's label, so ``get_by_label("Year").select_option(...)`` stopped
resolving to one element and the orders and confirmations downloads failed.

Skipped when no browser can be launched (CI does not install one).
"""

from collections.abc import Iterator
from datetime import date

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")

from tax_engine.etrade_filters import (  # noqa: E402
    ORDER_ROWS_SELECTOR,
    choose_filter_option,
    earliest_offered_year,
    executed_timestamps,
    set_filter_start_date,
)

# Trimmed from the live page: same roles, ids and data attributes, plus the few
# lines of behaviour the widget has (open on click, write the choice to the
# hidden input and the button caption).
CUSTOM_DROPDOWN = """
<div data-test-id="stockplanconf.year" id="y1">
  <label id="label-y1">Year</label>
  <div>
    <button aria-labelledby="label-y1" aria-controls="menu-y1" aria-expanded="false"
            aria-haspopup="listbox" role="combobox" type="button"><span>2026</span></button>
    <ul aria-labelledby="label-y1" data-dropdown-expanded="false" id="menu-y1"
        role="listbox" style="display:none">
      <li role="presentation"><div role="option" data-dropdown-option-value="2026"><span>2026</span></div></li>
      <li role="presentation"><div role="option" data-dropdown-option-value="2023"><span>2023</span></div></li>
      <li role="presentation"><div role="option" data-dropdown-option-value="Custom"><span>Custom</span></div></li>
    </ul>
  </div>
  <input role="textbox" type="hidden" value="2026">
</div>
<script>
  const box = document.querySelector('[data-test-id="stockplanconf.year"]');
  const menu = box.querySelector('ul');
  box.querySelector('button').addEventListener('click', () => { menu.style.display = 'block'; });
  menu.querySelectorAll('[role=option]').forEach(option => option.addEventListener('click', () => {
    box.querySelector('input').value = option.dataset.dropdownOptionValue;
    box.querySelector('button span').textContent = option.textContent;
    menu.style.display = 'none';
  }));
</script>
"""

NATIVE_SELECT = """
<div data-test-id="stockplanconf.benefittype">
  <label for="bt">Benefit Type</label>
  <select id="bt"><option value="All">All</option><option value="RS">Restricted Stock</option></select>
</div>
"""


@pytest.fixture(scope="module")
def page() -> Iterator[object]:
    with playwright_sync.sync_playwright() as p:
        browser = None
        for launch in (lambda: p.chromium.launch(), lambda: p.chromium.launch(channel="chrome")):
            try:
                browser = launch()
                break
            except Exception:
                continue
        if browser is None:
            pytest.skip("no browser available to Playwright")
        yield browser.new_page()
        browser.close()


def test_picks_an_option_from_the_custom_listbox(page) -> None:
    page.set_content(CUSTOM_DROPDOWN)
    container = page.locator('[data-test-id="stockplanconf.year"]')

    choose_filter_option(container, "Custom")

    assert container.locator("input").input_value() == "Custom"
    assert container.get_by_role("combobox").inner_text() == "Custom"


def test_still_drives_a_native_select(page) -> None:
    page.set_content(NATIVE_SELECT)
    container = page.locator('[data-test-id="stockplanconf.benefittype"]')

    choose_filter_option(container, "RS")

    assert container.locator("select").input_value() == "RS"


# The start-date field changed with the same redesign: it used to be a textbox
# named "Start date (format: MM/DD/YY)"; it is now "Date Range Start", with a
# four-digit year.
NEW_DATE_RANGE = """
<label for="s">Date Range Start</label>
<input type="text" id="s" name="Date Range Start" placeholder="MM/DD/YYYY" value="01/01/2026"
       aria-label="Date Range Start. Press Tab to move out from the date range start input field.">
<label for="e">Date Range End</label>
<input type="text" id="e" name="Date Range End" placeholder="MM/DD/YYYY" value="12/31/2026">
"""

OLD_DATE_RANGE = """
<input type="text" aria-label="Start date (format: MM/DD/YY)" value="01/01/26">
<input type="text" aria-label="End date (format: MM/DD/YY)" value="12/31/26">
"""


def test_start_date_goes_into_the_new_field_with_a_four_digit_year(page) -> None:
    page.set_content(NEW_DATE_RANGE)

    set_filter_start_date(page, date(2019, 1, 1))

    assert page.locator('input[name="Date Range Start"]').input_value() == "01/01/2019"
    assert page.locator('input[name="Date Range End"]').input_value() == "12/31/2026"


def test_start_date_still_fills_the_old_two_digit_field(page) -> None:
    page.set_content(OLD_DATE_RANGE)

    set_filter_start_date(page, date(2019, 1, 1))

    assert page.get_by_role("textbox", name="Start date (format: MM/DD/YY)").input_value() == (
        "01/01/19"
    )


class TestEarliestOfferedYear:
    """The custom range now rejects a start date older than the oldest year the
    Year filter lists ("Please enter valid date", and Apply stays disabled), so
    the full-history download has to start exactly there."""

    def test_reads_the_oldest_year_of_the_custom_listbox(self, page) -> None:
        page.set_content(CUSTOM_DROPDOWN)

        assert earliest_offered_year(page.locator('[data-test-id="stockplanconf.year"]')) == 2023

    def test_reads_the_oldest_year_of_a_native_select(self, page) -> None:
        page.set_content(
            '<div id="y"><select><option value="2026">2026</option>'
            '<option value="2021">2021</option><option value="Custom">Custom</option></select></div>'
        )

        assert earliest_offered_year(page.locator("#y")) == 2021

    def test_falls_back_when_the_filter_lists_no_years(self, page) -> None:
        page.set_content(NATIVE_SELECT)
        container = page.locator('[data-test-id="stockplanconf.benefittype"]')

        assert earliest_offered_year(container, default=2019) == 2019


class TestOrderRowsSelector:
    """The orders table lost its ``role="table"`` attribute in the redesign; the
    scraper found no rows and reported an empty history."""

    def test_finds_the_rows_of_the_current_table(self, page) -> None:
        page.set_content(
            '<div class="spTable" data-test-id="orders.odrtbl"><table class="table">'
            "<thead><tr><th>Order Date</th></tr></thead>"
            '<tbody><tr class="spTableRow"><td>a</td></tr><tr class="spTableRow"><td>b</td></tr>'
            "</tbody></table></div><table><tbody><tr><td>unrelated</td></tr></tbody></table>"
        )

        assert page.locator(ORDER_ROWS_SELECTOR).count() == 2

    def test_still_finds_the_rows_of_the_old_table(self, page) -> None:
        page.set_content('<table role="table"><tbody><tr><td>a</td></tr></tbody></table>')

        assert page.locator(ORDER_ROWS_SELECTOR).count() == 1


class TestExecutedTimestamps:
    """The order-history cells lost ``role="cell"`` in the redesign. The scraper
    then found no "Order Executed" entry and silently fell back to the ORDER
    date — wrong for any order that fills on a later day, and it rewrote the
    execution date of every order already on file."""

    HISTORY = """
    <div data-test-id="orders.ordertbl.odrhistoryexpand"><table>
      <thead><tr><th>Transaction</th><th>Date &amp; Time</th><th>Sale Quantity</th></tr></thead>
      <tbody><tr><td{role}>Order Placed</td><td{role}>01/28/2025 03:10:00 PM ET</td><td{role}>440</td></tr></tbody>
      <tbody><tr><td{role}>Order Executed</td><td{role}>02/04/2025 09:34:05 AM ET</td><td{role}>440</td></tr></tbody>
    </table></div>
    """

    def _history(self, page, role: str):
        page.set_content(self.HISTORY.format(role=role))
        return page.locator('[data-test-id="orders.ordertbl.odrhistoryexpand"]')

    def test_reads_the_execution_time_from_the_current_markup(self, page) -> None:
        assert executed_timestamps(self._history(page, "")) == ["02/04/2025 09:34:05 AM ET"]

    def test_reads_the_execution_time_from_the_old_markup(self, page) -> None:
        assert executed_timestamps(self._history(page, ' role="cell"')) == [
            "02/04/2025 09:34:05 AM ET"
        ]

    def test_an_order_that_never_executed_has_none(self, page) -> None:
        page.set_content(
            '<div id="h"><table><tbody><tr><td>Order Placed</td><td>01/27/2025</td></tr>'
            "</tbody></table></div>"
        )

        assert executed_timestamps(page.locator("#h")) == []
