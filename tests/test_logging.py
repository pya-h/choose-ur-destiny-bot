import json
import logging
import sys

from destinies.logging_setup import ConsoleFormatter, JsonFormatter, redact


def _record(message: str, **extra: object) -> logging.LogRecord:
    record = logging.LogRecord(
        name="destinies.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg=message,
        args=(),
        exc_info=None,
    )
    for key, value in extra.items():
        setattr(record, key, value)
    return record


def test_json_formatter_keeps_structured_fields() -> None:
    rendered = JsonFormatter().format(
        _record("turn finished", event="llm_completed", provider="gemini", chars=42)
    )
    payload = json.loads(rendered)

    assert payload["event"] == "llm_completed"
    assert payload["message"] == "turn finished"
    assert payload["provider"] == "gemini"
    assert payload["chars"] == 42
    assert payload["level"] == "INFO"
    assert payload["logger"] == "destinies.test"


def test_json_formatter_keeps_flat_timing_fields() -> None:
    rendered = JsonFormatter().format(
        _record(
            "llm attempt",
            event="llm_attempt",
            provider="gemini",
            model="flash",
            attempt=2,
            outcome="http_error",
            queue_wait_ms=120,
            ttft_ms=None,
            duration_ms=450,
            status=429,
            error_kind="ProviderHTTPError",
        )
    )
    payload = json.loads(rendered)

    assert payload["event"] == "llm_attempt"
    assert payload["attempt"] == 2
    assert payload["outcome"] == "http_error"
    assert payload["queue_wait_ms"] == 120
    assert payload["ttft_ms"] is None
    assert payload["duration_ms"] == 450
    assert payload["status"] == 429
    assert payload["error_kind"] == "ProviderHTTPError"


def test_json_formatter_includes_exception() -> None:
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        record = _record("failed")
        record.exc_info = sys.exc_info()

    payload = json.loads(JsonFormatter().format(record))

    assert "RuntimeError: boom" in payload["exception"]


def test_redact_removes_known_secrets_and_token_shapes() -> None:
    secret = "abcdefgh-123456"
    text = (
        f"key={secret} Authorization: Bearer sk-or-v1-abcdef123456 "
        "token 123456789:AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw"
    )

    redacted = redact(text, (secret,))

    assert secret not in redacted
    assert "sk-or-v1-abcdef123456" not in redacted
    assert "AAHdqTcvCH1vGWJxfSeofSAs0K5PALDsaw" not in redacted
    assert redacted.count("[redacted]") == 3


def test_console_formatter_prints_extras_and_redacts() -> None:
    rendered = ConsoleFormatter(("hidden-secret",)).format(
        _record("provider failed", event="llm_failed", provider="groq", detail="hidden-secret")
    )

    assert "destinies.test: provider failed" in rendered
    assert "provider=groq" in rendered
    assert "hidden-secret" not in rendered


def test_telegram_bot_token_redacted_in_urls_and_bot_prefix() -> None:
    from destinies.logging_setup import redact

    token = "123456789:ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijk"
    assert len(token.split(":", 1)[1]) >= 30
    for sample in (
        f"https://api.telegram.org/bot{token}/sendMessage",
        f"bot{token}",
        token,
        f"prefix {token} suffix",
    ):
        rendered = redact(sample)
        assert token not in rendered
        assert token.split(":", 1)[1] not in rendered
