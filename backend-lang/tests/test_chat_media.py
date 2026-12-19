"""Archivos del chat: se guardan al llegar, se ligan al mensaje y nunca tumban la atención."""
import pytest

from services import inbound_message_service as inbound

OGG = b"OggS\x00\x02" + b"0" * 40


@pytest.mark.asyncio
async def test_store_media_saves_audio_and_returns_key(monkeypatch):
    calls = []

    async def store_file(workspace_id, data, kind, folder=""):
        calls.append((workspace_id, kind, folder))
        return "w1/chat/x.ogg"

    monkeypatch.setattr(inbound.attachment_service, "store_file", store_file)
    assert await inbound._store_media("w1", OGG) == ("w1/chat/x.ogg", "audio/ogg", len(OGG))
    assert calls == [("w1", "audio/ogg", "chat")]


@pytest.mark.asyncio
async def test_store_media_ignores_unknown_and_survives_disk_errors(monkeypatch):
    assert await inbound._store_media("w1", b"GIF89a" + b"0" * 20) is None
    assert await inbound._store_media("w1", None) is None

    async def boom(*a, **k):
        raise OSError("disco lleno")

    monkeypatch.setattr(inbound.attachment_service, "store_file", boom)
    assert await inbound._store_media("w1", OGG) is None  # el mensaje queda con su etiqueta


@pytest.mark.asyncio
async def test_attach_removes_the_file_when_the_message_cannot_be_linked(monkeypatch):
    removed = []

    async def attach_media(*a):
        return False  # p. ej. sin la migración 030

    monkeypatch.setattr(inbound.ConversationService, "attach_media", attach_media)
    monkeypatch.setattr(inbound.attachment_service, "remove_file", removed.append)
    await inbound._attach({"id": "m1"}, "w1", ("w1/chat/x.ogg", "audio/ogg", 10))
    assert removed == ["w1/chat/x.ogg"]
