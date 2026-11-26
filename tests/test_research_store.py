"""Phase 7 Step 3: research store, turn-wide source numbers, citation check and /sources commands. No network."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from typing import Any, Optional

from app.core.agent import Agent
from app.core.config import Settings
from app.interfaces.cli import CLI
from app.personal.store import PersonalStore
from app.personal.tools import AddNoteTool
from app.providers.base import AIProvider, Message, MessageRole, ProviderError, ProviderResponse, ToolCallRequest
from app.research import ResearchStore, SourceLedger
from app.research.citations import (WARNING_NONE, build_sources_list, check_citations, find_citations,
                                    finalize_answer, mark_unknown_citations, strip_sources_section)
from app.research.fetcher import FetchedPage
from app.research.sources import SearchHit, format_hits
from app.research.store import Source, normalize_url
from app.research.tools import ReadWebPageTool, SearchPapersTool, SearchWikipediaTool, create_research_tools
from app.security.permissions import PermissionScope
from app.tools.base import AutonomyLevel
from app.tools.registry import ToolRegistry


class FakeSource:
    def __init__(self, name, hits):
        self.name, self.hits = name, hits

    def search(self, query, limit=5, **options):
        return self.hits[:limit]


class FakeFetcher:
    def __init__(self, html: str):
        self.html = html

    def get(self, url: str) -> FetchedPage:
        return FetchedPage(url=url, final_url=url, status=200, content_type="text/html", charset="utf-8",
                           body=self.html.encode("utf-8"), truncated=False, retrieved_at="2026-11-24T10:00:00Z")


WIKI_HITS = [
    SearchHit("Kochi Metro", "https://en.wikipedia.org/wiki/Kochi_Metro", "rapid transit", "encyclopedia",
              "2026-10-01"),
    SearchHit("Kochi Water Metro", "https://en.wikipedia.org/wiki/Kochi_Water_Metro", "boats", "encyclopedia"),
]
PAPER_HITS = [
    SearchHit("Urban rail in India", "https://doi.org/10.1/abc", "study", "paper", "2021"),
    SearchHit("Kochi Metro", "https://en.wikipedia.org/wiki/Kochi_Metro/", "dup", "encyclopedia"),
]


def R(**kwargs) -> ProviderResponse:
    return ProviderResponse(model="scripted", **kwargs)


def call(cid: str, name: str, **arguments) -> ToolCallRequest:
    return ToolCallRequest(id=cid, name=name, arguments=arguments)


class ScriptedProvider(AIProvider):
    def __init__(self, responses: list[Any]) -> None:
        super().__init__(model="scripted")
        self.responses = list(responses)
        self.offered: list[set[str]] = []
        self.contexts: list[list[Message]] = []

    def generate_response(self, messages: list[Message], tools: Optional[list[dict[str, Any]]] = None):
        self.offered.append({t["name"] for t in (tools or [])})
        self.contexts.append(list(messages))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


# ---------------------------------------------------------------------------------------------------------------
class TestResearchStore(unittest.TestCase):
    def setUp(self):
        self.store = ResearchStore(":memory:")

    def tearDown(self):
        self.store.close()

    def test_tables_exist(self):
        tables = {r[0] for r in self.store._conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertTrue({"research_sessions", "sources", "notes"} <= tables)
        columns = {r[1] for r in self.store._conn.execute("PRAGMA table_info(sources)")}
        for col in ("url", "title", "source_type", "published", "retrieved_at", "content_hash", "number"):
            self.assertIn(col, columns)

    def test_session_sources_and_notes(self):
        sid = self.store.start_session("How old is Kochi Metro?")
        src = self.store.add_source(sid, 1, "https://a.org", "A", "web", "2020", digest="ab" * 32)
        self.store.add_note(sid, "Opened 2017", source_id=src.id)
        self.store.finish_session(sid, "done")
        session = self.store.get_session(sid)
        self.assertEqual(session.status, "done")
        self.assertEqual(session.source_count, 1)
        self.assertIsNotNone(session.finished_at)
        self.assertEqual([s.title for s in self.store.sources(sid)], ["A"])
        self.assertEqual(self.store.notes(sid)[0].text, "Opened 2017")
        with self.assertRaises(ValueError):
            self.store.add_note(sid, "  ")

    def test_last_session_skips_sessions_without_sources(self):
        first = self.store.start_session("q1")
        self.store.add_source(first, 1, "https://a.org", "A")
        self.store.start_session("q2 (nothing found)")
        self.assertEqual(self.store.last_session().id, first)
        self.assertEqual([s.question for s in self.store.recent_sessions()], ["q2 (nothing found)", "q1"])

    def test_number_is_unique_per_session(self):
        sid = self.store.start_session("q")
        self.store.add_source(sid, 1, "https://a.org", "A")
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.add_source(sid, 1, "https://b.org", "B")

    def test_secrets_scrubbed_from_question(self):
        sid = self.store.start_session("my key is sk-abcdefghijklmnopqrstuvwxyz123456 what is it")
        self.assertNotIn("sk-abcdefghijklmnopqrstuvwxyz123456", self.store.get_session(sid).question)

    def test_file_database_is_created(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "kris_research.db")
            store = ResearchStore(path)
            store.start_session("q")
            store.close()
            self.assertTrue(os.path.exists(path))
            store = ResearchStore(path)
            self.assertEqual(len(store.recent_sessions()), 1)
            store.close()


class TestSourceLedger(unittest.TestCase):
    def setUp(self):
        self.store = ResearchStore(":memory:")
        self.ledger = SourceLedger(self.store)

    def tearDown(self):
        self.store.close()

    def test_no_session_until_first_source(self):
        self.ledger.begin_turn("hello")
        self.ledger.finish()
        self.assertEqual(self.store.recent_sessions(), [])

    def test_numbers_are_stable_and_deduplicated(self):
        self.ledger.begin_turn("q")
        self.assertEqual(self.ledger.record("https://a.org/x", "A"), 1)
        self.assertEqual(self.ledger.record("https://b.org", "B"), 2)
        self.assertEqual(self.ledger.record("https://A.org/x/#part", "A again"), 1)
        self.ledger.finish("done")
        session = self.store.last_session()
        self.assertEqual(session.source_count, 2)
        self.assertEqual(session.status, "done")

    def test_new_turn_restarts_numbering_in_a_new_session(self):
        self.ledger.begin_turn("q1")
        self.ledger.record("https://a.org", "A")
        self.ledger.begin_turn("q2")
        self.assertFalse(self.ledger.has_sources)
        self.assertEqual(self.ledger.record("https://b.org", "B"), 1)
        self.assertEqual(len(self.store.recent_sessions()), 2)

    def test_content_hash_saved(self):
        self.ledger.begin_turn("q")
        self.ledger.record("https://a.org", "A", text="some text")
        self.assertEqual(len(self.store.sources(self.ledger.session_id)[0].content_hash), 64)

    def test_works_in_memory_when_database_fails(self):
        self.store.close()
        self.ledger.begin_turn("q")
        self.assertEqual(self.ledger.record("https://a.org", "A"), 1)
        self.assertEqual(self.ledger.record("https://b.org", "B"), 2)
        self.ledger.finish()  # must not raise
        self.store = ResearchStore(":memory:")

    def test_works_without_store(self):
        ledger = SourceLedger(None)
        ledger.begin_turn("q")
        self.assertEqual(ledger.record("https://a.org", "A"), 1)
        self.assertIsNone(ledger.session_id)

    def test_normalize_url(self):
        self.assertEqual(normalize_url("HTTPS://Example.org/a/#x"), normalize_url("https://example.org/a"))
        self.assertNotEqual(normalize_url("https://example.org/a?x=1"), normalize_url("https://example.org/a"))


# ---------------------------------------------------------------------------------------------------------------
SOURCES = [
    Source(1, "https://en.wikipedia.org/wiki/Kochi_Metro", "Kochi Metro", "encyclopedia", "2026-10-01"),
    Source(2, "https://www.doi.org/10.1/abc", "Urban rail in India", "paper", "2021"),
]


class TestCitations(unittest.TestCase):
    def test_find_citations(self):
        self.assertEqual(find_citations("A [1]. B [2, 3]. C [4-6]. D [1]."), [1, 2, 3, 4, 5, 6])
        self.assertEqual(find_citations("en dash [2–3]"), [2, 3])
        self.assertEqual(find_citations("year [2017] and list [a]"), [])
        self.assertEqual(find_citations("no citations"), [])

    def test_check_ok(self):
        check = check_citations("Opened in 2017 [1]. Ridership grew [2].", {1, 2})
        self.assertTrue(check.ok)

    def test_unknown_number_fails(self):
        check = check_citations("Opened in 2017 [1]. Ridership grew [7].", {1, 2})
        self.assertFalse(check.ok)
        self.assertEqual(check.unknown, (7,))
        self.assertIn("[7]", check.problem(2))

    def test_no_citation_fails(self):
        check = check_citations("Opened in 2017, by Lewis (2020).", {1, 2})
        self.assertFalse(check.ok)
        self.assertIn("does not cite", check.problem(2))

    def test_model_sources_list_is_not_counted_and_is_replaced(self):
        answer = "Opened in 2017 [1].\n\n**Sources:**\n[1] Kochi Metro\n[9] Made up source"
        self.assertTrue(check_citations(answer, {1, 2}).ok)
        final = finalize_answer(answer, SOURCES)
        self.assertNotIn("Made up", final)
        self.assertEqual(final.count("Sources:"), 1)

    def test_strip_keeps_text_without_list(self):
        self.assertEqual(strip_sources_section("Just text [1]."), "Just text [1].")
        self.assertEqual(strip_sources_section("Text [1].\n\nReferences\n1. x"), "Text [1].")

    def test_sources_list_has_number_title_site_year_url(self):
        text = build_sources_list(SOURCES)
        self.assertIn("[1] Kochi Metro — en.wikipedia.org, updated 2026", text)  # last edit, not publication
        self.assertIn("https://en.wikipedia.org/wiki/Kochi_Metro", text)
        self.assertIn("[2] Urban rail in India — doi.org, 2021", text)  # www. dropped
        self.assertTrue(text.startswith("Sources:"))

    def test_only_cited_sources_listed(self):
        final = finalize_answer("Fact [2].", SOURCES)
        self.assertIn("[2] Urban rail", final)
        self.assertNotIn("[1] Kochi Metro", final)

    def test_wide_ranges_do_not_count(self):
        many = {n: None for n in range(1, 14)}
        check = check_citations("## Kochi [1-5]\nFacts.\n## RAG [6-13]\nMore.", many)
        self.assertFalse(check.ok)
        self.assertEqual(check.wide_ranges, ("[1-5]", "[6-13]"))
        self.assertIn("whole ranges", check.problem(13))
        self.assertTrue(check_citations("Fact [2-4]. Other [5].", many).ok)  # up to 3 sources is fine
        self.assertTrue(check_citations("Fact [2, 3].", many).ok)

    def test_wide_range_warning(self):
        final = finalize_answer("Section [1-2]. Everything [1-6].", SOURCES)
        self.assertIn("whole range of sources ([1-6])", final)

    def test_unknown_numbers_marked_in_text(self):
        final = finalize_answer("Fact [1]. Made up [31]. Mixed [1, 24]. Range [2-40].", SOURCES)
        body = final.split("Note:")[0]
        self.assertIn("Fact [1].", body)
        self.assertIn("Made up [?].", body)
        self.assertIn("Mixed [1, ?].", body)
        self.assertIn("Range [?].", body)
        self.assertNotIn("[31]", body)
        self.assertIn("the answer said [31], [24]", final)

    def test_mark_unknown_leaves_good_text_alone(self):
        self.assertEqual(mark_unknown_citations("A [1]. B [1-2].", {1, 2}), "A [1]. B [1-2].")

    def test_non_encyclopedia_year_unchanged(self):
        self.assertIn("doi.org, 2021", build_sources_list(SOURCES))
        self.assertNotIn("updated 2021", build_sources_list(SOURCES))

    def test_warnings(self):
        self.assertIn(WARNING_NONE, finalize_answer("No numbers here.", SOURCES))
        self.assertIn("[1] Kochi Metro", finalize_answer("No numbers here.", SOURCES))  # all listed
        self.assertIn("do not match", finalize_answer("Fact [5].", SOURCES))


# ---------------------------------------------------------------------------------------------------------------
class TestToolsUseTurnNumbers(unittest.TestCase):
    def setUp(self):
        self.store = ResearchStore(":memory:")
        self.ledger = SourceLedger(self.store)
        self.ledger.begin_turn("Tell me about Kochi Metro")

    def tearDown(self):
        self.store.close()

    def test_second_search_continues_numbering(self):
        wiki = SearchWikipediaTool(FakeSource("wikipedia", WIKI_HITS))
        papers = SearchPapersTool([FakeSource("openalex", PAPER_HITS)])
        wiki.ledger = papers.ledger = self.ledger
        first = wiki.execute({"query": "Kochi Metro"}).data["results"]
        second = papers.execute({"query": "Kochi Metro"}).data["results"]
        self.assertIn("[1] Kochi Metro", first)
        self.assertIn("[2] Kochi Water Metro", first)
        self.assertIn("[3] Urban rail in India", second)
        self.assertIn("[1] Kochi Metro", second)  # same page as before keeps its number
        self.assertEqual(len(self.ledger.sources), 3)

    def test_read_web_page_reuses_search_number(self):
        wiki = SearchWikipediaTool(FakeSource("wikipedia", WIKI_HITS))
        wiki.ledger = self.ledger
        wiki.execute({"query": "Kochi"})
        page = ReadWebPageTool(FakeFetcher("<title>Kochi Water Metro</title><p>Boats.</p>"), ledger=self.ledger)
        result = page.execute({"url": "https://en.wikipedia.org/wiki/Kochi_Water_Metro"})
        self.assertEqual(result.data["cite_as"], "[2]")
        other = page.execute({"url": "https://example.org/new"})
        self.assertEqual(other.data["source_number"], 3)

    def test_tools_without_ledger_unchanged(self):
        result = SearchWikipediaTool(FakeSource("wikipedia", WIKI_HITS)).execute({"query": "Kochi"})
        self.assertIn("[1] Kochi Metro", result.data["results"])

    def test_empty_search_records_nothing(self):
        tool = SearchWikipediaTool(FakeSource("wikipedia", []))
        tool.ledger = self.ledger
        tool.execute({"query": "nothing"})
        self.assertFalse(self.ledger.has_sources)

    def test_create_research_tools_shares_ledger(self):
        tools = create_research_tools(ledger=self.ledger)
        self.assertTrue(all(getattr(t, "ledger", None) is self.ledger for t in tools))

    def test_format_hits_with_numbers(self):
        self.assertIn("[7] Kochi Metro", format_hits(WIKI_HITS[:1], [7]))
        self.assertIn("[1] Kochi Metro", format_hits(WIKI_HITS[:1], [7, 8]))  # mismatched list ignored


# ---------------------------------------------------------------------------------------------------------------
class TestAgentCitations(unittest.TestCase):
    def setUp(self):
        self.store = ResearchStore(":memory:")
        self.ledger = SourceLedger(self.store)
        self.personal = PersonalStore(":memory:")
        self.registry = ToolRegistry(max_allowed_level=AutonomyLevel.LEVEL_2)
        wiki = SearchWikipediaTool(FakeSource("wikipedia", WIKI_HITS))
        wiki.ledger = self.ledger
        self.registry.register(wiki)
        self.registry.register(AddNoteTool(self.personal))
        self.scope = PermissionScope(max_autonomy_level=AutonomyLevel.LEVEL_2,
                                     allowed_tools=frozenset({"search_wikipedia", "add_note"}))

    def tearDown(self):
        self.store.close()
        self.personal.close()

    def agent(self, responses):
        provider = ScriptedProvider(responses)
        agent = Agent(provider=provider, tool_registry=self.registry, settings=Settings(), scope=self.scope,
                      research_ledger=self.ledger)
        return agent, provider

    SEARCH = R(content="", tool_calls=[call("c1", "search_wikipedia", query="Kochi Metro")])

    def test_cited_answer_gets_exact_sources_list(self):
        agent, provider = self.agent([self.SEARCH, R(content="Kochi Metro is a rapid transit system [1].")])
        response = agent.process("What is Kochi Metro?")
        self.assertTrue(response.success)
        self.assertIn("[1].", response.content)
        self.assertIn("Sources:\n[1] Kochi Metro — en.wikipedia.org, updated 2026", response.content)
        self.assertIn("https://en.wikipedia.org/wiki/Kochi_Metro", response.content)
        self.assertEqual(len(provider.contexts), 2)  # no retry needed
        self.assertEqual(self.store.last_session().status, "done")
        self.assertEqual(self.store.last_session().question, "What is Kochi Metro?")
        # the stored reply is the checked one
        self.assertIn("Sources:", agent.memory.get_messages()[-1].content)

    def test_uncited_answer_is_retried_once_without_tools(self):
        agent, provider = self.agent([
            self.SEARCH,
            R(content="Kochi Metro is a rapid transit system (Wikipedia)."),
            R(content="Kochi Metro is a rapid transit system [1]."),
        ])
        response = agent.process("What is Kochi Metro?")
        self.assertTrue(response.success)
        self.assertEqual(len(provider.contexts), 3)
        self.assertEqual(provider.offered[2], set())  # retry offers no tools at all
        self.assertIn("CITATION CHECK FAILED", provider.contexts[2][-1].content)
        self.assertEqual(provider.contexts[2][-1].role, MessageRole.SYSTEM)
        self.assertNotIn("Note:", response.content)
        self.assertIn("[1] Kochi Metro", response.content)
        self.assertLessEqual(len(provider.contexts[2]), Settings().max_short_term_messages)

    def test_still_wrong_after_retry_returns_answer_with_warning(self):
        agent, provider = self.agent([
            self.SEARCH,
            R(content="It opened in 2017 [5]."),
            R(content="It opened in 2017 [6]."),
        ])
        response = agent.process("When did Kochi Metro open?")
        self.assertTrue(response.success)
        self.assertEqual(len(provider.contexts), 3)  # only one retry
        self.assertIn("[5]", response.content)
        self.assertIn("do not match", response.content)
        self.assertIn("Sources:", response.content)

    def test_section_ranges_trigger_retry(self):
        agent, provider = self.agent([
            self.SEARCH,
            R(content="## Kochi [1-2]\nMetro and water metro.\n## More [1-2]"),
            R(content="Kochi Metro is rail [1]. The water metro uses boats [2]."),
        ])
        # [1-2] covers only 2 sources, so it is fine and no retry is needed
        self.assertNotIn("Note:", agent.process("Kochi transport?").content)
        self.assertEqual(len(provider.contexts), 2)

    def test_wide_range_retried_then_warned(self):
        hits = [SearchHit(f"Page {n}", f"https://p{n}.org", "s", "web") for n in range(1, 7)]
        self.registry._tools["search_wikipedia"].source = FakeSource("wikipedia", hits)
        agent, provider = self.agent([self.SEARCH, R(content="All facts [1-6]."), R(content="Still [1-6].")])
        response = agent.process("Tell me everything")
        self.assertEqual(len(provider.contexts), 3)
        self.assertIn("whole ranges", provider.contexts[2][-1].content)
        self.assertIn("whole range of sources ([1-6])", response.content)

    def test_retry_provider_error_keeps_first_answer(self):
        agent, _ = self.agent([self.SEARCH, R(content="No numbers."), ProviderError("down")])
        response = agent.process("What is Kochi Metro?")
        self.assertTrue(response.success)
        self.assertIn("No numbers.", response.content)
        self.assertIn(WARNING_NONE, response.content)

    def test_retry_tool_call_is_ignored(self):
        agent, _ = self.agent([self.SEARCH, R(content="No numbers."),
                               R(content="", tool_calls=[call("c9", "add_note", text="x")])])
        response = agent.process("What is Kochi Metro?")
        self.assertTrue(response.success)
        self.assertEqual(self.personal.search_notes(), [])
        self.assertIn(WARNING_NONE, response.content)

    def test_answer_without_research_is_not_forced_to_cite(self):
        agent, provider = self.agent([R(content="Hello! How can I help?")])
        response = agent.process("hi")
        self.assertEqual(response.content, "Hello! How can I help?")
        self.assertEqual(len(provider.contexts), 1)
        self.assertEqual(self.store.recent_sessions(), [])

    def test_search_with_no_results_is_not_forced_to_cite(self):
        self.registry._tools["search_wikipedia"].source = FakeSource("wikipedia", [])
        agent, _ = self.agent([self.SEARCH, R(content="I found nothing reliable.")])
        response = agent.process("What is Kochi Metro?")
        self.assertEqual(response.content, "I found nothing reliable.")

    def test_failed_turn_marks_session_failed(self):
        agent, _ = self.agent([self.SEARCH, R(content="")])
        response = agent.process("What is Kochi Metro?")
        self.assertFalse(response.success)
        self.assertEqual(self.store.last_session().status, "failed")

    def test_read_only_lock_still_applies(self):
        agent, provider = self.agent([
            self.SEARCH,
            R(content="", tool_calls=[call("c2", "add_note", text="from search")]),
            R(content="Kochi Metro [1]."),
        ])
        response = agent.process("What is Kochi Metro?")
        self.assertTrue(response.success)
        self.assertEqual(self.personal.search_notes(), [])
        self.assertNotIn("add_note", provider.offered[1])

    def test_system_prompt_asks_for_citations(self):
        from app.core.agent import FOUNDATIONAL_SYSTEM_INSTRUCTION
        self.assertIn("square brackets", FOUNDATIONAL_SYSTEM_INSTRUCTION)


# ---------------------------------------------------------------------------------------------------------------
class TestResearchCommands(unittest.TestCase):
    def setUp(self):
        self.store = ResearchStore(":memory:")
        self.ledger = SourceLedger(self.store)
        self.output: list[str] = []
        self.agent = Agent(provider=ScriptedProvider([]), settings=Settings(), research_ledger=self.ledger)
        self.cli = CLI(agent=self.agent, output_fn=self.output.append, use_color=False)

    def tearDown(self):
        self.store.close()

    def run_cmd(self, text: str) -> str:
        self.output.clear()
        self.assertTrue(self.cli.handle_command(text))
        return "\n".join(self.output)

    def add_session(self, question: str, urls: list[str]) -> int:
        self.ledger.begin_turn(question)
        for n, url in enumerate(urls, 1):
            self.ledger.record(url, f"Title {n}", "paper", "2020")
        self.ledger.finish("done")
        return self.ledger.session_id

    def test_sources_of_last_answer(self):
        self.add_session("first question", ["https://a.org"])
        self.add_session("second question", ["https://b.org", "https://c.org"])
        text = self.run_cmd("/sources")
        self.assertIn("second question", text)
        self.assertIn("[2] Title 2 — c.org, 2020", text)
        self.assertIn("https://c.org", text)
        self.assertNotIn("a.org", text)

    def test_sources_by_id(self):
        sid = self.add_session("first question", ["https://a.org"])
        self.add_session("second question", ["https://b.org"])
        self.assertIn("https://a.org", self.run_cmd(f"/sources {sid}"))
        self.assertIn("No research session", self.run_cmd("/sources 999"))
        self.assertIn("Usage", self.run_cmd("/sources abc"))

    def test_empty_states(self):
        self.assertIn("No research answers yet", self.run_cmd("/sources"))
        self.assertIn("No research sessions yet", self.run_cmd("/research_history"))

    def test_history(self):
        sid = self.add_session("What is retrieval augmented generation?", ["https://a.org", "https://b.org"])
        text = self.run_cmd("/research_history")
        self.assertIn(f"#{sid}", text)
        self.assertIn("2 sources", text)
        self.assertIn("retrieval augmented generation", text)

    def test_research_off(self):
        cli = CLI(agent=Agent(provider=ScriptedProvider([]), settings=Settings()),
                  output_fn=self.output.append, use_color=False)
        self.output.clear()
        cli.handle_command("/sources")
        self.assertIn("Research Mode is off", "\n".join(self.output))

    def test_help_lists_commands(self):
        text = self.run_cmd("/help")
        self.assertIn("/sources", text)
        self.assertIn("/research_history", text)

    def test_web_chat_runs_the_commands(self):
        from app.web.server import KrisWebApp

        self.add_session("web question", ["https://w.org"])
        app = KrisWebApp(self.agent, PersonalStore(":memory:"))
        result = app.chat("/sources")
        self.assertTrue(result["ok"])
        self.assertIn("https://w.org", result["reply"])
        self.assertIn("web question", app.chat("/research_history")["reply"])


if __name__ == "__main__":
    unittest.main()
