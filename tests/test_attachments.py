"""附件校验、解析和本地存储的无数据库单元测试。"""

from __future__ import annotations

import asyncio
import base64
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest import mock

from PIL import Image

from melonclaw.core.config import Settings
from melonclaw.parsers.documents import (
    DOCUMENT_PART_SIZE,
    INLINE_DOCUMENT_MAX_CHARS,
    parse_document,
)
from melonclaw.parsers.validation import (
    AttachmentValidationError,
    ValidatedAttachment,
    validate_attachment,
)
from melonclaw.parsers.worker import parse_document_isolated
from melonclaw.services import attachment_images
from melonclaw.services.attachment_images import OutboundImageEncoder
from melonclaw.services.attachments import AttachmentService
from melonclaw.storage import LocalAttachmentStorage


class AttachmentParserTests(unittest.TestCase):
    def test_validates_png_and_rejects_mismatched_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            image_path = root / "image.png"
            Image.new("RGB", (2, 2), "#00aa00").save(image_path)

            self.assertEqual(
                validate_attachment(image_path, "image.png", "image/png"),
                ValidatedAttachment("image.png", "image/png", "image", page_count=1),
            )
            with self.assertRaises(AttachmentValidationError) as context:
                validate_attachment(image_path, "image.jpg", "image/jpeg")
            self.assertEqual(context.exception.error_code, "magic_mismatch")

    def test_writes_markdown_parts_and_can_run_in_terminable_process(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "blob"
            source.write_text("第一行\n第二行", encoding="utf-8")
            output = root / "derived"

            parsed = parse_document(source, output, max_chars=100, original_name="notes.txt")
            self.assertEqual(parsed.character_count, 7)
            self.assertEqual(parsed.files, ("index.md",))
            self.assertTrue((output / "index.md").is_file())
            self.assertFalse((output / "part-001.md").exists())
            self.assertIn("第一行\n第二行", (output / "index.md").read_text(encoding="utf-8"))

            isolated_output = root / "isolated"
            asyncio.run(
                parse_document_isolated(
                    source,
                    isolated_output,
                    max_chars=100,
                    timeout_seconds=10,
                    original_name="renamed.txt",
                )
            )
            self.assertTrue((isolated_output / "index.md").is_file())
            self.assertIn("第一行\n第二行", (isolated_output / "index.md").read_text(encoding="utf-8"))

    def test_splits_large_document_into_part_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "blob"
            body = "甲" * (INLINE_DOCUMENT_MAX_CHARS + 50)
            source.write_text(body, encoding="utf-8")
            output = root / "derived"

            parsed = parse_document(source, output, max_chars=DOCUMENT_PART_SIZE * 2, original_name="long.txt")
            self.assertEqual(parsed.files, ("index.md", "part-001.md"))
            self.assertTrue((output / "part-001.md").is_file())
            self.assertIn("[part-001.md](part-001.md)", (output / "index.md").read_text(encoding="utf-8"))
            self.assertEqual((output / "part-001.md").read_text(encoding="utf-8"), body)

    def test_parses_extensionless_xlsx_blob_via_streaming_handle(self):
        from openpyxl import Workbook

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "blob"
            wb = Workbook()
            sheet = wb.active
            sheet.title = "财务"
            sheet.append(["指标", "数值"])
            sheet.append(["营收", 123])
            with source.open("wb") as handle:
                wb.save(handle)
            output = root / "derived"

            parsed = parse_document(source, output, max_chars=10_000, original_name="report.xlsx")
            self.assertEqual(parsed.files, ("index.md",))
            content = (output / "index.md").read_text(encoding="utf-8")
            self.assertIn("## 财务", content)
            self.assertIn("营收", content)
            self.assertIn("123", content)

    def test_oversized_xlsx_aborts_early_with_parse_output_too_large(self):
        from openpyxl import Workbook

        from melonclaw.parsers.documents import DocumentParseError

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root / "blob"
            wb = Workbook()
            sheet = wb.active
            sheet.title = "Big"
            sheet.append(["ColA", "ColB"])
            for idx in range(200):
                sheet.append([f"row-{idx}", "X" * 40])
            with source.open("wb") as handle:
                wb.save(handle)
            output = root / "derived"

            with self.assertRaises(DocumentParseError) as ctx:
                parse_document(source, output, max_chars=200, original_name="big.xlsx")
            self.assertEqual(ctx.exception.error_code, "parse_output_too_large")

    def test_rejects_unsafe_file_name(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "notes.txt"
            source.write_text("safe", encoding="utf-8")
            with self.assertRaises(AttachmentValidationError) as context:
                validate_attachment(source, "../notes.txt", "text/plain")
            self.assertEqual(context.exception.error_code, "invalid_file_name")


class AttachmentStorageTests(unittest.TestCase):
    def test_original_and_derived_paths_are_attachment_id_scoped(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = LocalAttachmentStorage(Path(directory))
            attachment_id = "2a7b1d6b-83cb-4b75-8cf4-ff3b0e3e1212"
            self.assertEqual(
                storage.original_path(attachment_id),
                (Path(directory) / ".attachments" / attachment_id / "original" / "blob").resolve(),
            )
            self.assertEqual(
                storage.derived_dir(attachment_id),
                (Path(directory) / ".attachments" / attachment_id / "derived").resolve(),
            )


class AttachmentValidationFrontLoadTests(unittest.TestCase):
    def test_rejects_invalid_json_structure_during_upload(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "data.json"
            source.write_text("{not-json}", encoding="utf-8")
            with self.assertRaises(AttachmentValidationError) as context:
                validate_attachment(source, "data.json", "application/json")
            self.assertEqual(context.exception.error_code, "attachment_invalid")

    def test_accepts_valid_json_structure(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "data.json"
            source.write_text('{"a": 1}', encoding="utf-8")
            self.assertEqual(
                validate_attachment(source, "data.json", "application/json"),
                ValidatedAttachment("data.json", "application/json", "text"),
            )

    def test_rejects_non_utf8_text(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "notes.txt"
            source.write_bytes(b"\xff\xfe\x00bad")
            with self.assertRaises(AttachmentValidationError) as context:
                validate_attachment(source, "notes.txt", "text/plain")
            self.assertEqual(context.exception.error_code, "attachment_invalid")


class OutboundImageEncoderTests(unittest.TestCase):
    def test_downscales_oversized_image(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "image.png"
            Image.new("RGB", (400, 200), "#3366cc").save(source)
            encoder = OutboundImageEncoder(max_edge=100, jpeg_quality=80)

            encoded, media_type = asyncio.run(
                encoder.encode("att-1", source, "image/png")
            )

            self.assertEqual(media_type, "image/png")
            with Image.open(BytesIO(base64.b64decode(encoded))) as image:
                self.assertEqual(max(image.size), 100)

    def test_caches_encoded_result_per_file_version(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "image.jpg"
            Image.new("RGB", (800, 600), "#221133").save(source)
            encoder = OutboundImageEncoder(max_edge=100, jpeg_quality=80)

            with mock.patch.object(
                attachment_images,
                "_encode_image",
                wraps=attachment_images._encode_image,
            ) as spy:
                first, _ = asyncio.run(encoder.encode("att-1", source, "image/jpeg"))
                second, _ = asyncio.run(encoder.encode("att-1", source, "image/jpeg"))

            self.assertEqual(first, second)
            self.assertEqual(spy.call_count, 1)

    def test_exif_transposes_rotated_jpeg_for_small_and_oversized_images(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "portrait.jpg"
            raw = Image.new("RGB", (200, 100), "#112233")
            exif = raw.getexif()
            exif[274] = 6  # Rotate 90 CW -> upright size should become (100, 200)
            raw.save(source, format="JPEG", exif=exif)

            small_encoder = OutboundImageEncoder(max_edge=500, jpeg_quality=85)
            encoded_small, mime_small = asyncio.run(small_encoder.encode("att-exif-1", source, "image/jpeg"))
            self.assertEqual(mime_small, "image/jpeg")
            with Image.open(BytesIO(base64.b64decode(encoded_small))) as upright:
                self.assertEqual(upright.size, (100, 200))
                self.assertIn(upright.getexif().get(274), (None, 1))

            large_encoder = OutboundImageEncoder(max_edge=100, jpeg_quality=85)
            encoded_large, mime_large = asyncio.run(large_encoder.encode("att-exif-2", source, "image/jpeg"))
            self.assertEqual(mime_large, "image/jpeg")
            with Image.open(BytesIO(base64.b64decode(encoded_large))) as scaled:
                self.assertEqual(scaled.size, (50, 100))

    def test_preserves_original_bytes_when_small_and_no_exif_rotation(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "plain.jpg"
            Image.new("RGB", (120, 80), "#445566").save(source, format="JPEG")
            original = source.read_bytes()
            encoder = OutboundImageEncoder(max_edge=500, jpeg_quality=85)

            encoded, media_type = asyncio.run(encoder.encode("att-plain", source, "image/jpeg"))
            self.assertEqual(media_type, "image/jpeg")
            self.assertEqual(base64.b64decode(encoded), original)

    def test_corrupted_exif_png_keeps_pixels_and_alpha(self):
        from PIL import PngImagePlugin

        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "corrupted_exif.png"
            img = Image.new("RGBA", (24, 16), (255, 0, 0, 128))
            info = PngImagePlugin.PngInfo()
            info.add_text("Raw profile type exif", "\nexif\n     4\nZZZZZZZZ\n")
            img.save(source, format="PNG", pnginfo=info)

            encoder = OutboundImageEncoder(max_edge=500, jpeg_quality=85)
            encoded, media_type = asyncio.run(encoder.encode("att-bad-exif", source, "image/png"))
            self.assertEqual(media_type, "image/png")
            with Image.open(BytesIO(base64.b64decode(encoded))) as decoded:
                self.assertEqual(decoded.size, (24, 16))
                self.assertEqual(decoded.mode, "RGBA")
                self.assertEqual(decoded.getpixel((0, 0)), (255, 0, 0, 128))

    def test_invalid_exif_orientation_value_is_ignored(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "odd_orientation.jpg"
            raw = Image.new("RGB", (60, 40), "#224466")
            exif = raw.getexif()
            exif[274] = 99
            raw.save(source, format="JPEG", exif=exif)

            encoder = OutboundImageEncoder(max_edge=500, jpeg_quality=85)
            encoded, media_type = asyncio.run(encoder.encode("att-odd-orient", source, "image/jpeg"))
            self.assertEqual(media_type, "image/jpeg")
            with Image.open(BytesIO(base64.b64decode(encoded))) as decoded:
                self.assertEqual(decoded.size, (60, 40))


class _StubRuntime:
    """capabilities 只读取 settings，给 AttachmentService 一个最小运行时。"""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.storage = None


class AttachmentCapabilitiesTests(unittest.TestCase):
    def test_capabilities_expose_supported_types_and_runtime_limits(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Settings(
                workspace_root=Path(directory),
                attachment_max_file_bytes=1234,
                attachment_max_per_message=3,
            )
            service = AttachmentService(_StubRuntime(settings), None)  # type: ignore[arg-type]

            capabilities = service.capabilities()

            extensions = {item["extension"] for item in capabilities["items"]}
            self.assertIn(".png", extensions)
            self.assertIn(".pdf", extensions)
            self.assertIn(".docx", extensions)
            self.assertEqual(capabilities["max_file_bytes"], 1234)
            self.assertEqual(capabilities["max_per_message"], 3)
            self.assertEqual(capabilities["workspace_max_bytes"], settings.attachment_project_max_bytes)


class AttachmentSemaphoreTimeoutTests(unittest.TestCase):
    def test_parse_timeout_starts_after_acquiring_semaphore(self):
        from uuid import uuid4

        async def run():
            with tempfile.TemporaryDirectory() as directory:
                ws = Path(directory) / "ws"
                att_id = uuid4()
                local = LocalAttachmentStorage(ws)
                original = local.original_path(att_id)
                original.parent.mkdir(parents=True, exist_ok=True)
                original.write_bytes(b"%PDF-1.4")

                completed = []
                failed = []

                class StubRepo:
                    async def claim_attachment_parse(self, attachment_id, worker_id, **_kw):
                        return {
                            "id": attachment_id,
                            "user_id": "u1",
                            "project_id": None,
                            "owner_conversation_id": uuid4(),
                            "original_name": "doc.pdf",
                            "media_type": "application/pdf",
                            "kind": "pdf",
                        }

                    async def renew_attachment_parse_lease(self, *_args, **_kw):
                        return True

                    async def get_conversation(self, cid, _uid):
                        return {"id": str(cid), "project_id": None}

                    async def complete_attachment_parse(self, attachment_id, *_args, publish_derived, **_kw):
                        publish_derived()
                        completed.append(attachment_id)
                        return True

                    async def fail_attachment_parse(self, attachment_id, _wid, error_code):
                        failed.append((attachment_id, error_code))

                repo = StubRepo()
                settings = Settings(
                    workspace_root=Path(directory),
                    attachment_parse_timeout_seconds=0.3,  # type: ignore[arg-type]
                    attachment_parse_lease_seconds=10,
                    attachment_parse_concurrency=1,
                )
                runtime = mock.MagicMock()
                runtime.settings = settings
                runtime.require_ready.return_value = repo
                runtime.conversation_workspace_dir.return_value = ws
                service = AttachmentService(runtime, None)  # type: ignore[arg-type]
                service._parse_semaphore = asyncio.Semaphore(1)

                # 先占住唯一信号量超过 timeout 长度的一半以上，随后释放，验证排队等待不消耗 OCR 执行时限
                await service._parse_semaphore.acquire()

                async def release_later():
                    await asyncio.sleep(0.25)
                    service._parse_semaphore.release()

                async def fake_ocr(_settings, _source, output_dir, _attachment):
                    await asyncio.sleep(0.15)
                    (output_dir / "index.md").write_text("# doc\n", encoding="utf-8")

                with mock.patch("melonclaw.services.attachments.parse_attachment_ocr", side_effect=fake_ocr):
                    releaser = asyncio.create_task(release_later())
                    await service._parse_one(
                        att_id,
                        on_request=True,
                        attachment=ValidatedAttachment("doc.pdf", "application/pdf", "pdf", page_count=1),
                    )
                    await releaser

                self.assertEqual(completed, [att_id])
                self.assertEqual(failed, [])

        asyncio.run(run())

    def test_stale_attempt_that_loses_lease_while_queued_never_calls_ocr(self):
        from uuid import uuid4

        async def run():
            with tempfile.TemporaryDirectory() as directory:
                ws = Path(directory) / "ws"
                att_id = uuid4()
                local = LocalAttachmentStorage(ws)
                original = local.original_path(att_id)
                original.parent.mkdir(parents=True, exist_ok=True)
                original.write_bytes(b"%PDF-1.4")

                ocr_calls = []
                failed = []

                class LostLeaseRepo:
                    async def claim_attachment_parse(self, attachment_id, worker_id, **_kw):
                        return {
                            "id": attachment_id, "user_id": "u1", "project_id": None,
                            "owner_conversation_id": uuid4(), "original_name": "doc.pdf",
                            "media_type": "application/pdf", "kind": "pdf",
                        }

                    async def renew_attachment_parse_lease(self, *_args, **_kw):
                        return False

                    async def get_conversation(self, cid, _uid):
                        return {"id": str(cid), "project_id": None}

                    async def complete_attachment_parse(self, *_args, **_kw):
                        raise AssertionError("失租尝试不应发布结果")

                    async def fail_attachment_parse(self, attachment_id, _wid, error_code):
                        failed.append((attachment_id, error_code))

                settings = Settings(
                    workspace_root=Path(directory),
                    attachment_parse_timeout_seconds=1,
                    attachment_parse_lease_seconds=10,
                    attachment_parse_concurrency=1,
                )
                runtime = mock.MagicMock()
                runtime.settings = settings
                runtime.require_ready.return_value = LostLeaseRepo()
                runtime.conversation_workspace_dir.return_value = ws
                service = AttachmentService(runtime, None)  # type: ignore[arg-type]
                service._parse_semaphore = asyncio.Semaphore(1)
                await service._parse_semaphore.acquire()

                async def release_later():
                    await asyncio.sleep(0.05)
                    service._parse_semaphore.release()

                async def fake_ocr(*_args, **_kw):
                    ocr_calls.append(True)

                with mock.patch("melonclaw.services.attachments.parse_attachment_ocr", side_effect=fake_ocr):
                    releaser = asyncio.create_task(release_later())
                    await service._parse_one(
                        att_id,
                        on_request=True,
                        attachment=ValidatedAttachment("doc.pdf", "application/pdf", "pdf", page_count=1),
                    )
                    await releaser

                self.assertEqual(ocr_calls, [])
                self.assertEqual(failed, [])
                # 确认信号量已归还
                self.assertFalse(service._parse_semaphore.locked())

        asyncio.run(run())

    def test_queue_wait_timeout_fails_without_calling_ocr(self):
        from uuid import uuid4

        async def run():
            with tempfile.TemporaryDirectory() as directory:
                ws = Path(directory) / "ws"
                att_id = uuid4()
                local = LocalAttachmentStorage(ws)
                original = local.original_path(att_id)
                original.parent.mkdir(parents=True, exist_ok=True)
                original.write_bytes(b"%PDF-1.4")

                ocr_calls = []
                failed = []

                class BusyRepo:
                    async def claim_attachment_parse(self, attachment_id, worker_id, **_kw):
                        return {
                            "id": attachment_id, "user_id": "u1", "project_id": None,
                            "owner_conversation_id": uuid4(), "original_name": "doc.pdf",
                            "media_type": "application/pdf", "kind": "pdf",
                        }

                    async def renew_attachment_parse_lease(self, *_args, **_kw):
                        return True

                    async def get_conversation(self, cid, _uid):
                        return {"id": str(cid), "project_id": None}

                    async def fail_attachment_parse(self, attachment_id, _wid, error_code):
                        failed.append((attachment_id, error_code))

                settings = Settings(
                    workspace_root=Path(directory),
                    attachment_parse_timeout_seconds=0.1,  # type: ignore[arg-type]
                    attachment_parse_lease_seconds=10,
                    attachment_parse_concurrency=1,
                )
                runtime = mock.MagicMock()
                runtime.settings = settings
                runtime.require_ready.return_value = BusyRepo()
                runtime.conversation_workspace_dir.return_value = ws
                service = AttachmentService(runtime, None)  # type: ignore[arg-type]
                service._parse_semaphore = asyncio.Semaphore(1)
                await service._parse_semaphore.acquire()

                async def fake_ocr(*_args, **_kw):
                    ocr_calls.append(True)

                try:
                    with mock.patch("melonclaw.services.attachments.parse_attachment_ocr", side_effect=fake_ocr):
                        await service._parse_one(
                            att_id,
                            on_request=True,
                            attachment=ValidatedAttachment("doc.pdf", "application/pdf", "pdf", page_count=1),
                        )
                finally:
                    service._parse_semaphore.release()

                self.assertEqual(ocr_calls, [])
                self.assertEqual(failed, [(att_id, "attachment_parse_timeout")])

        asyncio.run(run())

    def test_cancel_while_queued_fails_cleanly_without_calling_ocr(self) -> None:
        from types import SimpleNamespace
        from uuid import UUID, uuid4

        async def run() -> None:
            with tempfile.TemporaryDirectory() as root:
                workspace = Path(root) / "ws"
                att_id = uuid4()
                original = workspace / ".attachments" / str(att_id) / "original" / "blob"
                original.parent.mkdir(parents=True, exist_ok=True)
                original.write_bytes(b"%PDF-1.4\n")

                failed: list[tuple[UUID, str]] = []
                ocr_calls: list[str] = []

                conv_id = uuid4()

                async def claim(*args, **kwargs):
                    return {
                        "id": att_id,
                        "user_id": "u1",
                        "project_id": None,
                        "owner_conversation_id": conv_id,
                        "original_name": "doc.pdf",
                        "media_type": "application/pdf",
                        "kind": "pdf",
                    }

                async def renew(*args, **kwargs):
                    return True

                async def fail(aid, _attempt, reason):
                    failed.append((aid, reason))

                repo = SimpleNamespace(
                    claim_attachment_parse=claim,
                    renew_attachment_parse_lease=renew,
                    fail_attachment_parse=fail,
                    complete_attachment_parse=mock.AsyncMock(return_value=True),
                    get_conversation=mock.AsyncMock(return_value={"id": str(conv_id), "project_id": None}),
                )
                settings = Settings(
                    database_url="postgresql://localhost/test",
                    data_root=Path(root) / "data",
                    workspace_root=Path(root),
                    attachment_parse_timeout_seconds=5.0,
                    attachment_parse_lease_seconds=10,
                )
                runtime = SimpleNamespace(
                    require_ready=lambda: repo,
                    settings=settings,
                    conversation_workspace_dir=lambda _cid: workspace,
                )
                service = AttachmentService(runtime, None)  # type: ignore[arg-type]
                service._parse_semaphore = asyncio.Semaphore(1)

                async def fake_ocr(*args, **kwargs):
                    ocr_calls.append("called")

                await service._parse_semaphore.acquire()
                try:
                    with mock.patch("melonclaw.services.attachments.parse_attachment_ocr", side_effect=fake_ocr):
                        task = asyncio.create_task(
                            service._parse_one(
                                att_id,
                                on_request=True,
                                attachment=ValidatedAttachment("doc.pdf", "application/pdf", "pdf", page_count=1),
                            )
                        )
                        await asyncio.sleep(0.05)
                        task.cancel()
                        with self.assertRaises(asyncio.CancelledError):
                            await task
                finally:
                    service._parse_semaphore.release()

                self.assertEqual(ocr_calls, [])
                self.assertEqual(failed, [(att_id, "attachment_parse_interrupted")])
                # 确认信号量未被错误多释放，仍只有 1 个名额。
                self.assertEqual(service._parse_semaphore._value, 1)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
