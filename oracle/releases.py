"""Read event-dated values from the issuing agencies."""
import csv
import io
import logging
import re
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from fractions import Fraction
from xml.etree import ElementTree

from pypdf import PdfReader

from . import net
from .calendar import ET, _html_text
from .models import Release, event_kind

BLS_SERIES = {"cpi": "cpi", "ppi": "ppi", "nfp": "empsit"}
EIA_TABLE = "https://ir.eia.gov/wpsr/table4.csv"
DOL_PDF = "https://www.dol.gov/ui/data.pdf"
FRED_TARGET = "https://fred.stlouisfed.org/graph/fredgraph.csv?id=DFEDTARU"
FRED_PAYEMS = "https://alfred.stlouisfed.org/series?seid=PAYEMS"
FRED_ICSA = "https://alfred.stlouisfed.org/series?seid=ICSA"
# Serie FRED per le uscite con variazione mensile: titolo e «core» (None se non c'è).
FRED_INDEXES = {"cpi": ("CPIAUCSL", "CPILFESL"), "ppi": ("PPIFIS", None), "pce": ("PCEPI", "PCEPILFE")}
# Pagina dati EIA (stesso ente della tabella WPSR): riserva per le scorte settimanali.
EIA_DNAV = "https://www.eia.gov/dnav/pet/hist/LeafHandler.ashx?n=PET&s={series}&f=W"
EIA_BACKUP = {"crude_mb": "WCESTUS1", "gasoline_mb": "WGTSTUS1", "distillates_mb": "WDISTUS1"}
WASDE_URL = "https://www.usda.gov/oce/commodity/wasde/wasde{edition}.xml"
MONTH = r"[A-Z][a-z]+"
MOVE = r"(increased|rose|rising|up|decreased|declined|fell|falling|down)"
NUMBER = r"([+-]?\d[\d,]*(?:\.\d+)?)"


def download(url):
    return net.get(url, timeout=10)


def _number(text):
    return float(text.replace(",", ""))


def _signed(verb, value):
    return (-1 if verb in {"decreased", "declined", "fell", "falling", "down"} else 1) * abs(_number(value))


def _dated(text, day):
    # La data di pubblicazione sta nella riga di embargo, in cima. Una pagina vecchia può
    # citare la data del giorno più in basso («prossima pubblicazione»): non deve bastare.
    head = text[:600]
    return bool(re.search(rf"\(ET\)|\(Eastern\)", head, re.I) and re.search(
        rf"{day:%B}\s+0?{day.day},\s+{day.year}", head, re.I))


def _stale(kind, reference):
    logging.info("[RELEASE] %s: la pagina non è ancora quella di %s, riprovo", kind, reference)
    return None


def _headline_month(text, start):
    """Mese di riferimento della frase del titolo, es. «rose 0.3 percent in October»."""
    found = re.search(rf"\bin ({MONTH})\b", text[start:start + 90])
    return found[1] if found else None


def parse_bls(html, kind, url, day):
    # BLS puts the embargo, headline and text in the first PRE block.
    pre = re.search(r"<pre\b[^>]*>(.*?)</pre>", html, re.I | re.S)
    text = _html_text(pre.group(1) if pre else html)
    if not _dated(text, day):
        return None
    # BLS pubblica il mese precedente: una pagina ancora vecchia lo rivela dal titolo.
    reference = f"{day.replace(day=1) - timedelta(days=1):%B}"
    if kind == "nfp":
        move = re.search(rf"Total nonfarm payroll employment {MOVE} (?:by )?{NUMBER} in {MONTH}", text, re.I)
        if move is not None:
            payrolls = _signed(move[1].lower(), move[2])
            headline_month = move[0].split()[-1]
        else:
            move = re.search(
                rf"Total nonfarm payroll employment changed little \(({NUMBER[1:-1]})\) in {MONTH}", text, re.I
            )
            if move is not None:
                payrolls = _number(move[1])
                headline_month = move[0].split()[-1]
            else:
                # «was essentially unchanged in November (-6,000)»: qui il mese viene prima del numero.
                flat = re.search(
                    rf"Total nonfarm payroll employment (?:was )?essentially unchanged in ({MONTH}) \(({NUMBER[1:-1]})\)",
                    text, re.I,
                )
                if flat is None:
                    return None
                payrolls = _number(flat[2])
                headline_month = flat[1]
        if headline_month != reference:
            return _stale(kind, reference)
        previous, revised = {}, {}
        updates = re.findall(rf"change (?:in total nonfarm payroll employment )?for ({MONTH}) was revised (?:up|down) by [\d,]+, from {NUMBER} to {NUMBER}", text)
        if updates:
            month, old, new = updates[-1]
            previous["payrolls"], revised["payrolls"] = _number(old), _number(new)
            for older_month, older_old, older_new in updates[:-1]:
                key = f"payrolls_{older_month.lower()}"
                previous[key], revised[key] = _number(older_old), _number(older_new)
        actual = {"payrolls": payrolls}
        unemployment = re.search(r"the unemployment rate\b[^.%]{0,60}?\b(\d+\.\d) percent", text, re.I)
        if unemployment:
            actual["unemployment_pct"] = _number(unemployment[1])
        return Release(actual, url, previous, revised)

    prefix = (r"Consumer Price Index for All Urban Consumers \(CPI-U\)" if kind == "cpi"
              else r"Producer Price Index for final demand")
    match = re.search(rf"{prefix} {MOVE} {NUMBER} percent", text, re.I)
    zero = re.search(rf"{prefix} (?:was unchanged|was flat|held steady)", text, re.I)
    if not match and not zero:
        return None
    end = (match or zero).end()
    if _headline_month(text, end) != reference:
        return _stale(kind, reference)
    previous = re.search(rf"after {MOVE} {NUMBER} percent", text[end:end + 110])
    values = {"headline_mom_pct": _signed(match[1].lower(), match[2]) if match else 0.0}
    core_prefix = "index for all items less food and energy" if kind == "cpi" else "index for final demand less foods, energy, and trade services"
    core = re.search(rf"{core_prefix} {MOVE} {NUMBER} percent in {MONTH}", text[:4200], re.I)
    if core:
        values["core_mom_pct"] = _signed(core[1].lower(), core[2])
    prior = {"headline_mom_pct": _signed(previous[1], previous[2])} if previous else {}
    return Release(values, url, prior)


def parse_eia_table(content, period):
    rows = csv.reader(io.StringIO(content))
    header = next(rows, [])
    if len(header) < 4 or header[0] != "STUB_1" or header[3] != "Difference":
        return {}
    if datetime.strptime(header[1], "%m/%d/%y").date() != period:
        return {}
    keys = {"Commercial (Excluding SPR)": "crude_mb", "Total Motor Gasoline": "gasoline_mb",
            "Distillate Fuel Oil": "distillates_mb"}
    return {keys[row[0]]: _number(row[3]) for row in rows
            if len(row) >= 4 and row[0] in keys and re.fullmatch(r"[+-]?\d+(?:\.\d+)?", row[3])}


def _eia(event, day, preliminary):
    """Table 4 of the WPSR is published at release time and carries the weekly change."""
    if preliminary:
        return None
    actual = parse_eia_table(download(EIA_TABLE).text, date.fromisoformat(event["period"]))
    return Release(actual, EIA_TABLE) if actual else None


def parse_claims(text, day):
    text = " ".join(text.split())
    if not _dated(text, day):
        return None
    section = text.split("The 4-week moving average", 1)[0]
    actual = re.search(rf"seasonally adjusted initial claims was {NUMBER}", section)
    if not actual:
        return None
    revision = re.search(rf"previous week's level was revised (?:up|down) by [\d,]+ from {NUMBER} to {NUMBER}", section)
    previous, revised = {}, {}
    if revision:
        previous["claims"], revised["claims"] = _number(revision[1]), _number(revision[2])
    else:
        change = re.search(rf"an? (increase|decrease) of {NUMBER} from the previous week's (?:unrevised )?level", section)
        if change:
            previous["claims"] = _number(actual[1]) - (-1 if change[1] == "decrease" else 1) * _number(change[2])
        elif "unchanged from the previous week's" in section:
            previous["claims"] = _number(actual[1])
    return Release({"claims": _number(actual[1])}, DOL_PDF, previous, revised)


def _rate(text):
    whole, separator, fraction = text.partition("-")
    return float(Fraction(whole) + (Fraction(fraction) if separator else 0))


def parse_fomc(html, url):
    text = _html_text(html)
    rate = r"(\d+(?:-\d+/\d+|\.\d+|/\d+)?)"
    match = re.search(
        rf"target range for the federal funds rate (?:by {rate} percentage point[s]? )?(?:at|to) {rate} to {rate} percent",
        text, re.I,
    )
    if not match:
        return None
    previous = {"upper_pct": _rate(match[3])} if re.search(
        r"maintain the target range for the federal funds rate", text, re.I) else {}
    return Release({"upper_pct": _rate(match[3]), "lower_pct": _rate(match[2])}, url, previous,
                   notes=text[text.find("The Committee decided"):][:900])


def _fomc_html(response):
    """La Fed non dichiara il charset: requests lo leggerebbe come ISO-8859-1 e lo spazio stretto
    (U+202F) tra «1/4» e «percentage point» diventerebbe caratteri sbagliati. Il comunicato è UTF-8."""
    return response.content.decode("utf-8", errors="replace")


def _fomc_page_summary(page):
    """Riassunto breve di una pagina Fed senza il testo atteso, per capire cosa è arrivato davvero."""
    title = re.search(r"<title>(.*?)</title>", page, re.I | re.S)
    preview = " ".join(_html_text(page).split())[:160]
    return f"len={len(page)} title={(title.group(1).strip()[:80] if title else '-')!r} text={preview!r}"


def _fed_prior(day):
    csv = download(f"{FRED_TARGET}&cosd={day - timedelta(days=7)}&coed={day - timedelta(days=1)}").text
    rows = [row.split(",") for row in csv.splitlines()[1:]]
    for stamp, value in reversed(rows):
        if value not in {"", "."} and date.fromisoformat(stamp) < day:
            return {"upper_pct": _number(value)}
    return {}


def parse_wasde(content, day, url):
    root = ElementTree.fromstring(content)
    keys = {
        "U.S. Wheat Supply and Use": ("Wheat", 1),
        "U.S. Feed Grain and Corn Supply and Use": ("Corn", 2),
        "U.S. Soybeans and Products Supply and Use": ("Soybeans", 4),
    }
    actual, previous, periods = {}, {}, {}
    prior_period = (day.replace(day=1) - timedelta(days=1)).strftime("%b").lower()
    for report in root.iter("Report"):
        title = report.get("sub_report_title", "")
        if report.get("Report_Month") != day.strftime("%B %Y"):
            continue
        for label, (asset, number) in keys.items():
            if not title.startswith(label):
                continue
            for row in report.iter(f"attribute{number}"):
                if row.get(f"attribute{number}", "").lower() != "ending stocks":
                    continue
                by_period = {}
                for year in row.iter():
                    period = year.get(f"market_year{number}", "")
                    if "Proj." not in period:
                        continue
                    values = by_period.setdefault(period, {})
                    for month in year:
                        for group in month:
                            name = group.get(f"forecast_month{number}", "")[:3].lower()
                            cell = group.find("Cell")
                            value = cell.get(f"cell_value{number}", "") if cell is not None else ""
                            if re.fullmatch(r"[\d,]+(?:\.\d+)?", value):
                                values[name] = _number(value)
                for period, values in by_period.items():
                    current = values.get(day.strftime("%b").lower())
                    if current is not None:
                        actual[asset] = current
                        periods[asset] = period.split()[0]
                        if prior_period in values:
                            previous[asset] = values[prior_period]
    return Release(actual, url, previous, periods=periods) if actual else None


def parse_pce(html, day, url):
    text = _html_text(html)
    if not re.search(rf"EMBARGOED UNTIL RELEASE AT [^,]+, \w+, {day:%B} 0?{day.day}, {day.year}", text):
        return None
    table = text.partition("[Percent change from preceding month]")[2][:900]
    headline = re.search(rf"PCE price index {NUMBER} {NUMBER} PCE price index excluding food and energy {NUMBER} {NUMBER}", table)
    if headline:
        previous = {"headline_mom_pct": _number(headline[1]), "core_mom_pct": _number(headline[3])}
        return Release({"headline_mom_pct": _number(headline[2]), "core_mom_pct": _number(headline[4])},
                       url, previous)
    return None


def _fred(series, day):
    """Serie come l'ha pubblicata FRED il giorno dell'uscita (ALFRED), non la versione revisionata di oggi.

    Il BLS rivede il mese precedente a ogni uscita: la riserva deve riportare la stessa cifra del titolo.
    """
    return download(f"https://alfred.stlouisfed.org/graph/alfredgraph.csv?id={series}"
                    f"&vintage_date={day.isoformat()}&cosd={day - timedelta(days=400)}").text


def _fred_rows(content):
    """Osservazioni FRED (data, valore), senza i buchi («.» o vuoti)."""
    rows = []
    for line in content.splitlines()[1:]:
        if "," not in line:
            continue
        stamp, value = line.split(",", 1)
        if value not in {"", "."}:
            rows.append((date.fromisoformat(stamp), _number(value)))
    return rows


def _reference_rows(rows, day):
    """Ultime tre osservazioni mensili consecutive; l'ultima deve essere del mese di riferimento."""
    reference = day.replace(day=1) - timedelta(days=1)
    if len(rows) < 3 or (rows[-1][0].year, rows[-1][0].month) != (reference.year, reference.month):
        return None
    last = rows[-3:]
    months = [stamp.year * 12 + stamp.month for stamp, _ in last]
    if months[1] - months[0] != 1 or months[2] - months[1] != 1:
        return None  # un mese mancante: le differenze non sarebbero del mese giusto
    return last


def _round1(value):
    return float(Decimal(str(value)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _mom_pct(rows):
    """Variazione % mensile dell'ultimo mese e di quello prima, arrotondata come BLS e BEA."""
    (_, first), (_, second), (_, third) = rows
    return _round1((third / second - 1) * 100), _round1((second / first - 1) * 100)


def parse_fred_payems(content, day):
    """Variazione degli occupati non agricoli (PAYEMS, in migliaia): livello del mese meno quello prima.

    Dati alla data di uscita (ALFRED): revisione del mese precedente inclusa, come nel titolo BLS.
    Vale solo se l'ultimo dato è del mese atteso.
    """
    rows = _reference_rows(_fred_rows(content), day)
    if rows is None:
        return None
    (_, before_previous), (_, previous_level), (_, last_level) = rows
    return Release({"payrolls": (last_level - previous_level) * 1000}, FRED_PAYEMS,
                   {"payrolls": (previous_level - before_previous) * 1000})


def parse_fred_claims(content, day):
    """Richieste iniziali (ICSA): l'ultima settimana finisce il sabato prima della pubblicazione."""
    rows = _fred_rows(content)
    if len(rows) < 2:
        return None
    (previous_day, previous), (last_day, last) = rows[-2:]
    if last_day.weekday() != 5 or not 0 < (day - last_day).days <= 7 or (last_day - previous_day).days != 7:
        return None
    return Release({"claims": last}, FRED_ICSA, {"claims": previous})


def parse_eia_dnav(html, period):
    """Pagina dati EIA (settimane per mese): variazione dell'ultima settimana, in milioni di barili.

    Vale solo se l'ultima settimana pubblicata è quella del periodo atteso.
    """
    weeks = []
    for block in re.finditer(r"<tr>\s*<td class='B6'>&nbsp;&nbsp;(\d{4})-\w{3}</td>(.*?)</tr>", html, re.S):
        year = int(block[1])
        for month, day, value in re.findall(
                r"<td class='B5'>(\d{2})/(\d{2})&nbsp;</td>\s*<td class='B3'>([\d,]+)&nbsp;", block[2]):
            weeks.append((date(year, int(month), int(day)), _number(value)))
    weeks.sort()
    if len(weeks) < 2 or weeks[-1][0] != period:
        return None
    return (weeks[-1][1] - weeks[-2][1]) / 1000


def _eia_backup(event, day):
    period = date.fromisoformat(event["period"])
    actual = {}
    for key, series in EIA_BACKUP.items():
        url = EIA_DNAV.format(series=series)
        value = parse_eia_dnav(download(url).text, period)
        if value is None:
            return None  # una serie mancante: meglio aspettare che un dato a metà
        actual[key] = value
    return Release(actual, EIA_DNAV.format(series="WCESTUS1"))


def _backup_release(kind, day, event):
    """Fonte di riserva, solo per le uscite che hanno una serie pubblica."""
    if kind == "eia":
        return _eia_backup(event, day)
    if kind == "nfp":
        return parse_fred_payems(_fred("PAYEMS", day), day)
    if kind == "claims":
        return parse_fred_claims(_fred("ICSA", day), day)
    if kind not in FRED_INDEXES:
        return None
    headline_id, core_id = FRED_INDEXES[kind]
    rows = _reference_rows(_fred_rows(_fred(headline_id, day)), day)
    if rows is None:
        return None
    current, prior = _mom_pct(rows)
    actual, previous = {"headline_mom_pct": current}, {"headline_mom_pct": prior}
    core_rows = _reference_rows(_fred_rows(_fred(core_id, day)), day) if core_id else None
    if core_rows is not None:
        actual["core_mom_pct"] = _mom_pct(core_rows)[0]
    return Release(actual, f"https://alfred.stlouisfed.org/series?seid={headline_id}", previous)


def _primary_release(event, preliminary=False):
    kind = event_kind(event["event"])
    day = datetime.fromisoformat(event["date_utc"]).astimezone(ET).date()
    try:
        if kind == "eia":
            return _eia(event, day, preliminary)
        if kind == "fomc":
            url = f"https://www.federalreserve.gov/newsevents/pressreleases/monetary{day:%Y%m%d}a.htm"
            if preliminary:
                return None
            page = _fomc_html(download(url))
            release = parse_fomc(page, url)
            if release is None:
                # Pagina letta ma senza il testo della decisione: lo registriamo, altrimenti sembra "non ancora uscito".
                logging.info("[RELEASE] id=%s fomc page without decision text: %s",
                             event["id"], _fomc_page_summary(page))
                return None
            if release and not release.previous:
                try:
                    release.previous = _fed_prior(day)
                except Exception:
                    pass
            return release
        if preliminary:
            return None
        if kind == "pce":
            return parse_pce(download(event["url"]).text, day, event["url"])
        if kind in BLS_SERIES:
            series = BLS_SERIES[kind]
            url = f"https://www.bls.gov/news.release/{series}.nr0.htm"
            return parse_bls(download(url).text, kind, url, day)
        if kind == "claims":
            pdf = PdfReader(io.BytesIO(download(DOL_PDF).content))
            return parse_claims(pdf.pages[0].extract_text(), day) if pdf.pages else None
        if kind == "wasde":
            url = WASDE_URL.format(edition=day.strftime("%m%y"))
            return parse_wasde(download(url).content, day, url)
    except Exception as exc:  # HTTP, timeout, malformed document: the release is not usable yet
        logging.info("[RELEASE] id=%s waiting error=%s", event["id"], type(exc).__name__)
    return None


def fetch_release(event, preliminary=False):
    """Fonte ufficiale; se non è pronta, la riserva ALFRED alla data di uscita (mai prima dell'uscita).

    Se ALFRED non risponde, nessuna riserva: meglio aspettare che usare dati già revisionati.
    """
    release = _primary_release(event, preliminary)
    if release is not None or preliminary:
        return release
    kind = event_kind(event["event"])
    day = datetime.fromisoformat(event["date_utc"]).astimezone(ET).date()
    try:
        return _backup_release(kind, day, event)
    except Exception as exc:  # rete o formato cambiato: la riserva non è disponibile
        logging.info("[RELEASE] id=%s backup error=%s", event["id"], type(exc).__name__)
        return None
