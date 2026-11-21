"""A model that repeats the same tool call gets told to answer instead of the tool running again."""

from __future__ import annotations

import unittest

from app.core.agent import Agent
from app.core.config import Settings
from app.providers.base import AIProvider, ProviderResponse, ToolCallRequest
from app.tools.base import AutonomyLevel, BaseTool
from app.tools.registry import ToolRegistry


class CountingTool(BaseTool):
    def __init__(self):
        super().__init__(name="read_thing", description="Reads a thing.", autonomy_level=AutonomyLevel.LEVEL_0,
                         input_schema={"type": "object", "properties": {"path": {"type": "string"}}})
        self.runs = 0

    def _run(self, arguments):
        self.runs += 1
        return {"text": "Amount payable: Rs. 640"}


class RepeatingProvider(AIProvider):
    """Asks for the same tool call twice, then answers."""

    def __init__(self):
        super().__init__(model="fake", settings=Settings())
        self.turn = 0

    def generate_response(self, messages, tools=None):
        self.turn += 1
        if self.turn <= 2:
            call = ToolCallRequest(id=f"c{self.turn}", name="read_thing", arguments={"path": "bill.jpg"})
            return ProviderResponse(content="", model="fake", tool_calls=[call])
        return ProviderResponse(content="You owe Rs. 640.", model="fake")


class TestRepeatedToolCalls(unittest.TestCase):
    def test_repeat_is_not_executed_and_turn_completes(self):
        tool = CountingTool()
        registry = ToolRegistry()
        registry.register(tool)
        agent = Agent(provider=RepeatingProvider(), tool_registry=registry, settings=Settings())
        response = agent.process("how much is the bill?")
        self.assertTrue(response.success, response.error)
        self.assertEqual(response.content, "You owe Rs. 640.")
        self.assertEqual(tool.runs, 1)
        self.assertIn("already made this exact tool call", response.tool_results[1].error)


if __name__ == "__main__":
    unittest.main()
