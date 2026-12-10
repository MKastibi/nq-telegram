import calendar
import json
import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit, urlunsplit
from xml.etree import ElementTree

from .domain import AMSTERDAM, NEW_YORK, UTC, TOPICS, Publication, Scheduled, classify, fmt_number, summarize

FED_CALENDAR = "https://www.federalreserve.gov/newsevents/"
BLS_CALENDAR = "https://www.bls.gov/schedule/news_release/bls.ics"
BEA_CALENDAR = "https://www.bea.gov/news/schedule/full"
BEA_NEXT_YEAR = "https://www.bea.gov/news/schedule/next-year"
ECB_CALENDAR = "https://www.ecb.europa.eu/press/calendars/mgcgc/html/index.en.html"
NVIDIA_CALENDAR = "https://investor.nvidia.com/rss/event.aspx"

FEEDS = {
    "Fed": ("fed", "https://www.federalreserve.gov/feeds/press_monetary.xml"),
    "Fed-toespraken": ("fed_speeches", "https://www.federalreserve.gov/feeds/speeches.xml"),
    "BLS CPI": ("bls", "https://www.bls.gov/feed/cpi.rss"),
    "BLS banen": ("bls", "https://www.bls.gov/feed/empsit.rss"),
    "BLS PPI": ("bls", "https://www.bls.gov/feed/ppi.rss"),
    "BLS JOLTS": ("bls", "https://www.bls.gov/feed/jolts.rss"),
    "BLS ECI": ("bls", "https://www.bls.gov/feed/eci.rss"),
    "BEA": ("bea", "https://apps.bea.gov/rss/rss.xml"),
    "ECB": ("ecb", "https://www.ecb.europa.eu/rss/press.html"),
    "NVIDIA": ("nvidia", "https://nvidianews.nvidia.com/cats/press_release.xml"),
}
HOSTS = {
    "fed": {"www.federalreserve.gov", "federalreserve.gov"},
    "fed_speeches": {"www.federalreserve.gov", "federalreserve.gov"},
    "bls": {"www.bls.gov", "bls.gov", "blsmon1.bls.gov"},
    "bea": {"www.bea.gov", "bea.gov", "apps.bea.gov"},
    "ecb": {"www.ecb.europa.eu", "ecb.europa.eu"},
    "nvidia": {"nvidianews.nvidia.com", "investor.nvidia.com"},
}
BLS_SERIES = {
    "cpi": ("CUSR0000SA0", "cpi"),
    "jobs": ("CES0000000001", "empsit"),
}
BLS_FEED_TOPICS = {
    "/feed/cpi.rss": "cpi",
    "/feed/empsit.rss": "jobs",
    "/feed/ppi.rss": "ppi",
    "/feed/jolts.rss": "jolts",
    "/feed/eci.rss": "eci",
}


@dataclass(frozen=True)
class Entry:
    source: str
    topic: str
    title: str
    url: str
    published: datetime
    description: str


class SourceError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class Http:
    """curl gebruikt het systeemcertificaat. Geheime URL's gaan via stdin."""

    def __init__(self):
        self.validators = {}

    def request(self, url, payload=None, *, label, conditional=False):
        arguments = [
            "curl", "-q", "--silent", "--show-error", "--compressed",
            "--connect-timeout", "4", "--max-time", "8",
            "--max-filesize", "3000000", "--proto", "=https",
            "--proto-redir", "=https", "--user-agent", "NQ1PersonalNews/0.1",
            "--write-out", "\n%{http_code}\t%header{etag}\t%header{last-modified}", "--config", "-",
        ]
        if payload is None:
            arguments += ["--location", "--max-redirs", "3"]
        if conditional:
            for name, value in self.validators.get(url, {}).items():
                arguments += ["--header", f"{name}: {value}"]
        config = "url = " + json.dumps(url) + "\n"
        if payload is not None:
            config += 'header = "Content-Type: application/json"\n'
            config += "data = " + json.dumps(json.dumps(payload, ensure_ascii=True)) + "\n"
        try:
            result = subprocess.run(arguments, input=config.encode(), capture_output=True, timeout=10)
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SourceError(f"{label} · {type(error).__name__}") from None
        if result.returncode:
            raise SourceError(f"{label} · netwerkfout (curl {result.returncode})")
        body, _, metadata = result.stdout.rpartition(b"\n")
        try:
            status_text, etag, last_modified = metadata.decode(errors="replace").split("\t", 2)
            status = int(status_text)
        except ValueError:
            raise SourceError(f"{label} · onverwachte HTTP-metadata van curl") from None
        if status == 304 and conditional:
            return None
        if status != 200:
            raise SourceError(f"{label} · HTTP {status}", status)
        if conditional:
            self.validators[url] = {
                name: value for name, value in (("If-None-Match", etag), ("If-Modified-Since", last_modified)) if value
            }
        return body

    def forget(self, url):
        self.validators.pop(url, None)


class Text(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style"}:
            self.skip += 1
        if tag in {"p", "br", "div", "li", "td"}:
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self.skip:
            self.skip -= 1

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def plain(fragment):
    parser = Text()
    parser.feed(fragment)
    return " ".join("".join(parser.parts).split())


def canonical_url(value):
    parts = urlsplit(value.strip())
    return urlunsplit(("https", parts.hostname or "", re.sub("/+", "/", parts.path), "", ""))


def parse_date(value):
    try:
        result = parsedate_to_datetime(value)
    except (ValueError, TypeError):
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("Brontijd zonder tijdzone")
    return result.astimezone(UTC)


def parse_feed(body, source, base):
    root = ElementTree.fromstring(body)
    if root.tag != "rss" and not root.tag.endswith("}feed"):
        raise ValueError("Verwacht een RSS- of Atom-feed")
    for item in (*root.findall("./channel/item"), *root.findall("{*}entry")):
        title = plain(item.findtext("{*}title", ""))
        topic = BLS_FEED_TOPICS.get(urlsplit(base).path) if source == "bls" else classify(source, title)
        link = item.find("{*}link")
        if not topic or link is None:
            continue
        if source == "nvidia" and re.search(r"\b(?:to announce|sets conference call)\b", title, re.I):
            continue
        url = canonical_url(urljoin(base, link.get("href") or link.text or ""))
        if urlsplit(url).hostname not in HOSTS[source] or not urlsplit(url).path.strip("/"):
            continue
        timestamp = item.findtext("{*}pubDate", "") or item.findtext("{*}published", "") or item.findtext("{*}updated", "")
        try:
            published = parse_date(timestamp)
        except (ValueError, TypeError, OverflowError):
            continue
        description = (item.findtext("{*}description", "") or item.findtext("{*}summary", "")
                       or item.findtext("{*}content", "") or item.findtext("{*}subtitle", ""))
        yield Entry(source, topic, title, url, published, plain(description))


def article_evidence(body, entry):
    html = body.decode("utf-8", errors="replace")
    if entry.source == "bls":
        block = re.search(r'<pre\b[^>]*>(.*?)</pre>', html, re.S | re.I)
        return plain(block[1] if block else html)[:18000]
    paragraphs = [plain(p) for p in re.findall(r"<p\b[^>]*>(.*?)</p>", html, re.S | re.I)]
    if entry.topic == "fomc":
        return " ".join(p for p in paragraphs if "target range for the federal funds rate" in p or "Federal Open Market Committee approved" in p)
    if entry.source == "ecb":
        return " ".join(p for p in paragraphs if len(p) > 85 and re.search(r"Governing Council|key ECB interest rates|monetary policy", p, re.I))[:1800]
    if entry.topic == "pce":
        return " ".join(p for p in paragraphs if "PCE price index" in p)[:3200]
    return entry.description


def publication(entry, evidence=None):
    summary, actual = summarize(entry.topic, entry.title, evidence or entry.description)
    return Publication(entry.topic, entry.title, entry.url, entry.published, summary, actual)


def schedule(topic, title, when, url, *, key=None, fallback=False):
    local_day = when.astimezone(NEW_YORK if TOPICS[topic].currency == "USD" else AMSTERDAM).date()
    return Scheduled(key or f"{topic}:{local_day}", topic, title, when.astimezone(UTC), url, fallback)


def parse_bls_calendar(body, url):
    text = re.sub(r"\r?\n[ \t]", "", body.decode("utf-8-sig"))
    if "BEGIN:VCALENDAR" not in text or "BEGIN:VEVENT" not in text:
        raise ValueError("BLS-kalender bevat geen agenda-items")
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S):
        fields = {}
        for line in block.splitlines():
            name, sep, value = line.partition(":")
            if sep:
                fields[name] = value.strip()
        title = fields.get("SUMMARY", "").replace(r"\,", ",")
        start = next((value for name, value in fields.items() if name.split(";")[0] == "DTSTART"), "")
        topic = classify("bls", title)
        if not topic or not start or len(start) < 15 or fields.get("STATUS") == "CANCELLED":
            continue
        when = datetime.strptime(start.rstrip("Z"), "%Y%m%dT%H%M%S")
        when = when.replace(tzinfo=UTC if start.endswith("Z") else NEW_YORK)
        uid = fields.get("UID")
        yield schedule(topic, title, when, url, key=f"{topic}:{uid}" if uid else None)


def fed_calendar_url(value):
    return f"{FED_CALENDAR}{value.year}-{calendar.month_name[value.month].lower()}.htm"


def parse_fed_calendar(body, url):
    match = re.search(r"/(\d{4})-([a-z]+)\.htm$", url)
    year, month = int(match[1]), list(calendar.month_name).index(match[2].title())
    text = body.decode("utf-8", errors="replace")
    if "cal-nojs__rowTitle" not in text:
        raise ValueError("Fed-maandkalender niet herkend")
    rows = re.findall(
        r'<div class="col-xs-2">\s*<p>(.*?)</p>\s*</div>'
        r'\s*<div class="col-xs-7">(.*?)</div>\s*'
        r'<div class="col-xs-3">\s*<p>(.*?)</p>',
        text, re.S,
    )
    for raw_time, content, day in rows:
        head = re.search(r"<p\b[^>]*>(.*?)</p>", content, re.S)
        title = plain(head[1]) if head else ""
        topic = {
            "FOMC Meeting": "fomc",
            "FOMC Press Conference": "fed_press",
            "FOMC Minutes": "fed_minutes",
        }.get(title)
        if not topic or not plain(day).isdigit():
            continue
        stamp = plain(raw_time).upper().replace(".", "")
        when = datetime.combine(datetime(year, month, int(plain(day))).date(), datetime.strptime(stamp, "%I:%M %p").time(), NEW_YORK)
        yield schedule(topic, title, when, url)


def parse_bea_calendar(body, url):
    text = body.decode("utf-8", errors="replace")
    year = re.search(r">\s*Year (\d{4})\s*<", text)
    if year is None:
        raise ValueError("BEA-jaarkalender niet herkend")
    for row in re.findall(r'<tr\b[^>]*class="scheduled-releases-type-press"[^>]*>(.*?)</tr>', text, re.S):
        release_date = re.search(r'<div class="release-date">(.*?)</div>', row, re.S)
        release_time = re.search(r'<small class="text-muted">(.*?)</small>', row, re.S)
        title_cell = re.search(r'<td class="release-title[^"]*"[^>]*>(.*?)</td>', row, re.S)
        if not (release_date and release_time and title_cell):
            continue
        title = plain(title_cell[1])
        topic = classify("bea", title)
        if topic:
            stamp = " ".join((year[1], plain(release_date[1]), plain(release_time[1])))
            when = datetime.strptime(stamp, "%Y %B %d %I:%M %p").replace(tzinfo=NEW_YORK)
            yield schedule(topic, title, when, url, key=f"{topic}:{title.casefold()}")


def parse_ecb_calendar(body, url):
    text = body.decode("utf-8", errors="replace")
    pairs = re.findall(r"<dt>\s*(\d{2}/\d{2}/\d{4})\s*</dt>\s*<dd>(.*?)</dd>", text, re.S)
    if not pairs:
        raise ValueError("ECB-kalender niet herkend")
    for stamp, raw in pairs:
        description = plain(raw).casefold()
        if "non-monetary" in description or "monetary policy meeting" not in description or "day 2" not in description:
            continue
        day = datetime.strptime(stamp, "%d/%m/%Y").date()
        for topic, at in (("ecb", time(14, 15)), ("ecb_press", time(14, 45))):
            yield schedule(topic, TOPICS[topic].name, datetime.combine(day, at, AMSTERDAM), url)


def parse_nvidia_calendar(body, url):
    root = ElementTree.fromstring(body)
    if root.tag != "rss":
        raise ValueError("NVIDIA-agendaformaat niet herkend")
    for item in root.findall("./channel/item"):
        title = plain(item.findtext("title", ""))
        start = next((child.text for child in item if child.tag.split("}")[-1].lower() in {"eventdate", "eventstartdate", "startdate", "starttime"}), None)
        if re.search(r"financial results|earnings", title, re.I) and start:
            yield schedule("nvidia_results", title, parse_date(start), url)


def parse_bls_snapshot(body):
    for when, title, url in json.loads(body):
        yield schedule(classify("bls", title), title, parse_date(when), url, fallback=True)


def bls_api_release(body, event, observed_at):
    """Vertrouw op de verslagmaand in de officiële agenda, nooit op 'latest'."""
    data = json.loads(body)
    if data["status"] != "REQUEST_SUCCEEDED":
        raise ValueError("BLS Data API accepteerde het verzoek niet")
    period = re.search(r"\b(" + "|".join(calendar.month_name[1:]) + r") (\d{4})\b", event.title, re.I)
    if not period:
        return None
    month = list(calendar.month_name).index(period[1].title())
    year = int(period[2])
    prior_month = 12 if month == 1 else month - 1
    prior_year = year - (month == 1)
    series_id, release = BLS_SERIES[event.topic]
    if not data["Results"]["series"] or data["Results"]["series"][0]["seriesID"] != series_id:
        return None
    series = data["Results"]["series"][0]["data"]
    values = {(int(row["year"]), row["period"]): row["value"] for row in series}
    current = values.get((year, f"M{month:02}"))
    previous = values.get((prior_year, f"M{prior_month:02}"))
    if current is None or previous is None:
        return None
    current, previous = Decimal(current), Decimal(previous)
    if event.topic == "jobs":
        actual = int((current - previous) * 1000)
        summary = f"Het BLS meldt een verandering van {actual:,} Amerikaanse banen buiten de landbouw.".replace(",", ".")
    else:
        actual = float(((current / previous - 1) * 100).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
        summary = f"Het BLS meldt {fmt_number(actual)}% voor de CPI m/m."
    url = f"https://www.bls.gov/news.release/{release}.nr0.htm"
    return Publication(event.topic, event.title, url, observed_at, summary, actual)
