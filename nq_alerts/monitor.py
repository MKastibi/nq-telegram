import logging
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from time import monotonic

from .domain import NEW_YORK, UTC, is_trading_day, message, nl_time
from .sources import (
    BEA_CALENDAR, BEA_NEXT_YEAR, BLS_CALENDAR, BLS_SERIES, ECB_CALENDAR,
    FEEDS, NVIDIA_CALENDAR, Http, SourceError, article_evidence, bls_api_release,
    fed_calendar_url, parse_bea_calendar, parse_bls_calendar, parse_bls_snapshot,
    parse_ecb_calendar, parse_fed_calendar, parse_feed, parse_nvidia_calendar, publication,
)

LOGGER = logging.getLogger("nq")
POLL_SECONDS = 25
CALENDAR_SECONDS = 300
REMINDER = timedelta(minutes=10)
RECENT = timedelta(minutes=20)
CORRECTION_WINDOW = timedelta(days=2)
BLS_API = "https://api.bls.gov/publicAPI/v2/timeseries/data/"
BLS_SNAPSHOT = Path(__file__).with_name("bls_calendar.json")


@dataclass(frozen=True)
class Alert:
    key: str
    revision: str
    text: str
    observed: datetime
    expires: datetime
    source_time: datetime | None = None


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS alerts (
                id INTEGER PRIMARY KEY,
                event_key TEXT NOT NULL,
                revision TEXT NOT NULL,
                message TEXT NOT NULL,
                observed_at TEXT NOT NULL,
                source_at TEXT,
                expires_at TEXT NOT NULL,
                sent_at TEXT
            );
            CREATE INDEX IF NOT EXISTS alerts_by_event ON alerts(event_key, id);
            CREATE TABLE IF NOT EXISTS bls_requests (event_key TEXT, requested_at TEXT);
        """)

    def close(self):
        self.db.close()

    def latest(self, key):
        return self.db.execute(
            """SELECT revision, EXISTS(
                   SELECT 1 FROM alerts AS previous WHERE previous.event_key = a.event_key
                   AND previous.sent_at IS NOT NULL
               ) AS had_delivery
               FROM alerts AS a WHERE event_key = ? ORDER BY id DESC LIMIT 1""", (key,)
        ).fetchone()

    def known(self, key, revision):
        latest = self.latest(key)
        return latest is not None and latest["revision"] == revision

    def add(self, alert):
        with self.db:
            # Een wachtende eerdere versie vervalt wanneer een nieuwere versie binnenkomt.
            if self.known(alert.key, alert.revision):
                return
            self.db.execute(
                "UPDATE alerts SET expires_at = ? WHERE event_key = ? AND sent_at IS NULL AND expires_at > ?",
                (alert.observed.isoformat(), alert.key, alert.observed.isoformat()),
            )
            self.db.execute(
                """INSERT INTO alerts
                   (event_key,revision,message,observed_at,source_at,expires_at)
                   VALUES (?,?,?,?,?,?)""",
                (alert.key, alert.revision, alert.text, alert.observed.isoformat(),
                 alert.source_time.isoformat() if alert.source_time else None, alert.expires.isoformat()),
            )

    def pending(self, now):
        return self.db.execute(
            "SELECT * FROM alerts WHERE sent_at IS NULL AND expires_at > ? ORDER BY id", (now.isoformat(),)
        ).fetchall()

    def sent(self, row, sent_at):
        with self.db:
            self.db.execute("UPDATE alerts SET sent_at = ? WHERE id = ?", (sent_at.isoformat(), row["id"]))
        detected = datetime.fromisoformat(row["observed_at"])
        source = datetime.fromisoformat(row["source_at"]) if row["source_at"] else None
        source_lag = f"{(sent_at - source).total_seconds():.1f}s" if source else "onbekend"
        LOGGER.info("melding=%s brontijd=%s detectie=%s verzonden=%s bron→melding=%s detectie→melding=%.1fs",
                    row["event_key"], source.isoformat() if source else "onbekend", detected.isoformat(),
                    sent_at.isoformat(), source_lag, (sent_at - detected).total_seconds())

    def reserve_bls(self, key, now):
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        with self.db:
            count, latest = self.db.execute(
                """SELECT count(*), max(CASE WHEN event_key = ? THEN requested_at END)
                   FROM bls_requests WHERE requested_at >= ?""", (key, day.isoformat())
            ).fetchone()
            if count >= 20 or (latest and now - datetime.fromisoformat(latest) < timedelta(seconds=40)):
                return False
            self.db.execute("INSERT INTO bls_requests VALUES (?,?)", (key, now.isoformat()))
        return True


def reminder_alert(event, now, settings, store):
    remaining = event.when - now
    key = "reminder:" + event.key
    revision = event.when.isoformat()
    previous = store.latest(key)
    if remaining <= timedelta(0) or (remaining > REMINDER and not previous) or store.known(key, revision):
        return None
    minutes = math.ceil(remaining.total_seconds() / 60)
    title = f"Gepland over {minutes} min"
    if previous and previous["had_delivery"]:
        title = "Correctie publicatietijd"
    body = message(title, event.topic, event.when, event.url, settings, scheduled=event)
    return Alert(key, revision, body, now, event.when)


def release_key(topic, when, url):
    if topic in {"cpi", "jobs", "ppi", "jolts", "eci"}:
        day = when.astimezone(NEW_YORK).date()
        return f"release:bls:{topic}:{day}"
    return f"release:{url}"


def release_alert(item, schedule, now, settings, store, *, observed_only=False, time_from_agenda=False):
    event = next((event for event in schedule if item.topic == event.topic and
                  abs(event.when - item.published) <= timedelta(minutes=25)), None)
    key = release_key(item.topic, event.when if event else item.published, item.url)
    revision = item.revision
    if item.actual is not None and key.startswith("release:bls:"):
        revision = f"{item.topic}:{item.actual:g}"
    previous = store.latest(key)
    if (not previous or not previous["had_delivery"]) and now - item.published > RECENT:
        return None
    if store.known(key, revision):
        return None
    if item.topic in {"fomc", "cpi", "jobs", "ppi"} and item.actual is None and previous:
        # Een terugval naar alleen de kop mag een cijferupdate niet overschrijven.
        if item.summary.startswith("De bron heeft een update"):
            return None
    if previous and previous["had_delivery"]:
        title = "Correctie / aangevulde publicatie"
    else:
        title = "Publicatie gedetecteerd" if observed_only else ("Geplande publicatie" if event else "Nieuw bericht")
    summary = item.summary
    if observed_only:
        summary += f" Gezien in de BLS-data-API om {nl_time(now)}."
    body = message(title, item.topic, item.published, item.url, settings, summary=summary, scheduled=event, actual=item.actual)
    return Alert(key, revision, body, now, now + RECENT, None if observed_only or time_from_agenda else item.published)


class Monitor:
    def __init__(self, settings, store, send, *, http=None, now=None):
        self.settings = settings
        self.store = store
        self.send = send
        self.http = http or Http()
        self.now = now or (lambda: datetime.now(UTC))
        self.calendars = {}
        self.health = {}
        self.next_attempt = {}
        self.next_calendar = 0.0
        self.feed_entries = {}
        self.evidence = {}
        self.bls_snapshot = list(parse_bls_snapshot(BLS_SNAPSHOT.read_bytes()))
        self.retry_delivery_after = 0.0
        self.pool = ThreadPoolExecutor(max_workers=20)

    def close(self):
        self.pool.shutdown()

    def report_health(self, label, error=None):
        state = str(error) if error else "bereikbaar"
        if self.health.get(label) == state:
            return
        self.health[label] = state
        if error:
            LOGGER.warning("%s", state)
        else:
            LOGGER.info("%s · bereikbaar", label)

    def fetch(self, label, url, parser, *, conditional=True):
        try:
            body = self.http.request(url, label=label, conditional=conditional)
            return None if body is None else list(parser(body))
        except Exception:
            self.http.forget(url)
            raise

    def schedule(self):
        combined = {event.key: event for events in self.calendars.values() for event in events}
        return sorted(combined.values(), key=lambda event: event.when)

    def calendar_jobs(self, now):
        ny = now.astimezone(NEW_YORK)
        horizon = ny + timedelta(days=14)
        jobs = {
            "BLS-kalender": (BLS_CALENDAR, parse_bls_calendar),
            "BEA-kalender": (BEA_CALENDAR, parse_bea_calendar),
            "BEA-kalender volgend jaar": (BEA_NEXT_YEAR, parse_bea_calendar),
            "ECB-kalender": (ECB_CALENDAR, parse_ecb_calendar),
            "NVIDIA-kalender": (NVIDIA_CALENDAR, parse_nvidia_calendar),
        }
        for value in (ny, horizon):
            jobs[f"Fed-kalender {value:%Y-%m}"] = (fed_calendar_url(value), parse_fed_calendar)
        return jobs

    def collect(self, now, *, calendar_only=False, force=False):
        jobs = {}
        if calendar_only or monotonic() >= self.next_calendar or force:
            self.next_calendar = monotonic() + CALENDAR_SECONDS
            calendar_jobs = self.calendar_jobs(now)
            self.calendars = {key: value for key, value in self.calendars.items() if key in calendar_jobs}
            for label, (url, parser) in calendar_jobs.items():
                jobs[label] = (url, lambda body, parser=parser, url=url: parser(body, url), True)
        if not calendar_only:
            for label, (source, url) in FEEDS.items():
                jobs[label] = (url, lambda body, source=source, url=url: parse_feed(body, source, url), False)
        futures = {
            label: (self.pool.submit(self.fetch, label, url, parser), is_calendar)
            for label, (url, parser, is_calendar) in jobs.items()
            if force or monotonic() >= self.next_attempt.get(label, 0)
        }
        entries = []
        for label, (future, is_calendar) in futures.items():
            try:
                results = future.result()
            except Exception as error:
                public_error = error if isinstance(error, SourceError) else f"{label} · formaatfout ({type(error).__name__})"
                self.report_health(label, public_error)
                self.next_attempt[label] = monotonic() + (300 if getattr(error, "status", None) in {403, 429} else 60)
                if label == "BLS-kalender" and label not in self.calendars:
                    self.calendars[label] = self.bls_snapshot
                continue
            self.report_health(label)
            if results is not None:
                if is_calendar:
                    if label == "BLS-kalender":
                        titles = {(event.topic, event.when.date()): event.title for event in self.bls_snapshot}
                        results = [replace(event, title=titles.get((event.topic, event.when.date()), event.title)) for event in results]
                    self.calendars[label] = results
                else:
                    entries.extend(results)
        return entries

    def materialize(self, entry):
        if entry.source not in {"bls", "ecb"} and entry.topic not in {"fomc", "pce"}:
            return publication(entry)
        try:
            body = self.http.request(entry.url, label=entry.source, conditional=True)
            if body is not None:
                self.evidence[entry.url] = article_evidence(body, entry)
            return publication(entry, self.evidence.get(entry.url))
        except SourceError as error:
            LOGGER.warning("%s · feedtekst gebruikt", error)
            return publication(entry, self.evidence.get(entry.url))

    def process_bls(self, events, now):
        for event in events:
            if event.topic not in BLS_SERIES or not event.when <= now < event.when + timedelta(minutes=8):
                continue
            day = event.when.astimezone(NEW_YORK).date()
            if self.store.latest(f"release:bls:{event.topic}:{day}") or not self.store.reserve_bls(event.key, now):
                continue
            series_id, _ = BLS_SERIES[event.topic]
            try:
                body = self.http.request(BLS_API + series_id, label="BLS Data API")
                item = bls_api_release(body, event, self.now())
            except (SourceError, ValueError, KeyError, ArithmeticError) as error:
                LOGGER.warning("BLS Data API · geen bruikbaar cijfer (%s)", type(error).__name__)
                continue
            if item:
                alert = release_alert(item, events, self.now(), self.settings, self.store, observed_only=True)
                if alert:
                    self.store.add(alert)

    def tick(self):
        now = self.now()
        if not is_trading_day(now):
            return
        self.queue_reminders(self.schedule(), now)
        self.deliver()
        updated = self.collect(now)
        updated_urls = {entry.url for entry in updated}
        for entry in updated:
            self.feed_entries[entry.url] = entry
        events = self.schedule()
        now = self.now()
        self.queue_reminders(events, now)
        self.deliver()
        active_entries = []
        bls_day_events = {
            (event.topic, event.when.astimezone(NEW_YORK).date()): event
            for event in events if event.topic in {"cpi", "jobs", "ppi", "jolts", "eci"}
        }
        for key, entry in list(self.feed_entries.items()):
            time_from_agenda = False
            if entry.source == "bls":
                # De BLS Atom-tijd kan vóór de publicatie liggen: gebruik de officiële agenda.
                day = entry.published.astimezone(NEW_YORK).date()
                event = bls_day_events.get((entry.topic, day))
                if event is None:
                    self.feed_entries.pop(key, None)
                    if day == now.astimezone(NEW_YORK).date():
                        LOGGER.warning("BLS %s · geen bevestigde agendatijd voor %s", entry.topic, day)
                    continue
                entry = replace(entry, published=event.when)
                time_from_agenda = True
            lag = now - entry.published
            if lag > RECENT:
                self.feed_entries.pop(key, None)
                self.evidence.pop(key, None)
                self.http.forget(key)
                if (key in updated_urls and lag <= CORRECTION_WINDOW
                        and self.store.latest(release_key(entry.topic, entry.published, entry.url))):
                    active_entries.append((entry, time_from_agenda))
            elif timedelta(0) <= lag and is_trading_day(entry.published):
                active_entries.append((entry, time_from_agenda))
        observed_at = self.now()
        futures = [(self.pool.submit(self.materialize, entry), agenda_time) for entry, agenda_time in active_entries]
        for future, agenda_time in futures:
            item = future.result()
            alert = release_alert(item, events, observed_at, self.settings, self.store, time_from_agenda=agenda_time)
            if alert:
                self.store.add(alert)
        self.deliver()
        self.process_bls(events, self.now())
        self.deliver()

    def queue_reminders(self, events, now):
        for event in events:
            alert = reminder_alert(event, now, self.settings, self.store)
            if alert:
                self.store.add(alert)

    def seconds_until_reminder(self):
        now = self.now()
        upcoming = [event.when - REMINDER - now for event in self.schedule()
                    if event.when - REMINDER > now and is_trading_day(event.when)]
        return min(upcoming).total_seconds() if upcoming else POLL_SECONDS

    def deliver(self):
        if monotonic() < self.retry_delivery_after:
            return
        for row in self.store.pending(self.now()):
            if datetime.fromisoformat(row["expires_at"]) <= self.now():
                continue
            try:
                self.send(row["message"])
            except SourceError as error:
                LOGGER.error("%s · melding blijft in de wachtrij", error)
                self.retry_delivery_after = monotonic() + (60 if error.status == 429 else 15)
                return
            self.store.sent(row, self.now())
