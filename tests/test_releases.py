import io
import unittest
from datetime import date

from pypdf import PdfReader

from oracle.releases import parse_bls, parse_claims, parse_eia_table, parse_fomc, parse_pce, parse_wasde
from tests.fixtures import raw, text


class HistoricalReleaseTests(unittest.TestCase):
    def test_june_2026_cpi_reads_mom_and_rejects_stale_publication(self):
        html = """<PRE>8:30 a.m. (ET) Wednesday, June 10, 2026
        The Consumer Price Index for All Urban Consumers (CPI-U) increased 0.5 percent on a seasonally adjusted basis in May,
        after rising 0.6 percent in April. Over the last 12 months, the all items index increased 4.2 percent.
        The index for all items less food and energy rose 0.2 percent in May.</PRE>"""
        url = "https://www.bls.gov/news.release/archives/cpi_06102026.htm"
        release = parse_bls(html, "cpi", url, date(2026, 6, 10))
        self.assertEqual(release.actual, {"headline_mom_pct": 0.5, "core_mom_pct": 0.2})
        self.assertEqual(release.previous, {"headline_mom_pct": 0.6})
        self.assertIsNone(parse_bls(html, "cpi", url, date(2026, 7, 10)))

    def test_dol_november_19_2026_keeps_original_and_revised_claims(self):
        text = """8:30 A.M. (Eastern) Thursday, November 19, 2026
        The advance figure for seasonally adjusted initial claims was 203,000, an increase of 1,000
        from the previous week's revised level. The previous week's level was revised up by 2,000
        from 200,000 to 202,000. The 4-week moving average was 197,750."""
        release = parse_claims(text, date(2026, 11, 19))
        self.assertEqual(release.actual, {"claims": 203000})
        self.assertEqual(release.previous, {"claims": 200000})
        self.assertEqual(release.revised, {"claims": 202000})

    def test_eia_november_18_2026_uses_commercial_stocks_and_exact_period(self):
        text = """STUB_1,11/13/26,11/6/26,Difference
Crude Oil,694.158,693.952,0.206
Commercial (Excluding SPR),417.797,414.417,3.380
Total Motor Gasoline,215.949,210.757,5.193
Distillate Fuel Oil,104.901,103.330,1.571"""
        self.assertEqual(parse_eia_table(text, date(2026, 11, 13)),
                         {"crude_mb": 3.38, "gasoline_mb": 5.193, "distillates_mb": 1.571})
        self.assertEqual(parse_eia_table(text, date(2026, 11, 20)), {})

    def test_fomc_rate_with_fractions_and_range(self):
        html = "The Committee decided to maintain the target range for the federal funds rate at 3-3/4 to 4 percent."
        release = parse_fomc(html, "https://federalreserve.gov")
        self.assertEqual(release.actual, {"upper_pct": 4, "lower_pct": 3.75})
        self.assertEqual(release.previous, {"upper_pct": 4})

    def test_pce_october_29_2026_reads_monthly_table(self):
        html = """EMBARGOED UNTIL RELEASE AT 8:30 a.m. EDT, Thursday, October 29, 2026
        Personal Income and Related Measures [Percent change from preceding month]
        August September PCE price index 0.3 0.5 PCE price index excluding food and energy 0.3 0.3"""
        release = parse_pce(html, date(2026, 10, 29), "https://bea.gov")
        self.assertEqual(release.actual, {"headline_mom_pct": 0.5, "core_mom_pct": 0.3})

    def test_wasde_uses_prior_projection_for_same_marketing_year(self):
        xml = """<Report><Report Report_Month="November 2026"
            sub_report_title="U.S. Wheat Supply and Use 1/">
            <attribute1 attribute1="Ending Stocks">
              <year market_year1="2026/27 Proj."><months><month forecast_month1="Oct">
                <Cell cell_value1="740"/></month></months></year>
              <year market_year1="2026/27 Proj."><months><month forecast_month1="Nov">
                <Cell cell_value1="743"/></month></months></year>
            </attribute1></Report></Report>"""
        release = parse_wasde(xml, date(2026, 11, 10), "https://usda.gov")
        self.assertEqual(release.actual, {"Wheat": 743})
        self.assertEqual(release.previous, {"Wheat": 740})
        self.assertIsNone(parse_wasde(xml, date(2026, 12, 10), "https://usda.gov"))


class OfficialReleaseFixtureTests(unittest.TestCase):
    """Real releases downloaded from the agencies on 2026-11-21."""

    def test_cpi_october_2026(self):
        release = parse_bls(text("bls_cpi_2026-11-10.txt"), "cpi", "u", date(2026, 11, 10))
        self.assertEqual(release.actual, {"headline_mom_pct": 0.4, "core_mom_pct": 0.3})
        self.assertEqual(release.previous, {"headline_mom_pct": 0.6})

    def test_ppi_october_2026(self):
        release = parse_bls(text("bls_ppi_2026-11-13.txt"), "ppi", "u", date(2026, 11, 13))
        self.assertEqual(release.actual["headline_mom_pct"], 0.3)

    def test_employment_october_2026_with_revisions_and_unemployment(self):
        release = parse_bls(text("bls_empsit_2026-11-06.txt"), "nfp", "u", date(2026, 11, 6))
        self.assertEqual(release.actual["payrolls"], 165000)
        self.assertIn("unemployment_pct", release.actual)
        self.assertEqual(release.revised["payrolls"], 60000)

    def test_claims_november_19_2026_from_official_pdf(self):
        page = PdfReader(io.BytesIO(raw("dol_claims_2026-11-19.pdf"))).pages[0].extract_text()
        release = parse_claims(page, date(2026, 11, 19))
        self.assertEqual((release.actual, release.previous, release.revised),
                         ({"claims": 203000}, {"claims": 200000}, {"claims": 202000}))
        self.assertIsNone(parse_claims(page, date(2026, 11, 25)))

    def test_eia_fomc_pce_wasde(self):
        self.assertEqual(parse_eia_table(text("eia_table4_2026-11-18.csv"), date(2026, 11, 13)),
                         {"crude_mb": 3.38, "gasoline_mb": 5.193, "distillates_mb": 1.571})
        self.assertEqual(parse_fomc(text("fomc_2026-10-28.txt"), "u").actual, {"upper_pct": 4.0, "lower_pct": 3.75})
        self.assertEqual(parse_pce(text("bea_pce_2026-10-29.txt"), date(2026, 10, 29), "u").actual,
                         {"headline_mom_pct": 0.5, "core_mom_pct": 0.3})
        wasde = parse_wasde(raw("wasde_2026-11.xml"), date(2026, 11, 10), "u")
        self.assertEqual(wasde.actual, {"Wheat": 743, "Corn": 1758, "Soybeans": 300})
        self.assertEqual(wasde.previous, {"Wheat": 740, "Corn": 1849, "Soybeans": 315})


class StaleReleasePageTests(unittest.TestCase):
    """Il 4 dicembre 2026 BLS era ancora sulla pagina di ottobre, che cita il 4 dicembre in fondo."""

    def test_october_page_is_not_accepted_on_december_release_day(self):
        self.assertIsNone(parse_bls(text("bls_empsit_2026-11-06.txt"), "nfp", "u", date(2026, 12, 4)))

    def test_december_release_must_name_november(self):
        html = """<PRE>Transmission of material in this news release is embargoed until USDL-26-1700 8:30 a.m. (ET) Friday, December 4, 2026
        THE EMPLOYMENT SITUATION - NOVEMBER 2026
        Total nonfarm payroll employment rose by 92,000 in November, and the unemployment rate changed little at 4.2 percent.</PRE>"""
        release = parse_bls(html, "nfp", "u", date(2026, 12, 4))
        self.assertEqual(release.actual["payrolls"], 92000)

    def test_december_embargo_on_october_headline_is_rejected(self):
        page = text("bls_empsit_2026-11-06.txt").replace("Friday, November 6, 2026", "Friday, December 4, 2026")
        self.assertIn("Friday, December 4, 2026", page)
        self.assertIsNone(parse_bls(page, "nfp", "u", date(2026, 12, 4)))

    def test_ppi_october_page_with_november_2022_mention_is_rejected(self):
        page = text("bls_ppi_2026-11-13.txt").replace("Friday, November 13, 2026", "Friday, December 11, 2026")
        self.assertIn("Friday, December 11, 2026", page)
        self.assertIsNone(parse_bls(page, "ppi", "u", date(2026, 12, 11)))


class FredPayrollsFallbackTests(unittest.TestCase):
    """FRED ha il dato di novembre il 4 dicembre 2026 (valori in migliaia, letti da fredgraph.csv)."""

    CSV = """observation_date,PAYEMS
2026-08-01,159068
2026-09-01,159071
2026-10-01,159215
2026-11-01,159209
"""

    def test_november_change_from_level_difference(self):
        from oracle.releases import parse_fred_payems
        release = parse_fred_payems(self.CSV, date(2026, 12, 4))
        self.assertEqual(release.actual, {"payrolls": -6000})
        self.assertEqual(release.previous, {"payrolls": 144000})

    def test_no_november_observation_yet(self):
        from oracle.releases import parse_fred_payems
        self.assertIsNone(parse_fred_payems(self.CSV.replace("2026-11-01,159209\n", ""), date(2026, 12, 4)))

    def test_missing_value_is_skipped(self):
        from oracle.releases import parse_fred_payems
        csv = self.CSV.replace("2026-10-01,159215", "2026-10-01,.")
        self.assertIsNone(parse_fred_payems(csv, date(2026, 12, 4)))


class AlfredVintageTests(unittest.TestCase):
    """Riserva alla data di uscita (ALFRED, vintage_date): ottobre 2026 come pubblicato il 6 novembre."""

    CSV_NOV_6 = """observation_date,PAYEMS_20261106
2026-08-01,159068
2026-09-01,159128
2026-10-01,159293
"""

    def test_october_release_day_vintage_matches_bls_first_print(self):
        from oracle.releases import parse_fred_payems
        release = parse_fred_payems(self.CSV_NOV_6, date(2026, 11, 6))
        self.assertEqual(release.actual, {"payrolls": 165000})   # BLS 6 nov: +165.000 per ottobre
        self.assertEqual(release.previous, {"payrolls": 60000})  # BLS 6 nov: +60.000 per settembre

    def test_fallback_request_pins_the_release_day(self):
        from unittest.mock import patch
        from oracle import releases
        with patch("oracle.releases.download") as download:
            download.return_value.text = self.CSV_NOV_6
            releases._fred("PAYEMS", date(2026, 11, 6))
        url = download.call_args[0][0]
        self.assertTrue(url.startswith("https://alfred.stlouisfed.org/graph/alfredgraph.csv?id=PAYEMS"))
        self.assertIn("vintage_date=2026-11-06", url)

    def test_no_fallback_to_revised_fred_when_alfred_fails(self):
        from unittest.mock import patch
        from oracle import releases
        event = {"id": "e1", "event": "Employment Situation", "date_utc": "2026-11-06T13:30:00+00:00"}
        with patch("oracle.releases._primary_release", return_value=None), \
                patch("oracle.releases.download", side_effect=OSError("alfred down")):
            self.assertIsNone(releases.fetch_release(event))
        with patch("oracle.releases._primary_release", return_value=None), \
                patch("oracle.releases.download") as download:
            download.return_value.text = self.CSV_NOV_6
            self.assertIsNotNone(releases.fetch_release(event))  # controllo: con ALFRED la riserva esce


class NovemberFlatPayrollsTests(unittest.TestCase):
    """Rapporto di novembre 2026 (4 dicembre): «was essentially unchanged in November (-6,000)»."""

    PAGE = """Transmission of material in this news release is embargoed until USDL-26-1747
    8:30 a.m. (ET) Friday, December 4, 2026
    THE EMPLOYMENT SITUATION - NOVEMBER 2026
    Total nonfarm payroll employment was essentially unchanged in November (-6,000), and the unemployment rate changed little at 4.0 percent, the U.S. Bureau of Labor Statistics reported today.
    The change in total nonfarm payroll employment for September was revised down by 57,000, from +60,000 to +3,000, and the change for October was revised down by 21,000, from +165,000 to +144,000."""

    def test_flat_wording_reads_november_change_and_unemployment(self):
        release = parse_bls(self.PAGE, "nfp", "u", date(2026, 12, 4))
        self.assertEqual(release.actual, {"payrolls": -6000, "unemployment_pct": 4.0})

    def test_flat_wording_for_a_different_month_is_rejected(self):
        self.assertIsNone(parse_bls(self.PAGE, "nfp", "u", date(2027, 1, 8)))


class FredBackupTests(unittest.TestCase):
    """Riserve FRED: i valori sono quelli letti da fredgraph.csv, confrontati con i fixture ufficiali."""

    def _mom(self, csv, day):
        from oracle.releases import _fred_rows, _mom_pct, _reference_rows
        return _mom_pct(_reference_rows(_fred_rows(csv), day))

    def test_cpi_october_matches_official_headline_and_previous(self):
        csv = "observation_date,CPIAUCSL\n2026-08-01,334.131\n2026-09-01,336.298\n2026-10-01,337.476\n"
        self.assertEqual(self._mom(csv, date(2026, 11, 10)), (0.4, 0.6))  # fixture: 0.4, prima 0.6

    def test_cpi_core_october_matches_official(self):
        csv = "observation_date,CPILFESL\n2026-08-01,337.765\n2026-09-01,338.896\n2026-10-01,339.900\n"
        self.assertEqual(self._mom(csv, date(2026, 11, 10))[0], 0.3)  # fixture: 0.3

    def test_ppi_october_matches_official_headline(self):
        csv = "observation_date,PPIFIS\n2026-08-01,157.482\n2026-09-01,159.699\n2026-10-01,160.254\n"
        self.assertEqual(self._mom(csv, date(2026, 11, 13))[0], 0.3)  # fixture: 0.3

    def test_pce_september_matches_official_headline_and_core(self):
        pce = "observation_date,PCEPI\n2026-07-01,131.185\n2026-08-01,131.625\n2026-09-01,132.283\n"
        core = "observation_date,PCEPILFE\n2026-07-01,130.148\n2026-08-01,130.505\n2026-09-01,130.929\n"
        self.assertEqual(self._mom(pce, date(2026, 10, 29))[0], 0.5)   # fixture: 0.5
        self.assertEqual(self._mom(core, date(2026, 10, 29))[0], 0.3)  # fixture: 0.3

    def test_rounding_is_half_up_like_bls(self):
        from oracle.releases import _round1
        self.assertEqual(_round1(0.35), 0.4)
        self.assertEqual(_round1(0.3499), 0.3)

    def test_claims_week_before_release_day(self):
        from oracle.releases import parse_fred_claims
        csv = "observation_date,ICSA\n2026-11-07,202000\n2026-11-14,203000\n"
        release = parse_fred_claims(csv, date(2026, 11, 19))
        self.assertEqual((release.actual, release.previous), ({"claims": 203000}, {"claims": 202000}))

    def test_claims_stale_week_is_rejected(self):
        from oracle.releases import parse_fred_claims
        csv = "observation_date,ICSA\n2026-11-07,202000\n2026-11-14,203000\n"
        self.assertIsNone(parse_fred_claims(csv, date(2026, 11, 26)))

    def test_no_backup_for_kinds_without_a_fred_series(self):
        from oracle.releases import _backup_release
        self.assertIsNone(_backup_release("fomc", date(2026, 12, 4), {}))
        self.assertIsNone(_backup_release("wasde", date(2026, 12, 4), {}))


class EiaBackupTests(unittest.TestCase):
    """Pagina dati EIA (stesso ente della tabella WPSR), fotografata il giorno della pubblicazione."""

    def snapshot_until(self, last_week):
        html = text("eia_dnav_crude_2026-11.html")
        if last_week == "11/13":
            return html.split("<td class='B5'>11/20")[0] + "</tr></table>"
        return html

    def test_crude_change_matches_official_difference(self):
        from oracle.releases import parse_eia_dnav
        self.assertEqual(parse_eia_dnav(self.snapshot_until("11/13"), date(2026, 11, 13)), 3.38)  # fixture: 3.380

    def test_week_not_yet_published_is_not_used(self):
        from oracle.releases import parse_eia_dnav
        self.assertIsNone(parse_eia_dnav(self.snapshot_until("11/13"), date(2026, 11, 20)))

    def test_newer_week_on_the_page_is_not_mistaken_for_the_release(self):
        from oracle.releases import parse_eia_dnav
        self.assertIsNone(parse_eia_dnav(self.snapshot_until("full"), date(2026, 11, 13)))


class FomcDecisionTextTests(unittest.TestCase):
    URL = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm"

    def test_december_2026_raise_is_read_from_the_statement(self):
        release = parse_fomc(text("fomc_2026-12-09.txt"), self.URL)
        self.assertEqual(release.actual, {"upper_pct": 4.25, "lower_pct": 4.0})

    def test_page_without_decision_text_is_logged_and_waits(self):
        from unittest import mock
        from oracle.releases import _primary_release
        event = {"id": "FED:FOMC:2026-12-09", "event": "FOMC policy decision / statement (scheduled meeting day 2)",
                 "date_utc": "2026-12-09T19:00:00+00:00", "url": self.URL}
        blocked = "<html><head><title>Access Denied</title></head><body>Request blocked</body></html>"
        with mock.patch("oracle.releases.download", return_value=mock.Mock(content=blocked.encode("utf-8"))):
            with self.assertLogs(level="INFO") as logs:
                self.assertIsNone(_primary_release(event))
        joined = "\n".join(logs.output)
        self.assertIn("fomc page without decision text", joined)
        self.assertIn("Access Denied", joined)
        self.assertIn(f"len={len(blocked)}", joined)


class FomcEncodingTests(unittest.TestCase):
    URL = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm"

    class _Response:
        def __init__(self, body):
            self.content = body

    def _body(self):
        # Il comunicato usa uno spazio stretto (U+202F) tra «1/4» e «percentage point».
        return text("fomc_2026-12-09.txt").replace("1/4 percentage", "1/4 percentage").encode("utf-8")

    def test_utf8_body_with_narrow_space_is_read(self):
        from oracle.releases import _fomc_html
        release = parse_fomc(_fomc_html(self._Response(self._body())), self.URL)
        self.assertEqual(release.actual, {"upper_pct": 4.25, "lower_pct": 4.0})

    def test_latin1_decoding_loses_the_decision_text(self):
        # È il difetto che ha fatto attendere il bot: decodificare come ISO-8859-1 rompe la frase.
        latin1 = self._body().decode("iso-8859-1")
        self.assertIsNone(parse_fomc(latin1, self.URL))
