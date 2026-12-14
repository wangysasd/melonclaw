"""任意分片凭据不得先进入 SSE；普通文字不等待整条消息。"""

from melonclaw.output.stream_redaction import StreamingRedactor


def test_credentials_are_redacted_at_every_split():
    for secret in ['api_key="offline-private-value"', "OPENAI_API_KEY=offline-private-value", "sk-offlineprivatevalue",
        '"api_key"  :  "offline-private-value"', "apikey = offline-private-value", "Authorization: Bearer offline-private-value"]:
        raw = "开始 " + secret + "\n结束"
        for split in range(1, len(raw)):
            redactor = StreamingRedactor()
            chunks = [redactor.feed(raw[:split]), redactor.feed(raw[split:]), redactor.feed("", final=True)]
            assert "offline-private-value" not in "".join(chunks)
            assert "offlineprivatevalue" not in "".join(chunks)
            assert "开始" in "".join(chunks) and "结束" in "".join(chunks)


def test_plain_content_is_immediate_and_long_secret_buffer_is_bounded():
    redactor = StreamingRedactor()
    assert redactor.feed("我先读取资料。") == "我先读取资料。"
    assert redactor.feed('api_key="' + "x" * 5000).endswith("<redacted>")
    assert len(redactor.pending) == 0
    assert redactor.feed('more-secret" 正文') == '" 正文'
    assert redactor.feed("sk-" + "x" * 5000).endswith("<redacted-token>")
    assert len(redactor.pending) == 0
    assert redactor.feed("more-secret 正文") == " 正文"


def test_vendor_credentials_at_every_boundary_and_character():
    secret = "samplePrivateMarker"
    for prefix in ("TUSHARE_MCP_TOKEN=", "TAVILY_API_KEY=", "LANGSMITH_API_KEY=", "NEW_VENDOR_TOKEN=",
                   "Bearer ", "Basic ", "https://user:", "ghp-", "glpat-", "cookie: "):
        raw = prefix + secret + ("@example.org" if "://" in prefix else "") + "\n完成"
        for parts in [[raw[:i], raw[i:]] for i in range(len(raw))] + [list(raw)]:
            stream = StreamingRedactor()
            chunks = [stream.feed(part) for part in parts] + [stream.feed("", final=True)]
            assert all(secret[:6] not in part for part in chunks), prefix
            assert secret[:6] not in "".join(chunks) and "完成" in "".join(chunks), prefix


def test_secret_replacement_matches_installed_strategy():
    from langchain.agents.middleware._redaction import apply_strategy

    from melonclaw.core.tool_redaction import build_tool_result_secret_detector, redact_secret_text
    detect = build_tool_result_secret_detector()
    for line in ("无敏感字段", "TUSHARE_MCP_TOKEN=samplePrivateMarker", "Bearer samplePrivateMarker",
                 "TAVILY_API_KEY=samplePrivateMarker LANGSMITH_API_KEY=secondPrivateMarker"):
        assert redact_secret_text(line) == apply_strategy(line, detect(line), "redact")


def test_activity_switch_and_failure_do_not_disclose_buffer():
    import asyncio

    from melonclaw.output.model_activity import model_text_with_activity

    async def stream(failure):
        yield {"event": "content-block-delta", "delta": {"type": "reasoning-delta", "reasoning": "NEW_VENDOR_TOKEN=sample"}}
        yield {"event": "content-block-delta", "delta": {"type": "text-delta", "text": "PrivateMarker"}}
        if failure:
            raise failure
        yield {"event": "content-block-delta", "delta": {"type": "text-delta", "text": "\n完成"}}

    async def run(failure):
        emitted = []
        try:
            async for _, value in model_text_with_activity(stream(failure), None, report_activity=False):
                emitted.append(value)
        except (ValueError, asyncio.CancelledError) as exc:
            assert exc is failure
        assert "sample" not in "".join(emitted)
        assert "PrivateMarker" not in "".join(emitted)
    for failure in (None, asyncio.CancelledError(), ValueError()):
        asyncio.run(run(failure))


def test_incomplete_url_and_short_vendor_prefix_are_never_flushed_raw():
    for raw in ["https://user:private", "sk-priv", "Bearer priv", 'TAVILY_API_KEY="priv\\"ate']:
        for end in range(1, len(raw) + 1):
            stream = StreamingRedactor()
            visible = stream.feed(raw[:end]) + stream.feed(raw[end:], final=True)
            assert "priv" not in visible
