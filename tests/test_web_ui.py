"""UI upgrade: urgency colours, digest cards data, home-screen app files, safe page rendering. No network."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import re
import struct
import unittest
import zlib
from pathlib import Path

from app.digest import DigestConfig, DigestOrchestrator, DigestStore
from app.digest.models import DigestItem, DigestReport, MarketIndex, local_time_label
from app.web import icons
from app.web.server import PAGE_PATH, urgency
from tests.test_web import TOKEN, WebTestBase


def report(generated_at: str = "") -> DigestReport:
    generated_at = generated_at or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
    return DigestReport(
        generated_at=generated_at,
        sections={
            "market_news": [DigestItem(1, "market_news", "Bond market cautious", "RBI review ahead", "ET",
                                       "https://economictimes.indiatimes.com/a")],
            "ai_research": [DigestItem(2, "ai_research", "Planning agents", "New preprint", "arXiv",
                                       "https://arxiv.org/abs/1")],
            "topic:Kochi": [DigestItem(3, "topic:Kochi", "Metro extension", "", "Google News",
                                       "https://news.google.com/x")],
        },
        market_indices=[MarketIndex("^NSEI", "NIFTY 50", 24312.5, 200.0, 0.84, "2026-11-28T09:00:00Z")],
    )


class TestUrgency(unittest.TestCase):
    NOW = dt.datetime(2026, 11, 28, 12, 0)

    def test_levels(self):
        self.assertEqual(urgency("2026-11-28T11:59:00", self.NOW), "overdue")
        self.assertEqual(urgency("2026-11-28T12:30:00", self.NOW), "soon")
        self.assertEqual(urgency("2026-11-28T13:00:00", self.NOW), "soon")
        self.assertEqual(urgency("2026-11-28T13:01:00", self.NOW), "later")
        self.assertEqual(urgency("not a date", self.NOW), "later")
        self.assertEqual(urgency(None, self.NOW), "later")


class TestDigestModel(unittest.TestCase):
    def test_to_dict_is_plain_data(self):
        data = report().to_dict()
        json.dumps(data)  # must be serialisable
        self.assertEqual([s["key"] for s in data["sections"]], ["market_news", "ai_research", "topic:Kochi"])
        self.assertEqual(data["sections"][2]["title"], "Kochi")
        self.assertEqual(data["sections"][1]["title"], "AI and research")
        self.assertEqual(data["total_items"], 3)
        self.assertEqual(data["market_indices"][0]["name"], "NIFTY 50")

    def test_local_time_label(self):
        utc = dt.datetime(2026, 11, 28, 6, 56, tzinfo=dt.timezone.utc)
        expected = utc.astimezone().strftime("%d %b, %H:%M")
        self.assertEqual(local_time_label(utc.isoformat()), expected)
        self.assertEqual(local_time_label("garbage"), "garbage")

    def test_sections_are_not_numbered(self):
        text = report().format_text()
        self.assertNotIn("1. Stock Market", text)
        self.assertNotIn("2. Tech News", text)
        self.assertIn("MARKET", text)
        self.assertIn("2. Planning agents", text)  # items keep their numbers


class TestIcons(unittest.TestCase):
    def test_png_is_valid(self):
        data = icons.png_icon(48)
        self.assertTrue(data.startswith(b"\x89PNG\r\n\x1a\n"))
        width, height = struct.unpack(">II", data[16:24])
        self.assertEqual((width, height), (48, 48))
        idat = data[data.index(b"IDAT") + 4:]
        raw = zlib.decompress(idat[: struct.unpack(">I", data[data.index(b"IDAT") - 4:data.index(b"IDAT")])[0]])
        self.assertEqual(len(raw), 48 * (1 + 48 * 3))

    def test_manifest(self):
        data = json.loads(icons.manifest())
        self.assertEqual(data["display"], "standalone")
        self.assertEqual(data["start_url"], "/")
        self.assertEqual({i["src"] for i in data["icons"]}, {"/icon-192.png", "/icon-512.png", "/icon.svg"})


class TestServer(WebTestBase):
    def raw_get(self, path, host=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("GET", path, headers={"Host": host or f"127.0.0.1:{self.port}"})
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp, body

    def attach_digest(self, rep=None):
        store = DigestStore(":memory:")
        store.save_digest(rep or report())
        self.agent.digest = DigestOrchestrator(config=DigestConfig(enabled=True), store=store)
        self.addCleanup(store.close)

    def test_app_files_without_token(self):
        for path, kind in (("/manifest.webmanifest", "application/manifest+json"), ("/icon.svg", "image/svg+xml"),
                           ("/icon-192.png", "image/png")):
            resp, body = self.raw_get(path)
            self.assertEqual(resp.status, 200, path)
            self.assertEqual(resp.getheader("Content-Type"), kind)
            self.assertTrue(body)

    def test_app_files_check_host(self):
        resp, _ = self.raw_get("/manifest.webmanifest", host="evil.example")
        self.assertEqual(resp.status, 403)

    def test_csp_allows_manifest_only_from_self(self):
        resp, _ = self.raw_get("/")
        csp = resp.getheader("Content-Security-Policy")
        self.assertIn("manifest-src 'self'", csp)
        self.assertIn("default-src 'none'", csp)

    def test_today_urgency_and_headlines(self):
        now = dt.datetime.now()
        self.store.add_reminder("past", now - dt.timedelta(minutes=5))
        self.store.add_reminder("soon", now + dt.timedelta(minutes=20))
        self.store.add_reminder("later", now + dt.timedelta(hours=5))
        self.attach_digest()
        status, data, _ = self.request("GET", "/api/today")
        self.assertEqual(status, 200)
        levels = {r["text"]: r["urgency"] for r in data["reminders"]}
        self.assertEqual(levels, {"past": "overdue", "soon": "soon", "later": "later"})
        self.assertEqual([h["number"] for h in data["headlines"]], [1, 2, 3])
        self.assertTrue(data["digest_time"])

    def test_today_without_digest(self):
        status, data, _ = self.request("GET", "/api/today")
        self.assertEqual(data["headlines"], [])
        self.assertEqual(data["digest_time"], "")

    def test_digest_command_returns_cards_data(self):
        self.attach_digest()
        status, data, _ = self.request("POST", "/api/chat", {"message": "/digest"})
        self.assertTrue(data["ok"])
        self.assertIn("Planning agents", data["reply"])
        self.assertEqual(data["digest"]["total_items"], 3)
        status, data, _ = self.request("POST", "/api/chat", {"message": "/digest 2"})
        self.assertNotIn("digest", data)  # one item: text only

    def test_digest_command_when_off(self):
        status, data, _ = self.request("POST", "/api/chat", {"message": "/digest"})
        self.assertNotIn("digest", data)


class TestPageSafety(unittest.TestCase):
    page = Path(PAGE_PATH).read_text(encoding="utf-8")

    def test_inner_html_only_clears(self):
        for match in re.finditer(r"innerHTML\s*=\s*([^;]+);", self.page):
            self.assertEqual(match.group(1).strip(), '""')

    def test_links_are_checked_and_isolated(self):
        self.assertIn('u.protocol === "https:" || u.protocol === "http:"', self.page)
        self.assertIn('rel = "noopener noreferrer"', self.page)
        self.assertNotIn("insertAdjacentHTML", self.page)
        self.assertNotIn("document.write", self.page)

    def test_app_files_linked(self):
        self.assertIn('rel="manifest" href="/manifest.webmanifest"', self.page)
        self.assertIn('href="/icon-192.png"', self.page)
        self.assertIn("prefers-reduced-motion", self.page)


if __name__ == "__main__":
    unittest.main()
