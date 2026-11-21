"""Read text from images (photos of pages, screenshots, scanned PDF pages) with a local vision model.

The image is sent only to the local Ollama server. It is first decoded and re-encoded by Pillow
(which also strips metadata such as GPS location) and shrunk so it fits the model.
"""

from __future__ import annotations

import base64
import io
import json
import os
import urllib.request
from typing import Optional

from app.core.logging import get_logger

logger = get_logger("vision")

MAX_IMAGE_SIDE = 1600
MAX_IMAGE_PIXELS = 60_000_000  # refuse decompression bombs
OCR_PROMPT = (
    "Transcribe all the text in this image exactly as written, keeping the reading order and line "
    "breaks. Include numbers, dates and amounts precisely. If a part is unreadable write [unreadable]. "
    "Output only the transcribed text, nothing else."
)


class VisionError(RuntimeError):
    """Raised when an image cannot be decoded or the vision model fails."""


def prepare_image(data: bytes) -> bytes:
    """Decode, sanity-check, downscale and re-encode an image as JPEG."""
    from PIL import Image

    Image.MAX_IMAGE_PIXELS = MAX_IMAGE_PIXELS
    try:
        with Image.open(io.BytesIO(data)) as img:
            img.load()
            img = img.convert("RGB")
            img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            out = io.BytesIO()
            img.save(out, format="JPEG", quality=90)
    except Exception as exc:
        raise VisionError(f"Could not open this image ({type(exc).__name__}).") from None
    return out.getvalue()


class VisionReader:
    """Transcribes images through a vision-capable model on the local Ollama server."""

    def __init__(self, model: str, base_url: Optional[str] = None, timeout: float = 240.0) -> None:
        self.model = model
        self.base_url = (base_url or os.getenv("OLLAMA_BASE_URL") or "http://localhost:11434").rstrip("/")
        self.timeout = timeout

    def transcribe(self, image_bytes: bytes) -> str:
        payload = {
            "model": self.model,
            "prompt": OCR_PROMPT,
            "images": [base64.b64encode(prepare_image(image_bytes)).decode("ascii")],
            "stream": False,
            "think": False,
            "options": {"temperature": 0, "num_ctx": 8192},
        }
        request = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as resp:
                result = json.loads(resp.read().decode("utf-8"))
        except Exception as exc:
            logger.warning("Vision request failed: %s", type(exc).__name__)
            raise VisionError(
                f"The local vision model '{self.model}' could not read the image ({type(exc).__name__}). "
                "Is Ollama running?"
            ) from None
        return str(result.get("response", "")).strip()
