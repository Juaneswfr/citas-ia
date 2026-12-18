// Eventos que el equipo puso directo en Google Calendar (solo lectura)

import { apiFetch } from './client';
import type { ExternalEventsOut } from '../types/api';

/** GET /workspaces/{workspaceId}/calendar-events — días del negocio, máximo 62. */
export async function listCalendarEvents(
  workspaceId: string,
  range: { from_date: string; to_date: string }, // YYYY-MM-DD
): Promise<ExternalEventsOut> {
  const qs = new URLSearchParams(range);
  return apiFetch<ExternalEventsOut>(`/workspaces/${workspaceId}/calendar-events?${qs.toString()}`);
}
