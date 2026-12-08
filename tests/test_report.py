"""
Tests for the HTML/PDF report renderer (``tax_engine.report``):

- Spanish localization of the transaction-ledger "Tipo" column notes.
- The report covers complete tax years only — the in-progress current year is
  excluded from the rendered tables while the FIFO engine still processes it —
  unless a cutoff is passed (``--include-current-year`` / ``--max-year``), and
  the coverage note then says which window the tables show.
"""

from datetime import date
from decimal import Decimal

from tax_engine.models import EventType, StockEvent
from tax_engine.report import ReportRenderer, _translate_notes
from tax_engine.tax_engine import TaxEngine


class TestNoteTranslation:
    def test_spanish_translates_broker_terms(self):
        note = "Sell Order (Restricted Stock) (Includes $5 fees)"
        out = _translate_notes(note, is_es=True)
        assert "Acciones Restringidas" in out
        assert "Orden de Venta" in out
        assert "Restricted Stock" not in out
        assert "Sell Order" not in out

    def test_spanish_translates_wash_sale_and_options(self):
        # The amount is localized too: a Spanish page must not mix "€10.00" in a
        # ledger note with "10,00 €" in the table beside it.
        assert _translate_notes("[Wash Sale Blocked Loss: €10.00]", is_es=True) == (
            "[Pérdida Bloqueada Regla 2 Meses: €10,00]"
        )
        assert "Opción sobre Acciones" in _translate_notes("Sell Order (Stock Option)", is_es=True)

    def test_english_is_unchanged(self):
        note = "Sell Order (Restricted Stock)"
        assert _translate_notes(note, is_es=False) == note


def _events_spanning_in_progress_year() -> tuple[list[StockEvent], int, int]:
    """A buy + a complete-year sale + an in-progress (current-year) sale.

    Returns the events plus (prior_year, current_year) so assertions stay correct
    whenever the suite runs.
    """
    current = date.today().year
    prior = current - 1
    buy = current - 2
    events = [
        StockEvent(
            event_date=date(buy, 1, 10),
            event_type=EventType.BUY,
            shares=Decimal("100"),
            price_usd=Decimal("10"),
            fx_rate=Decimal("1.0"),
        ),
        StockEvent(
            event_date=date(prior, 6, 1),
            event_type=EventType.SELL,
            shares=Decimal("40"),
            price_usd=Decimal("20"),
            fx_rate=Decimal("1.0"),
            notes="Sell Order (Restricted Stock)",
        ),
        StockEvent(
            event_date=date(current, 3, 1),
            event_type=EventType.SELL,
            shares=Decimal("30"),
            price_usd=Decimal("25"),
            fx_rate=Decimal("1.0"),
            notes="Sell Order (Stock Option)",
        ),
    ]
    return events, prior, current


class TestCompleteYearsOnly:
    def test_in_progress_year_excluded_from_html(self):
        events, prior, current = _events_spanning_in_progress_year()
        engine = TaxEngine()
        engine.process_all(events)
        html = ReportRenderer(engine).generate_html_content(lang="es")

        # The complete prior-year disposal is present; the in-progress sale is not.
        assert f"01/06/{prior}" in html
        assert f"01/03/{current}" not in html

    def test_engine_still_processes_in_progress_year(self):
        events, _prior, current = _events_spanning_in_progress_year()
        engine = TaxEngine()
        engine.process_all(events)

        # Calculation is unaffected — only the report view is bounded.
        assert any(s.year == current for s in engine.get_all_yearly_summaries())

    def test_default_coverage_note_says_complete_years_only(self):
        events, prior, current = _events_spanning_in_progress_year()
        engine = TaxEngine()
        engine.process_all(events)
        html = ReportRenderer(engine).generate_html_content(lang="es")

        assert f"ejercicios <strong>completos</strong> (hasta {prior})" in html
        assert f"El año en curso ({current}) se excluye" in html

    def test_spanish_ledger_localizes_notes(self):
        events, _prior, _current = _events_spanning_in_progress_year()
        engine = TaxEngine()
        engine.process_all(events)
        html = ReportRenderer(engine).generate_html_content(lang="es")

        assert "Acciones Restringidas" in html
        assert "Restricted Stock" not in html


def _rendered_through(max_year: int, lang: str = "es") -> str:
    events, _prior, _current = _events_spanning_in_progress_year()
    engine = TaxEngine()
    engine.process_all(events)
    return ReportRenderer(engine).generate_html_content(lang=lang, max_year=max_year)


class TestReportCutoff:
    """``--include-current-year`` / ``--max-year`` move the report's window.

    The coverage note at the top of the PDF goes to Hacienda: it must describe
    the window the tables actually show, never claim a year is excluded when it
    is printed below, nor call a past year "in progress".
    """

    def test_current_year_is_shown_and_flagged_provisional(self):
        current = date.today().year
        html = _rendered_through(current)

        assert f"01/03/{current}" in html
        assert "provisionales" in html
        assert "se excluye de todas las tablas por no haber finalizado" not in html
        assert f"({current + 1})" not in html

    def test_current_year_note_in_english(self):
        current = date.today().year
        html = _rendered_through(current, lang="en")

        assert "<strong>provisional</strong>" in html
        assert "complete</strong> tax years only" not in html

    def test_an_earlier_cutoff_hides_later_years_without_calling_them_in_progress(self):
        current = date.today().year
        cutoff = current - 2
        html = _rendered_through(cutoff)

        assert f"01/06/{current - 1}" not in html
        assert f"01/03/{current}" not in html
        assert "<code>--max-year</code>" in html
        assert "año en curso" not in html

    def test_console_headers_name_the_window(self, capsys):
        events, prior, current = _events_spanning_in_progress_year()
        engine = TaxEngine()
        engine.process_all(events)
        renderer = ReportRenderer(engine)

        renderer.print_tax_summary()
        assert f"{current} in progress, excluded" in capsys.readouterr().out

        renderer.print_tax_summary(max_year=current)
        out = capsys.readouterr().out
        assert "provisional" in out
        assert f"{current}  " in out or f"\n{current} " in out

        renderer.print_ledger(max_year=prior - 1)
        assert "cutoff set with --max-year" in capsys.readouterr().out


class TestCryptoInFlagshipReport:
    """Crypto folds into the combined savings base and gets its own GP line."""

    def _stock_engine_with_prior_gain(self):
        # Buy 100 @ 10 (two years ago), sell 40 @ 20 last year -> +400 stock gain.
        current = date.today().year
        prior, buy = current - 1, current - 2
        events = [
            StockEvent(
                date(buy, 1, 10),
                EventType.BUY,
                Decimal("100"),
                Decimal("10"),
                fx_rate=Decimal("1.0"),
            ),
            StockEvent(
                date(prior, 6, 1),
                EventType.SELL,
                Decimal("40"),
                Decimal("20"),
                fx_rate=Decimal("1.0"),
            ),
        ]
        engine = TaxEngine()
        engine.process_all(events)
        return engine, prior

    def test_crypto_line_and_combined_base(self):
        from tax_engine.models import YearlyTaxSummary

        engine, prior = self._stock_engine_with_prior_gain()
        crypto = {prior: YearlyTaxSummary(year=prior, total_losses=Decimal("-100"))}
        html = ReportRenderer(engine).generate_html_content(lang="en", crypto_summaries=crypto)

        # The distinct crypto capital-gains line is rendered...
        assert "otros elementos patrimoniales" in html
        # ...and the integrated base reflects the merged total (400 - 100 = 300),
        # not the stock-only 400.
        assert "€300.00" in html

    def test_stock_only_report_has_no_crypto_line(self):
        engine, _prior = self._stock_engine_with_prior_gain()
        html = ReportRenderer(engine).generate_html_content(lang="en")
        assert "otros elementos patrimoniales" not in html


def _two_broker_portfolio():
    """A portfolio whose gross realized result differs from its computable one.

    TSLA realises a loss that a repurchase two weeks later blocks (Art. 33.5.f),
    so the broker table's gross total and the portfolio table's computable total
    are genuinely different numbers — which is exactly what the report has to
    explain rather than leave as an apparent contradiction.
    """
    from tax_engine.portfolio import run_portfolio

    def _ev(d, kind, shares, price, isin, symbol, broker):
        return StockEvent(
            event_date=d,
            event_type=kind,
            shares=Decimal(shares),
            price_usd=Decimal(price),
            fx_rate=Decimal("1"),
            isin=isin,
            symbol=symbol,
            broker=broker,
        )

    events = [
        _ev(date(2023, 1, 10), EventType.BUY, "100", "100", "AAA", "AAA", "E*TRADE"),
        _ev(date(2023, 6, 10), EventType.SELL, "100", "40", "AAA", "AAA", "E*TRADE"),
        _ev(date(2023, 6, 24), EventType.BUY, "100", "40", "AAA", "AAA", "E*TRADE"),
        _ev(date(2023, 2, 1), EventType.BUY, "10", "10", "BBB", "BBB", "Revolut"),
        _ev(date(2023, 8, 1), EventType.SELL, "10", "30", "BBB", "BBB", "Revolut"),
    ]
    return run_portfolio(events)


class TestGrossVersusComputableLosses:
    """The two loss columns hold different quantities and must not share a name.

    The per-broker table reports the gross realized result; the portfolio table
    reports what is computable after Art. 33.5.f. Labelling both "Realized
    Losses" makes the report look like it contradicts itself, and invites the
    reader to carry the wrong figure to the Modelo 100.
    """

    def _html(self, lang: str) -> str:
        portfolio = _two_broker_portfolio()
        return ReportRenderer(portfolio.aggregate).generate_html_content(
            lang=lang, securities=portfolio.results
        )

    def _note(self, lang: str) -> str:
        """The reconciliation paragraph, isolated from the rest of the report."""
        html = self._html(lang)
        anchor = "Conciliación" if lang == "es" else "Reconciliation"
        assert anchor in html, f"no reconciliation note in the {lang} report"
        start = html.index(anchor)
        return html[start : html.index("</p>", start)]

    def test_spanish_portfolio_table_drops_the_realizadas_label(self):
        # Anchored on the neighbouring columns: "Pérdidas Deducibles" alone also
        # appears in the yearly table, which was never the one at issue.
        assert (
            "<th>Bróker(es)</th><th>Ganancias Realizadas</th><th>Pérdidas Deducibles</th>"
            in self._html("es")
        )

    def test_english_portfolio_table_drops_the_realized_label(self):
        assert "<th>Broker(s)</th><th>Realized Gains</th><th>Deductible Losses</th>" in self._html(
            "en"
        )

    def test_the_broker_column_says_it_is_gross(self):
        assert "<th>Pérdidas Realizadas (brutas)</th>" in self._html("es")
        assert "<th>Realized Losses (gross)</th>" in self._html("en")

    def test_the_bridge_adds_back_what_the_two_month_rule_defers(self):
        """A deferred loss RAISES the computable result; it is added, not subtracted.

        -5,800 gross + 6,000 that Art. 33.5.f defers = 200 computable. Wording
        the step as "less" would describe the opposite operation.
        """
        note = self._note("es")
        assert "más" in note
        assert "menos" not in note

    def test_the_note_bridges_gross_to_computable(self):
        note = self._note("es")
        # -6000 gross loss, all of it blocked by the repurchase; +200 gain on BBB.
        assert "-5.800,00\u00a0€" in note  # gross realized net
        assert "6.000,00\u00a0€" in note  # blocked by the 2-month rule
        assert "200,00\u00a0€" in note  # computable net = what the Modelo 100 tables use

    def test_the_note_is_bilingual(self):
        note = self._note("en")
        assert "€-5,800.00" in note
        assert "€200.00" in note

    def test_the_note_omits_a_renuncia_that_did_not_happen(self):
        assert "renuncia" not in self._note("es").lower()


class TestSpanishNumberFormat:
    """The Spanish report must read 1.234,56 €, not €1,234.56.

    This report is transcribed into the Modelo 100 by hand, often by an adviser.
    A decimal point read as a thousands separator is a three-orders-of-magnitude
    error on a figure that goes straight into a tax return. The renderer already
    localizes dates and notes; the amounts were left in en-US.
    """

    NBSP = " "

    def _html(self, lang: str) -> str:
        portfolio = _two_broker_portfolio()
        return ReportRenderer(portfolio.aggregate).generate_html_content(
            lang=lang, securities=portfolio.results
        )

    def test_spanish_swaps_the_separators(self):
        html = self._html("es")
        assert "6.000,00" in html
        assert "6,000.00" not in html

    def test_spanish_puts_the_symbol_after_the_amount(self):
        assert f"200,00{self.NBSP}€" in self._html("es")

    def test_spanish_keeps_the_minus_in_front_of_the_digits(self):
        assert f"-5.800,00{self.NBSP}€" in self._html("es")

    def test_english_keeps_its_own_convention(self):
        html = self._html("en")
        assert "€6,000.00" in html
        assert "6.000,00" not in html

    def test_the_fx_rate_column_is_localized_too(self):
        """The ledger prints the ECB rate beside the amounts it converted.

        Left in en-US it is the one value on the row with a decimal point,
        which is precisely the mixed-separator reading this change removes.
        """
        engine = TaxEngine()
        engine.process_all(
            [
                StockEvent(
                    event_date=date(date.today().year - 2, 3, 1),
                    event_type=EventType.BUY,
                    shares=Decimal("10"),
                    price_usd=Decimal("100"),
                    fx_rate=Decimal("0.8618"),
                )
            ]
        )
        html = ReportRenderer(engine).generate_html_content(lang="es")

        assert "0,8618" in html
        assert "0.8618" not in html

    def test_four_decimal_amounts_are_localized_too(self):
        # Share prices and average costs render at 4 decimals.
        assert "100,0000" in self._html("es")


def _deferral_released_portfolio():
    """A deferral that is blocked in 2023 and definitively released in 2024.

    Without a closed-year declaration nothing is renounced, so the release
    genuinely reduces the computable result — the one scenario in which the
    bridge's "released" term is non-zero.
    """
    from tax_engine.portfolio import run_portfolio

    def _ev(d, kind, shares, price, isin, symbol, broker):
        return StockEvent(
            event_date=d,
            event_type=kind,
            shares=Decimal(shares),
            price_usd=Decimal(price),
            fx_rate=Decimal("1"),
            isin=isin,
            symbol=symbol,
            broker=broker,
        )

    return run_portfolio(
        [
            _ev(date(2022, 1, 10), EventType.BUY, "100", "100", "AAA", "AAA", "E*TRADE"),
            _ev(date(2023, 5, 10), EventType.SELL, "100", "50", "AAA", "AAA", "E*TRADE"),
            _ev(date(2023, 5, 20), EventType.BUY, "100", "50", "AAA", "AAA", "E*TRADE"),
            _ev(date(2024, 9, 10), EventType.SELL, "100", "50", "AAA", "AAA", "E*TRADE"),
            _ev(date(2023, 2, 1), EventType.BUY, "10", "10", "BBB", "BBB", "Revolut"),
            _ev(date(2023, 8, 1), EventType.SELL, "10", "30", "BBB", "BBB", "Revolut"),
        ]
    )


class TestTheNoteReportsARenuncia:
    """A forfeited release is a figure the reader cannot derive from the tables.

    It is the difference between what the engine computes and what the taxpayer
    has decided to declare, so an AEAT-facing report has to state it rather than
    leave it inside an unexplained gap.
    """

    def _forfeited_portfolio(self):
        portfolio = _deferral_released_portfolio()
        # As filed, 2023 reported no blocked loss: the -5000 was deducted then.
        portfolio.aggregate.closed_years = {2023: {"blocked_losses": Decimal("0.00")}}
        portfolio.aggregate.apply_closed_year_forfeits(
            mirror_engines=[r.engine for r in portfolio.results]
        )
        return portfolio

    def _note(self) -> str:
        portfolio = self._forfeited_portfolio()
        html = ReportRenderer(portfolio.aggregate).generate_html_content(
            lang="es", securities=portfolio.results
        )
        start = html.index("Conciliación")
        return html[start : html.index("</p>", start)]

    def test_the_renounced_amount_is_stated(self):
        assert "renuncia" in self._note().lower()
        assert "5.000,00\u00a0€" in self._note()


class TestTheBridgeArithmetic:
    """gross + deferred - released == computable, as a number, not as prose.

    The wording and the endpoints were right while the operation between them
    was inverted, because nothing asserted that the terms actually add up.
    """

    def _bridge(self, portfolio):
        ctx = ReportRenderer(portfolio.aggregate)._broker_context()
        return ctx["broker_bridge"]

    def test_the_terms_add_up_with_a_deferred_loss(self):
        b = self._bridge(_two_broker_portfolio())

        assert b["blocked"] > 0, "scenario must actually defer something"
        assert b["gross_net"] + b["blocked"] - b["released"] == b["computable_net"]

    def test_the_terms_add_up_when_a_deferral_is_released(self):
        b = self._bridge(_deferral_released_portfolio())

        assert b["released"] > 0, "scenario must actually release something"
        assert b["gross_net"] + b["blocked"] - b["released"] == b["computable_net"]

    def test_the_terms_add_up_when_a_release_is_renounced(self):
        portfolio = TestTheNoteReportsARenuncia()._forfeited_portfolio()
        b = self._bridge(portfolio)

        assert b["forfeited"] > 0, "scenario must actually renounce something"
        assert b["gross_net"] + b["blocked"] - b["released"] == b["computable_net"]


class TestThePrintedBridgeBalances:
    """The three numbers on the page must add up as printed, not just internally.

    Every term is a 4-decimal Decimal rounded to cents for display. Rounding
    each one independently can leave the printed line a cent out — on a note
    whose whole purpose is to show that two different totals reconcile, that
    single cent is what makes a reader stop trusting it.
    """

    def _bridge(self):
        from tax_engine.portfolio import run_portfolio

        def _ev(d, kind, shares, price, isin, symbol, broker):
            return StockEvent(
                event_date=d,
                event_type=kind,
                shares=Decimal(shares),
                price_usd=Decimal(price),
                fx_rate=Decimal("1"),
                isin=isin,
                symbol=symbol,
                broker=broker,
            )

        # 6 shares at 16.6675 put the gross total and the computable total on
        # opposite sides of a half-cent.
        portfolio = run_portfolio(
            [
                _ev(date(2022, 1, 10), EventType.BUY, "6", "100", "AAA", "AAA", "E*TRADE"),
                _ev(date(2023, 5, 10), EventType.SELL, "6", "16.6675", "AAA", "AAA", "E*TRADE"),
                _ev(date(2023, 5, 20), EventType.BUY, "6", "16.6675", "AAA", "AAA", "E*TRADE"),
                _ev(date(2023, 2, 1), EventType.BUY, "7", "14.2857", "BBB", "BBB", "Revolut"),
                _ev(date(2023, 8, 1), EventType.SELL, "7", "28.5715", "BBB", "BBB", "Revolut"),
            ]
        )
        return ReportRenderer(portfolio.aggregate)._broker_context()["broker_bridge"]

    def test_the_terms_balance_after_rounding_to_cents(self):
        b = self._bridge()
        cents = Decimal("0.01")

        assert b["gross_net"].quantize(cents) + b["blocked"].quantize(cents) - b[
            "released"
        ].quantize(cents) == b["computable_net"].quantize(cents)

    def test_the_deferred_term_stays_within_a_cent_of_the_real_figure(self):
        """Absorbing the residual must not let the term drift from the truth."""
        b = self._bridge()

        assert abs(b["blocked"] - Decimal("500.00")) <= Decimal("0.02")


def _deferral_engine():
    """A deferral blocked in 2022 and definitively freed in the CURRENT year.

    Pending at 31 December of the last complete year, gone today — which is
    exactly the difference the two columns exist to show.
    """
    cur = date.today().year

    def _ev(d, kind, shares, price):
        return StockEvent(
            event_date=d,
            event_type=kind,
            shares=Decimal(shares),
            price_usd=Decimal(price),
            fx_rate=Decimal("1"),
        )

    engine = TaxEngine(release_policy="definitive")
    engine.process_all(
        [
            _ev(date(2021, 1, 10), EventType.BUY, "100", "100"),
            _ev(date(2022, 5, 10), EventType.SELL, "100", "50"),  # loss -5000
            _ev(date(2022, 5, 20), EventType.BUY, "100", "50"),  # blocks it
            _ev(date(cur, 3, 10), EventType.SELL, "100", "50"),  # clean exit, frees it
        ]
    )
    return engine


class TestOutstandingDeferrals:
    """What Art. 33.5.f still has locked up, and what would free it.

    The yearly table says how much was blocked in each year; nothing said how
    much is still deferred now, on which lot it sits, or what has to be sold to
    integrate it. Without that a técnico cannot verify a future deduction, and
    the taxpayer cannot plan one.
    """

    def _ctx(self):
        cutoff = date.today().year - 1
        return ReportRenderer(_deferral_engine())._deferrals_context(max_year=cutoff)

    def test_the_deferral_is_listed_with_the_year_it_came_from(self):
        rows = self._ctx()["deferral_rows"]

        assert len(rows) == 1
        assert rows[0]["origin_year"] == 2022

    def test_it_was_still_pending_at_the_last_year_end(self):
        assert self._ctx()["deferral_rows"][0]["pending_cutoff"] == Decimal("-5000.0000")

    def test_and_is_gone_today(self):
        assert self._ctx()["deferral_rows"][0]["pending_today"] == Decimal("0")

    def test_the_row_names_the_lot_holding_it(self):
        row = self._ctx()["deferral_rows"][0]

        assert row["lot_date"] == date(2022, 5, 20)
        assert row["lot_shares_today"] == Decimal("0")  # sold, which is what freed it

    def test_the_totals_match_the_rows(self):
        ctx = self._ctx()

        assert ctx["deferral_totals"]["pending_cutoff"] == Decimal("-5000.0000")
        assert ctx["deferral_totals"]["pending_today"] == Decimal("0")

    def test_the_pending_balance_reconciles_with_the_yearly_table(self):
        """Balance at 31/12 == blocked in all years so far, less what was released.

        Ties the new table to the "Pérdidas Bloqueadas" column it explains; if
        the two ever disagree, one of them is lying.
        """
        engine = _deferral_engine()
        cutoff = date.today().year - 1
        summaries = [s for s in engine.get_all_yearly_summaries() if s.year <= cutoff]
        expected = sum((s.blocked_losses for s in summaries), Decimal("0")) - sum(
            (s.unlocked_historical_losses for s in summaries), Decimal("0")
        )

        ctx = ReportRenderer(engine)._deferrals_context(max_year=cutoff)
        assert ctx["deferral_totals"]["pending_cutoff"] == expected

    def test_an_engine_with_no_deferrals_produces_no_rows(self):
        engine = TaxEngine()
        engine.process_all(
            [
                StockEvent(
                    event_date=date(2022, 1, 10),
                    event_type=EventType.BUY,
                    shares=Decimal("10"),
                    price_usd=Decimal("10"),
                    fx_rate=Decimal("1"),
                )
            ]
        )

        assert ReportRenderer(engine)._deferrals_context(max_year=2025)["deferral_rows"] == []


class TestTheDeferralsSectionRenders:
    """The section has to say the one thing the reviewer of this report got wrong.

    Art. 33.5.f deferrals do not expire at four years — that is Art. 49, for the
    negative balance of the savings base. Confusing the two leads to selling
    shares to "rescue" losses that were never at risk.
    """

    def _html(self, lang="es"):
        return ReportRenderer(_deferral_engine()).generate_html_content(lang=lang)

    def test_the_section_is_present(self):
        assert "Pérdidas Diferidas" in self._html()

    def test_it_states_that_these_do_not_expire(self):
        html = self._html()
        assert "no caducan" in html
        assert "Art. 49" in html  # the four-year rule it is contrasted with

    def test_both_dates_are_labelled(self):
        html = self._html()
        assert f"31/12/{date.today().year - 1}" in html
        assert date.today().strftime("%d/%m/%Y") in html

    def test_english_has_its_own_wording(self):
        html = self._html(lang="en")
        assert "Outstanding Deferred Losses" in html
        assert "do not expire" in html

    def test_a_report_with_no_deferrals_omits_the_section_entirely(self):
        engine = TaxEngine()
        engine.process_all(
            [
                StockEvent(
                    event_date=date(2022, 1, 10),
                    event_type=EventType.BUY,
                    shares=Decimal("10"),
                    price_usd=Decimal("10"),
                    fx_rate=Decimal("1"),
                )
            ]
        )

        assert "Pérdidas Diferidas" not in ReportRenderer(engine).generate_html_content(lang="es")


def _espp_exposure_engine():
    """An ESPP lot still inside the 36 months, behind an RSU cushion that a
    current-year sell-to-cover has just eaten through.

    Timeline (fx = 1 throughout):
      2024-01-10  VEST 50 @ 40   -> the cushion standing in front
      2024-06-15  ESPP 20 @ 34, FMV 40 -> €6/share of discount at risk
      <this year> SELL 55        -> consumes the 50 RSU and reaches 5 ESPP shares

    So 20 shares were exposed at the last year end and 15 are exposed today,
    with nothing left in front of them.
    """
    from tax_engine.models import LotOrigin

    engine = TaxEngine()
    engine.process_all(
        [
            StockEvent(
                event_date=date(2024, 1, 10),
                event_type=EventType.VEST,
                shares=Decimal("50"),
                price_usd=Decimal("40"),
                fx_rate=Decimal("1"),
                origin=LotOrigin.RSU,
            ),
            StockEvent(
                event_date=date(2024, 6, 15),
                event_type=EventType.BUY,
                shares=Decimal("20"),
                price_usd=Decimal("34"),
                fx_rate=Decimal("1"),
                origin=LotOrigin.ESPP,
                espp_fmv_usd=Decimal("40"),
                espp_price_usd=Decimal("34"),
            ),
            StockEvent(
                event_date=date(date.today().year, 3, 1),
                event_type=EventType.SELL,
                shares=Decimal("55"),
                price_usd=Decimal("45"),
                fx_rate=Decimal("1"),
            ),
        ]
    )
    return engine


class TestLiveEsppExposure:
    """ESPP lots still inside the 36 months, and what stands between them and FIFO.

    The existing table reports exemption breaches that already happened. Nothing
    reported the exposure still open, so a reader could not see that a future
    vest's sell-to-cover turns a clean file into a complementaria.
    """

    def _ctx(self):
        cutoff = date.today().year - 1
        return ReportRenderer(_espp_exposure_engine())._espp_exposure_context(max_year=cutoff)

    def test_the_lot_still_inside_the_window_is_listed(self):
        rows = self._ctx()["espp_exposure_rows"]

        assert len(rows) == 1
        assert rows[0]["acq_date"] == date(2024, 6, 15)

    def test_it_reports_the_shares_exposed_at_each_date(self):
        row = self._ctx()["espp_exposure_rows"][0]

        assert row["shares_cutoff"] == Decimal("20")
        assert row["shares_today"] == Decimal("15")

    def test_the_discount_at_risk_follows_the_shares_still_held(self):
        row = self._ctx()["espp_exposure_rows"][0]

        assert row["discount_cutoff"] == Decimal("120.00")  # 20 x €6
        assert row["discount_today"] == Decimal("90.00")  # 15 x €6

    def test_it_says_when_the_exemption_is_secured(self):
        assert self._ctx()["espp_exposure_rows"][0]["exempt_from"] == date(2027, 6, 15)

    def test_the_cushion_counts_only_shares_ahead_in_the_queue(self):
        """The RSU lot in front was consumed by the sale, so nothing shields it now."""
        row = self._ctx()["espp_exposure_rows"][0]

        assert row["cushion_today"] == Decimal("0")

    def test_a_lot_past_36_months_is_not_listed(self):
        from tax_engine.models import LotOrigin

        engine = TaxEngine()
        engine.process_all(
            [
                StockEvent(
                    event_date=date(2019, 1, 10),
                    event_type=EventType.BUY,
                    shares=Decimal("10"),
                    price_usd=Decimal("34"),
                    fx_rate=Decimal("1"),
                    origin=LotOrigin.ESPP,
                    espp_fmv_usd=Decimal("40"),
                    espp_price_usd=Decimal("34"),
                )
            ]
        )

        ctx = ReportRenderer(engine)._espp_exposure_context(max_year=date.today().year - 1)
        assert ctx["espp_exposure_rows"] == []


class TestTheEsppExposureSectionRenders:
    def _html(self, lang="es"):
        return ReportRenderer(_espp_exposure_engine()).generate_html_content(lang=lang)

    def test_the_section_is_present(self):
        assert "Exposición ESPP" in self._html()

    def test_it_shows_the_cushion_and_says_it_is_a_projection(self):
        html = self._html()
        assert "Colchón FIFO" in html
        assert "proyección" in html

    def test_it_names_the_consequence_of_breaching(self):
        html = self._html()
        assert "complementaria" in html
        assert "rendimiento del trabajo" in html.lower()

    def test_english_has_its_own_wording(self):
        html = self._html(lang="en")
        assert "Live ESPP Exposure" in html
        assert "FIFO cushion" in html

    def test_a_report_with_no_live_espp_lots_omits_the_section(self):
        engine = TaxEngine()
        engine.process_all(
            [
                StockEvent(
                    event_date=date(2022, 1, 10),
                    event_type=EventType.BUY,
                    shares=Decimal("10"),
                    price_usd=Decimal("10"),
                    fx_rate=Decimal("1"),
                )
            ]
        )

        assert "Exposición ESPP" not in ReportRenderer(engine).generate_html_content(lang="es")


class TestTheDeferralNoteExplainsAFullySoldLot:
    """A lot with no shares left can still hold a pending deferral.

    Under the 'definitive' policy a transmission only frees the loss if no
    homogeneous securities are repurchased in the following two months. Real
    data has three such rows, and a footnote claiming the loss was already
    integrated would contradict the very table it sits under.
    """

    def _html(self, lang="es"):
        cur = date.today().year

        def _ev(d, kind, shares, price):
            return StockEvent(
                event_date=d,
                event_type=kind,
                shares=Decimal(shares),
                price_usd=Decimal(price),
                fx_rate=Decimal("1"),
            )

        engine = TaxEngine(release_policy="definitive")
        engine.process_all(
            [
                _ev(date(2021, 1, 10), EventType.BUY, "100", "100"),
                _ev(date(2022, 5, 10), EventType.SELL, "100", "50"),  # loss
                _ev(date(2022, 5, 20), EventType.BUY, "100", "50"),  # blocks it
                _ev(date(cur, 3, 10), EventType.SELL, "100", "50"),  # sells the lot...
                _ev(date(cur, 3, 20), EventType.BUY, "100", "50"),  # ...but buys back
            ]
        )
        return ReportRenderer(engine).generate_html_content(lang=lang)

    def test_the_note_does_not_claim_a_sold_lot_is_settled(self):
        html = self._html()

        assert "ya se integró" not in html
        assert "se integró en esa venta" not in html

    def test_it_explains_that_a_repurchase_keeps_the_loss_waiting(self):
        html = self._html()

        assert "recompra" in html
        assert "2 meses siguientes" in html

    def test_english_says_the_same(self):
        html = self._html(lang="en")

        assert "repurchase" in html.lower()
        assert "following two months" in html


def _fee_rounding_engine():
    """One sale consuming three equal lots, with a fee that does not divide by three.

    Each row's share of the €10 fee rounds to €3.33, so the rows deduct €9.99
    while the engine deducts the whole €10 once. The disposal table therefore
    totals €290.01 where every aggregate table says €290.00 — the same mechanism
    that puts a cent between the real report's two totals.
    """

    def _ev(d, kind, shares, price, fees="0"):
        return StockEvent(
            event_date=d,
            event_type=kind,
            shares=Decimal(shares),
            price_usd=Decimal(price),
            fx_rate=Decimal("1"),
            fees_usd=Decimal(fees),
        )

    engine = TaxEngine()
    engine.process_all(
        [
            _ev(date(2023, 1, 10), EventType.BUY, "10", "10"),
            _ev(date(2023, 2, 10), EventType.BUY, "10", "10"),
            _ev(date(2023, 3, 10), EventType.BUY, "10", "10"),
            _ev(date(2023, 6, 10), EventType.SELL, "30", "20", fees="10"),
        ]
    )
    return engine


class TestTheDisposalTableExplainsItsOwnTotal:
    """Per-row rounding puts a cent between this table and every aggregate one.

    The row total must keep matching the column above it — a table whose own
    figures do not add up is worse than one that differs from another table. So
    the total stays as printed and the report states the other figure and why
    they differ, instead of leaving a reader to find the cent themselves.
    """

    def _ctx(self):
        return ReportRenderer(_fee_rounding_engine())._transmisiones_context(max_year=2025)

    def test_the_total_is_the_sum_of_the_printed_rows(self):
        ctx = self._ctx()

        assert ctx["transm_total"] == sum((r["net"] for r in ctx["transm_rows"]), Decimal("0"))
        assert ctx["transm_total"] == Decimal("290.01")

    def test_the_aggregate_figure_is_reported_alongside(self):
        assert self._ctx()["transm_total_aggregate"] == Decimal("290.00")

    def test_the_report_explains_the_difference(self):
        html = ReportRenderer(_fee_rounding_engine()).generate_html_content(lang="es")

        assert "redondeo" in html
        assert "290,01" in html
        assert "290,00" in html

    def test_english_explains_it_too(self):
        html = ReportRenderer(_fee_rounding_engine()).generate_html_content(lang="en")

        assert "rounding" in html
        assert "290.01" in html and "290.00" in html

    def test_nothing_is_said_when_the_two_agree(self):
        """No note when there is nothing to explain."""

        engine = TaxEngine()
        engine.process_all(
            [
                StockEvent(
                    event_date=date(2023, 1, 10),
                    event_type=EventType.BUY,
                    shares=Decimal("10"),
                    price_usd=Decimal("10"),
                    fx_rate=Decimal("1"),
                ),
                StockEvent(
                    event_date=date(2023, 6, 10),
                    event_type=EventType.SELL,
                    shares=Decimal("10"),
                    price_usd=Decimal("20"),
                    fx_rate=Decimal("1"),
                ),
            ]
        )
        ctx = ReportRenderer(engine)._transmisiones_context(max_year=2025)

        assert ctx["transm_total"] == ctx["transm_total_aggregate"]
        assert "redondeo" not in ReportRenderer(engine).generate_html_content(lang="es")


class TestTheDeferralsSectionAccountsForARenuncia:
    """With a renuncia applied, this table stops tying to the yearly columns.

    The renounced part genuinely released — the block broke — so it is not
    pending here; and the yearly table no longer credits it, because it was
    given up. Both figures are right and they differ by exactly the renounced
    amount, which is the same unexplained-gap problem this whole section was
    added to remove. So the section states it.
    """

    def _html(self):
        """A portfolio with BOTH a renounced release and a deferral still alive.

        AAA's deferral is blocked in 2023, released in 2024, and renounced.
        BBB's is blocked in 2023 and still held, so the section actually renders
        and there is a table for the renounced amount to fail to tie to.
        """
        from tax_engine.portfolio import run_portfolio

        def _ev(d, kind, shares, price, isin):
            return StockEvent(
                event_date=d,
                event_type=kind,
                shares=Decimal(shares),
                price_usd=Decimal(price),
                fx_rate=Decimal("1"),
                isin=isin,
                symbol=isin,
                broker="E*TRADE",
            )

        portfolio = run_portfolio(
            [
                _ev(date(2022, 1, 10), EventType.BUY, "100", "100", "AAA"),
                _ev(date(2023, 5, 10), EventType.SELL, "100", "50", "AAA"),
                _ev(date(2023, 5, 20), EventType.BUY, "100", "50", "AAA"),
                _ev(date(2024, 9, 10), EventType.SELL, "100", "50", "AAA"),
                # BBB blocks a loss in 2023 and simply keeps the replacement.
                _ev(date(2022, 2, 1), EventType.BUY, "10", "100", "BBB"),
                _ev(date(2023, 3, 1), EventType.SELL, "10", "50", "BBB"),
                _ev(date(2023, 3, 10), EventType.BUY, "10", "50", "BBB"),
            ]
        )
        portfolio.aggregate.closed_years = {2023: {"blocked_losses": Decimal("-500.00")}}
        portfolio.aggregate.apply_closed_year_forfeits(
            mirror_engines=[r.engine for r in portfolio.results]
        )
        return ReportRenderer(portfolio.aggregate).generate_html_content(
            lang="es", securities=portfolio.results
        )

    def test_the_renounced_amount_is_stated_in_this_section_too(self):
        html = self._html()
        start = html.index("Pérdidas Diferidas del Art")
        section = html[start : html.index("<h2", start + 10)]

        assert "renuncia" in section.lower()
        assert "5.000,00 €" in section

    def test_nothing_is_said_when_there_was_no_renuncia(self):
        html = ReportRenderer(_deferral_engine()).generate_html_content(lang="es")
        start = html.index("Pérdidas Diferidas del Art")
        section = html[start : html.index("<h2", start + 10)]

        assert "renuncia" not in section.lower()


# --- The report as a reviewer reads it ---------------------------------------


def _ev(d, kind, shares, price, fees="0"):
    return StockEvent(
        event_date=d,
        event_type=kind,
        shares=Decimal(shares),
        price_usd=Decimal(price),
        fx_rate=Decimal("1"),
        fees_usd=Decimal(fees),
    )


def _released_deferral_engine():
    """A €5,000 loss deferred in 2023 and integrated by a clean exit in 2024."""
    engine = TaxEngine(release_policy="definitive")
    engine.process_all(
        [
            _ev(date(2022, 1, 10), EventType.BUY, "100", "100"),
            _ev(date(2023, 5, 10), EventType.SELL, "100", "50"),  # loss -5000
            _ev(date(2023, 5, 20), EventType.BUY, "100", "50"),  # defers it
            _ev(date(2024, 9, 10), EventType.SELL, "100", "50"),  # clean exit
        ]
    )
    return engine


def _row_rounding_engine():
    """Lots whose cost does not land on a cent: the rows round, the total does not.

    Three lots of 1 share at €10.004 cost €30.012; the rows print €10.00 each.
    """
    engine = TaxEngine()
    engine.process_all(
        [
            _ev(date(2023, 1, 10), EventType.BUY, "1", "10.004"),
            _ev(date(2023, 2, 10), EventType.BUY, "1", "10.004"),
            _ev(date(2023, 3, 10), EventType.BUY, "1", "10.004"),
            _ev(date(2023, 6, 10), EventType.SELL, "3", "20"),
        ]
    )
    return engine


def _purchase_fee_engine():
    """A purchase commission, which Art. 35 LIRPF adds to the acquisition value."""
    engine = TaxEngine()
    engine.process_all(
        [
            _ev(date(2021, 1, 10), EventType.BUY, "100", "100", fees="7"),
            _ev(date(2022, 5, 10), EventType.SELL, "50", "120", fees="3"),
            _ev(date(2023, 5, 10), EventType.SELL, "50", "120", fees="3"),
        ]
    )
    return engine


def _renounced_and_pending_portfolio():
    """Origin 2023: €5,000 released in 2024 but renounced, €500 still deferred."""
    from tax_engine.portfolio import run_portfolio

    def ev(d, kind, shares, price, isin):
        return StockEvent(
            event_date=d,
            event_type=kind,
            shares=Decimal(shares),
            price_usd=Decimal(price),
            fx_rate=Decimal("1"),
            isin=isin,
            symbol=isin,
            broker="E*TRADE",
        )

    portfolio = run_portfolio(
        [
            ev(date(2022, 1, 10), EventType.BUY, "100", "100", "AAA"),
            ev(date(2023, 5, 10), EventType.SELL, "100", "50", "AAA"),
            ev(date(2023, 5, 20), EventType.BUY, "100", "50", "AAA"),
            ev(date(2024, 9, 10), EventType.SELL, "100", "50", "AAA"),
            ev(date(2022, 2, 1), EventType.BUY, "10", "100", "BBB"),
            ev(date(2023, 3, 1), EventType.SELL, "10", "50", "BBB"),
            ev(date(2023, 3, 10), EventType.BUY, "10", "50", "BBB"),
        ]
    )
    portfolio.aggregate.closed_years = {2023: {"blocked_losses": Decimal("-500.00")}}
    portfolio.aggregate.apply_closed_year_forfeits(
        mirror_engines=[r.engine for r in portfolio.results]
    )
    return portfolio


def _declare_years(engine, max_year=2025):
    renderer = ReportRenderer(engine)
    rows = renderer._transmisiones_context(max_year=max_year)["transm_rows"]
    loss_ctx = renderer._loss_context(None, None, max_year=max_year)
    years = renderer._hacienda_summary_context(rows, loss_ctx, None, None, max_year=max_year)
    return {y["year"]: y for y in years["hacienda_years"]}


def _section(html: str, title: str) -> str:
    start = html.index(title)
    end = html.find("<h2", start + len(title))
    return html[start : end if end != -1 else len(html)]


class TestAnIntegratedDeferralIsALineOfItsYear:
    """The year a deferred loss is integrated has to show it being subtracted.

    Without that line the year's block reads transmission − acquisition − fees
    and arrives at a figure thousands of euros away from the saldo printed under
    it, with nothing on the page saying why.
    """

    def test_the_year_that_integrates_it_states_the_amount(self):
        assert _declare_years(_released_deferral_engine())[2024]["released"] == Decimal("5000")

    def test_and_the_year_the_loss_came_from(self):
        year = _declare_years(_released_deferral_engine())[2024]

        assert year["released_origins"] == [(2023, Decimal("5000"))]

    def test_the_year_that_deferred_it_integrates_nothing(self):
        assert _declare_years(_released_deferral_engine())[2023]["released"] == Decimal("0")

    def test_the_spanish_block_prints_the_line(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="es", max_year=2025
        )
        block = html[html.index("Ejercicio 2024") :]
        block = block[: block.index("</table>")]

        assert "Se resta: pérdidas diferidas de ejercicios anteriores" in block
        assert "−5.000,00\xa0€" in block
        assert "2023" in block

    def test_the_english_block_prints_the_line(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="en", max_year=2025
        )
        block = html[html.index("Tax Year 2024") :]
        block = block[: block.index("</table>")]

        assert "Less: losses deferred in earlier years" in block
        assert "−€5,000.00" in block

    def test_a_year_with_nothing_integrated_has_no_such_line(self):
        html = ReportRenderer(_row_rounding_engine()).generate_html_content(
            lang="es", max_year=2025
        )

        assert "Se resta: pérdidas diferidas" not in html


class TestEachYearsBlockAddsUp:
    """Every figure of a year's block has to lead, to the cent, to its saldo."""

    def _chain(self, y) -> Decimal:
        return (
            y["transm_value"]
            - y["acq_value"]
            - y["fees"]
            + y["blocked"]
            - y["released"]
            + y["rounding"]
        )

    def _assert_adds_up(self, engine):
        years = _declare_years(engine)
        assert years
        for y in years.values():
            assert self._chain(y) == y["saldo_neto"].quantize(Decimal("0.01")), y["year"]

    def test_with_a_deferral_and_its_integration(self):
        self._assert_adds_up(_released_deferral_engine())

    def test_with_a_purchase_commission(self):
        self._assert_adds_up(_purchase_fee_engine())

    def test_with_rows_that_round(self):
        self._assert_adds_up(_row_rounding_engine())

    def test_a_purchase_commission_is_part_of_the_acquisition_value(self):
        rows = ReportRenderer(_purchase_fee_engine())._transmisiones_context(max_year=2025)[
            "transm_rows"
        ]

        assert [r["acq_value"] for r in rows] == [Decimal("5003.50"), Decimal("5003.50")]
        assert all(r["transm_value"] - r["acq_value"] - r["fee"] == r["net"] for r in rows)

    def test_a_purchase_commission_is_not_also_deducted_as_a_sale_expense(self):
        years = _declare_years(_purchase_fee_engine())

        assert years[2022]["fees"] == Decimal("3.00")

    def test_a_cent_of_row_rounding_is_named_not_hidden(self):
        y = _declare_years(_row_rounding_engine())[2023]

        assert y["rounding"] == Decimal("-0.01")
        html = ReportRenderer(_row_rounding_engine()).generate_html_content(
            lang="es", max_year=2025
        )
        assert "Redondeo" in html

    def test_no_rounding_line_when_the_figures_already_add_up(self):
        assert _declare_years(_released_deferral_engine())[2024]["rounding"] == Decimal("0")
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="es", max_year=2025
        )
        assert "Redondeo" not in html


class TestTheYearlyTableSeparatesWhatWasIntegrated:
    """Losses of the year and deferrals integrated from earlier years, apart.

    One "deductible losses" column that silently adds the two cannot be checked
    against the sales of the year.
    """

    def _table(self, lang: str) -> str:
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang=lang, max_year=2025
        )
        title = "Resumen Fiscal Anual" if lang == "es" else "Yearly Tax Summary"
        return _section(html, title)

    def test_spanish_has_the_column(self):
        assert "Diferidas de Años Anteriores Integradas" in self._table("es")

    def test_english_has_the_column(self):
        assert "Earlier Deferrals Integrated" in self._table("en")

    def test_the_integrating_year_shows_the_amount(self):
        table = self._table("es")
        row = table[table.index("<td>2024") :]
        row = row[: row.index("</tr>")]

        assert "-5.000,00\xa0€" in row

    def test_the_table_says_how_a_row_adds_up(self):
        assert "Ganancias + Pérdidas − Bloqueadas + Integradas" in self._table("es")


class TestTheDeferralTrail:
    """Where each deferred loss came from and where it went, by year of origin.

    A reviewer checking a loss integrated this year needs to see that it is the
    same loss a previous year left out, and that it is not counted twice.
    """

    def _rows(self, engine, max_year=2025):
        return ReportRenderer(engine)._deferral_trail_context(max_year=max_year)[
            "deferral_trail_rows"
        ]

    def test_an_integrated_deferral_names_the_year_that_took_it(self):
        (row,) = self._rows(_released_deferral_engine())

        assert row["origin_year"] == 2023
        assert row["deferred"] == Decimal("5000")
        assert row["integrated"] == Decimal("5000")
        assert row["integrated_years"] == [2024]
        assert row["forfeited"] == Decimal("0")
        assert row["pending"] == Decimal("0")

    def test_a_deferral_not_yet_integrated_is_pending(self):
        cutoff = date.today().year - 1
        (row,) = self._rows(_deferral_engine(), max_year=cutoff)

        assert row["integrated"] == Decimal("0")
        assert row["integrated_years"] == []
        assert row["pending"] == Decimal("5000")

    def test_a_renounced_release_is_neither_integrated_nor_pending(self):
        portfolio = _renounced_and_pending_portfolio()
        (row,) = self._rows(portfolio.aggregate)

        assert row["deferred"] == Decimal("5500")
        assert row["integrated"] == Decimal("0")
        assert row["forfeited"] == Decimal("5000")
        assert row["pending"] == Decimal("500")

    def test_every_row_accounts_for_the_whole_deferral(self):
        engines = [
            _released_deferral_engine(),
            _deferral_engine(),
            _renounced_and_pending_portfolio().aggregate,
        ]
        for engine in engines:
            for row in self._rows(engine):
                assert row["deferred"] == row["integrated"] + row["forfeited"] + row["pending"]

    def test_the_section_renders_even_when_nothing_is_left_pending(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="es", max_year=2025
        )

        section = _section(html, "<h2>Origen y Destino de las Pérdidas Diferidas")
        assert "2023" in section and "2024" in section
        assert "5.000,00\xa0€" in section

    def test_english_has_its_own_wording(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="en", max_year=2025
        )

        assert "Where Each Deferred Loss Came From and Went" in html

    def test_a_report_with_no_deferrals_has_no_trail(self):
        html = ReportRenderer(_row_rounding_engine()).generate_html_content(
            lang="es", max_year=2025
        )

        assert "Origen y Destino" not in html


class TestTheDisposalTableClosesEachYear:
    """The per-lot table has to be checkable against the year it feeds."""

    def _ctx(self):
        return ReportRenderer(_released_deferral_engine())._transmisiones_context(max_year=2025)

    def test_each_year_has_a_subtotal_of_its_rows(self):
        ctx = self._ctx()

        for year, totals in ctx["transm_year_totals"].items():
            rows = [r for r in ctx["transm_rows"] if r["transm_date"].year == year]
            for key in ("acq_value", "transm_value", "fee", "net"):
                assert totals[key] == sum((r[key] for r in rows), Decimal("0"))
        assert sorted(ctx["transm_year_totals"]) == [2023, 2024]

    def test_the_subtotals_are_the_figures_of_the_years_block(self):
        ctx = self._ctx()
        years = _declare_years(_released_deferral_engine())

        for year, totals in ctx["transm_year_totals"].items():
            assert totals["transm_value"] == years[year]["transm_value"]
            assert totals["acq_value"] == years[year]["acq_value"]

    def test_the_subtotals_are_printed(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="es", max_year=2025
        )

        assert "Subtotal 2023" in html
        assert "Subtotal 2024" in html

    def test_a_loss_the_two_month_rule_deferred_is_marked(self):
        rows = self._ctx()["transm_rows"]

        assert [r["deferred"] for r in rows] == [True, False]

    def test_the_mark_is_explained(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="es", max_year=2025
        )
        section = _section(html, "<h2>Detalle de Ganancias Patrimoniales")

        assert "†" in section
        assert "art. 33.5.f" in section

    def test_no_mark_without_a_deferral(self):
        html = ReportRenderer(_row_rounding_engine()).generate_html_content(
            lang="es", max_year=2025
        )

        assert "†" not in html


class TestTheReportOpensWithItsSummary:
    """One page a reviewer can read first; the detail that proves it comes after."""

    def test_the_yearly_table_comes_before_the_methodology(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="es", max_year=2025
        )

        assert html.index("Resumen Fiscal Anual") < html.index("<h2>Metodología")

    def test_it_says_where_each_figure_is_proved(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="es", max_year=2025
        )
        guide = html[html.index("Cómo leer este informe") : html.index("<h2>Metodología")]

        assert "Qué declarar" in guide
        assert "Origen y Destino" in guide
        assert "Detalle de Ganancias Patrimoniales" in guide

    def test_the_guide_does_not_point_at_a_section_that_is_not_there(self):
        html = ReportRenderer(_row_rounding_engine()).generate_html_content(
            lang="es", max_year=2025
        )
        guide = html[html.index("Cómo leer este informe") : html.index("<h2>Metodología")]

        assert "Origen y Destino" not in guide

    def test_english_has_the_guide_too(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="en", max_year=2025
        )

        assert html.index("Yearly Tax Summary") < html.index("<h2>Methodology")
        assert "How to read this report" in html

    def test_the_year_in_progress_is_marked_in_the_table(self):
        current = date.today().year
        table = _section(_rendered_through(current), "Resumen Fiscal Anual")

        assert f"<td>{current} (provisional)</td>" in table

    def test_a_complete_year_is_not_marked(self):
        current = date.today().year
        table = _section(_rendered_through(current), "Resumen Fiscal Anual")

        assert f"<td>{current - 1}</td>" in table


class TestASubCentLeftoverIsNotAnIntegration:
    """A renuncia is settled in cents and can leave a fraction of a cent behind.

    That fraction prints as 0,00 €. Naming its year as one that "integrates" the
    loss would tell the reviewer a renounced deferral was deducted after all.
    """

    def _engine(self):
        engine = _released_deferral_engine()
        engine.yearly_summaries[2024].unlocked_losses_by_origin[2022] = Decimal("-0.0004")
        return engine

    def test_the_years_block_does_not_list_it_as_an_origin(self):
        year = _declare_years(self._engine())[2024]

        assert year["released_origins"] == [(2023, Decimal("5000"))]

    def test_the_trail_has_no_row_for_it(self):
        rows = ReportRenderer(self._engine())._deferral_trail_context(max_year=2025)[
            "deferral_trail_rows"
        ]

        assert [r["origin_year"] for r in rows] == [2023]
        assert rows[0]["integrated_years"] == [2024]


def _filed_year_engine(declared_net: str = "-5000"):
    """2023 was filed deducting a €5,000 loss that Art. 33.5.f deferred.

    The recalculation gives 0 for 2023; the return said ``declared_net``. The
    later release of that loss is renounced, as the taxpayer chose not to amend.
    """
    engine = _released_deferral_engine()
    engine.closed_years = {
        2023: {"net_gain_loss": Decimal(declared_net), "blocked_losses": Decimal("0")}
    }
    engine.apply_closed_year_forfeits()
    return engine


class TestFiledYearsAreSetAgainstTheRecalculation:
    """A filed year can differ from what the engine now computes for it.

    The report used both figures — the recalculated saldo in one table, the
    declared one behind the savings base — and said so nowhere. A reviewer who
    holds the filed return finds the gap on their own; the report has to state
    it, and say how much of it is the two-month rule.
    """

    def _rows(self, engine, max_year=2025):
        return ReportRenderer(engine)._closed_years_context(max_year=max_year)["closed_year_rows"]

    def test_a_filed_year_shows_both_figures_and_the_gap(self):
        (row,) = self._rows(_filed_year_engine())

        assert row["year"] == 2023
        assert row["declared"] == Decimal("-5000")
        assert row["recomputed"] == Decimal("0")
        assert row["difference"] == Decimal("5000")

    def test_the_part_due_to_the_two_month_rule_is_separated(self):
        (row,) = self._rows(_filed_year_engine(declared_net="-5010"))

        assert row["difference"] == Decimal("5010")
        assert row["deferral_part"] == Decimal("5000")
        assert row["other"] == Decimal("10")

    def test_a_year_filed_as_recalculated_is_listed_with_no_gap(self):
        engine = _released_deferral_engine()
        engine.closed_years = {
            2023: {"net_gain_loss": Decimal("0"), "blocked_losses": Decimal("-5000")}
        }
        (row,) = self._rows(engine)

        assert (row["difference"], row["deferral_part"], row["other"]) == (0, 0, 0)

    def test_a_year_outside_the_report_window_is_left_out(self):
        assert self._rows(_filed_year_engine(), max_year=2022) == []

    def test_the_section_is_printed(self):
        html = ReportRenderer(_filed_year_engine()).generate_html_content(lang="es", max_year=2025)
        section = _section(html, "<h2>Ejercicios ya Presentados")

        assert "-5.000,00\xa0€" in section
        assert "5.000,00\xa0€" in section
        assert "art. 33.5.f" in section

    def test_english_has_its_own_wording(self):
        html = ReportRenderer(_filed_year_engine()).generate_html_content(lang="en", max_year=2025)

        assert "<h2>Years Already Filed: Declared versus Recomputed" in html

    def test_the_guide_points_at_it(self):
        html = ReportRenderer(_filed_year_engine()).generate_html_content(lang="es", max_year=2025)
        guide = html[html.index("Cómo leer este informe") : html.index("<h2>Metodología")]

        assert "Ejercicios ya Presentados" in guide

    def test_a_report_with_no_filed_years_has_no_such_section(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="es", max_year=2025
        )

        assert "Ejercicios ya Presentados" not in html

    def test_the_years_block_names_the_declared_saldo_its_base_starts_from(self):
        html = ReportRenderer(_filed_year_engine()).generate_html_content(lang="es", max_year=2025)
        block = html[html.index("Ejercicio 2023") :]
        block = block[: block.index("</table>")]

        assert "Saldo declarado en la autoliquidación presentada" in block
        assert "-5.000,00\xa0€" in block

    def test_a_year_filed_as_recalculated_needs_no_such_line(self):
        engine = _released_deferral_engine()
        engine.closed_years = {
            2023: {"net_gain_loss": Decimal("0"), "blocked_losses": Decimal("-5000")}
        }
        html = ReportRenderer(engine).generate_html_content(lang="es", max_year=2025)

        assert "Saldo declarado en la autoliquidación presentada" not in html


class TestARenunciaShowsTheYearThatBoreIt:
    """A renounced loss has to be visible in the year whose base it did not reduce.

    "Renounced" on its own is a claim. The year that would have integrated the
    loss, printed with the amount it gave up, is what lets a reviewer check that
    the loss deducted early was not deducted again.
    """

    def test_the_trail_names_the_year_that_would_have_integrated_it(self):
        (row,) = ReportRenderer(_filed_year_engine())._deferral_trail_context(max_year=2025)[
            "deferral_trail_rows"
        ]

        assert row["forfeited_years"] == [(2024, Decimal("5000"))]

    def test_the_trail_prints_that_year(self):
        html = ReportRenderer(_filed_year_engine()).generate_html_content(lang="es", max_year=2025)
        section = _section(html, "<h2>Origen y Destino de las Pérdidas Diferidas")

        assert "Ejercicio que la habría integrado" in section
        assert "2024" in section

    def test_the_year_that_bore_it_says_so_in_its_block(self):
        years = _declare_years_with_closed(_filed_year_engine())

        assert years[2024]["forfeited"] == Decimal("5000")
        assert years[2024]["forfeited_origins"] == [2023]
        assert years[2023]["forfeited"] == Decimal("0")

    def test_the_block_prints_it_as_not_subtracted(self):
        html = ReportRenderer(_filed_year_engine()).generate_html_content(lang="es", max_year=2025)
        block = html[html.index("Ejercicio 2024") :]
        block = block[: block.index("</table>")]

        assert "No se restan" in block
        assert "5.000,00\xa0€" in block
        assert "2023" in block

    def test_english_prints_it_too(self):
        html = ReportRenderer(_filed_year_engine()).generate_html_content(lang="en", max_year=2025)
        block = html[html.index("Tax Year 2024") :]
        block = block[: block.index("</table>")]

        assert "Not subtracted" in block

    def test_no_such_line_without_a_renuncia(self):
        html = ReportRenderer(_released_deferral_engine()).generate_html_content(
            lang="es", max_year=2025
        )

        assert "No se restan" not in html
        assert "Ejercicio que la habría integrado" not in html


def _declare_years_with_closed(engine, max_year=2025):
    renderer = ReportRenderer(engine)
    rows = renderer._transmisiones_context(max_year=max_year)["transm_rows"]
    loss_ctx = renderer._loss_context(None, None, max_year=max_year)
    years = renderer._hacienda_summary_context(rows, loss_ctx, None, None, max_year=max_year)
    return {y["year"]: y for y in years["hacienda_years"]}
