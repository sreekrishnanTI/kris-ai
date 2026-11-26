"""Tests for uploads (validation, endpoint security, attachments) and image / scanned-PDF reading."""

from __future__ import annotations

import io
import tempfile
import unittest
from pathlib import Path

from PIL import Image

from app.personal import DocumentAccessError, DocumentLibrary, PersonalStore
from app.personal.vision import VisionError, prepare_image
from app.web.uploads import UploadError, resolve_attachment, save_upload
from tests.test_documents import write_pdf
from tests.test_web import TOKEN, WebTestBase


def png_bytes(size=(40, 20)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, format="PNG")
    return out.getvalue()


class FakeVision:
    def __init__(self, text="Total due: 1450 rupees"):
        self.text = text
        self.calls = 0

    def transcribe(self, image_bytes: bytes) -> str:
        self.calls += 1
        prepare_image(image_bytes)  # must be a real, decodable image
        return self.text


class TestSaveUpload(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name) / "uploads"

    def tearDown(self):
        self.tmp.cleanup()

    def test_valid_files_are_stored_with_safe_names(self):
        stored = save_upload(self.dir, "..\\..\\My Bill (Nov).pdf", b"%PDF-1.4 data")
        self.assertEqual(stored.parent, self.dir)
        self.assertTrue(stored.name.endswith("_My_Bill_Nov.pdf"))
        second = save_upload(self.dir, "My Bill (Nov).pdf", b"%PDF-1.4 data")
        self.assertNotEqual(stored, second)
        self.assertTrue(save_upload(self.dir, "page.png", png_bytes()).is_file())
        self.assertTrue(save_upload(self.dir, "notes.txt", "नमस्ते hello".encode()).is_file())

    def test_rejects_bad_uploads(self):
        cases = [
            ("virus.exe", b"MZ..."),          # type not allowed
            ("fake.pdf", b"MZ not a pdf"),    # contents don't match extension
            ("fake.png", b"%PDF-1.4"),
            ("notes.txt", b"\x00\x01binary"),
            ("empty.pdf", b""),
            ("big.pdf", b"%PDF" + b"0" * (30 * 1024 * 1024)),
        ]
        for name, data in cases:
            with self.subTest(name=name), self.assertRaises(UploadError):
                save_upload(self.dir, name, data)

    def test_attachment_names_cannot_escape_uploads(self):
        stored = save_upload(self.dir, "a.txt", b"hi")
        self.assertEqual(resolve_attachment(self.dir, stored.name), stored.resolve())
        for bad in ["../secret.txt", "..\\x.txt", "missing.txt", "", "a/b.txt", None]:
            with self.subTest(bad=bad), self.assertRaises(UploadError):
                resolve_attachment(self.dir, bad)


class TestImageReading(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.store = PersonalStore(":memory:")

    def tearDown(self):
        self.store.close()
        self.tmp.cleanup()

    def test_photo_is_read_through_vision_model(self):
        (self.root / "bill.png").write_bytes(png_bytes())
        vision = FakeVision()
        library = DocumentLibrary(self.store, vision=vision, extra_roots=(self.root,))
        text = library.read("bill.png")["text"]
        self.assertIn("1450 rupees", text)
        self.assertIn("may contain mistakes", text)
        library.read("bill.png")
        self.assertEqual(vision.calls, 1)  # cached, not re-read

    def test_without_vision_model_images_are_refused(self):
        (self.root / "bill.png").write_bytes(png_bytes())
        library = DocumentLibrary(self.store, vision=None, extra_roots=(self.root,))
        with self.assertRaises(DocumentAccessError):
            library.read("bill.png")

    def test_scanned_pdf_pages_use_vision_but_text_pdfs_do_not(self):
        Image.new("RGB", (200, 100), "white").save(self.root / "scan.pdf")  # image-only PDF
        write_pdf(self.root / "typed.pdf", "Typed letter with a real text layer here")
        vision = FakeVision("Scanned letter: meeting on Monday")
        library = DocumentLibrary(self.store, vision=vision, extra_roots=(self.root,))
        scanned = library.read("scan.pdf")["text"]
        self.assertIn("meeting on Monday", scanned)
        self.assertIn("scanned", scanned)
        typed = library.read("typed.pdf")["text"]
        self.assertIn("real text layer", typed)
        self.assertEqual(vision.calls, 1)

    def test_search_never_runs_ocr(self):
        (self.root / "bill.png").write_bytes(png_bytes())
        vision = FakeVision()
        library = DocumentLibrary(self.store, vision=vision, extra_roots=(self.root,))
        self.assertEqual(library.search("rupees"), [])
        self.assertEqual(vision.calls, 0)

    def test_prepare_image_rejects_garbage_and_shrinks_large(self):
        with self.assertRaises(VisionError):
            prepare_image(b"not an image")
        big = io.BytesIO()
        Image.new("RGB", (4000, 3000), "white").save(big, format="PNG")
        with Image.open(io.BytesIO(prepare_image(big.getvalue()))) as out:
            self.assertLessEqual(max(out.size), 1600)


class TestUploadEndpoint(WebTestBase):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.TemporaryDirectory()
        self.app.uploads_dir = Path(self.tmp.name) / "uploads"

    def tearDown(self):
        super().tearDown()
        self.tmp.cleanup()

    def upload(self, name, data, token=TOKEN, content_type="application/octet-stream"):
        import http.client
        import json
        from urllib.parse import quote

        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        headers = {"Host": f"127.0.0.1:{self.port}", "Content-Type": content_type, "X-Filename": quote(name)}
        if token:
            headers["X-Kris-Token"] = token
        conn.request("POST", "/api/upload", body=data, headers=headers)
        resp = conn.getresponse()
        body = json.loads(resp.read())
        conn.close()
        return resp.status, body

    def test_upload_requires_token_and_raw_body(self):
        self.assertEqual(self.upload("a.txt", b"hi", token=None)[0], 401)
        self.assertEqual(self.upload("a.txt", b"hi", content_type="application/json")[0], 415)
        self.assertFalse(self.app.uploads_dir.exists())

    def test_upload_then_chat_with_attachment(self):
        status, body = self.upload("Rent Agreement.txt", b"Rent is 18000 per month")
        self.assertEqual(status, 200)
        self.assertTrue(body["ok"])
        status, chat, _ = self.request("POST", "/api/chat", {"message": "", "attachment": body["attachment"]})
        self.assertTrue(chat["ok"])
        sent = [m for m in self.agent.memory.get_messages() if m.role.value == "user"][0].content
        self.assertIn("Please read this file and summarise it.", sent)
        self.assertIn(body["attachment"], sent)
        history = self.request("GET", "/api/history")[1]["messages"]
        self.assertTrue(history[0]["content"].endswith("[attached: " + body["attachment"] + "]"))

    def test_long_message_becomes_attached_text_file(self):
        long_text = "ഓക്കെ, ഇത് ഒരു നീണ്ട സന്ദേശമാണ്. " * 300  # Malayalam: 3 bytes per character
        status, chat, _ = self.request("POST", "/api/chat", {"message": long_text})
        self.assertEqual(status, 200)
        self.assertTrue(chat["ok"])
        sent = [m for m in self.agent.memory.get_messages() if m.role.value == "user"][0].content
        self.assertLess(len(sent), 1000)  # the agent gets a short prompt, never the whole text
        self.assertIn("long message", sent)
        saved = list(self.app.uploads_dir.glob("*_long_message.txt"))
        self.assertEqual(len(saved), 1)
        self.assertEqual(saved[0].read_text(encoding="utf-8"), long_text.strip())

    def test_short_messages_and_commands_are_not_saved_as_files(self):
        self.request("POST", "/api/chat", {"message": "hello"})
        self.request("POST", "/api/chat", {"message": "/note " + "x" * 2000})
        self.assertFalse(self.app.uploads_dir.exists() and any(self.app.uploads_dir.iterdir()))

    def test_bad_uploads_and_attachments_are_refused(self):
        self.assertFalse(self.upload("evil.exe", b"MZ")[1]["ok"])
        self.assertFalse(self.upload("fake.pdf", b"MZ")[1]["ok"])
        chat = self.request("POST", "/api/chat", {"message": "hi", "attachment": "../../.env"})[1]
        self.assertFalse(chat["ok"])
        self.assertEqual(self.request("POST", "/api/chat", {"message": "hi", "attachment": 5})[0], 400)


if __name__ == "__main__":
    unittest.main()
