"""Horas en formato de 12 h («3:00 pm») y huecos libres de un día como rangos.

Lógica pura, sin BD ni Google: el agente no debe convertir ni calcular horas, el backend le
entrega el texto ya hecho («de 11:00 am a 3:00 pm»).
"""
import re
from datetime import datetime, time, timedelta

STEP_MIN = 15  # los huecos empiezan en múltiplos de 15 min


def fmt_12h(t: time | datetime) -> str:
    """15:00 → «3:00 pm»; 00:30 → «12:30 am»; 12:00 → «12:00 pm»."""
    h12 = t.hour % 12 or 12
    return f"{h12}:{t.minute:02d} {'am' if t.hour < 12 else 'pm'}"


def _ceil(dt: datetime, step: int = STEP_MIN) -> datetime:
    """Sube al siguiente múltiplo de `step` minutos (los segundos cuentan como minuto parcial)."""
    base = dt.replace(second=0, microsecond=0)
    extra = (-base.minute) % step
    if extra == 0 and dt != base:
        extra = step
    return base + timedelta(minutes=extra)


def free_spans(win_start: datetime, win_end: datetime, busy: list[tuple[datetime, datetime]],
               now: datetime, duration_min: int) -> list[tuple[datetime, datetime]]:
    """Tramos libres [inicio, fin) de la ventana donde cabe un servicio de `duration_min`.

    `busy` son intervalos ocupados (Google + bloqueos), en cualquier orden y posiblemente solapados.
    Lo que ya pasó se descarta: el primer inicio posible es el siguiente múltiplo de 15 min tras `now`.
    """
    dur = timedelta(minutes=duration_min)
    # Google entrega los ocupados en UTC. Se pasan a la zona de la ventana: `fmt_12h` imprime `.hour` tal cual,
    # y un tramo que empezaba o terminaba en un evento salía 5 h corrido (hasta «11:00 pm» en un negocio que cierra a las 8).
    tz = win_start.tzinfo
    busy = [(s.astimezone(tz), e.astimezone(tz)) for s, e in busy]
    cursor = _ceil(max(win_start, now).astimezone(tz))
    spans: list[tuple[datetime, datetime]] = []
    for b_start, b_end in sorted(busy):
        if b_end <= cursor:
            continue
        if b_start >= win_end:
            break
        if b_start - cursor >= dur:
            spans.append((cursor, min(b_start, win_end)))
        cursor = max(cursor, _ceil(b_end))
    if win_end - cursor >= dur:
        spans.append((cursor, win_end))
    return spans


def fmt_spans(spans: list[tuple[datetime, datetime]], duration_min: int) -> str:
    """Horas en que se puede AGENDAR (inicio de la cita), en 12 h y sin horas sueltas de 24 h.

    Cada rango va de la primera a la última hora de inicio posible: un hueco libre de 9 a 1 con un servicio de
    45 min se dice «de 9:00 am a 12:15 pm». Así toda hora dentro del rango, extremos incluidos, se puede agendar
    y el cliente no tiene que adivinar si la hora final entra.
    """
    if not spans:
        return "Sin horarios libres ese día."
    lines = []
    for a, b in spans:
        last = b - timedelta(minutes=duration_min)
        lines.append(f"a las {fmt_12h(a)}" if last <= a else f"de {fmt_12h(a)} a {fmt_12h(last)}")
    return ("Horas en que se puede agendar (inicio de la cita): " + "; ".join(lines)
            + f". Toda hora dentro de cada rango, extremos incluidos, está libre; el servicio dura {duration_min} min.")


_H24 = re.compile(r"(?<![\d:])(1[3-9]|2[0-3]):([0-5]\d)(?![\d:])")


def to_12h_text(reply: str) -> str:
    """Red de seguridad: si el modelo escribió «15:00», lo pasa a «3:00 pm» (13:00–23:59; el resto no es ambiguo)."""
    return _H24.sub(lambda m: fmt_12h(time(int(m[1]), int(m[2]))), reply)
