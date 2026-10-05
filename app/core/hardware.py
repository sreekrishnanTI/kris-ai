"""Hardware and local AI/GPU readiness inspection for KRIS AI.

Collects system telemetry and provides model size recommendations for running local LLMs
without assuming specific GPU hardware, crashing on headless systems, or executing unrestricted commands.
"""

from __future__ import annotations

import os
import platform
import sys
from typing import Any, Optional


def get_system_specs() -> dict[str, Any]:
    """Safely gather host hardware specifications using Python standard library.
    
    Security Guarantee:
        Executes zero shell commands and zero dynamic code. Uses safe OS builtins only.
    """
    specs: dict[str, Any] = {
        "os_name": platform.system(),
        "os_release": platform.release(),
        "os_version": platform.version(),
        "architecture": platform.machine(),
        "processor": platform.processor() or "Unknown CPU",
        "cpu_count": os.cpu_count() or 1,
        "python_version": sys.version.split()[0],
    }

    # Attempt to query physical RAM if available via os/sys without external libraries
    try:
        if hasattr(os, "sysconf") and "SC_PAGE_SIZE" in os.sysconf_names and "SC_PHYS_PAGES" in os.sysconf_names:
            ram_bytes = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
            specs["total_ram_gb"] = round(ram_bytes / (1024 ** 3), 2)
    except Exception:
        pass

    return specs


def get_model_recommendations(
    vram_gb: Optional[float] = None, system_ram_gb: Optional[float] = None
) -> dict[str, Any]:
    """Provide local model size guidance based on available hardware resources.
    
    Guidance:
    - 3B Models (Llama 3.2 3B): Minimum 4 GB VRAM or 8 GB system RAM.
    - 7B/8B Models (Llama 3.1 8B, Qwen 2.5 7B, Mistral 7B): Minimum 6-8 GB VRAM or 16 GB system RAM.
    - 14B Models (Qwen 2.5 14B): Minimum 10-12 GB VRAM or 24 GB system RAM.
    - 32B+ Models: Minimum 20+ GB VRAM or 48+ GB system RAM.
    """
    tiers = [
        {
            "tier": "Small (1B - 3B)",
            "examples": ["llama3.2:3b", "qwen2.5:3b"],
            "min_vram_gb": 4.0,
            "min_ram_gb": 8.0,
            "description": "Fast response, low latency, ideal for low-VRAM laptops and CPUs.",
        },
        {
            "tier": "Standard (7B - 8B)",
            "examples": ["llama3.1:8b", "mistral:7b", "qwen2.5:7b"],
            "min_vram_gb": 8.0,
            "min_ram_gb": 16.0,
            "description": "Balanced general intelligence and tool-calling accuracy.",
        },
        {
            "tier": "Advanced (14B)",
            "examples": ["qwen2.5:14b"],
            "min_vram_gb": 12.0,
            "min_ram_gb": 24.0,
            "description": "High coding and reasoning capability. Requires dedicated GPU.",
        },
        {
            "tier": "Workstation (32B - 70B)",
            "examples": ["llama3.3:70b", "qwen2.5:32b"],
            "min_vram_gb": 24.0,
            "min_ram_gb": 64.0,
            "description": "Flagship open-weights performance. Requires multi-GPU or high-VRAM workstation.",
        },
    ]

    selected_tier = "Standard (7B - 8B)"
    if vram_gb is not None:
        if vram_gb < 6.0:
            selected_tier = "Small (1B - 3B)"
        elif vram_gb >= 20.0:
            selected_tier = "Workstation (32B - 70B)"
        elif vram_gb >= 12.0:
            selected_tier = "Advanced (14B)"
        else:
            selected_tier = "Standard (7B - 8B)"

    return {
        "hardware_inputs": {"vram_gb": vram_gb, "system_ram_gb": system_ram_gb},
        "recommended_tier": selected_tier,
        "tiers": tiers,
        "note": "Hardware inference speeds vary based on quantization (Q4_K_M recommended).",
    }
