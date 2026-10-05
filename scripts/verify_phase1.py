"""Automated sanity and verification script for KRIS AI Phase 1.

Performs non-destructive, in-process health checks:
1. Validates configuration loading and secret masking.
2. Verifies ToolRegistry and Level-0 tool registration.
3. Tests MockProvider initialization without API keys.
4. Executes a single test cycle through the Agent orchestrator.
"""

from __future__ import annotations

import sys
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from app.core.agent import Agent
from app.core.config import get_settings
from app.tools.base import AutonomyLevel
from app.tools.registry import create_default_registry


def run_verification() -> bool:
    """Run all Phase 1 baseline component checks."""
    print("========================================")
    print("      KRIS AI - Phase 1 Verification    ")
    print("========================================")

    # 1. Configuration Check
    print("[1/4] Checking Configuration & Secret Redaction...")
    settings = get_settings()
    assert settings.app_name == "KRIS AI", "Invalid App Name"
    assert "***REDACTED***" not in settings.app_name
    repr_str = repr(settings)
    if settings.ai_api_key:
        assert settings.ai_api_key not in repr_str, "Secret leaked in config representation!"
    print("  -> Configuration loaded securely.")

    # 2. Tool Registry Check
    print("[2/4] Checking Tool Registry & Autonomy Policy...")
    registry = create_default_registry(settings=settings)
    assert registry.has("get_current_time"), "Missing get_current_time tool"
    assert registry.has("get_project_info"), "Missing get_project_info tool"
    assert registry.max_allowed_level == AutonomyLevel.LEVEL_0, "Autonomy policy not LEVEL_0"
    print("  -> Tool Registry initialized (LEVEL_0 deny-by-default).")

    # 3. Agent Bootstrap Check
    print("[3/4] Initializing Agent Orchestrator...")
    agent = Agent(settings=settings, tool_registry=registry)
    assert agent.memory.count == 0, "Memory not initially empty"
    print("  -> Agent initialized cleanly.")

    # 4. End-to-End Turn Check
    print("[4/4] Executing test turn through Agent...")
    response = agent.process("System verification probe")
    assert response.success is True, f"Agent turn failed: {response.error}"
    assert "[MOCK]" in response.content, "Unexpected mock response format"
    assert agent.memory.count == 2, f"Memory turn count mismatch: {agent.memory.count}"
    print(f"  -> Agent response verified: {response.content}")

    print("\n----------------------------------------")
    print(">>> ALL PHASE 1 HEALTH CHECKS PASSED <<<")
    print("----------------------------------------")
    return True


if __name__ == "__main__":
    success = run_verification()
    sys.exit(0 if success else 1)
