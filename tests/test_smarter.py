"""Phase 12 Step 1: Smarter answers backend tests (profile, visuals, search_news, /now, /practice)."""

from __future__ import annotations

import datetime as dt
import http.client
import json
import re
import tempfile
import threading
import unittest
from typing import Any, Callable, Optional

from app.cloud.context import build_cloud_messages
from app.cloud.log import CloudLog
from app.cloud.service import CloudConfig, CloudService
from app.core.agent import Agent
from app.core.config import Settings
from app.interfaces.cli import CLI
from app.live.service import LIVE_SYSTEM_PROMPT, LiveService
from app.live.store import LiveStore
from app.memory.persistent import SQLitePersistentMemory
from app.memory.short_term import ShortTermMemory
from app.personal.store import PersonalStore
from app.personal.tools import AddNoteTool
from app.practice import (
    MAX_ANSWER_CHARS,
    MAX_QUESTION_CHARS,
    MAX_SCENARIO_CHARS,
    format_practice_text,
    parse_practice_response,
    validate_practice_data,
)
from app.profile import (
    MAX_INTERESTS,
    MAX_INTEREST_CHARS,
    default_profile,
    load_profile,
    save_profile,
)
from app.providers.base import AIProvider, Message, MessageRole, ProviderResponse, ToolCallRequest
from app.providers.dual_provider import DualModelProvider
from app.research import ResearchStore, SourceLedger
from app.research.fetcher import FetchedPage, FetchError
from app.research.orchestrator import ResearchLimits, ResearchOrchestrator
from app.research.sources import NewsSource, SearchHit
from app.research.tools import (
    RESEARCH_TOOL_NAMES,
    ReadWebPageTool,
    SearchNewsTool,
    SearchPapersTool,
    SearchWikipediaTool,
    create_research_tools,
)
from app.security.permissions import PermissionScope
from app.tools.base import AutonomyLevel
from app.tools.registry import ToolRegistry
from app.visuals import VISUAL_SYSTEM_INSTRUCTION, validate_visuals
from app.web.phone import PhoneAuth
from app.web.server import KrisWebApp, create_server

GOOGLE_NEWS_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0">
  <channel>
    <title>Search News</title>
    <item>
      <title>RBI keeps repo rate steady at 6.5% - The Hindu</title>
      <link>https://example.com/rbi-rate</link>
      <description>RBI keeps repo rate steady at 6.5% - The Hindu</description>
      <pubDate>Tue, 15 Dec 2026 09:30:00 GMT</pubDate>
    </item>
    <item>
      <title>Analysts expect inflation to ease in early 2027 - Mint</title>
      <link>https://example.com/inflation-mint</link>
      <description>Economists forecast headline CPI moderation over the next quarter.</description>
      <pubDate>Mon, 14 Dec 2026 11:00:00 GMT</pubDate>
    </item>
  </channel>
</rss>"""


class RecordingProvider(AIProvider):
    """Offline fake provider supporting fixed/callable responses and recording calls."""

    def __init__(self, handler: Any, model: str = "fake-chat") -> None:
        super().__init__(model=model, settings=Settings(max_short_term_messages=40, max_input_length=12000))
        self.handler = handler
        self.calls: list[tuple[list[Message], Optional[list[dict[str, Any]]]]] = []
        self.on_token: Optional[Callable[[str], None]] = None

    def generate_response(
        self,
        messages: list[Message],
        tools: Optional[list[dict[str, Any]]] = None,
    ) -> ProviderResponse:
        self.calls.append((list(messages), tools))
        val = self.handler(messages, tools, len(self.calls)) if callable(self.handler) else self.handler
        if isinstance(val, ProviderResponse):
            return val
        if self.on_token is not None and isinstance(val, str):
            self.on_token(val)
        return ProviderResponse(model=self.model, content=str(val))


class FakeFetcher:
    def __init__(self, responses: dict[str, str]) -> None:
        self.responses = responses
        self.urls: list[str] = []

    def get(self, url: str, headers: Optional[dict[str, str]] = None) -> FetchedPage:
        self.urls.append(url)
        for prefix, body in self.responses.items():
            if url == prefix or url.startswith(prefix):
                return FetchedPage(
                    url=url,
                    final_url=url,
                    status=200,
                    content_type="application/xml",
                    charset="utf-8",
                    body=body.encode("utf-8"),
                    truncated=False,
                    retrieved_at="2026-12-16T08:00:00Z",
                )
        raise FetchError(f"Unexpected test URL: {url}")


class FakeSource:
    def __init__(self, name: str, hits: list[SearchHit]) -> None:
        self.name = name
        self.hits = hits
        self.calls: list[str] = []

    def search(self, query: str, limit: int = 5, **options: Any) -> list[SearchHit]:
        self.calls.append(query)
        return self.hits[:limit]


class TestAnswerProfile(unittest.TestCase):
    def setUp(self) -> None:
        self.pstore = PersonalStore(":memory:")

    def tearDown(self) -> None:
        self.pstore.close()

    def test_defaults_validation_and_storage(self) -> None:
        self.assertEqual(
            load_profile(self.pstore),
            {
                "language": "en",
                "level": "intermediate",
                "length": "normal",
                "interests": [],
                "scenarios": True,
            },
        )

        # Corrupt JSON in DB falls back cleanly to defaults
        self.pstore.set_meta("answer_profile", "{not valid json")
        self.assertEqual(load_profile(self.pstore), default_profile())

        # Partial update, unknown keys ignored, interests capped & deduplicated & HTML stripped
        long_interest = "a" * (MAX_INTEREST_CHARS + 30)
        raw_interests = [f"<b>{long_interest}</b>", "Video Editing", "video editing"] + [
            f"topic{i}" for i in range(12)
        ]
        saved = save_profile(
            self.pstore,
            {
                "language": "both",
                "level": "expert",
                "length": "detailed",
                "interests": raw_interests,
                "scenarios": False,
                "evil_extra_key": "should_be_ignored",
            },
        )
        self.assertEqual(saved["language"], "both")
        self.assertEqual(saved["level"], "expert")
        self.assertEqual(saved["length"], "detailed")
        self.assertFalse(saved["scenarios"])
        self.assertNotIn("evil_extra_key", saved)
        self.assertEqual(len(saved["interests"]), MAX_INTERESTS)
        self.assertEqual(len(saved["interests"][0]), MAX_INTEREST_CHARS)
        self.assertNotIn("<b>", saved["interests"][0])

        # Reloads identically from SQLite meta
        self.assertEqual(load_profile(self.pstore), saved)

        # Invalid values rejected in strict update
        with self.assertRaises(ValueError):
            save_profile(self.pstore, {"language": "fr"})
        with self.assertRaises(ValueError):
            save_profile(self.pstore, {"level": "wizard"})
        with self.assertRaises(ValueError):
            save_profile(self.pstore, {"length": "epic"})
        with self.assertRaises(ValueError):
            save_profile(self.pstore, {"scenarios": "yes"})  # must be bool
        with self.assertRaises(ValueError):
            save_profile(self.pstore, {"interests": "not a list"})

    def test_profile_in_agent_research_cloud_live_and_privacy(self) -> None:
        save_profile(
            self.pstore,
            {
                "language": "both",
                "level": "beginner",
                "length": "short",
                "interests": ["video editing", "secret hobby xyz"],
                "scenarios": True,
            },
        )
        prof = load_profile(self.pstore)

        # 1. Agent build_context
        persistent = SQLitePersistentMemory(":memory:")
        provider = RecordingProvider("Ok!")
        agent = Agent(
            provider=provider,
            memory=ShortTermMemory(),
            tool_registry=ToolRegistry(),
            settings=Settings(max_short_term_messages=20),
            persistent_memory=persistent,
            personal_store=self.pstore,
        )
        ctx = agent.build_context("How do codecs work?")
        sys_txt = ctx[0].content
        self.assertIn("Malayalam", sys_txt)
        self.assertIn("beginner", sys_txt)
        self.assertIn("video editing", sys_txt)
        self.assertIn("kris-visual", sys_txt)
        persistent.close()

        # 2. Research ANSWER_PROMPT
        rstore = ResearchStore(":memory:")
        ledger = SourceLedger(rstore)
        reg = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_1)
        wiki = FakeSource("wikipedia", [SearchHit("Codec", "https://en.wikipedia.org/wiki/Codec", "A codec encodes media", "encyclopedia", "2026")])
        fetcher = FakeFetcher({"https://en.wikipedia.org/wiki/Codec": "<p>A codec compresses video.</p>"})
        wtool = SearchWikipediaTool(wiki)
        wtool.ledger = ledger
        rtool = ReadWebPageTool(fetcher, ledger=ledger)
        reg.register(wtool)
        reg.register(rtool)
        scope = PermissionScope(max_autonomy_level=AutonomyLevel.LEVEL_1, allowed_tools=frozenset({"search_wikipedia", "read_web_page"}))

        def research_handler(msgs: list[Message], tools: Any, call_no: int) -> str:
            first = msgs[0].content
            if first.startswith("You plan"):
                return '{"queries": [{"q": "codec", "sources": ["wikipedia"]}]}'
            if first.startswith("You extract"):
                return '{"facts": ["A codec compresses digital video and audio streams."]}'
            return "## Answer\nA codec encodes media [1].\n## Where sources disagree\nNo disagreements found.\n## What I could not find\nNothing."

        rprov = RecordingProvider(research_handler)
        orch = ResearchOrchestrator(reg, scope, ledger, rprov, personal_store=self.pstore)
        orch.run("What is a codec?")
        ans_sys = rprov.calls[-1][0][0].content
        self.assertIn("Malayalam", ans_sys)
        self.assertIn("beginner", ans_sys)
        self.assertIn("video editing", ans_sys)
        self.assertIn("kris-visual", ans_sys)
        rstore.close()

        # 3. Cloud /deep context: language, level, length ONLY; NEVER interests or scenarios
        cloud_msgs, _ = build_cloud_messages("Explain B-trees", [], 0, model="claude-sonnet-4", label="OmniRoute", profile=prof)
        cloud_sys = cloud_msgs[0].content
        self.assertIn("Malayalam", cloud_sys)
        self.assertIn("beginner", cloud_sys)
        self.assertIn("short", cloud_sys)
        self.assertNotIn("video editing", cloud_sys)
        self.assertNotIn("secret hobby xyz", cloud_sys)
        self.assertNotIn("real-world examples", cloud_sys)
        self.assertIn("kris-visual", cloud_sys)

        # 4. Live mode: keeps 1-3 spoken sentences rule, overrides 'both' language to spoken turn language, NO interests/visuals
        live_store = LiveStore(":memory:")
        live_local = RecordingProvider("Hello!")
        live_svc = LiveService(live_store, live_local, personal_store=self.pstore)
        sid = live_svc.start("local")["session_id"]
        live_svc.turn(sid, "Hi Kris", source="voice")
        live_sys = live_local.calls[-1][0][0].content
        self.assertTrue(live_sys.startswith(LIVE_SYSTEM_PROMPT))
        self.assertIn("1 to 3 short sentences", live_sys)
        self.assertIn("The user just spoke English; reply in that language.", live_sys)
        self.assertNotIn("keeping English technical terms", live_sys)
        self.assertIn("beginner", live_sys)
        self.assertNotIn("video editing", live_sys)
        self.assertNotIn("secret hobby xyz", live_sys)
        self.assertNotIn("kris-visual", live_sys)
        live_store.close()


class TestVisualBlocks(unittest.TestCase):
    def _extract_visual(self, text: str) -> list[dict[str, Any]]:
        matches = re.findall(r"```kris-visual\s*\n(.*?)```", text, flags=re.DOTALL)
        return [json.loads(m) for m in matches]

    def test_all_five_valid_visual_types_normalized_and_stripped(self) -> None:
        samples = [
            {
                "type": "steps",
                "title": "<b>Deploy</b> Flow",
                "unknown": "drop-me",
                "items": [
                    {"title": "Step 1", "text": "Build artifact", "extra": 1},
                    {"title": "Step 2", "text": "Run tests"},
                ],
            },
            {
                "type": "compare",
                "title": "DBs",
                "columns": ["Engine", "Type"],
                "rows": [["SQLite", "Embedded " + ("x" * 100)], ["Postgres", "Server"]],
            },
            {
                "type": "timeline",
                "title": "History",
                "events": [
                    {"when": "2020", "title": "Start", "text": "Founded"},
                    {"when": "2024", "title": "V2", "text": "Launched"},
                ],
            },
            {
                "type": "bars",
                "title": "Latency",
                "unit": "ms",
                "bars": [{"label": "Local", "value": 24}, {"label": "Cloud", "value": 120.5}],
            },
            {
                "type": "mindmap",
                "title": "Overview",
                "center": "RAG",
                "branches": [
                    {"label": "Index", "children": ["Chunking", "Embeddings"]},
                    {"label": "Query", "children": ["Search", "Rerank"]},
                ],
            },
        ]

        for sample in samples:
            wrapped = f"Intro\n```kris-visual\n{json.dumps(sample)}\n```\nOutro"
            out = validate_visuals(wrapped)
            blocks = self._extract_visual(out)
            self.assertEqual(len(blocks), 1, msg=f"Expected valid visual for {sample['type']}: {out}")
            self.assertEqual(blocks[0]["type"], sample["type"])
            self.assertNotIn("unknown", blocks[0])
            if sample["type"] == "steps":
                self.assertEqual(blocks[0]["title"], "Deploy Flow")
                self.assertNotIn("extra", blocks[0]["items"][0])
            if sample["type"] == "compare":
                self.assertLessEqual(len(blocks[0]["rows"][0][1]), 80)

    def test_common_model_typos_are_repaired_but_still_validated(self) -> None:
        # Extra "[" opening a row (seen live from gemini, Malayalam table) + a trailing comma
        raw = (
            '{"type": "compare", "title": "ഹീറ്റ് പമ്പ് vs ഗ്യാസ് ബോയിലർ", '
            '"columns": ["സവിശേഷത", "ഹീറ്റ് പമ്പ്", "ഗ്യാസ് ബോയിലർ"], '
            '"rows": [["പ്രവർത്തനം", "ചൂട് വലിച്ചെടുക്കുന്നു", "വാതകം കത്തിക്കുന്നു"], '
            '[["ഊർജ്ജം", "വൈദ്യുതി", "ഗ്യാസ്"],]}'
        )
        out = validate_visuals(f"Intro\n```kris-visual\n{raw}\n```\nAfter")
        blocks = self._extract_visual(out)
        self.assertEqual(len(blocks), 1)
        self.assertEqual(blocks[0]["rows"][1], ["ഊർജ്ജം", "വൈദ്യുതി", "ഗ്യാസ്"])
        self.assertIn("Intro", out)
        self.assertIn("After", out)

        # A repaired block must still pass the strict checks (NaN stays refused)
        nan_raw = '{"type": "bars", "title": "T", "bars": [{"label": "a", "value": NaN},]}'
        nan_out = validate_visuals(f"```kris-visual\n{nan_raw}\n```")
        self.assertNotIn("```kris-visual", nan_out)

    def test_invalid_bad_json_caps_non_finite_and_max_two(self) -> None:
        # Bad JSON -> plain text, no kris-visual fence
        bad_json = validate_visuals("Here:\n```kris-visual\n{not json\n```")
        self.assertNotIn("```kris-visual", bad_json)
        # Unreadable data shows a short note, never raw JSON
        self.assertIn("A diagram was skipped", bad_json)
        self.assertNotIn("{not json", bad_json)

        # Unknown type -> plain text
        unknown = validate_visuals('```kris-visual\n{"type": "pie", "title": "Share"}\n```')
        self.assertNotIn("```kris-visual", unknown)

        # Non-finite numbers (NaN / Infinity) -> rejected -> plain text
        nan_out = validate_visuals(
            '```kris-visual\n{"type": "bars", "title": "Bad", "bars": [{"label": "A", "value": NaN}, {"label": "B", "value": 10}]}\n```'
        )
        self.assertNotIn("```kris-visual", nan_out)
        self.assertNotIn("```", nan_out)
        self.assertIn("A diagram was skipped", nan_out)
        self.assertNotIn("NaN", nan_out)

        # Too big / out of range -> plain text
        too_many_steps = {
            "type": "steps",
            "title": "Long",
            "items": [{"title": f"S{i}", "text": "t"} for i in range(11)],
        }
        self.assertNotIn("```kris-visual", validate_visuals(f"```kris-visual\n{json.dumps(too_many_steps)}\n```"))

        too_many_cols = {
            "type": "compare",
            "columns": ["A", "B", "C", "D", "E", "F"],
            "rows": [["1", "2", "3", "4", "5", "6"]],
        }
        self.assertNotIn("```kris-visual", validate_visuals(f"```kris-visual\n{json.dumps(too_many_cols)}\n```"))

        too_many_children = {
            "type": "mindmap",
            "center": "Core",
            "branches": [
                {"label": "B1", "children": ["1", "2", "3", "4", "5", "6", "7"]},
                {"label": "B2", "children": ["a"]},
            ],
        }
        self.assertNotIn("```kris-visual", validate_visuals(f"```kris-visual\n{json.dumps(too_many_children)}\n```"))

        # Max 2 blocks: 3rd valid block becomes plain text
        b1 = json.dumps({"type": "bars", "title": "B1", "bars": [{"label": "x", "value": 1}, {"label": "y", "value": 2}]})
        b2 = json.dumps({"type": "steps", "title": "B2", "items": [{"title": "S1", "text": "a"}, {"title": "S2", "text": "b"}]})
        b3 = json.dumps({"type": "timeline", "title": "B3", "events": [{"when": "2025", "title": "E1", "text": "c"}, {"when": "2026", "title": "E2", "text": "d"}]})
        three = f"```kris-visual\n{b1}\n```\n\n```kris-visual\n{b2}\n```\n\n```kris-visual\n{b3}\n```"
        out3 = validate_visuals(three)
        self.assertEqual(len(self._extract_visual(out3)), 2)
        self.assertIn("B3:", out3)
        self.assertIn("E1", out3)

    def test_validate_visuals_runs_on_agent_and_cloud_deep_before_saving(self) -> None:
        bad_block = 'Answer.\n```kris-visual\n{"type": "bars", "title": "Bad", "bars": [{"label": "A", "value": Infinity}, {"label": "B", "value": 5}]}\n```'
        # Agent chat
        persistent = SQLitePersistentMemory(":memory:")
        pstore = PersonalStore(":memory:")
        provider = RecordingProvider(bad_block)
        agent = Agent(
            provider=provider,
            memory=ShortTermMemory(),
            tool_registry=ToolRegistry(),
            settings=Settings(max_short_term_messages=10),
            persistent_memory=persistent,
            personal_store=pstore,
        )
        res = agent.process("Show bars")
        self.assertTrue(res.success)
        self.assertNotIn("```kris-visual", res.content)
        self.assertNotIn("```kris-visual", agent.memory.get_messages()[-1].content)
        agent.close()

        # Cloud /deep
        with tempfile.TemporaryDirectory() as tmp:
            cfg = CloudConfig(enabled=True, base_url="http://localhost:20128/v1", api_key="sk-secret", model="claude-sonnet-4", name="OmniRoute")
            cprov = RecordingProvider(bad_block, model="claude-sonnet-4")
            svc = CloudService(config=cfg, provider=cprov, log=CloudLog(f"{tmp}/cloud.jsonl"))
            req_id, _, _ = svc.prepare_deep("Deep question", [])
            ok, content, _, _ = svc.execute_pending(req_id)
            self.assertTrue(ok)
            self.assertNotIn("```kris-visual", content)


class TestNewsAndNow(unittest.TestCase):
    def test_search_news_parsing_untrusted_and_readonly_lock(self) -> None:
        fetcher = FakeFetcher({"https://news.google.com/rss/search": GOOGLE_NEWS_RSS})
        source = NewsSource(fetcher=fetcher)
        tool = SearchNewsTool(source=source)
        self.assertEqual(tool.autonomy_level, AutonomyLevel.LEVEL_0)
        self.assertTrue(tool.returns_untrusted_content)
        self.assertIn("search_news", RESEARCH_TOOL_NAMES)

        pstore = PersonalStore(":memory:")
        reg = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_2)
        reg.register(tool)
        note_tool = AddNoteTool(pstore)
        reg.register(note_tool)
        scope = PermissionScope(max_autonomy_level=AutonomyLevel.LEVEL_2, allowed_tools=frozenset({"search_news", "add_note"}))

        def lock_handler(msgs: list[Message], tools: Any, call_no: int) -> Any:
            if call_no == 1:
                return ProviderResponse(
                    model="fake",
                    content="",
                    tool_calls=(ToolCallRequest(id="t1", name="search_news", arguments={"query": "RBI repo rate"}),),
                )
            if call_no == 2:
                # Verify add_note (LEVEL_1) was stripped from authorized tools after untrusted search_news
                offered = {t["name"] for t in (tools or [])}
                assert "add_note" not in offered
                return ProviderResponse(
                    model="fake",
                    content="",
                    tool_calls=(ToolCallRequest(id="t2", name="add_note", arguments={"text": "hijacked"}),),
                )
            return ProviderResponse(model="fake", content="RBI kept the repo rate at 6.5% [1].")

        agent = Agent(
            provider=RecordingProvider(lock_handler),
            memory=ShortTermMemory(),
            tool_registry=reg,
            settings=Settings(max_short_term_messages=20),
            personal_store=pstore,
            scope=scope,
        )
        res = agent.process("Latest RBI repo rate news")
        self.assertTrue(res.success)
        self.assertIn("https://news.google.com/rss/search?", fetcher.urls[0])
        self.assertIn("when%3A7d", fetcher.urls[0])
        self.assertEqual(pstore.search_notes(), [])  # blocked by read-only lock!

        # Check tool output format directly
        raw_res = reg.execute("search_news", {"query": "RBI repo rate"}, scope=scope)
        self.assertTrue(raw_res.success)
        self.assertIn("<search_results>", raw_res.data["results"])
        self.assertIn("The Hindu", raw_res.data["results"])
        self.assertIn("untrusted", raw_res.data["source"].lower())
        pstore.close()

    def test_now_uses_news_only_and_recency_prompt(self) -> None:
        rstore = ResearchStore(":memory:")
        ledger = SourceLedger(rstore)
        pstore = PersonalStore(":memory:")
        fetcher = FakeFetcher(
            {
                "https://news.google.com/rss/search": GOOGLE_NEWS_RSS,
                "https://example.com/rbi-rate": "<p>On 15 Dec 2026 RBI kept rates steady at 6.5%.</p>",
                "https://example.com/inflation-mint": "<p>Mint forecasts CPI may ease in Q1 2027.</p>",
            }
        )
        wiki = FakeSource("wikipedia", [SearchHit("RBI", "https://en.wikipedia.org/wiki/RBI", "Central bank", "encyclopedia", "2020")])
        papers = FakeSource("openalex", [])
        tools = [
            SearchNewsTool(NewsSource(fetcher)),
            SearchWikipediaTool(wiki),
            SearchPapersTool([papers]),
            ReadWebPageTool(fetcher, ledger=ledger),
        ]
        reg = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_1)
        for t in tools:
            if hasattr(t, "ledger"):
                t.ledger = ledger
            reg.register(t)
        scope = PermissionScope(
            max_autonomy_level=AutonomyLevel.LEVEL_1,
            allowed_tools=frozenset({"search_news", "search_wikipedia", "search_papers", "read_web_page"}),
        )

        def now_handler(msgs: list[Message], tools: Any, call_no: int) -> str:
            first = msgs[0].content
            if first.startswith("You plan"):
                # Even if model tries to ask for wikipedia, orchestrator must force news only
                return '{"queries": [{"q": "RBI rate", "sources": ["news", "wikipedia"]}]}'
            if first.startswith("You extract"):
                return '{"facts": ["On 15 Dec 2026, RBI kept the repo rate at 6.5%."]}'
            return (
                "## Answer\n"
                "As of 16 December 2026, RBI held the repo rate at 6.5% on 15 Dec 2026 [1]. "
                "Prediction (Mint): inflation may ease in Q1 2027 [2].\n"
                "## Where sources disagree\nNo disagreements found.\n"
                "## What I could not find\nNothing.\n"
                '```kris-visual\n{"type": "steps", "items": [{"title": "BadTooShort"}]}\n```'
            )

        prov = RecordingProvider(now_handler)
        orch = ResearchOrchestrator(reg, scope, ledger, prov, limits=ResearchLimits(max_pages=2), personal_store=pstore)
        answer = orch.run_now("RBI rates", today=dt.date(2026, 12, 16))

        self.assertEqual(wiki.calls, [])
        self.assertEqual(papers.calls, [])
        self.assertIn("16 December 2026", prov.calls[-1][0][0].content)
        self.assertIn("as of 16 December 2026", prov.calls[-1][0][0].content)
        self.assertIn("prediction with its source", prov.calls[-1][0][0].content.lower())
        self.assertIn("Sources:", answer)
        self.assertIn("Confidence:", answer)
        self.assertNotIn("```kris-visual", answer)  # invalid visual converted to plain text
        rstore.close()
        pstore.close()


class TestPracticeAndEndpointsAndCLI(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.pstore = PersonalStore(":memory:")
        self.persistent = SQLitePersistentMemory(":memory:")
        self.rstore = ResearchStore(":memory:")
        self.ledger = SourceLedger(self.rstore)

        def smart_handler(msgs: list[Message], tools: Any, call_no: int) -> str:
            sys_txt = msgs[0].content
            if "scenario practice questions" in sys_txt:
                return json.dumps(
                    {
                        "questions": [
                            {
                                "scenario": "<b>Client</b> sends 4K RAW footage on a slow drive.",
                                "question": "How should you proxy-edit smoothly?",
                                "answer": "Generate low-res ProRes proxies first and relink for export.",
                                "extra": "drop",
                            },
                            {
                                "scenario": "Audio clips peak above 0 dB during dialogue.",
                                "question": "What fix preserves dynamics without distortion?",
                                "answer": "Lower clip gain and apply gentle compression before a -1 dBTP limiter.",
                            },
                            {
                                "scenario": "Render stalls on timeline effects.",
                                "question": "What quick workflow isolates the bottleneck?",
                                "answer": "Render-in-place heavy nodes or bypass LUTs temporarily.",
                            },
                        ]
                    }
                )
            if sys_txt.startswith("You plan"):
                return '{"queries": [{"q": "AI chips", "sources": ["news"]}]}'
            if sys_txt.startswith("You extract"):
                return '{"facts": ["On 15 Dec 2026, new edge AI chips were announced."]}'
            if sys_txt.startswith("You are KRIS AI writing a research answer"):
                return (
                    "## Answer\nAs of 16 December 2026, new edge AI chips launched on 15 Dec 2026 [1].\n"
                    "## Where sources disagree\nNo disagreements found.\n"
                    "## What I could not find\nPricing."
                )
            return "Normal chat reply."

        self.chat_provider = RecordingProvider(smart_handler, model="fake-chat")
        self.tool_provider = RecordingProvider(smart_handler, model="fake-tool")
        self.dual = DualModelProvider(tool_provider=self.tool_provider, chat_provider=self.chat_provider)

        fetcher = FakeFetcher(
            {
                "https://news.google.com/rss/search": GOOGLE_NEWS_RSS,
                "https://example.com/": "<p>New edge AI chips announced Dec 15 2026.</p>",
            }
        )
        reg = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_1)
        for t in create_research_tools(fetcher=fetcher, ledger=self.ledger):
            reg.register(t)
        scope = PermissionScope(max_autonomy_level=AutonomyLevel.LEVEL_1, allowed_tools=frozenset(RESEARCH_TOOL_NAMES))

        self.agent = Agent(
            provider=self.dual,
            memory=ShortTermMemory(),
            tool_registry=reg,
            settings=Settings(max_short_term_messages=20),
            persistent_memory=self.persistent,
            personal_store=self.pstore,
            scope=scope,
        )
        self.agent.research_orchestrator = ResearchOrchestrator(
            reg, scope, self.ledger, self.chat_provider, limits=ResearchLimits(max_pages=2), personal_store=self.pstore
        )
        self.auth = PhoneAuth(f"{self.tmp.name}/phone.json")
        self.auth.set_password("secret-pw-123")
        self.web_app = KrisWebApp(self.agent, self.pstore, token="tok-smart-123")
        self.server = create_server(
            self.web_app,
            0,
            allowed_hosts=["kris-smart.tail1234.ts.net"],
            remote_auth=self.auth,
        )
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.agent.close()
        self.rstore.close()
        self.tmp.cleanup()

    def call(
        self,
        method: str,
        path: str,
        body: Optional[dict[str, Any]] = None,
        *,
        token: Optional[str] = "tok-smart-123",
        host: Optional[str] = None,
    ) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers: dict[str, str] = {"Host": host or f"127.0.0.1:{self.port}"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        if token is not None:
            headers["X-Kris-Token"] = token
        conn.request(method, path, body=json.dumps(body).encode() if body is not None else None, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, raw

    def test_practice_validation_limits(self) -> None:
        with self.assertRaises(ValueError):
            validate_practice_data({"questions": []})
        too_many = [{"scenario": "S", "question": "Q", "answer": "A"} for _ in range(6)]
        with self.assertRaises(ValueError):
            validate_practice_data({"questions": too_many})
        with self.assertRaises(ValueError):
            parse_practice_response("not json at all")

        res = validate_practice_data(
            {
                "questions": [
                    {
                        "scenario": "<script>x</script>" + ("s" * (MAX_SCENARIO_CHARS + 50)),
                        "question": "q" * (MAX_QUESTION_CHARS + 50),
                        "answer": "a" * (MAX_ANSWER_CHARS + 50),
                        "extra": 123,
                    }
                ]
            }
        )
        item = res["questions"][0]
        self.assertLessEqual(len(item["scenario"]), MAX_SCENARIO_CHARS)
        self.assertLessEqual(len(item["question"]), MAX_QUESTION_CHARS)
        self.assertLessEqual(len(item["answer"]), MAX_ANSWER_CHARS)
        self.assertNotIn("<script>", item["scenario"])
        self.assertNotIn("extra", item)

    def test_profile_web_endpoints_and_token_guards(self) -> None:
        for method, path, body in (
            ("GET", "/api/profile", None),
            ("POST", "/api/profile", {"language": "ml"}),
        ):
            no_tok, _ = self.call(method, path, body, token=None)
            self.assertEqual(no_tok, 401)
            no_login, _ = self.call(method, path, body, host="kris-smart.tail1234.ts.net")
            self.assertEqual(no_login, 401)

        st, raw = self.call("GET", "/api/profile")
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["profile"]["language"], "en")

        bad_st, bad_raw = self.call("POST", "/api/profile", {"language": "klingon"})
        self.assertEqual(bad_st, 400)
        self.assertFalse(json.loads(bad_raw)["ok"])

        st, raw = self.call(
            "POST",
            "/api/profile",
            {"language": "both", "level": "expert", "interests": ["video editing"], "ignored": 99},
        )
        self.assertEqual(st, 200)
        prof = json.loads(raw)["profile"]
        self.assertEqual(prof["language"], "both")
        self.assertEqual(prof["level"], "expert")
        self.assertEqual(prof["interests"], ["video editing"])
        self.assertNotIn("ignored", prof)

    def test_practice_and_now_web_and_cli(self) -> None:
        save_profile(self.pstore, {"level": "expert", "interests": ["video editing"]})

        # Web /practice
        st, raw = self.call("POST", "/api/chat", {"message": "/practice video workflow"})
        self.assertEqual(st, 200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(len(data["practice"]), 3)
        self.assertIn("scenario", data["practice"][0])
        self.assertIn("question", data["practice"][0])
        self.assertIn("answer", data["practice"][0])
        self.assertIn("Answers:", data["reply"])
        self.assertEqual(data["model"], "fake-chat")  # used chat model, never tool/cloud

        # Web /now streaming NDJSON
        st, raw = self.call("POST", "/api/chat/stream", {"message": "/now AI chips"})
        self.assertEqual(st, 200)
        events = [json.loads(line) for line in raw.decode().splitlines() if line.strip()]
        deltas = "".join(e["delta"] for e in events if "delta" in e)
        self.assertIn("Planning searches", deltas)
        done = next(e for e in events if e.get("done"))
        self.assertTrue(done["ok"])
        self.assertIn("Sources:", done["reply"])

        # CLI /profile, /practice, /now, /help
        out: list[str] = []
        cli = CLI(agent=self.agent, output_fn=out.append, use_color=False, personal_store=self.pstore)
        cli.handle_command("/help")
        help_txt = "\n".join(out)
        self.assertIn("/profile", help_txt)
        self.assertIn("/now", help_txt)
        self.assertIn("/practice", help_txt)

        out.clear()
        cli.handle_command("/profile language ml")
        cli.handle_command("/profile scenarios off")
        cli.handle_command("/profile interests AI engineering, audio")
        cli.handle_command("/profile")
        prof_txt = "\n".join(out)
        self.assertIn("Malayalam", prof_txt)
        self.assertIn("off", prof_txt)
        self.assertIn("AI engineering, audio", prof_txt)

        out.clear()
        cli.handle_command("/practice DaVinci Resolve")
        cli_practice = "\n".join(out)
        self.assertIn("1. Scenario:", cli_practice)
        self.assertIn("Answers:", cli_practice)
        self.assertLess(cli_practice.index("1. Scenario:"), cli_practice.index("Answers:"))

        out.clear()
        cli.handle_command("/now AI chips")
        cli_now = "\n".join(out)
        self.assertIn("Sources:", cli_now)


if __name__ == "__main__":
    unittest.main()
