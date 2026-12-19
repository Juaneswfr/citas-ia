// Cómo se nombra a un cliente en pantalla: lo que escribió el equipo, luego el nombre del perfil
// de WhatsApp y, si no hay ninguno, el teléfono con formato. Nunca un id interno.

/** «573001112233» → «+57 300 111 2233». Otros países: «+» y los dígitos tal cual. */
export function formatPhone(phone: string | null | undefined): string {
  const digits = (phone ?? '').replace(/\D/g, '');
  if (!digits) return '';
  if (digits.length === 12 && digits.startsWith('57')) {
    return `+57 ${digits.slice(2, 5)} ${digits.slice(5, 8)} ${digits.slice(8)}`;
  }
  return `+${digits}`;
}

export function displayName(c: { name?: string | null; whatsapp_name?: string | null; phone?: string | null }): string {
  return c.name?.trim() || c.whatsapp_name?.trim() || formatPhone(c.phone) || 'Cliente';
}
