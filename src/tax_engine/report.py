"""
Spanish Tax Report rendering (HTML / PDF / console).

Separated from the calculation engine in ``tax_engine.py``: this module turns a
processed :class:`~tax_engine.tax_engine.TaxEngine` into the bilingual HTML/PDF
report and the console ledger/summary tables. It performs no FIFO, wash-sale, or
savings calculations itself — it only reads computed results off the engine.

The HTML report is rendered from the Jinja template ``templates/report.html.j2``;
this module's job for HTML is to assemble the render *context* (view-models for
the heavier aggregation tables) and expose the formatting filters. The console
tables (``print_ledger`` / ``print_tax_summary``) stay as direct ``print`` calls.
"""

import re
from datetime import date
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jinja2 import Environment, FileSystemLoader, pass_context

from .models import (
    EventType,
    SavingsIncomeYear,
    YearlyTaxSummary,
    merge_yearly_summaries,
)

if TYPE_CHECKING:
    from .portfolio import SecurityResult
    from .tax_engine import TaxEngine


# --- Jinja environment + formatting filters -------------------------------
#
# Autoescape is intentionally OFF: the report embeds its own trusted HTML markup
# and notes from the user's own brokerage files, matching the original
# string-concatenation renderer (which did no escaping). The bilingual filters
# take ``is_es`` explicitly because Jinja macros don't inherit the caller's
# template context.

_TEMPLATE_DIR = Path(__file__).parent / "templates"


def _swap_separators(text: str) -> str:
    """Turn en-US digit grouping into es-ES: ``1,234.56`` -> ``1.234,56``.

    Swapped through a placeholder, because a straight two-step replace would
    turn every comma into a dot and then that same dot back into a comma.
    """
    return text.replace(",", "\x00").replace(".", ",").replace("\x00", ".")


def _shares_filter(val: Decimal, is_es: bool = False) -> str:
    """Share counts, grouped the way the report's language groups digits.

    The console keeps ``TaxEngine.format_shares`` as-is; only the rendered
    report localizes, so a Spanish page never mixes ``0,008079`` in one column
    with ``0.008079`` in the next.
    """
    from .tax_engine import TaxEngine

    return _swap_separators(TaxEngine.format_shares(val)) if is_es else TaxEngine.format_shares(val)


def _localized_date(d: date, is_es: bool) -> str:
    return d.strftime("%d/%m/%Y") if is_es else d.isoformat()


_EVENT_TYPE_ES = {
    EventType.VEST: "Concesión",
    EventType.SELL: "Venta",
    EventType.BUY: "Compra",
    EventType.EXERCISE: "Ejercicio",
}

# Common English ledger notes -> Spanish, applied as ordered substring
# replacements. Order matters: longer/more specific phrases come before the
# shorter ones they contain (e.g. the "Options …" phrases before "Stock Option").
_NOTE_REPLACEMENTS_ES = [
    ("Wash Sale Blocked Loss", "Pérdida Bloqueada Regla 2 Meses"),
    ("RSU Vest", "Concesión RSU"),
    ("ESPP Purchase", "Compra ESPP"),
    ("Sell-to-Cover (Auto-detected)", "Venta para Impuestos (Automático)"),
    ("Pending Settlement", "Pendiente de Liquidación"),
    ("Manual Sell", "Venta Manual"),
    ("Sell Order", "Orden de Venta"),
    ("Options Same-Day Sale", "Venta Mismo Día de Opciones"),
    ("Options Exercise", "Ejercicio de Opciones"),
    ("Same-Day Sale", "Venta Mismo Día"),
    ("Restricted Stock", "Acciones Restringidas"),
    ("Stock Option", "Opción sobre Acciones"),
    ("Revolut Buy", "Compra Revolut"),
    ("Revolut Sell", "Venta Revolut"),
    ("Includes", "Incluye"),
    ("strike", "precio ejercicio"),
    ("order", "orden"),
    ("Unknown", "Desconocido"),
    ("fees", "comisiones"),
]


def _translate_event_type(event_type: EventType, is_es: bool) -> str:
    if is_es:
        return _EVENT_TYPE_ES.get(event_type, event_type.value)
    return event_type.value


# An amount the engine baked into a ledger note, e.g. "[Wash Sale Blocked Loss:
# €6,000.00]" or "(Includes $5.00 fees)". Anchored on the currency sign so plain
# numbers in the prose (share counts, years) are left alone.
_NOTE_AMOUNT = re.compile(r"(?<=[€$])(\d[\d,]*(?:\.\d+)?)")


def _translate_notes(notes: str, is_es: bool) -> str:
    if not is_es:
        return notes
    for en, es in _NOTE_REPLACEMENTS_ES:
        notes = notes.replace(en, es)
    # The amounts inside these notes are formatted by the engine, not by the
    # template filters, so they need localizing here or the Spanish page mixes
    # "€6,000.00" in the notes with "6.000,00 €" in the table beside it.
    return _NOTE_AMOUNT.sub(lambda m: _swap_separators(m.group(1)), notes)


_ENV = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=False,
    keep_trailing_newline=False,
)
# Non-breaking space, so "1.234,56 €" never wraps across a line in the PDF.
_NBSP = "\u00a0"


def _localized_number(value: Any, places: int, is_es: bool) -> str:
    """Group digits the way the target language does.

    en-US writes ``1,234.56``; es-ES swaps both separators to ``1.234,56``. The
    report is transcribed into the Modelo 100 by hand, so a decimal point read
    as a thousands separator is a three-orders-of-magnitude error on a figure
    that goes straight into a tax return.
    """
    text = f"{value:,.{places}f}"
    return _swap_separators(text) if is_es else text


def _amount(value: Any, places: int, is_es: bool) -> str:
    """A money amount with the euro sign where the language puts it."""
    number = _localized_number(value, places, is_es)
    return f"{number}{_NBSP}€" if is_es else f"€{number}"


# ``is_es`` lives in the render context rather than in every call site: these
# filters are used ~80 times across the template, and threading the language
# through each one by hand is exactly the kind of edit that gets half-applied.
@pass_context
def _num_filter(ctx: Any, value: Any, places: int = 2) -> str:
    return _localized_number(value, places, bool(ctx.get("is_es")))


@pass_context
def _num4_filter(ctx: Any, value: Any) -> str:
    return _localized_number(value, 4, bool(ctx.get("is_es")))


@pass_context
def _eur_filter(ctx: Any, value: Any, places: int = 2) -> str:
    return _amount(value, places, bool(ctx.get("is_es")))


@pass_context
def _eur4_filter(ctx: Any, value: Any) -> str:
    return _amount(value, 4, bool(ctx.get("is_es")))


_ENV.filters["num2"] = _num_filter
_ENV.filters["num4"] = _num4_filter
_ENV.filters["eur"] = _eur_filter
_ENV.filters["eur4"] = _eur4_filter


@pass_context
def _fx4_filter(ctx: Any, value: Any) -> str:
    """The ECB rate, ungrouped (it is never >= 1000) but locale-aware."""
    text = f"{value:.4f}"
    return _swap_separators(text) if ctx.get("is_es") else text


_ENV.filters["fx4"] = _fx4_filter
_ENV.filters["shares"] = pass_context(lambda ctx, val: _shares_filter(val, bool(ctx.get("is_es"))))
_ENV.filters["ld"] = _localized_date
_ENV.filters["tetype"] = _translate_event_type
_ENV.filters["tnotes"] = _translate_notes


def _cents(value: Decimal) -> Decimal:
    return Decimal(value).quantize(Decimal("0.01"), ROUND_HALF_UP)


def _claim_pending_at(claim: Any, when: date) -> Decimal:
    """What a deferral claim still held back on ``when``.

    Before it attached, the deferral did not exist. After that it is the amount
    less everything settled by then — freed (``releases``) and rolled onto
    successor shares (``rollovers``), which is why both halves carry dates.
    """
    if when < claim.anchor_date:
        return Decimal("0")
    settled = sum(
        (amount for on, amount in claim.releases + claim.rollovers if on <= when),
        Decimal("0"),
    )
    return Decimal(claim.amount - settled)


class ReportRenderer:
    """Renders a processed :class:`TaxEngine` into reports and console output."""

    def __init__(self, engine: "TaxEngine") -> None:
        self.engine = engine

    @staticmethod
    def _max_complete_year() -> int:
        """Last fully-elapsed tax year. The in-progress current year is excluded
        from every report view (console and PDF) since it isn't declarable yet;
        the FIFO engine still processes those transactions."""
        return date.today().year - 1

    @staticmethod
    def _coverage_line(max_year: int) -> str:
        """Console caption naming which tax years the tables cover, and why."""
        current = date.today().year
        if max_year >= current:
            return f"(tax years through {max_year}; {current} is still in progress — provisional)"
        if max_year == current - 1:
            return (
                f"(complete tax years only — through {max_year}; {current} in progress, excluded)"
            )
        return f"(tax years through {max_year} — cutoff set with --max-year)"

    def print_ledger(self, max_year: int | None = None) -> None:
        """Print the full transaction ledger in a readable format."""
        if max_year is None:
            max_year = self._max_complete_year()
        print("\n" + "=" * 120)
        print("TRANSACTION LEDGER (Spanish FIFO)")
        print(self._coverage_line(max_year))
        print("=" * 120)
        print(
            f"{'Date':<12} {'Type':<6} {'Shares':>10} {'Price USD':>12} "
            f"{'FX Rate':>10} {'Price EUR':>12} {'Total Qty':>10} "
            f"{'Avg Cost':>12} {'Gain/Loss':>12}"
        )
        print("-" * 120)

        for pe in self.engine.processed_events:
            if pe.event.event_date.year > max_year:
                continue
            e = pe.event
            shares_sign = "+" if e.event_type != EventType.SELL else "-"
            shares_str = f"{shares_sign}{self.engine.format_shares(e.shares)}"
            gain_str = f"€{pe.realized_gain_loss:,.4f}" if pe.realized_gain_loss != 0 else ""

            wash_sale_info = ""
            if (
                pe.event.event_type == EventType.SELL
                and pe.realized_gain_loss < 0
                and "Wash Sale Blocked Loss" in pe.event.notes
            ):
                wash_sale_info = " (Wash Blocked)"

            print(
                f"{e.event_date.isoformat():<12} {e.event_type.value:<6} "
                f"{shares_str:>10} ${e.price_usd:>11,.2f} "
                f"{e.resolved_fx_rate:>10.4f} €{e.price_eur:>11,.4f} "
                f"{pe.total_shares_after:>10,.0f} €{pe.avg_cost_eur_after:>11,.4f} "
                f"{gain_str + wash_sale_info:>12}"
            )

            if pe.fifo_matches:
                for match in pe.fifo_matches:
                    print(
                        f"   └─ FIFO Match: {self.engine.format_shares(match.shares)} shares acq on {match.acquisition_date.isoformat()} "
                        f"cost €{match.acquisition_price_eur:,.4f} -> Gain/Loss: €{match.realized_gain_loss:,.4f}"
                    )

        print("=" * 120)

    def print_tax_summary(
        self,
        opening_losses: dict[int, Decimal] | None = None,
        savings_income: dict[int, SavingsIncomeYear] | None = None,
        max_year: int | None = None,
    ) -> None:
        """Print the yearly tax summary."""
        if max_year is None:
            max_year = self._max_complete_year()
        summaries = [s for s in self.engine.get_all_yearly_summaries() if s.year <= max_year]
        print("\n" + "=" * 95)
        print("YEARLY TAX SUMMARY (Spain)")
        print(self._coverage_line(max_year))
        print("=" * 95)
        print(
            f"{'Year':<8} {'Total Gains':>15} {'Total Losses':>15} {'Blocked Loss':>15} "
            f"{'Taxable Base':>15} {'Est. Tax':>15}"
        )
        print("-" * 95)

        for summary in summaries:
            print(
                f"{summary.year:<8} €{summary.total_gains:>14,.2f} "
                f"€{summary.total_losses:>14,.2f} €{summary.blocked_losses:>14,.2f} "
                f"€{summary.taxable_gain:>14,.2f} €{summary.tax_due:>14,.2f}"
            )

        print("=" * 95)

        print("\nSPANISH RENTA (Modelo 100 - Base Imponible del Ahorro)")
        print("-" * 95)
        print("Report these values under capital gains from stock transfers:")
        print()
        for summary in summaries:
            print(f"  Year {summary.year}:")
            print(f"    Total Realized Gains:      €{summary.total_gains:>12,.2f}")
            print(f"    Total Realized Losses:     €{summary.total_losses:>12,.2f}")
            # Pending balance at 31/12, not the gross amount ever deferred: a
            # deferral released within its own year leaves nothing pending.
            print(f"    Blocked Losses (pend. 31/12): €{summary.blocked_losses:>12,.2f}")
            if summary.unlocked_historical_losses:
                origins = ", ".join(
                    f"{origin_year}: €{amount:,.2f}"
                    for origin_year, amount in sorted(summary.unlocked_losses_by_origin.items())
                )
                print(
                    f"    Unblocked Prior Losses:    "
                    f"€{summary.unlocked_historical_losses:>12,.2f}  (from {origins})"
                )
            print(f"    Total Fees Deducted:       €{summary.total_fees_eur:>12,.2f}")
            print(f"    Net Taxable Capital Gains: €{summary.taxable_gain:>12,.2f}")
            print(f"    Estimated Tax Due:         €{summary.tax_due:>12,.2f}")
            print()

        if savings_income:
            # Two-bucket savings base supersedes the single-bucket ledger to avoid
            # contradictory pending balances (cross-offset changes what carries forward).
            sledger = self.engine.compute_savings_ledger(
                savings_income, opening_losses=opening_losses, max_year=max_year
            )
            print("\nSAVINGS BASE — CAPITAL GAINS + DIVIDENDS/INTEREST (Art. 48 & 49 LIRPF)")
            print("-" * 95)
            print(
                f"{'Year':<8} {'Capital G/L':>15} {'Div+Interest':>15} "
                f"{'Cross Offset':>15} {'Savings Base':>15} {'Foreign Tax':>13}"
            )
            for r in sledger.rows:
                print(
                    f"{r.year:<8} €{r.gp_net:>14,.2f} €{r.rcm_net:>14,.2f} "
                    f"€{r.cross_offset:>14,.2f} €{r.savings_base:>14,.2f} €{r.foreign_tax_eur:>12,.2f}"
                )
            if sledger.gp_pending_end:
                print("\n  Pending capital losses carried forward:")
                for oy, rem, ub in sledger.gp_pending_end:
                    print(f"    From {oy}: €{rem:>12,.2f}  ->  use by {ub}")
            if sledger.rcm_pending_end:
                print("\n  Pending RCM (dividend/interest) losses carried forward:")
                for oy, rem, ub in sledger.rcm_pending_end:
                    print(f"    From {oy}: €{rem:>12,.2f}  ->  use by {ub}")
            if sledger.expired:
                print("\n  ⚠️  Losses that EXPIRED unused (4-year limit passed):")
                for bucket, oy, amount in sledger.expired:
                    print(f"    {bucket} from {oy}: €{amount:>12,.2f} lost")
            if sledger.total_foreign_tax > 0:
                print(
                    f"\n  Foreign tax withheld total: €{sledger.total_foreign_tax:,.2f} "
                    "(claim as deducción por doble imposición — advisor)."
                )
        else:
            # 4-Year Loss Carryforward Ledger (capital gains only)
            ledger = self.engine.compute_carryforward(opening_losses, max_year=max_year)
            print("\nLOSS CARRYFORWARD LEDGER (Art. 49 LIRPF)")
            print("-" * 95)
            if opening_losses:
                seeded = ", ".join(
                    f"{y}: €{abs(Decimal(str(a))):,.2f}" for y, a in sorted(opening_losses.items())
                )
                print(f"Seeded with prior-year pending losses -> {seeded}")
            print(
                f"{'Year':<8} {'Net Result':>15} {'Prior Loss Applied':>20} "
                f"{'Taxable After C/F':>20}"
            )
            for cf_row in ledger.rows:
                print(
                    f"{cf_row.year:<8} €{cf_row.net_result:>14,.2f} €{cf_row.prior_losses_applied:>19,.2f} "
                    f"€{cf_row.taxable_after:>19,.2f}"
                )
            if ledger.pending_end:
                print("\n  Pending losses carried forward (still usable):")
                for origin_year, remaining, use_by in ledger.pending_end:
                    print(f"    From {origin_year}: €{remaining:>12,.2f}  ->  use by {use_by}")
            if ledger.expired:
                print("\n  ⚠️  Losses that EXPIRED unused (4-year limit passed):")
                for origin_year, amount in ledger.expired:
                    print(f"    From {origin_year}: €{amount:>12,.2f} lost")
            if (
                not ledger.pending_end
                and not ledger.expired
                and all(cf_row.prior_losses_applied == 0 for cf_row in ledger.rows)
            ):
                print("  No losses to carry forward.")

        print("\n" + "=" * 95)
        print(
            "  NOTE: Transaction Fees (Commissions, SEC Fees) ARE DEDUCTED (Wire Transfers EXCLUDED)"
        )
        print("  from your capital gains automatically, per Spanish Tax Law (Gastos Inherentes).")
        print("  NOTE: 'Est. Tax' is an ISOLATED estimate on these stock gains only — your real")
        print("  liability depends on total savings income and prior-year loss carryforward.")
        print("=" * 95 + "\n")

    def _portfolio_context(
        self, securities: "list[SecurityResult]", max_year: int | None = None
    ) -> dict[str, Any]:
        """Per-security rollup view-model (gains / deductible losses / net / position).

        ``max_year`` bounds the report to complete tax years: realized gains/losses
        sum only years ``<= max_year`` and the share count is the position as of the
        end of that year, so the in-progress current year is excluded everywhere.
        """
        rows = []
        total_gains = total_losses = total_net = Decimal("0")
        for r in securities:
            events = [
                pe
                for pe in r.engine.processed_events
                if max_year is None or pe.event.event_date.year <= max_year
            ]
            summaries = [
                s
                for s in r.engine.get_all_yearly_summaries()
                if max_year is None or s.year <= max_year
            ]
            gains = sum((s.total_gains for s in summaries), Decimal("0"))
            losses = sum((s.deductible_losses for s in summaries), Decimal("0"))
            net = gains + losses
            # Open position as of the end of the last complete year (FIFO running
            # balance after the last in-window event); falls back to 0 if none.
            shares = events[-1].total_shares_after if events else Decimal("0")
            total_gains += gains
            total_losses += losses
            total_net += net
            brokers = ", ".join(sorted({pe.event.broker for pe in events})) or "—"
            rows.append(
                {
                    "label": r.security.label,
                    "isin": r.security.isin,
                    "brokers": brokers,
                    "gains": gains,
                    "losses": losses,
                    "net": net,
                    "shares": shares,
                }
            )
        return {
            "portfolio_rows": rows,
            "portfolio_totals": {"gains": total_gains, "losses": total_losses, "net": total_net},
        }

    def _deferrals_context(self, max_year: int | None = None) -> dict[str, Any]:
        """Art. 33.5.f deferrals still locked up, and the lot that would free each.

        The yearly table says how much each year blocked; this says how much is
        still deferred, where it sits, and what has to be transmitted to
        integrate it — the balance a técnico needs to verify a future deduction,
        and the taxpayer needs to plan one.

        Two dates, because the two answers differ and both matter: 31 December of
        the last complete year (the figure that belongs with the declared years)
        and today (the live position). Unlike the Art. 49 carry-forward these
        deferrals do **not** expire; they wait for the replacement shares to go.
        """
        cutoff = date(max_year, 12, 31) if max_year is not None else date.today()
        today = date.today()

        rows: list[dict[str, Any]] = []
        for lot in self.engine.lot_ledger:
            for claim in lot.deferred_claims:
                at_cutoff = _claim_pending_at(claim, cutoff)
                at_today = _claim_pending_at(claim, today)
                if at_cutoff == 0 and at_today == 0:
                    continue
                rows.append(
                    {
                        "origin_year": claim.origin_year,
                        "pending_cutoff": at_cutoff,
                        "pending_today": at_today,
                        "lot_date": lot.acquisition_date,
                        "lot_broker": lot.broker,
                        "lot_label": lot.isin or "—",
                        "lot_shares_today": lot.remaining_shares,
                    }
                )
        rows.sort(key=lambda r: (r["origin_year"], r["lot_date"]))
        # A renuncia leaves this table short of the yearly columns by exactly the
        # amount given up: those deferrals did release — the block broke, so they
        # are not pending here — but the yearly table no longer credits them. Both
        # figures are right, and the gap between them has to be named.
        forfeited = sum(
            (
                amount
                for origin, amount in self.engine.forfeited_releases.items()
                if max_year is None or origin <= max_year
            ),
            Decimal("0"),
        )
        return {
            "deferral_rows": rows,
            "deferral_forfeited": forfeited,
            "deferral_cutoff": cutoff,
            "deferral_today": today,
            "deferral_totals": {
                "pending_cutoff": sum((r["pending_cutoff"] for r in rows), Decimal("0")),
                "pending_today": sum((r["pending_today"] for r in rows), Decimal("0")),
            },
        }

    def _deferral_trail_context(self, max_year: int | None = None) -> dict[str, Any]:
        """Each Art. 33.5.f deferral by year of origin: how much, and what became of it.

        The yearly table shows a deferral leaving one year and a release entering
        another, but nothing ties the two. A reviewer checking a loss integrated
        this year needs to see it is the loss an earlier year left out, once.
        A deferral can only end three ways — integrated in a later year, renounced,
        or still pending at the cutoff — so the three columns add up to the amount
        deferred, and that sum is the check.
        """
        cents = Decimal("0.01")
        cutoff = date(max_year, 12, 31) if max_year is not None else date.today()
        summaries = [
            s
            for s in self.engine.get_all_yearly_summaries()
            if max_year is None or s.year <= max_year
        ]

        deferred = {s.year: abs(s.blocked_losses) for s in summaries if s.blocked_losses}
        integrated: dict[int, Decimal] = {}
        integrated_years: dict[int, list[int]] = {}
        for s in summaries:
            for origin, amount in s.unlocked_losses_by_origin.items():
                # A renuncia is settled in cents and can leave a fraction of one
                # behind; that is not a year integrating the loss.
                if _cents(amount):
                    integrated[origin] = integrated.get(origin, Decimal("0")) + abs(amount)
                    integrated_years.setdefault(origin, []).append(s.year)
        pending: dict[int, Decimal] = {}
        for lot in self.engine.lot_ledger:
            for claim in lot.deferred_claims:
                amount = _claim_pending_at(claim, cutoff)
                if amount:
                    pending[claim.origin_year] = (
                        pending.get(claim.origin_year, Decimal("0")) + amount
                    )

        rows: list[dict[str, Any]] = []
        for origin in sorted(set(deferred) | set(integrated) | set(pending)):
            row_deferred = deferred.get(origin, Decimal("0")).quantize(cents, ROUND_HALF_UP)
            row_integrated = integrated.get(origin, Decimal("0")).quantize(cents, ROUND_HALF_UP)
            # Claims carry the loss with its sign; this table works in amounts.
            row_pending = abs(pending.get(origin, Decimal("0"))).quantize(cents, ROUND_HALF_UP)
            # A renounced release is recorded by origin, whenever it would have
            # been integrated. Inside a report window that ends before that date
            # the loss is still pending, so it cannot also count as renounced.
            unaccounted = max(row_deferred - row_integrated - row_pending, Decimal("0"))
            row_forfeited = min(
                self.engine.forfeited_releases.get(origin, Decimal("0")).quantize(
                    cents, ROUND_HALF_UP
                ),
                unaccounted,
            )
            if not (row_deferred or row_integrated or row_pending):
                continue
            forfeited_years = (
                sorted(
                    (year, _cents(by_origin[origin]))
                    for year, by_origin in self.engine.forfeited_by_year.items()
                    if origin in by_origin and (max_year is None or year <= max_year)
                )
                if row_forfeited
                else []
            )
            rows.append(
                {
                    "origin_year": origin,
                    "deferred": row_deferred,
                    "integrated": row_integrated,
                    "integrated_years": sorted(integrated_years.get(origin, [])),
                    "forfeited": row_forfeited,
                    "forfeited_years": forfeited_years,
                    "pending": row_pending,
                }
            )
        return {
            "deferral_trail_rows": rows,
            "deferral_trail_cutoff": cutoff,
            "deferral_trail_totals": {
                key: sum((r[key] for r in rows), Decimal("0"))
                for key in ("deferred", "integrated", "forfeited", "pending")
            },
        }

    def _closed_years_context(self, max_year: int | None = None) -> dict[str, Any]:
        """Filed years: the saldo that was declared against the one now computed.

        A closed year is never rewritten — the savings-base tables keep using the
        figure that was filed — but the yearly table prints the recalculation, so
        the two can differ on the same page. This states both, the gap, and how
        much of the gap is losses Art. 33.5.f deferred that the return deducted;
        the rest is whatever else the recalculation moved.
        """
        rows: list[dict[str, Any]] = []
        for year in sorted(self.engine.closed_years):
            filed = self.engine.closed_years[year]
            if "net_gain_loss" not in filed or (max_year is not None and year > max_year):
                continue
            summary = self.engine.yearly_summaries.get(year)
            declared = _cents(Decimal(str(filed["net_gain_loss"])))
            recomputed = _cents(summary.net_gain_loss) if summary else Decimal("0.00")
            difference = recomputed - declared
            deferral_part = Decimal("0.00")
            if "blocked_losses" in filed:
                deferred_now = abs(_cents(summary.blocked_losses)) if summary else Decimal("0.00")
                deferred_filed = abs(_cents(Decimal(str(filed["blocked_losses"]))))
                deferral_part = deferred_now - deferred_filed
            rows.append(
                {
                    "year": year,
                    "declared": declared,
                    "recomputed": recomputed,
                    "difference": difference,
                    "deferral_part": deferral_part,
                    "other": difference - deferral_part,
                }
            )
        return {
            "closed_year_rows": rows,
            "closed_year_differs": any(r["difference"] for r in rows),
            "closed_year_has_other": any(r["other"] for r in rows),
            "closed_year_forfeited": sum(
                (
                    amount
                    for origin, amount in self.engine.forfeited_releases.items()
                    if max_year is None or origin <= max_year
                ),
                Decimal("0"),
            ),
        }

    def _espp_exposure_context(self, max_year: int | None = None) -> dict[str, Any]:
        """ESPP lots still inside the 36 months, and the FIFO cushion in front.

        The Art. 42.3.f table above reports breaches that already happened. This
        reports the exposure still open: how much of the purchase discount would
        become rendimiento del trabajo if those shares left now, and how many
        shares stand ahead of them in the FIFO queue — because what usually
        reaches an ESPP lot is not a decision to sell it, but a later vest's
        sell-to-cover eating through everything in front of it.

        The cushion is a projection over the current queue, not a tax figure. It
        is computed per security: Spanish FIFO is per ISIN, so a holding in
        another security shields nothing.
        """
        from .cli_main import ESPP_HOLDING_MONTHS
        from .dates import add_months
        from .ecb_rates import ECBRateFetcher
        from .models import LotOrigin

        cutoff = date(max_year, 12, 31) if max_year is not None else date.today()
        today = date.today()
        ledger = self.engine.lot_ledger

        def discount_per_share(lot: Any) -> Decimal | None:
            """EUR discount on one share, at the lot's own acquisition rate.

            The salary accrued at purchase, not at sale, so the purchase-date
            rate is the right one — same basis as the breach table, so the two
            can be added together.
            """
            if lot.espp_fmv_usd is None or lot.espp_price_usd is None:
                return None
            fx = lot.fx_rate or ECBRateFetcher.get_rate(lot.acquisition_date)
            return Decimal((lot.espp_fmv_usd - lot.espp_price_usd) * fx)

        rows: list[dict[str, Any]] = []
        warnings: list[str] = []
        for index, lot in enumerate(ledger):
            if lot.origin is not LotOrigin.ESPP:
                continue
            exempt_from = add_months(lot.acquisition_date, ESPP_HOLDING_MONTHS)
            if today >= exempt_from:
                continue  # exemption already secured; nothing at risk
            shares_today = lot.shares_held_at(today)
            shares_cutoff = lot.shares_held_at(cutoff)
            if shares_today <= 0 and shares_cutoff <= 0:
                continue

            per_share = discount_per_share(lot)
            if per_share is None:
                # A missing input must never read as "nothing at risk".
                warnings.append(lot.acquisition_date.isoformat())
                continue

            # Everything acquired earlier in the same security and still held is
            # consumed before FIFO can reach this lot.
            cushion = sum(
                (
                    earlier.shares_held_at(today)
                    for earlier in ledger[:index]
                    if earlier.isin == lot.isin
                ),
                Decimal("0"),
            )
            rows.append(
                {
                    "acq_date": lot.acquisition_date,
                    "broker": lot.broker,
                    "shares_cutoff": shares_cutoff,
                    "shares_today": shares_today,
                    "discount_cutoff": (per_share * shares_cutoff).quantize(Decimal("0.01")),
                    "discount_today": (per_share * shares_today).quantize(Decimal("0.01")),
                    "exempt_from": exempt_from,
                    "cushion_today": cushion,
                }
            )
        rows.sort(key=lambda r: r["acq_date"])
        return {
            "espp_exposure_rows": rows,
            "espp_exposure_cutoff": cutoff,
            "espp_exposure_today": today,
            "espp_exposure_unvalued": warnings,
            "espp_exposure_totals": {
                "discount_cutoff": sum((r["discount_cutoff"] for r in rows), Decimal("0")),
                "discount_today": sum((r["discount_today"] for r in rows), Decimal("0")),
            },
        }

    def _broker_context(self, max_year: int | None = None) -> dict[str, Any]:
        """Per-broker realized G/L view-model, attributed to the selling broker."""
        gains: dict[str, Decimal] = {}
        losses: dict[str, Decimal] = {}
        for pe in self.engine.processed_events:
            if pe.event.event_type != EventType.SELL:
                continue
            if max_year is not None and pe.event.event_date.year > max_year:
                continue
            b = pe.event.broker
            if pe.realized_gain_loss > 0:
                gains[b] = gains.get(b, Decimal("0")) + pe.realized_gain_loss
            elif pe.realized_gain_loss < 0:
                losses[b] = losses.get(b, Decimal("0")) + pe.realized_gain_loss

        rows = []
        total_gain = total_loss = Decimal("0")
        for b in sorted(set(gains) | set(losses)):
            gain_amt = gains.get(b, Decimal("0"))
            loss_amt = losses.get(b, Decimal("0"))
            total_gain += gain_amt
            total_loss += loss_amt
            rows.append(
                {"broker": b, "gains": gain_amt, "losses": loss_amt, "net": gain_amt + loss_amt}
            )
        # Bridge from this table's gross result to the computable one used
        # everywhere else, so two different totals never read as a contradiction.
        #
        #   gross + deferred - released = computable
        #
        # A loss Art. 33.5.f defers does NOT reduce the base yet, so deferring it
        # RAISES the computable result — it is added back, not subtracted. A
        # deferral from an earlier year whose block has since broken does reduce
        # it, so it is subtracted. A renuncia is not a step in this chain: it
        # removes a release before the chain starts, and is reported separately
        # because it is the one figure the reader cannot derive from the tables.
        # Every term comes from the same yearly summaries that feed the Modelo
        # 100 tables, so the arithmetic ties to the cent.
        summaries = [
            s
            for s in self.engine.get_all_yearly_summaries()
            if max_year is None or s.year <= max_year
        ]
        blocked = sum((abs(s.blocked_losses) for s in summaries), Decimal("0"))
        released = sum((abs(s.unlocked_historical_losses) for s in summaries), Decimal("0"))
        forfeited = sum(
            (
                amount
                for origin, amount in self.engine.forfeited_releases.items()
                if max_year is None or origin <= max_year
            ),
            Decimal("0"),
        )
        # Both endpoints have to keep matching the tables they point at — the
        # broker total above and the portfolio total below, each rounded to cents
        # on its own. Rounding the bridging terms independently too can leave the
        # printed line a cent out, on a note whose only job is to show that those
        # two totals reconcile. So the endpoints are pinned and the deferral term
        # (failing that, the release term) absorbs the residual; it moves by at
        # most a cent or two from its own rounded value.
        cents = Decimal("0.01")
        gross_net = (total_gain + total_loss).quantize(cents, ROUND_HALF_UP)
        computable_net = sum((s.net_gain_loss for s in summaries), Decimal("0")).quantize(
            cents, ROUND_HALF_UP
        )
        blocked_shown = blocked.quantize(cents, ROUND_HALF_UP)
        released_shown = released.quantize(cents, ROUND_HALF_UP)
        residual = computable_net - (gross_net + blocked_shown - released_shown)
        if blocked_shown:
            blocked_shown += residual
        elif released_shown:
            released_shown -= residual
        return {
            "broker_rows": rows,
            "broker_totals": {
                "gains": total_gain,
                "losses": total_loss,
                "net": total_gain + total_loss,
            },
            "broker_bridge": {
                "gross_net": gross_net,
                "blocked": blocked_shown,
                "released": released_shown,
                "forfeited": forfeited,
                "computable_net": computable_net,
            },
        }

    def _transmisiones_context(self, max_year: int | None = None) -> dict[str, Any]:
        """Per-disposal capital-gains rows (one row per FIFO lot consumed by a sale)."""
        sells = [
            pe
            for pe in self.engine.processed_events
            if pe.event.event_type == EventType.SELL
            and pe.fifo_matches
            and (max_year is None or pe.event.event_date.year <= max_year)
        ]
        rows: list[dict[str, Any]] = []
        total_net = Decimal("0")
        for pe in sells:
            e = pe.event
            sale_fees_eur = (
                (e.fees_usd * e.resolved_fx_rate).quantize(Decimal("0.01"), ROUND_HALF_UP)
                if e.fees_usd > 0
                else Decimal("0")
            )
            for m in pe.fifo_matches:
                transm_exact = e.price_eur * m.shares
                transm_value = transm_exact.quantize(Decimal("0.01"), ROUND_HALF_UP)
                # Art. 35.1 LIRPF: the acquisition value includes the costs of the
                # purchase. The match's result is already net of them, so the value
                # that produced it is what the sale fetched minus that result —
                # not the bare price paid, which would leave the row not adding up.
                acq_value = (transm_exact - m.realized_gain_loss).quantize(
                    Decimal("0.01"), ROUND_HALF_UP
                )
                fee_alloc = (
                    (sale_fees_eur * m.shares / e.shares).quantize(Decimal("0.01"), ROUND_HALF_UP)
                    if e.shares > 0
                    else Decimal("0")
                )
                net = (m.realized_gain_loss - fee_alloc).quantize(Decimal("0.01"), ROUND_HALF_UP)
                total_net += net
                rows.append(
                    {
                        "symbol": e.symbol,
                        "isin": e.isin,
                        "acq_date": m.acquisition_date,
                        "acq_value": acq_value,
                        "transm_date": e.event_date,
                        "transm_value": transm_value,
                        "fee": fee_alloc,
                        "net": net,
                        # Art. 33.5.f held this loss back on the day of the sale.
                        "deferred": net < 0 and "Wash Sale Blocked" in e.notes,
                    }
                )
        # Grouped by year so each one can close with a subtotal; the sort is
        # stable, so rows keep their order within the year.
        rows.sort(key=lambda r: r["transm_date"].year)
        year_totals: dict[int, dict[str, Decimal]] = {}
        for r in rows:
            totals = year_totals.setdefault(
                r["transm_date"].year,
                {key: Decimal("0") for key in ("acq_value", "transm_value", "fee", "net")},
            )
            for key in totals:
                totals[key] += r[key]
        # Each row is rounded to cents on its own — including its prorated share
        # of the sale's fee — so the column can drift a cent or two from the
        # figure every aggregate table shows, which rounds once at the end. The
        # total stays the sum of the printed rows, because a table that does not
        # add up is worse than two tables that differ; the aggregate is carried
        # alongside so the report can state both and name the reason.
        aggregate = sum(
            (
                s.total_gains + s.total_losses
                for s in self.engine.get_all_yearly_summaries()
                if max_year is None or s.year <= max_year
            ),
            Decimal("0"),
        ).quantize(Decimal("0.01"), ROUND_HALF_UP)
        return {
            "transm_rows": rows,
            "transm_year_totals": year_totals,
            "transm_has_deferred": any(r["deferred"] for r in rows),
            "transm_total": total_net,
            "transm_total_aggregate": aggregate,
        }

    def _hacienda_summary_context(
        self,
        transm_rows: list[dict[str, Any]],
        loss_ctx: dict[str, Any],
        savings_income: dict[int, SavingsIncomeYear] | None,
        espp_early_sale_discounts: dict[int, Decimal] | None,
        max_year: int | None = None,
        crypto_summaries: dict[int, YearlyTaxSummary] | None = None,
        closed_year_rows: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """Per-year "what to declare" view-model grouping the three IRPF buckets.

        One row per relevant year, each bundling: (1) rendimientos del trabajo
        (only ESPP early-sale discounts — ordinary vest/ESPP income is already on
        the payroll and pre-filled by Hacienda, so it is shown as a note, not a
        figure), (2) ganancias y pérdidas patrimoniales (valor de transmisión /
        adquisición, fees, blocked 2-month losses, and the *deductible* net that
        actually feeds the base), and (3) RCM (dividendos + intereses).

        The capital-gains figures come from the engine's yearly summary, **not**
        from the per-lot disposal rows: the disposal rows carry the *raw* realized
        result (which still includes blocked wash-sale losses), whereas the saldo
        that integrates into the savings base excludes them. Mixing the two is
        what made the displayed G/P look smaller than the resulting base. The
        valor de transmisión / adquisición totals still come from the disposal
        rows (those are gross, pre-fee values). The "base del ahorro integrada"
        reuses the loss-ledger result so cross-offset and 4-year carryforward stay
        consistent with the tables below.
        """
        # Integrated savings base per year (after cross-offset / carryforward),
        # taken from whichever loss ledger is active so figures never contradict.
        base_by_year: dict[int, Decimal] = {}
        if loss_ctx.get("use_savings"):
            for row in loss_ctx["sledger"].rows:
                base_by_year[row.year] = row.savings_base
        else:
            for row in loss_ctx["cf_ledger"].rows:
                base_by_year[row.year] = row.taxable_after

        # Deductible net / fees / blocked losses come from the engine summary so
        # the saldo reconciles with the base (raw disposal nets include blocked
        # losses that the base excludes).
        summary_by_year = {s.year: s for s in self.engine.get_all_yearly_summaries()}
        # A filed year whose declared saldo differs from the recalculation: the
        # integrated base starts from the declared one, so the block has to say so.
        declared_by_year = {
            r["year"]: r["declared"] for r in closed_year_rows or [] if r["difference"]
        }

        years: set[int] = {r["transm_date"].year for r in transm_rows}
        years |= set(base_by_year)
        years |= set(summary_by_year)
        if savings_income:
            years |= set(savings_income)
        if espp_early_sale_discounts:
            years |= set(espp_early_sale_discounts)
        if crypto_summaries:
            years |= set(crypto_summaries)
        if max_year is not None:
            years = {y for y in years if y <= max_year}

        rows = []
        for y in sorted(years):
            sells = [r for r in transm_rows if r["transm_date"].year == y]
            transm_value = sum((r["transm_value"] for r in sells), Decimal("0"))
            acq_value = sum((r["acq_value"] for r in sells), Decimal("0"))
            summary = summary_by_year.get(y)
            # Only the costs of selling: those of buying are already inside the
            # acquisition value above (Art. 35 LIRPF), and would count twice here.
            fees = summary.disposal_fees_eur if summary else Decimal("0")
            # blocked_losses is stored negative; show the add-back as positive.
            blocked = -summary.blocked_losses if summary else Decimal("0")
            # Deferrals from earlier years integrated in this one (stored negative).
            released = -summary.unlocked_historical_losses if summary else Decimal("0")
            released_origins = (
                sorted(
                    (origin, -amount)
                    for origin, amount in summary.unlocked_losses_by_origin.items()
                    if _cents(amount)
                )
                if summary
                else []
            )
            saldo_neto = summary.net_gain_loss if summary else Decimal("0")
            # Deferrals this year would have integrated but renounces: not part of
            # the sum, shown so the year that bore the renuncia can be checked.
            forfeited_here = self.engine.forfeited_by_year.get(y, {})
            # The lines above are each rounded to cents — the two values lot by
            # lot — while the saldo is rounded once. What is left over is named on
            # its own line, so the block adds up as printed.
            rounding = _cents(saldo_neto) - (
                transm_value - acq_value - _cents(fees) + _cents(blocked) - _cents(released)
            )
            cs = crypto_summaries.get(y) if crypto_summaries else None
            si = savings_income.get(y) if savings_income else None
            rows.append(
                {
                    "year": y,
                    "espp_early": (
                        espp_early_sale_discounts.get(y) if espp_early_sale_discounts else None
                    ),
                    "has_disposals": bool(sells),
                    "transm_value": transm_value,
                    "acq_value": acq_value,
                    "fees": fees,
                    "blocked": blocked,
                    "released": released,
                    "released_origins": released_origins,
                    "rounding": rounding,
                    "saldo_neto": saldo_neto,
                    "declared_saldo": declared_by_year.get(y),
                    "forfeited": sum(forfeited_here.values(), Decimal("0")),
                    "forfeited_origins": sorted(forfeited_here),
                    # Crypto net G/L for the year (distinct casilla — "otros
                    # elementos patrimoniales"); None when no crypto is supplied.
                    "crypto_saldo": cs.net_gain_loss if cs else None,
                    "dividends": si.dividends_eur if si else Decimal("0"),
                    "interest": si.interest_eur if si else Decimal("0"),
                    "rcm": si.rcm_net if si else Decimal("0"),
                    "foreign_tax": si.foreign_tax_eur if si else Decimal("0"),
                    "base_ahorro": base_by_year.get(y, max(saldo_neto, Decimal("0"))),
                }
            )
        return {"hacienda_years": rows}

    def _loss_context(
        self,
        savings_income: dict[int, SavingsIncomeYear] | None,
        opening_losses: dict[int, Decimal] | None,
        max_year: int | None = None,
        base_engine: "TaxEngine | None" = None,
    ) -> dict[str, Any]:
        """Either the two-bucket savings ledger or the single-bucket carryforward.

        The two-bucket savings base supersedes the single-bucket ledger when
        dividend/interest is supplied (the cross-offset changes what carries
        forward, so showing both would contradict). ``max_year`` bounds both
        simulations to complete tax years.

        ``base_engine`` lets the caller run the ledger on a *combined* set of
        yearly summaries (e.g. stocks + crypto merged) so the savings base and
        carryforward reflect the whole base del ahorro; it defaults to the
        stock engine, leaving single-asset reports byte-identical.
        """
        eng = base_engine if base_engine is not None else self.engine
        if savings_income:
            sledger = eng.compute_savings_ledger(
                savings_income, opening_losses=opening_losses, max_year=max_year
            )
            over15: list[tuple[int, Decimal]] = []
            if sledger.total_foreign_tax > 0:
                over15 = [
                    (yr, (inc.foreign_tax_eur / inc.dividends_eur * 100).quantize(Decimal("0.1")))
                    for yr, inc in sorted(savings_income.items())
                    if inc.dividends_eur > 0
                    and inc.foreign_tax_eur > inc.dividends_eur * Decimal("0.15")
                    and (max_year is None or yr <= max_year)
                ]
            return {
                "use_savings": True,
                "sledger": sledger,
                "over15_flagged": (
                    ", ".join(f"{yr} ({rate}%)" for yr, rate in over15) if over15 else None
                ),
            }

        cf = eng.compute_carryforward(opening_losses, max_year=max_year)
        seed_str = (
            ", ".join(
                f"{y}: €{abs(Decimal(str(a))):,.2f}" for y, a in sorted(opening_losses.items())
            )
            if opening_losses
            else None
        )
        return {
            "use_savings": False,
            "cf_ledger": cf,
            "cf_no_losses": (
                not cf.pending_end
                and not cf.expired
                and all(r.prior_losses_applied == 0 for r in cf.rows)
            ),
            "seed_str": seed_str,
        }

    def generate_html_content(
        self,
        lang: str = "en",
        espp_discounts: dict[int, Decimal] | None = None,
        espp_early_sale_discounts: dict[int, Decimal] | None = None,
        opening_losses: dict[int, Decimal] | None = None,
        savings_income: dict[int, SavingsIncomeYear] | None = None,
        securities: "list[SecurityResult] | None" = None,
        crypto_summaries: dict[int, YearlyTaxSummary] | None = None,
        max_year: int | None = None,
    ) -> str:
        """Generate HTML content for the tax report (supports 'en' and 'es').

        ``crypto_summaries`` (per-year crypto net G/L) folds crypto into the
        combined savings base and adds a distinct crypto capital-gains line to
        the "what to declare" summary. When omitted, the stock-only report is
        unchanged.
        """
        is_es = lang.lower() == "es"
        engine = self.engine

        if max_year is None:
            max_year = self._max_complete_year()

        def _in_window(events: "list[Any]") -> "list[Any]":
            return [pe for pe in events if pe.event.event_date.year <= max_year]

        # Distinct brokers across the in-window transactions. Used to tag each
        # ledger row and, when more than one broker is present (e.g. E*TRADE +
        # Revolut), to add a per-broker realized G/L breakdown.
        brokers = sorted({pe.event.broker for pe in _in_window(engine.processed_events)})
        multi_broker = len(brokers) > 1

        ctx: dict[str, Any] = {
            "is_es": is_es,
            "today_str": (date.today().strftime("%d/%m/%Y") if is_es else date.today().isoformat()),
            "max_year": max_year,
            "current_year": date.today().year,
            "brokers": brokers,
            "brokers_joined": ", ".join(brokers),
            "multi_broker": multi_broker,
            "summaries": [s for s in engine.get_all_yearly_summaries() if s.year <= max_year],
            "securities": securities,
            "espp_discounts": espp_discounts,
            "espp_early_sale_discounts": espp_early_sale_discounts,
            "espp_early_sale_rows": (
                sorted((y, a) for y, a in espp_early_sale_discounts.items() if y <= max_year)
                if espp_early_sale_discounts
                else []
            ),
        }

        if securities is not None:
            ctx.update(self._portfolio_context(securities, max_year=max_year))
            ctx["ledger_sections"] = [
                {
                    "head": (
                        f"{r.security.label} ({r.security.isin})"
                        if r.security.isin
                        else r.security.label
                    ),
                    "events": _in_window(r.engine.processed_events),
                }
                for r in securities
            ]
        else:
            ctx["single_events"] = _in_window(engine.processed_events)

        # Deferrals are a live balance, not a yearly figure, so this section runs
        # on the whole lot ledger regardless of the report's year window.
        ctx.update(self._deferrals_context(max_year=max_year))
        ctx.update(self._deferral_trail_context(max_year=max_year))
        closed_ctx = self._closed_years_context(max_year=max_year)
        ctx.update(closed_ctx)
        ctx.update(self._espp_exposure_context(max_year=max_year))

        if multi_broker:
            ctx.update(self._broker_context(max_year=max_year))

        # When crypto is supplied, run the savings-base/carryforward ledger on the
        # merged stock + crypto totals so the integrated base reflects the whole
        # base del ahorro (cross-asset compensation). The stock-specific tables
        # still use self.engine, so single-asset reports stay byte-identical.
        from .tax_engine import TaxEngine

        base_engine: TaxEngine | None = None
        if crypto_summaries:
            base_engine = TaxEngine()
            base_engine.yearly_summaries = merge_yearly_summaries(
                {s.year: s for s in engine.get_all_yearly_summaries()}, crypto_summaries
            )

        loss_ctx = self._loss_context(
            savings_income, opening_losses, max_year=max_year, base_engine=base_engine
        )
        ctx.update(loss_ctx)
        ctx["has_crypto"] = bool(crypto_summaries)
        transm_ctx = self._transmisiones_context(max_year=max_year)
        ctx.update(transm_ctx)
        ctx.update(
            self._hacienda_summary_context(
                transm_ctx["transm_rows"],
                loss_ctx,
                savings_income,
                espp_early_sale_discounts,
                max_year=max_year,
                crypto_summaries=crypto_summaries,
                closed_year_rows=closed_ctx["closed_year_rows"],
            )
        )

        return _ENV.get_template("report.html.j2").render(**ctx)

    def generate_pdf_report(
        self,
        filepath: str,
        lang: str = "en",
        espp_discounts: dict[int, Decimal] | None = None,
        espp_early_sale_discounts: dict[int, Decimal] | None = None,
        opening_losses: dict[int, Decimal] | None = None,
        savings_income: dict[int, SavingsIncomeYear] | None = None,
        securities: "list[SecurityResult] | None" = None,
        crypto_summaries: dict[int, YearlyTaxSummary] | None = None,
        max_year: int | None = None,
    ) -> None:
        """Generate a PDF tax report using Playwright (supports lang='en' or lang='es')."""
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            print("Error: Playwright is not installed. Cannot generate PDF.")
            print("Please install it with: pip install playwright && playwright install")
            return

        html_content = self.generate_html_content(
            lang=lang,
            espp_discounts=espp_discounts,
            espp_early_sale_discounts=espp_early_sale_discounts,
            opening_losses=opening_losses,
            savings_income=savings_income,
            securities=securities,
            crypto_summaries=crypto_summaries,
            max_year=max_year,
        )

        try:
            with sync_playwright() as p:
                try:
                    browser = p.chromium.launch()
                except Exception as e:
                    print(f"Error launching browser: {e}")
                    print("Attempting to install browsers...")
                    import subprocess

                    subprocess.run(["playwright", "install", "chromium"])
                    browser = p.chromium.launch()

                page = browser.new_page()
                page.set_content(html_content)
                page.pdf(
                    path=filepath,
                    format="A4",
                    margin={"top": "2cm", "bottom": "2cm", "left": "2cm", "right": "2cm"},
                )
                browser.close()
        except Exception as e:
            print(f"Failed to generate PDF: {e}")
