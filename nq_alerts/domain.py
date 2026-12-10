import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
from zoneinfo import ZoneInfo

UTC = timezone.utc
AMSTERDAM = ZoneInfo("Europe/Amsterdam")
LONDON = ZoneInfo("Europe/London")
NEW_YORK = ZoneInfo("America/New_York")

LUCID_NEWS = "https://support.lucidtrading.com/en/articles/11404728-other-trading-activities"
LUCID_DAILY = "https://support.lucidtrading.com/en/articles/15997244-luciddaily-funded-account"
LUCID_EVALUATION = "https://support.lucidtrading.com/en/articles/15996664-luciddaily-evaluation"


@dataclass(frozen=True)
class Topic:
    name: str
    risk: str
    impact: str
    currency: str
    metric: str = ""


TOPICS = {
    "fomc": Topic("Fed-rentebesluit", "hoog", "Een strakker rentepad dan verwacht kan NQ onder druk zetten. Een soepeler pad kan steun geven. De toelichting en rentes kunnen de reactie veranderen.", "USD"),
    "fed_press": Topic("Fed-persconferentie", "hoog", "De uitleg over inflatie en toekomstige rente kan de eerste reactie van NQ op het rentebesluit versterken of omkeren.", "USD"),
    "fed_minutes": Topic("Fed-notulen", "verhoogd", "Nieuwe signalen over het rentepad kunnen via de obligatierente doorwerken in NQ.", "USD"),
    "fed_speech": Topic("Fed-toespraak", "verhoogd", "Nieuwe signalen over inflatie of rente kunnen NQ raken. De reactie hangt af van wat de markt al verwachtte.", "USD"),
    "cpi": Topic("Amerikaanse CPI", "hoog", "Hogere inflatie dan verwacht kan rentes opdrijven en NQ onder druk zetten. Een lagere uitkomst kan steun geven. Kerninflatie en revisies tellen mee.", "USD", "CPI m/m"),
    "jobs": Topic("Amerikaanse banencijfers", "hoog", "Sterke cijfers kunnen via hogere rente op NQ drukken. Zwakke cijfers kunnen rente verlagen en tegelijk groeizorgen aanwakkeren.", "USD", "Banengroei"),
    "ppi": Topic("Amerikaanse producentenprijzen", "verhoogd", "Een opwaartse inflatieverrassing kan de renteverwachting verhogen en druk zetten op NQ.", "USD", "PPI m/m"),
    "jolts": Topic("Amerikaanse vacatures (JOLTS)", "verhoogd", "De ontwikkeling van vacatures kan de verwachting voor arbeidsmarkt, inflatie en Fed-rente verschuiven.", "USD"),
    "eci": Topic("Amerikaanse loonkosten (ECI)", "verhoogd", "Hogere loonkostengroei kan inflatie- en renteverwachtingen verhogen, wat NQ kan raken.", "USD"),
    "pce": Topic("Amerikaanse PCE-inflatie", "hoog", "Een hogere kern-PCE dan verwacht kan het verwachte rentepad verhogen. Een lagere kern-PCE kan NQ via lagere rente ondersteunen.", "USD", "Kern-PCE m/m"),
    "gdp": Topic("Amerikaans bbp", "verhoogd", "Groei boven verwachting kan winstvoorspellingen ondersteunen en tegelijk rentes opdrijven. Daardoor kan NQ beide kanten op reageren.", "USD"),
    "ecb": Topic("ECB-rentebesluit", "verhoogd", "De Europese rente en EUR/USD kunnen het risicosentiment tijdens London beïnvloeden. Voor de richting van NQ kan de Amerikaanse rente zwaarder wegen.", "EUR"),
    "ecb_press": Topic("ECB-persconferentie", "verhoogd", "De toelichting kan Europese rentes en EUR/USD bewegen en zo tijdens London doorwerken in NQ.", "EUR"),
    "nvidia_results": Topic("NVIDIA-kwartaalcijfers", "hoog", "Omzetvooruitzichten en vraag naar AI-chips kunnen NVIDIA en andere halfgeleideraandelen bewegen, met mogelijke impact op NQ.", "USD"),
    "nvidia_news": Topic("NVIDIA-bedrijfsnieuws", "verhoogd", "Nieuws over exporttoegang, grote investeringen of vraag naar AI-chips kan halfgeleideraandelen en daarmee NQ bewegen.", "USD"),
}


@dataclass(frozen=True)
class Scheduled:
    key: str
    topic: str
    title: str
    when: datetime
    url: str
    fallback: bool = False


@dataclass(frozen=True)
class Publication:
    topic: str
    title: str
    url: str
    published: datetime
    summary: str
    actual: float | None = None

    @property
    def revision(self):
        evidence = f"{self.title}\n{self.summary}\n{self.actual}"
        return sha256(evidence.encode()).hexdigest()


@dataclass(frozen=True)
class Settings:
    lucid_plan: str = "unknown"
    lucid_phase: str = "unknown"
    daily_high_impact: frozenset[str] = frozenset()
    london_times: tuple[time, time] = (time(8), time(16, 30))
    new_york_times: tuple[time, time] = (time(9, 30), time(16))
    consensus: dict = field(default_factory=dict)


def nl_time(value):
    return value.astimezone(AMSTERDAM).strftime("%d-%m-%Y %H:%M:%S %Z")


def is_trading_day(value):
    # CME Globex: de zondagavond in New York valt onder de maandagse handelsdag.
    ny = value.astimezone(NEW_YORK)
    if ny.weekday() == 6:
        return ny.time() >= time(18)
    return ny.weekday() < 5 and not (ny.weekday() == 4 and ny.time() >= time(17))


def session_label(value, settings):
    active = []
    for zone, hours, name in (
        (LONDON, settings.london_times, "London"),
        (NEW_YORK, settings.new_york_times, "New York"),
    ):
        local = value.astimezone(zone)
        if local.weekday() < 5 and hours[0] <= local.time() < hours[1]:
            active.append(name)
    local_ny = value.astimezone(NEW_YORK)
    ny_open = datetime.combine(local_ny.date(), settings.new_york_times[0], NEW_YORK)
    if local_ny.weekday() < 5 and timedelta(0) < ny_open - local_ny <= timedelta(hours=2):
        return " · ".join([*active, "vóór New York"])
    if active:
        return " + ".join(active)
    if local_ny.weekday() < 5 and local_ny.time() < settings.new_york_times[0]:
        return "buiten ingestelde sessies, vóór New York"
    return "buiten ingestelde sessies"


def fmt_number(value):
    return f"{value:g}".replace(".", ",")


def classify(source, title):
    value = title.casefold()
    if source == "fed":
        if "issues fomc statement" in value or "fomc meeting statement" in value:
            return "fomc"
        if "minutes of the federal open market committee" in value or "fomc minutes" in value:
            return "fed_minutes"
    if source == "fed_speeches" and re.search(r"outlook|inflation|monetary policy|economic (activity|conditions)|federal funds", value):
        return "fed_speech"
    if source == "bls":
        for marker, topic in (
            ("consumer price index", "cpi"),
            ("employment situation", "jobs"),
            ("producer price index", "ppi"),
            ("job openings and labor turnover", "jolts"),
            ("employment cost index", "eci"),
        ):
            if marker in value:
                return topic
    if source == "bea":
        if value.startswith("personal income and outlays"):
            return "pce"
        if re.match(r"^(?:gross domestic product\b|gdp\b)", value) and not re.search(r"county|by state|by metropolitan", value):
            return "gdp"
    if source == "ecb":
        if value.startswith("monetary policy decisions"):
            return "ecb"
        if value.startswith(("monetary policy statement", "monetary policy press conference")):
            return "ecb_press"
    if source == "nvidia":
        if re.search(r"nvidia (?:announces|to announce|sets conference call).{0,70}(?:financial results|earnings)", value):
            return "nvidia_results"
        if re.search(r"export (controls?|restrictions?|licen[cs]e)|invest\w* \$[\d.]+\s*billion|acquires|to acquire|ceo transition", value):
            return "nvidia_news"
    return None


def summarize(topic, title, source_text):
    """Extract published facts, then use a fixed Dutch explanation for NQ."""
    text = " ".join(source_text.split())
    if topic == "fomc":
        match = re.search(
            r"\b(raise|increase|lower|reduce|maintain) (?:the )?target range for the federal funds rate"
            r"(?: by ([\d./¼½¾ -]+) percentage points?)? (?:at|to) ([\d./¼½¾ –-]+) (?:to|[-–]) ([\d./¼½¾ –-]+) percent",
            text, re.I,
        )
        if match:
            action, move, lower, upper = match.groups()
            verb = {"raise": "verhoogt", "increase": "verhoogt", "lower": "verlaagt", "reduce": "verlaagt", "maintain": "handhaaft"}[action.lower()]
            change = f" met {move.strip()} procentpunt" if move else ""
            return f"De Fed {verb} de beleidsrente{change}. De doelband staat op {lower.strip()}–{upper.strip()}%.", None
    if topic in {"cpi", "ppi"}:
        indicator = r"(?:Consumer Price Index for All Urban Consumers(?: \(CPI-U\))?|CPI for all items)" if topic == "cpi" else r"(?:Producer Price Index for final demand|PPI for final demand)"
        match = re.search(indicator + r" (increased?|rose|advanced|decreased?|fell|declined)\s+(\d+(?:\.\d+)?)\s*(?:percent|%)", text, re.I)
        if match:
            verb, amount = match.groups()
            actual = float(amount) * (-1 if verb.lower() in {"decrease", "decreased", "fell", "declined"} else 1)
            return f"Het BLS meldt {fmt_number(actual)}% voor de {TOPICS[topic].metric}.", actual
        if re.search(indicator + r" (?:was unchanged|was flat)", text, re.I):
            return f"Het BLS meldt dat de {TOPICS[topic].metric} gelijk bleef.", 0.0
    if topic == "jobs":
        match = re.search(r"\b(?:total )?nonfarm payroll employment (rose|increased|fell|decreased|declined|edged up|edged down) by ([\d,]+)", text, re.I)
        unchanged = re.search(r"\b(?:total )?nonfarm payroll employment (?:changed little|was essentially unchanged) in [A-Z][a-z]+ \(([+-]?[\d,]+)\)", text, re.I)
        if match:
            verb, amount = match.groups()
            actual = int(amount.replace(",", "")) * (-1 if verb.lower() in {"fell", "decreased", "declined", "edged down"} else 1)
            return f"Het BLS meldt een verandering van {actual:,} Amerikaanse banen buiten de landbouw.".replace(",", "."), actual
        if unchanged:
            actual = int(unchanged[1].replace(",", ""))
            return f"Het BLS meldt een verandering van {actual:,} Amerikaanse banen buiten de landbouw.".replace(",", "."), actual
    if topic == "pce":
        match = re.search(r"excluding food and energy(?: prices)?, (?:the )?PCE price index (?:also )?(increased|rose|decreased|fell) (\d+(?:\.\d+)?) percent", text, re.I)
        if match:
            verb, amount = match.groups()
            actual = float(amount) * (-1 if verb.lower() in {"decreased", "fell"} else 1)
            return f"Het BEA meldt {fmt_number(actual)}% kern-PCE ten opzichte van de voorafgaande maand.", actual
    if topic == "gdp":
        match = re.search(r"real gross domestic product \(GDP\) (increased|decreased) at an annual rate of (\d+(?:\.\d+)?) percent", text, re.I)
        if match:
            action = "groei" if match[1].lower() == "increased" else "krimp"
            return f"Het BEA meldt {fmt_number(float(match[2]))}% reële bbp-{action}, omgerekend naar jaarbasis.", None
    if topic == "nvidia_results":
        match = re.search(r"(?:^|\.)\s*revenue of \$([\d.,]+) billion,\s*(up|down) (\d+(?:\.\d+)?)% from a year ago", text, re.I)
        if match:
            direction = "hoger" if match[2].lower() == "up" else "lager"
            revenue = fmt_number(float(match[1].replace(",", "")))
            return f"NVIDIA meldt ${revenue} miljard omzet, {fmt_number(float(match[3]))}% {direction} dan een jaar eerder.", None
    if topic == "ecb":
        match = re.search(r"(?:interest rates? on the deposit facility)[^.]{0,160}?\b(?:at|to|be)\s+(\d+(?:\.\d+)?)%", text, re.I)
        if match:
            return f"De ECB brengt de depositorente op {fmt_number(float(match[1]))}% of handhaaft die op dat niveau. Bekijk de toelichting voor het rentepad.", None
    if text and text.casefold() != title.casefold():
        words = text.split()
        excerpt = " ".join(words[:22]) + ("…" if len(words) > 22 else "")
        return f"De bron publiceerde een update over {TOPICS[topic].name}. Bronfragment (Engels) · {excerpt}", None
    return f"De bron heeft een update gepubliceerd over {TOPICS[topic].name}. Bekijk de publicatie voor de cijfers en toelichting.", None


def lucid_check(topic_key, event_time, settings):
    plan, phase = settings.lucid_plan, settings.lucid_phase
    if plan == "unknown" or phase == "unknown":
        return "Lucid-status onbekend. Accounttype of accountfase is nog niet gekozen."
    if plan in {"pro", "flex"} and phase in {"evaluation", "funded"}:
        return f"Lucid{plan.title()} staat handel rond dit nieuws toe volgens de nieuwsregel.\nLucid-bron {LUCID_NEWS}"
    if plan == "daily" and phase == "evaluation":
        return f"LucidDaily Evaluatie meldt een nieuwsbeperking in de algemene regels. Het exacte evaluatievenster is onbekend.\nLucid-bron {LUCID_NEWS}\n{LUCID_EVALUATION}"
    if plan == "daily" and phase == "funded":
        if TOPICS[topic_key].currency != "USD":
            return f"De LucidDaily-nieuwsregel voor Amerikaanse publicaties geldt voor USD. Deze melding betreft een andere valuta.\nLucid-bron {LUCID_DAILY}"
        start = nl_time(event_time - timedelta(minutes=1))
        end = nl_time(event_time + timedelta(minutes=1))
        window = f"Geen posities openen of aanhouden van {start} t/m {end}."
        if topic_key in settings.daily_high_impact:
            return f"LucidDaily Funded · hoog USD-nieuws volgens je bevestigde configuratie. {window}\nLucid-bron {LUCID_DAILY}"
        return f"Lucid-status onbekend. Als Lucid dit als hoog USD-nieuws aanmerkt, geldt: {window}\nLucid-bron {LUCID_DAILY}"
    return "Lucid-status onbekend. Voor deze accountfase zijn geen nieuwsregels ingesteld."


def message(title, topic, when, url, settings, *, summary="", scheduled=None, actual=None):
    details = TOPICS[topic]
    lines = [
        f"NQ1! | {title} | {details.name}",
        f"{nl_time(when)} · {session_label(when, settings)}",
    ]
    if summary:
        lines += ["", summary]
    if scheduled and scheduled.fallback:
        lines.append("Planning uit de opgeslagen BLS-kalender. Controleer de officiële kalender bij wijzigingen.")
    if details.metric and summary:
        expectation = settings.consensus.get(scheduled.key) if scheduled else None
        if expectation and details.metric == expectation["metric"] and actual is not None:
            lines.append(f"{details.metric} · uitkomst {fmt_number(actual)} · verwachting {fmt_number(expectation['value'])}")
            lines.append(f"Bron marktverwachting {expectation['url']}")
        elif actual is not None:
            lines.append("Marktverwachting onbekend.")
    timing = "ongunstig rond publicatie" if details.risk == "hoog" else "extra voorzichtig rond publicatie"
    lines.extend(["", f"NQ-impact · {details.impact}",
                  f"Handelsmoment · {timing} ({details.risk} nieuwsrisico)",
                  "", lucid_check(topic, scheduled.when if scheduled else when, settings),
                  "", f"Officiële bron {url}"])
    return "\n".join(lines)
