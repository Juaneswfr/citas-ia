from datetime import datetime, time
from zoneinfo import ZoneInfo

from services.time_format import fmt_12h, fmt_spans, free_spans, to_12h_text

TZ = ZoneInfo("America/Bogota")


def at(h, m=0):
    return datetime(2026, 11, 13, h, m, tzinfo=TZ)


def test_fmt_12h():
    assert fmt_12h(time(0, 30)) == "12:30 am"
    assert fmt_12h(time(11, 0)) == "11:00 am"
    assert fmt_12h(time(12, 0)) == "12:00 pm"
    assert fmt_12h(time(15, 0)) == "3:00 pm"
    assert fmt_12h(time(23, 45)) == "11:45 pm"


def test_free_spans_day_without_busy():
    assert free_spans(at(9), at(19), [], at(6), 30) == [(at(9), at(19))]


def test_free_spans_skips_past_and_rounds_up():
    spans = free_spans(at(9), at(19), [], at(10, 5), 30)
    assert spans == [(at(10, 15), at(19))]


def test_free_spans_splits_around_busy_and_merges_overlaps():
    busy = [(at(12), at(13)), (at(12, 30), at(14)), (at(16), at(17))]
    assert free_spans(at(9), at(19), busy, at(6), 60) == [(at(9), at(12)), (at(14), at(16)), (at(17), at(19))]


def test_free_spans_drops_gaps_too_short_for_service():
    busy = [(at(10), at(11)), (at(11, 30), at(12))]
    spans = free_spans(at(10), at(12), busy, at(6), 60)
    assert spans == []


def test_free_spans_all_day_passed():
    assert free_spans(at(9), at(19), [], at(20), 30) == []


def test_fmt_spans_has_no_24h_times():
    txt = fmt_spans([(at(11), at(15)), (at(16, 30), at(18))], 45)
    assert txt == ("Horas en que se puede agendar (inicio de la cita): de 11:00 am a 2:15 pm; de 4:30 pm a 5:15 pm. "
                   "Toda hora dentro de cada rango, extremos incluidos, est\u00e1 libre; el servicio dura 45 min.")
    assert fmt_spans([(at(9), at(9, 45))], 45).startswith("Horas en que se puede agendar (inicio de la cita): a las 9:00 am.")
    assert fmt_spans([], 30) == "Sin horarios libres ese día."


def test_to_12h_text_converts_afternoon_times_only():
    assert to_12h_text("Tengo a las 15:00 y a las 16:30, o 9:00 am; el 13/11 también 12:00") == \
        "Tengo a las 3:00 pm y a las 4:30 pm, o 9:00 am; el 13/11 también 12:00"


def test_free_spans_with_busy_in_utc_prints_local_time():
    """Google entrega los ocupados en UTC: los tramos deben salir en la hora del negocio (caso Juan Aguilar)."""
    from datetime import timezone
    bog = ZoneInfo("America/Bogota")
    win_start, win_end = datetime(2026, 12, 21, 9, 0, tzinfo=bog), datetime(2026, 12, 21, 20, 0, tzinfo=bog)
    # ocupado 12:00-14:00 Bogotá = 17:00-19:00 UTC
    busy = [(datetime(2026, 12, 21, 17, 0, tzinfo=timezone.utc), datetime(2026, 12, 21, 19, 0, tzinfo=timezone.utc))]
    now = datetime(2026, 12, 19, 8, 0, tzinfo=bog)
    spans = free_spans(win_start, win_end, busy, now, 45)
    assert [(fmt_12h(a), fmt_12h(b)) for a, b in spans] == [("9:00 am", "12:00 pm"), ("2:00 pm", "8:00 pm")]
