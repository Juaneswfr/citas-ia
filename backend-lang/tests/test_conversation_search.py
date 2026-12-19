"""Buscador de conversaciones: respuesta combinada de cliente y texto de mensajes."""
from datetime import datetime, timezone

import pytest

from api.routes import conversations as routes


class _Result:
    def __init__(self, rows):
        self._rows = rows

    def mappings(self):
        return self

    def fetchall(self):
        return self._rows


class _Nested:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False


class FakeDB:
    def __init__(self, customers, messages):
        self.customers, self.messages, self.calls = customers, messages, []

    def begin_nested(self):
        return _Nested()

    async def execute(self, stmt, params):
        sql = str(stmt)
        self.calls.append((sql, params))
        return _Result(self.customers if "FROM conversations" in sql else self.messages)


def test_snippet_surrounds_the_match():
    text = "Hola buenas tardes, quisiera una cita para el sábado " + "x" * 80
    out = routes._snippet(text, "CITA")
    assert "cita" in out and out.endswith("…") and not out.startswith("…")


@pytest.mark.asyncio
async def test_short_term_returns_nothing_without_querying():
    db = FakeDB([], [])
    assert await routes.search_conversations("w1", q=" a ", db=db) == []
    assert db.calls == []


@pytest.mark.asyncio
async def test_message_match_wins_over_customer_match_and_is_scoped():
    when = datetime(2026, 12, 1, tzinfo=timezone.utc)
    db = FakeDB([{"conversation_id": "c1"}, {"conversation_id": "c2"}],
                [{"conversation_id": "c2", "message_id": "m9", "content": "🎤 quiero cita mañana", "created_at": when}])
    hits = await routes.search_conversations("w1", q="cita", db=db)
    by_conv = {h["conversation_id"]: h for h in hits}
    assert by_conv["c1"]["matched"] == "customer"
    assert by_conv["c2"]["matched"] == "message" and by_conv["c2"]["message_id"] == "m9"
    assert all(p["w"] == "w1" for _, p in db.calls)


@pytest.mark.asyncio
async def test_percent_is_escaped_and_digits_match_formatted_phone():
    db = FakeDB([], [])
    await routes.search_conversations("w1", q="50% 300 111", db=db)
    first_sql, first_params = db.calls[0]
    assert "\\%" in first_params["p"] and first_params["d"] == "%50300111%"
    assert "regexp_replace" in first_sql


def test_chat_media_types_by_signature():
    from services.attachment_service import detect_chat_media_type as d
    assert d(b"OggS\x00\x02" + b"0" * 30) == "audio/ogg"
    assert d(b"\x00\x00\x00\x18ftypM4A " + b"0" * 20) == "audio/mp4"
    assert d(b"#!AMR\n" + b"0" * 20) == "audio/amr"
    assert d(b"ID3\x04" + b"0" * 20) == "audio/mpeg"
    assert d(b"\xff\xf1" + b"0" * 20) == "audio/aac"
    assert d(b"\xff\xd8\xff\xe0" + b"0" * 20) == "image/jpeg"  # una foto sigue siendo foto
    assert d(b"GIF89a" + b"0" * 30) is None
    assert d(b"") is None
