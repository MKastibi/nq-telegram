import argparse
import json
import logging
import math
import os
import re
import sys
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from pathlib import Path
from time import monotonic, sleep
from urllib.parse import urlsplit

from .domain import TOPICS, UTC, Settings, nl_time, session_label
from .monitor import BLS_API, LOGGER, POLL_SECONDS, Monitor, Store, release_alert, reminder_alert
from .sources import BLS_SERIES, Entry, Http, SourceError, publication, schedule


def load_settings(path):
    if path is None:
        return Settings()
    data = json.loads(path.read_text())
    plan = data.get("lucid_plan", "unknown")
    phase = data.get("lucid_phase", "unknown")
    if plan not in {"unknown", "daily", "pro", "flex"} or phase not in {"unknown", "evaluation", "funded", "live"}:
        raise ValueError("Ongeldig Lucid-accounttype of ongeldige accountfase")
    high = frozenset(data.get("daily_high_impact", []))
    if not high <= {key for key, topic in TOPICS.items() if topic.currency == "USD"}:
        raise ValueError("Ongeldige categorie in daily_high_impact")
    sessions = data.get("sessions", {})

    def parse_session(name, defaults):
        if name not in sessions:
            return defaults
        start, end = [time.fromisoformat(value) for value in sessions[name]]
        if start.tzinfo is not None or end.tzinfo is not None or start >= end:
            raise ValueError(f"Ongeldige lokale sessietijden voor {name}")
        return start, end

    expectations = data.get("consensus", {})
    for key, item in expectations.items():
        if (not key or item["metric"] not in {topic.metric for topic in TOPICS.values() if topic.metric}
                or not math.isfinite(item["value"]) or urlsplit(item["url"]).scheme != "https"
                or not urlsplit(item["url"]).hostname):
            raise ValueError(f"Ongeldige marktverwachting voor {key}")
    return Settings(plan, phase, high, parse_session("london", Settings().london_times),
                    parse_session("new_york", Settings().new_york_times), expectations)


class Telegram:
    def __init__(self, *, need_chat=True):
        token = os.environ.get("NQ_TELEGRAM_BOT_TOKEN", "").strip()
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise ValueError("Stel NQ_TELEGRAM_BOT_TOKEN in met je eigen BotFather-token.")
        self.chat = os.environ.get("NQ_TELEGRAM_CHAT_ID", "").strip()
        if need_chat and not re.fullmatch(r"[1-9][0-9]*", self.chat):
            raise ValueError("Stel NQ_TELEGRAM_CHAT_ID in op het ID van je privéchat.")
        self.base = f"https://api.telegram.org/bot{token}/"
        self.http = Http()

    def call(self, method, parameters):
        body = self.http.request(self.base + method, parameters, label=f"Telegram {method}")
        try:
            response = json.loads(body)
            if response["ok"] is True:
                return response["result"]
        except (ValueError, KeyError, TypeError):
            pass
        raise SourceError(f"Telegram {method} · onverwacht antwoord")

    def send(self, content):
        result = self.call("sendMessage", {
            "chat_id": int(self.chat),
            "text": content,
            "link_preview_options": {"is_disabled": True},
        })
        if not isinstance(result, dict) or not isinstance(result.get("message_id"), int):
            raise SourceError("Telegram sendMessage · ontbrekend bericht-ID")

    def chats(self):
        updates = self.call("getUpdates", {"allowed_updates": ["message"], "limit": 100})
        chats = {}
        for update in updates:
            chat = update.get("message", {}).get("chat", {})
            if chat.get("type") == "private":
                chats[chat["id"]] = chat.get("username") or chat.get("first_name") or "privéchat"
        return chats


@contextmanager
def locked_store(path):
    # Voorkom dubbele verzending door twee processen op dezelfde Mac of Linux-host.
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError(f"Er draait al een NQ-service voor {path.name}.") from None
        store = Store(path)
        try:
            yield store
        finally:
            store.close()


def print_message(content):
    print(content, end="\n\n", flush=True)


def demo(settings):
    cases = [
        (
            "fed", "fomc", "Federal Reserve issues FOMC statement",
            datetime(2026, 12, 9, 19, tzinfo=UTC),
            "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm",
            "The Committee moved to raise the target range for the federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent.",
        ),
        (
            "bls", "cpi", "Consumer Price Index for October 2026",
            datetime(2026, 11, 10, 13, 30, tzinfo=UTC),
            "https://www.bls.gov/news.release/archives/cpi_11102026.htm",
            "CPI for all items increased 0.4 percent in October on a seasonally adjusted basis.",
        ),
    ]
    store = Store(":memory:")
    try:
        for source, topic, title, when, url, evidence in cases:
            event = schedule(topic, title, when, url)
            observed = when + timedelta(seconds=20)
            pre = reminder_alert(event, when - timedelta(minutes=10), settings, store)
            item = publication(Entry(source, topic, title, url, when, evidence))
            after = release_alert(item, [event], observed, settings, store)
            print_message(pre.text)
            print_message(after.text)
    finally:
        store.close()


def run(args, settings, live):
    sender = Telegram().send if live else print_message
    path = args.state_dir / ("live.sqlite" if live else "shadow.sqlite")
    with locked_store(path) as store:
        monitor = Monitor(settings, store, sender)
        LOGGER.info("NQ1! gestart · %s · controle elke %ss", "Telegram" if live else "lokaal", POLL_SECONDS)
        try:
            while True:
                start = monotonic()
                monitor.tick()
                if args.once:
                    return
                poll_wait = max(0.0, POLL_SECONDS - (monotonic() - start))
                sleep(min(poll_wait, monitor.seconds_until_reminder()))
        finally:
            monitor.close()


def inspect_sources(command, settings):
    store = Store(":memory:")
    monitor = Monitor(settings, store, print_message)
    now = datetime.now(UTC)
    try:
        entries = monitor.collect(now, calendar_only=command == "agenda", force=True)
        if command == "doctor":
            try:
                raw = monitor.http.request(BLS_API + BLS_SERIES["cpi"][0], label="BLS Data API")
                if json.loads(raw).get("status") != "REQUEST_SUCCEEDED":
                    raise ValueError("BLS Data API rapporteert geen succes")
                monitor.report_health("BLS Data API")
            except (SourceError, ValueError) as error:
                monitor.report_health("BLS Data API", error)
            print(f"{len(entries)} relevante publicaties aangetroffen in de opgehaalde feeds.")
        end = now + timedelta(days=14)
        print("Geplande meldingen voor de komende 14 dagen")
        for event in monitor.schedule():
            if now <= event.when <= end:
                fallback = " · opgeslagen BLS-kalender" if event.fallback else ""
                print(f"{nl_time(event.when)} · {session_label(event.when, settings)} · {event.title} · nieuwsrisico {TOPICS[event.topic].risk}{fallback}")
        unavailable = [label for label, status in monitor.health.items() if status != "bereikbaar"]
        if unavailable:
            print("Bronnen met een fout: " + ", ".join(unavailable))
            if command == "doctor":
                return 1
        return 0
    finally:
        monitor.close()
        store.close()


def main(argv=None):
    parser = argparse.ArgumentParser(description="NQ1!-nieuwsmeldingen uit gratis officiële bronnen.")
    parser.add_argument("--config", type=Path, help="optioneel JSON-configuratiebestand")
    parser.add_argument("--state-dir", type=Path, default=Path(".nq-data"))
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("demo", help="speel historische Fed- en CPI-voorbeelden lokaal af")
    commands.add_parser("doctor", help="controleer bronnen, kalenders en de BLS-data-API")
    commands.add_parser("agenda", help="bekijk de komende geplande publicaties")
    for name in ("watch", "run"):
        command = commands.add_parser(name, help="druk lokaal af" if name == "watch" else "stuur meldingen naar Telegram")
        command.add_argument("--once", action="store_true", help="voer één controle uit")
    commands.add_parser("telegram-chat", help="zoek je privéchat-ID nadat je /start hebt gestuurd")
    commands.add_parser("telegram-test", help="stuur één testbericht naar je ingestelde privéchat")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        settings = load_settings(args.config)
        if args.command == "demo":
            demo(settings)
        elif args.command in {"doctor", "agenda"}:
            return inspect_sources(args.command, settings)
        elif args.command == "telegram-chat":
            chats = Telegram(need_chat=False).chats()
            if not chats:
                raise ValueError("Open een privéchat met je bot, stuur /start en voer telegram-chat opnieuw uit.")
            for chat_id, name in chats.items():
                print(f"{chat_id} · {name}")
        elif args.command == "telegram-test":
            Telegram().send("NQ1! | Telegram-test geslaagd\nJe nieuwsassistent kan deze privéchat bereiken.")
            print("Telegram heeft het testbericht geaccepteerd.")
        else:
            run(args, settings, live=args.command == "run")
    except KeyboardInterrupt:
        return 0
    except (OSError, ValueError, TypeError, KeyError, SourceError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
