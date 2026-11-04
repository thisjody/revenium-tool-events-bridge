"""Responses recorded from Revenium's live metering API on 2026-11-04.

Each body below is what https://api.revenium.ai/meter/v2/tool/events actually
answered (ids and signatures trimmed). The tests pin how the bridge classifies
each one, and the dead-letter code it records.
"""

import json

import pytest

from revenium_tool_events.sender import HALT, REJECTED, SENT, _error_code, classify

ACCEPTED = {"resourceType": "metered-event", "label": "metered-event", "created": "2026-11-04T21:15:20.198Z",
            "updated": "2026-11-04T21:15:20.198Z", "id": "3291b9e9-7372-4602-b492-eff0a5cab183",
            "signature": "9864e857..."}
BAD_JOB_ID = {"timestamp": "2026-11-04T21:15:29.323594643Z", "status": 400, "error": "Bad Request",
              "message": "Validation failed for one or more fields", "path": "/meter/v2/tool/events",
              "details": {"agenticJobId": "agenticJobId must start with an alphanumeric character and contain "
                                          "only alphanumeric, hyphen, dot, or underscore characters (max 255 chars); "
                                          "reserved words (types, conversion-funnel) are not allowed"}}
MALFORMED = {"timestamp": "2026-11-04T21:15:38.028377883Z", "status": 400, "error": "Bad Request",
             "message": "Invalid JSON format", "path": "/meter/v2/tool/events",
             "details": {"Couldn't parse JSON": "Invalid JSON syntax near the reported location."}}
NO_TIMESTAMP = {"timestamp": "2026-11-04T21:15:42.381772341Z", "status": 400, "error": "Bad Request",
                "message": "Invalid JSON format", "path": "/meter/v2/tool/events",
                "details": {"Missing required parameter": "timestamp"}}
MISMATCH = {"error": {"type": "idempotency_error", "code": "idempotency_key_mismatch",
                      "message": "The same Idempotency-Key was used with a different request.",
                      "doc_url": "https://docs.revenium.io/integrations/idempotency"}}
UNKNOWN_KEY = {"message": "Forbidden"}


def _b(body):
    return json.dumps(body).encode()


@pytest.mark.parametrize("status, body, outcome, code", [
    (201, ACCEPTED, SENT, ""),
    (400, BAD_JOB_ID, REJECTED, "invalid.agenticJobId"),
    (400, MALFORMED, REJECTED, ""),
    (400, NO_TIMESTAMP, REJECTED, "missing.timestamp"),
    (409, MISMATCH, SENT, "idempotency_key_mismatch"),
    (403, UNKNOWN_KEY, HALT, ""),  # an unknown API key gets 403, not 401
])
def test_live_response_classification(status, body, outcome, code):
    got = _error_code(_b(body))
    assert got == code
    assert classify(status, got) == outcome


def test_error_code_never_keeps_the_server_message():
    code = _error_code(_b(BAD_JOB_ID))
    assert "must start" not in code and len(code) <= 64


def test_error_code_ignores_free_text_field_names_and_values():
    assert _error_code(_b({"details": {"a field with spaces": "x"}})) == ""
    assert _error_code(_b({"details": {"Missing required parameter": "two words"}})) == ""
    assert _error_code(_b(["not", "an", "object"])) == ""
