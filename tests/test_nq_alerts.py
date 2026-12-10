import json
import unittest
from dataclasses import replace
from datetime import datetime, timedelta
from unittest.mock import patch

from nq_alerts.__main__ import Telegram
from nq_alerts.domain import UTC, Settings, lucid_check, nl_time, session_label
from nq_alerts.monitor import Monitor, Store, release_alert, reminder_alert
from nq_alerts.sources import (
    BLS_CALENDAR, FEEDS, Entry, SourceError, bls_api_release, parse_bls_calendar,
    parse_ecb_calendar, parse_fed_calendar, parse_feed, publication, schedule,
)

CPI_URL = "https://www.bls.gov/news.release/archives/cpi_11102026.htm"
FED_URL = "https://www.federalreserve.gov/newsevents/pressreleases/monetary20261209a.htm"
CPI = datetime(2026, 11, 10, 13, 30, tzinfo=UTC)
FED = datetime(2026, 12, 9, 19, 0, tzinfo=UTC)
SETTINGS = Settings()
BLS_ATOM = b'''<feed xmlns="http://www.w3.org/2005/Atom"><entry>
<title>CPI for all items increases 0.4% in October</title>
<link href="https://www.bls.gov/news.release/archives/cpi_11102026.htm"/>
<published>2026-11-10T07:55:47.272-05:00</published>
<content>The Consumer Price Index for All Urban Consumers rose 0.4 percent in October.</content>
</entry></feed>'''


class SourcesTest(unittest.TestCase):
    def test_atom_bls_feed_uses_feed_topic_and_content(self):
        item, = parse_feed(BLS_ATOM, *FEEDS["BLS CPI"])
        self.assertEqual(item.published.hour, 12)
        self.assertEqual(item.url, CPI_URL)
        self.assertEqual(publication(item).actual, 0.4)

    def test_rss_normalizes_duplicates_and_rejects_non_source_links(self):
        payload = b'''<rss><channel>
        <item><title>Federal Reserve issues FOMC statement</title>
        <link>https://www.federalreserve.gov//newsevents/pressreleases/monetary20261209a.htm?a=2</link>
        <pubDate>Wed, 9 Dec 2026 19:00:00 GMT</pubDate></item>
        <item><title>Federal Reserve issues FOMC statement</title>
        <link>https://example.test/unrelated</link>
        <pubDate>Wed, 9 Dec 2026 19:00:00 GMT</pubDate></item>
        </channel></rss>'''
        item, = parse_feed(payload, *FEEDS["Fed"])
        self.assertEqual(item.url, FED_URL)

    def test_bls_calendar_uses_new_york_dst_and_ignores_cancellation(self):
        payload = b"""BEGIN:VCALENDAR
BEGIN:VEVENT
UID:cpi-id
DTSTART;TZID=US-Eastern:20260311T083000
SUMMARY:Consumer Price Index
END:VEVENT
BEGIN:VEVENT
UID:cancelled
DTSTART;TZID=US-Eastern:20260312T083000
SUMMARY:Consumer Price Index
STATUS:CANCELLED
END:VEVENT
END:VCALENDAR"""
        event, = parse_bls_calendar(payload, BLS_CALENDAR)
        self.assertEqual(event.key, "cpi:cpi-id")
        self.assertEqual(nl_time(event.when), "11-03-2026 13:30:00 CET")
        self.assertEqual(session_label(event.when, SETTINGS), "London · vóór New York")
        after = datetime(2026, 4, 10, 12, 30, tzinfo=UTC)
        self.assertEqual(nl_time(after), "10-04-2026 14:30:00 CEST")

    def test_fed_calendar_only_matches_real_calendar_entries(self):
        page = b'''<h4 class="cal-nojs__rowTitle">FOMC</h4>
<div class="col-xs-2"><p>2:00 p.m.</p></div>
<div class="col-xs-7"><p>FOMC Meeting</p><p>Two-day meeting</p></div>
<div class="col-xs-3"><p>9</p></div>'''
        event, = parse_fed_calendar(page, "https://www.federalreserve.gov/newsevents/2026-december.htm")
        self.assertEqual(event.when, FED)
        self.assertEqual(nl_time(event.when), "09-12-2026 20:00:00 CET")

    def test_ecb_calendar_pairs_decision_and_press_conference(self):
        page = b'''<dl><dt>17/12/2026</dt><dd>Governing Council: monetary policy meeting (Day 2)</dd>
        <dt>05/01/2027</dt><dd>Non-monetary policy meeting (Day 2)</dd></dl>'''
        events = list(parse_ecb_calendar(page, "https://www.ecb.europa.eu/test"))
        self.assertEqual([(event.topic, event.when.hour, event.when.minute) for event in events],
                         [("ecb", 13, 15), ("ecb_press", 13, 45)])

    def test_bls_data_api_only_accepts_the_expected_reporting_month(self):
        event = schedule("cpi", "Consumer Price Index for October 2026", CPI, CPI_URL)
        data = {"status": "REQUEST_SUCCEEDED", "Results": {"series": [{
            "seriesID": "CUSR0000SA0",
            "data": [{"year": "2026", "period": "M09", "value": "336.298"}],
        }]}}
        self.assertIsNone(bls_api_release(json.dumps(data), event, CPI))
        data["Results"]["series"][0]["data"].append({"year": "2026", "period": "M10", "value": "337.476"})
        self.assertEqual(bls_api_release(json.dumps(data), event, CPI).actual, 0.4)


class AlertsTest(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.addCleanup(self.store.close)
        self.event = schedule("cpi", "Consumer Price Index for October 2026", CPI, CPI_URL)

    def test_ten_minute_reminder_and_changed_time(self):
        before = CPI - timedelta(minutes=10)
        self.assertIsNone(reminder_alert(self.event, before - timedelta(seconds=1), SETTINGS, self.store))
        alert = reminder_alert(self.event, before, SETTINGS, self.store)
        self.assertIn("Gepland over 10 min", alert.text)
        self.store.add(alert)
        self.store.sent(self.store.pending(before)[0], before)
        self.assertIsNone(reminder_alert(self.event, before, SETTINGS, self.store))
        later = schedule("cpi", self.event.title, CPI + timedelta(hours=1), CPI_URL, key=self.event.key)
        self.assertIn("Correctie publicatietijd", reminder_alert(later, before, SETTINGS, self.store).text)

    def test_delivered_duplicates_are_suppressed_but_changed_numbers_send_an_update(self):
        entry, = parse_feed(BLS_ATOM, *FEEDS["BLS CPI"])
        entry = replace(entry, published=CPI)
        now = CPI + timedelta(seconds=20)
        first = release_alert(publication(entry), [self.event], now, SETTINGS, self.store)
        self.store.add(first)
        self.store.sent(self.store.pending(now)[0], now)
        self.assertIsNone(release_alert(publication(entry), [self.event], now, SETTINGS, self.store))
        item = publication(entry, "CPI for all items rose 0.5 percent in October.")
        changed = release_alert(item, [self.event], now, SETTINGS, self.store)
        self.assertIn("Correctie / aangevulde publicatie", changed.text)
        self.assertIn("0,5%", changed.text)
        self.store.add(changed)
        self.store.sent(self.store.pending(now)[0], now)
        restored = release_alert(publication(entry), [self.event], now, SETTINGS, self.store)
        self.assertIn("0,4%", restored.text)

    def test_fed_actual_from_historical_decision(self):
        item = publication(Entry(
            "fed", "fomc", "Federal Reserve issues FOMC statement", FED_URL, FED,
            "The Committee moved to raise the target range for the federal funds rate by 1/4 percentage point to 4 to 4-1/4 percent.",
        ))
        self.assertIn("verhoogt", item.summary)
        self.assertIn("4–4-1/4%", item.summary)

    def test_lucid_checks_use_verified_phase_and_confirmed_impact(self):
        self.assertIn("status onbekend", lucid_check("cpi", CPI, SETTINGS))
        self.assertIn("staat handel", lucid_check("cpi", CPI, Settings("flex", "funded")))
        self.assertIn("evaluatievenster is onbekend", lucid_check("cpi", CPI, Settings("daily", "evaluation")))
        self.assertIn("Als Lucid", lucid_check("cpi", CPI, Settings("daily", "funded")))
        result = lucid_check("cpi", CPI, Settings("daily", "funded", frozenset({"cpi"})))
        self.assertIn("14:29:00 CET t/m 10-11-2026 14:31:00 CET", result)

    def test_monitor_holds_bls_staged_timestamp_until_scheduled_release(self):
        current = [CPI - timedelta(minutes=1)]
        messages = []
        monitor = Monitor(SETTINGS, self.store, messages.append, now=lambda: current[0])
        self.addCleanup(monitor.close)
        monitor.calendars["test"] = [self.event]
        entries = [list(parse_feed(BLS_ATOM, *FEEDS["BLS CPI"])), [], []]
        with patch.object(monitor, "collect", side_effect=entries), patch.object(monitor, "materialize", side_effect=publication):
            monitor.tick()
            self.assertEqual(len(messages), 1)
            self.assertIn("Gepland", messages[0])
            current[0] = CPI + timedelta(seconds=20)
            monitor.tick()
            monitor.tick()
        self.assertEqual(len(messages), 2)
        self.assertIn("14:30:00 CET", messages[1])
        self.assertIn("0,4%", messages[1])
        record = self.store.db.execute("SELECT source_at, sent_at FROM alerts ORDER BY id DESC LIMIT 1").fetchone()
        self.assertIsNone(record["source_at"])
        self.assertEqual(datetime.fromisoformat(record["sent_at"]) - CPI, timedelta(seconds=20))

    def test_failed_telegram_send_stays_in_outbox_and_retries(self):
        before = CPI - timedelta(minutes=10)
        self.store.add(reminder_alert(self.event, before, SETTINGS, self.store))
        send = unittest.mock.Mock(side_effect=[SourceError("Telegram niet bereikbaar"), None])
        monitor = Monitor(SETTINGS, self.store, send, now=lambda: before)
        self.addCleanup(monitor.close)
        monitor.deliver()
        self.assertEqual(len(self.store.pending(before)), 1)
        monitor.retry_delivery_after = 0
        monitor.deliver()
        self.assertEqual(len(self.store.pending(before)), 0)
        self.assertEqual(send.call_count, 2)

    @patch.dict("os.environ", {"NQ_TELEGRAM_BOT_TOKEN": "123:fake", "NQ_TELEGRAM_CHAT_ID": "456"})
    def test_telegram_send_payload(self):
        telegram = Telegram()
        with patch.object(telegram.http, "request", return_value=b'{"ok":true,"result":{"message_id":1}}') as request:
            telegram.send("NQ1! | Test")
        payload = request.call_args.args[1]
        self.assertEqual(payload["chat_id"], 456)
        self.assertEqual(payload["text"], "NQ1! | Test")
        self.assertTrue(payload["link_preview_options"]["is_disabled"])


if __name__ == "__main__":
    unittest.main()
