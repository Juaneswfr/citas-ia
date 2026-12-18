// React Query: eventos de Google Calendar que no son citas de Zumit

import { useQuery } from '@tanstack/react-query';
import { useAuth } from '@/lib/auth-context';
import { listCalendarEvents } from '@/lib/api/calendar-events';
import type { ExternalEventsOut } from '@/lib/types/api';

const EMPTY: ExternalEventsOut = { events: [], failed_calendars: [] };

/** Se lee en vivo de Google (el backend guarda 30 s): se refresca solo cada minuto. */
export function useCalendarEvents(range: { from_date: string; to_date: string }) {
  const { workspaceId } = useAuth();
  return useQuery<ExternalEventsOut, Error>({
    queryKey: ['calendar-events', workspaceId, range.from_date, range.to_date],
    queryFn: async () => (workspaceId ? listCalendarEvents(workspaceId, range) : EMPTY),
    enabled: !!workspaceId,
    staleTime: 30 * 1000,
    refetchInterval: 60 * 1000,
  });
}
