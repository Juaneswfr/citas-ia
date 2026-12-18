// Eventos de Google Calendar: de la lista del backend a lo que dibujan el día, la semana y el mes.

import { addDays, differenceInMinutes, format, parseISO, startOfDay } from 'date-fns';
import type { ExternalEventOut } from '@/lib/types/api';

/** Un evento visto dentro de un día (uno de varios días se parte en un tramo por día). */
export interface ExternalSegment {
  key: string;
  dayKey: string;    // yyyy-MM-dd, día local
  startMin: number;  // minutos desde las 00:00 de ese día
  endMin: number;    // hasta 1440
  title: string;
  allDay: boolean;
  who: string;       // a quién le pertenece el calendario
}

const DAY_MIN = 24 * 60;

export function externalSegments(
  events: ExternalEventOut[],
  calendarNames: Map<string, string>,
): ExternalSegment[] {
  const out: ExternalSegment[] = [];
  for (const ev of events) {
    const start = parseISO(ev.start_at);
    const end = parseISO(ev.end_at);
    for (let day = startOfDay(start); day < end; day = addDays(day, 1)) {
      const startMin = Math.max(0, differenceInMinutes(start, day));
      const endMin = Math.min(DAY_MIN, differenceInMinutes(end, day));
      if (endMin <= startMin) continue;
      const dayKey = format(day, 'yyyy-MM-dd');
      out.push({
        key: `${ev.calendar_id}|${ev.id}|${dayKey}`,
        dayKey, startMin, endMin, title: ev.title, allDay: ev.all_day,
        who: calendarNames.get(ev.calendar_id) ?? 'Calendario',
      });
    }
  }
  return out.sort((a, b) => a.dayKey.localeCompare(b.dayKey) || a.startMin - b.startMin);
}

const hhmm = (min: number) => {
  const h = Math.floor(min / 60) % 24;
  return `${h % 12 || 12}:${String(min % 60).padStart(2, '0')} ${h < 12 ? 'am' : 'pm'}`;
};

/** «Todo el día» o «3:00 pm – 4:00 pm». */
export function externalRange(s: Pick<ExternalSegment, 'startMin' | 'endMin' | 'allDay'>): string {
  if (s.allDay) return 'Todo el día';
  return `${hhmm(s.startMin)} – ${hhmm(s.endMin >= DAY_MIN ? 0 : s.endMin)}`;
}
