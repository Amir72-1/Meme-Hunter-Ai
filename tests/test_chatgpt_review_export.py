"""Sanitizer for the local review export. Does not browse or collect."""

from tools.export_chatgpt_review import redact_text, sanitize


def test_review_export_removes_secrets_and_authorization_phrases() -> None:
    cleaned = sanitize(
        {
            "authorization_status": "COLLECTED",
            "required_confirmation": "CONFIRM_STAGE46_EXAMPLE_PHRASE",
            "note": "api_key=abc secret=nope",
            "providers": [{"coverage": "DOCUMENTED_NOT_LIVE_VERIFIED"}],
        }
    )
    assert cleaned["authorization_status"] == "COLLECTED"
    assert cleaned["required_confirmation"] == "REDACTED"
    assert "CONFIRM_" not in redact_text(cleaned["note"])
    assert "secret=" not in redact_text(cleaned["note"])
    assert cleaned["providers"][0]["coverage"] == "DOCUMENTED_NOT_LIVE_VERIFIED"
