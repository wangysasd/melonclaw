"""附件同步识别、重复上传和按消息绑定表示的集成验证。"""

import asyncio
import os
from contextlib import asynccontextmanager
from io import BytesIO
from types import SimpleNamespace
from uuid import UUID, uuid4

import pytest
from PIL import Image
from pypdf import PdfReader
from sqlalchemy import insert, text
from sqlalchemy.ext.asyncio import create_async_engine

from melonclaw.core.config import Settings
from melonclaw.core.database_url import normalize_async_database_url
from melonclaw.core.knowledge_ocr import IMAGE_PURPOSE, OcrPageResult
from melonclaw.database.schema import metadata, tenants, users
from melonclaw.repository import AttachmentStateError, BusinessRepository
from melonclaw.repository.mappers import _now
from melonclaw.services.attachments import AttachmentService


class Upload:
    def __init__(self, filename, content_type, data):
        self.filename = filename
        self.content_type = content_type
        self.file = BytesIO(data)

    async def read(self, size=-1):
        return self.file.read(size)


@asynccontextmanager
async def processing(tmp_path):
    schema = "test_attachment_processing_" + uuid4().hex
    engine = create_async_engine(
        normalize_async_database_url(os.environ["MELONCLAW_TEST_DATABASE_URL"]),
        connect_args={"server_settings": {"search_path": f"{schema},public"}},
    )
    try:
        async with engine.begin() as connection:
            await connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            await connection.run_sync(metadata.create_all)
            await connection.execute(insert(tenants).values(
                tenant_id="test", tenant_name_zh="测试", created_at=_now(),
            ))
            await connection.execute(insert(users).values(
                user_id="owner", tenant_id="test", user_name_zh="用户", created_at=_now(),
            ))
        repo = BusinessRepository(SimpleNamespace(engine=engine))
        conversation_id = UUID((await repo.create_conversation("owner", None))["id"])

        async def model(_user_id, model_id):
            return SimpleNamespace(input_modalities={"text", "image"} if model_id == "vision" else {"text"})

        settings = Settings(workspace_root=tmp_path / "workspace", deepseek_api_key="fixture")
        runtime = SimpleNamespace(
            require_ready=lambda: repo, settings=settings, storage=repo,
            resolve_model=model, conversation_workspace_dir=lambda cid: tmp_path / str(cid),
        )
        service = AttachmentService(runtime, SimpleNamespace(resolve_user=repo.get_user_context))
        await service.start()
        try:
            yield repo, service, conversation_id, settings
        finally:
            await service.close()
    finally:
        async with engine.begin() as connection:
            await connection.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()


@pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要隔离验证数据库连接")
def test_ocr_upload_reuses_claim_and_binds_visual_or_text_per_message(tmp_path, monkeypatch):
    async def run():
        async with processing(tmp_path) as (repo, service, conversation_id, settings):
            calls = []
            ocr_started, allow_ocr = asyncio.Event(), asyncio.Event()

            async def recognize(content, extension, **kwargs):
                calls.append((extension, kwargs.get("purpose")))
                if extension == ".png":
                    with Image.open(BytesIO(content)) as prepared:
                        assert prepared.format == "PNG"
                        assert prepared.convert("RGB").getpixel((0, 0)) == (255, 0, 0)
                    ocr_started.set()
                    await allow_ocr.wait()
                    return [OcrPageResult(1, "识别结果", "识别结果", "stop")]
                assert extension == ".pdf" and kwargs["purpose"] == IMAGE_PURPOSE
                assert len(PdfReader(BytesIO(content)).pages) == 2
                return [OcrPageResult(i, str(i), f"第 {i} 页正文", "stop") for i in [1, 2]]

            monkeypatch.setattr("melonclaw.services.attachment_ocr.recognize_file", recognize)
            red, blue = Image.new("RGB", (32, 32), "red"), Image.new("RGB", (32, 32), "blue")
            gif, tiff, single_page_tiff = BytesIO(), BytesIO(), BytesIO()
            red.save(gif, "GIF", save_all=True, append_images=[blue])
            red.save(tiff, "TIFF", save_all=True, append_images=[blue])
            red.save(single_page_tiff, "TIFF")
            uploaded_image = await service.upload(
                None, "owner", Upload("image.tif", "image/tiff", single_page_tiff.getvalue()),
                conversation_id=conversation_id, model_id="vision",
            )
            image_id = UUID(uploaded_image["attachment_id"])
            preview, mime = await service.image_preview(image_id, "owner", conversation_id=conversation_id)
            assert mime == "image/png"
            with Image.open(BytesIO(preview)) as image:
                assert image.getpixel((0, 0)) == (255, 0, 0)
            original, _ = await service.content_path(image_id, "owner", conversation_id=conversation_id)
            assert original.read_bytes() == single_page_tiff.getvalue()
            staged_tiff = await service.upload(
                None, "owner", Upload("scan.tiff", "image/tiff", tiff.getvalue()),
                conversation_id=conversation_id, model_id="vision",
            )
            assert staged_tiff["kind"] == "document" and staged_tiff["parse_status"] == "processed"
            key = str(uuid4())

            async def upload_gif():
                return await service.upload(
                    None, "owner", Upload("shot.gif", "image/gif", gif.getvalue()), key,
                    conversation_id=conversation_id, model_id="vision",
                )

            uploaded = await upload_gif()
            assert uploaded["first_frame_only"] and uploaded["parse_status"] == "not_required"
            attachment_id = UUID(uploaded["attachment_id"])

            async def pair(supports_image):
                return await repo.create_message_pair(
                    conversation_id, "owner", None, str(uuid4()), "描述图片",
                    attachment_ids=[attachment_id], model_id="chosen",
                    model_provider="test", model_name="test", model_display_name="测试模型",
                    model_supports_image=supports_image, max_attachment_count=10,
                    max_total_bytes=settings.attachment_max_total_bytes,
                )

            with pytest.raises(AttachmentStateError) as rejected:
                await pair(False)
            assert rejected.value.error_code == "attachment_ocr_required"
            visual = await pair(True)

            async def ocr():
                return await service.retry_parse(
                    attachment_id, "owner", conversation_id=conversation_id, model_id="text",
                )

            attempt = asyncio.create_task(ocr())
            await asyncio.wait_for(ocr_started.wait(), timeout=5)
            try:
                assert (await ocr())["parse_status"] == "processing"
                assert (await upload_gif())["attachment_id"] == str(attachment_id)
            finally:
                allow_ocr.set()
                parsed = await attempt
            assert parsed["parse_status"] == "processed"
            assert (await ocr())["parse_status"] == "processed"
            assert calls == [(".pdf", IMAGE_PURPOSE), (".png", None)]
            textual = await pair(False)
            visual_block = (await service.hydration_provider(visual.user_message["id"]))["attachments"][0]
            text_block = (await service.hydration_provider(textual.user_message["id"]))["attachments"][0]
            assert visual_block["type"] == "image" and visual_block["mime_type"] == "image/png"
            assert text_block["type"] == "document" and text_block["path"].endswith("/derived/index.md")
            assert visual_block["first_frame_only"] and text_block["first_frame_only"]

    asyncio.run(run())


def pdf(pages=1, encrypted=False):
    from pypdf import PdfWriter

    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(100, 100)
    if encrypted:
        writer.encrypt(uuid4().hex)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


async def assert_clean(repo, root):
    async with repo.engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM chat_attachments")) == 0
    assert not [path for path in root.rglob("*") if path.is_file()]


@pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要隔离验证数据库连接")
@pytest.mark.parametrize("scope", ["project", "conversation"])
@pytest.mark.parametrize(("case", "status", "code"), [
    ("pages", 413, "pdf_pages_exceeded"), ("bytes", 413, "attachment_file_too_large"),
    ("mime", 415, "mime_mismatch"), ("magic", 415, "magic_mismatch"),
    ("encrypted", 422, "ocr_password"), ("damaged", 422, "attachment_invalid"),
])
def test_direct_pdf_post(tmp_path, monkeypatch, scope, case, status, code):
    from dataclasses import replace
    from unittest.mock import AsyncMock

    import httpx
    from fastapi import FastAPI

    from melonclaw.api.routes.attachments import router

    async def run():
        async with processing(tmp_path) as (repo, service, cid, settings):
            service.runtime.settings = replace(settings, attachment_pdf_max_pages=1, attachment_max_file_bytes=65536)
            service.runtime.project_workspace_dir = lambda _: tmp_path / "project"
            remote = AsyncMock()
            monkeypatch.setattr("melonclaw.services.attachment_ocr.recognize_file", remote)
            app = FastAPI()
            app.state.chat = SimpleNamespace(ready=True, attachments=service)
            app.include_router(router)

            @app.middleware("http")
            async def identity(request, call_next):
                request.state.user = await repo.get_user_context("owner")
                return await call_next(request)

            owner = cid if scope == "conversation" else (await repo.create_project("owner", "示例"))["id"]
            payload = {"bytes": b"%PDF-" + bytes(65536), "magic": b"other", "damaged": b"%PDF-1.4"}.get(
                case, pdf(2 if case == "pages" else 1, case == "encrypted"),
            )
            mime = "image/png" if case == "mime" else "application/pdf"
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://test") as client:
                result = await client.post(f"/api/{scope}s/{owner}/attachments", files={"file": ("test.pdf", payload, mime)})
            assert result.status_code == status
            assert result.json()["error_code"] == code
            remote.assert_not_called()
            await assert_clean(repo, tmp_path)

    asyncio.run(run())


@pytest.mark.skipif(not os.getenv("MELONCLAW_TEST_DATABASE_URL"), reason="需要隔离验证数据库连接")
@pytest.mark.parametrize("when", ["registered", "queued", "disconnect", "sent"])
def test_upload_cancellation_boundary(tmp_path, monkeypatch, when):
    async def run():
        async with processing(tmp_path) as (repo, service, cid, _):
            ready = asyncio.Event()
            calls = []
            request_id = str(uuid4())
            data = pdf()

            async def recognize(*args, **kwargs):
                calls.append(True)
                ready.set()
                await asyncio.Event().wait()

            async def disconnected():
                return ready.is_set()

            monkeypatch.setattr("melonclaw.services.attachment_ocr.recognize_file", recognize)
            create = repo.create_attachment
            claim = repo.claim_attachment_parse

            async def publish(**kwargs):
                result = await create(**kwargs)
                if when == "registered":
                    ready.set()
                    await asyncio.Event().wait()
                return result

            async def acquire(*args, **kwargs):
                result = await claim(*args, **kwargs)
                if when in {"queued", "disconnect"}:
                    ready.set()
                return result

            monkeypatch.setattr(repo, "create_attachment", publish)
            monkeypatch.setattr(repo, "claim_attachment_parse", acquire)
            if when in {"queued", "disconnect"}:
                service._parse_semaphore = asyncio.Semaphore(0)

            def upload():
                return service.upload(
                    None, "owner", Upload("example.pdf", "application/pdf", data), request_id,
                    conversation_id=cid, **({"disconnected": disconnected} if when == "disconnect" else {}),
                )

            task = asyncio.create_task(upload())
            try:
                await asyncio.wait_for(ready.wait(), 3)
                if when != "disconnect":
                    task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 2)
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            if when == "sent":
                result = await upload()
                assert result["parse_status"] == "failed"
                assert len(calls) == 1
                assert (await service.content_path(UUID(result["attachment_id"]), "owner", conversation_id=cid))[0].is_file()
            else:
                assert not calls
                await assert_clean(repo, tmp_path)

    asyncio.run(run())
