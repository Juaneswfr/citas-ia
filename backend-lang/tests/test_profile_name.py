"""Nombre del perfil de WhatsApp: se lee del evento y nunca pisa el nombre que escribió el equipo."""
from services.inbound_message_service import extract_profile_name


def test_meta_contacts_format():
    item = {"message": {"from": "573001112233"}, "contacts": [{"profile": {"name": "  Juan P  "}, "wa_id": "573001112233"}]}
    assert extract_profile_name(item) == "Juan P"


def test_kapso_conversation_contact_name():
    assert extract_profile_name({"conversation": {"contact_name": "Ana"}, "message": {}}) == "Ana"


def test_missing_or_blank_name_is_none():
    assert extract_profile_name({"message": {}, "conversation": {"contact_name": "  "}}) is None
    assert extract_profile_name({}) is None


def test_name_is_capped():
    assert len(extract_profile_name({"conversation": {"contact_name": "x" * 500}})) == 120
