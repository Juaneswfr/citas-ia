from zoneinfo import ZoneInfo

from services.external_events import normalize

TZ = ZoneInfo("America/Bogota")


def ev(**kw):
    base = {"id": "e1", "start": {"dateTime": "2026-12-20T15:00:00-05:00"}, "end": {"dateTime": "2026-12-20T16:00:00-05:00"}}
    return {**base, **kw}


def test_evento_normal():
    out = normalize(ev(summary="Corte Juan"), "cal", TZ)
    assert out["title"] == "Corte Juan" and out["all_day"] is False and out["calendar_id"] == "cal"


def test_sin_titulo_dice_ocupado():
    assert normalize(ev(), "cal", TZ)["title"] == "Ocupado"


def test_todo_el_dia_se_ancla_a_la_zona_del_negocio():
    out = normalize({"id": "d", "start": {"date": "2026-12-24"}, "end": {"date": "2026-12-25"}}, "cal", TZ)
    assert out["all_day"] is True and out["start_at"].hour == 0 and out["start_at"].tzinfo is not None


def test_omite_cancelados_disponibles_y_rechazados():
    assert normalize(ev(status="cancelled"), "cal", TZ) is None
    assert normalize(ev(transparency="transparent"), "cal", TZ) is None
    assert normalize(ev(attendees=[{"self": True, "responseStatus": "declined"}]), "cal", TZ) is None
