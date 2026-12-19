import { useState } from 'react';
import { Icon } from '@/components/hilo/icons';
import { Button } from '@/components/hilo/primitives';
import { useUpdateCustomer } from '@/hooks/use-customers';

/**
 * Nombre del cliente en el encabezado del chat, con lápiz para ponerle el nombre con el que el negocio lo conoce.
 * Lo escrito aquí es `customers.name` y manda sobre el nombre del perfil de WhatsApp.
 */
export function CustomerName({ customerId, name, hasSavedName }: {
  customerId: string;
  name: string;
  /** false si `name` viene del perfil de WhatsApp o es el teléfono: el campo arranca vacío. */
  hasSavedName: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [value, setValue] = useState('');
  const update = useUpdateCustomer(customerId);

  const start = () => { setValue(hasSavedName ? name : ''); setEditing(true); };
  const save = () => {
    const next = value.trim();
    if (!next || (hasSavedName && next === name)) { setEditing(false); return; }
    update.mutate({ name: next }, { onSuccess: () => setEditing(false) });
  };

  if (editing) {
    return (
      <form onSubmit={e => { e.preventDefault(); save(); }} style={{ display: 'flex', gap: 6, alignItems: 'center' }}>
        <input
          autoFocus value={value} maxLength={120} placeholder="Nombre del cliente"
          aria-label="Nombre del cliente" onChange={e => setValue(e.target.value)}
          onKeyDown={e => { if (e.key === 'Escape') setEditing(false); }}
          style={{ font: '500 14px/1.2 var(--font-sans)', padding: '4px 8px', minWidth: 0, width: 190,
            border: '1px solid var(--line)', borderRadius: 'var(--r-sm)', background: 'var(--surface)', color: 'var(--ink-1)' }}
        />
        <Button type="submit" size="sm" disabled={update.isPending || !value.trim()}>Guardar</Button>
        <Button type="button" size="sm" variant="ghost" onClick={() => setEditing(false)}>Cancelar</Button>
      </form>
    );
  }

  return (
    <span style={{ display: 'inline-flex', alignItems: 'center', gap: 6, minWidth: 0 }}>
      <span style={{ font: '500 15px/1.2 var(--font-sans)', color: 'var(--ink-1)',
        whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{name}</span>
      <button type="button" onClick={start} aria-label="Poner o cambiar el nombre del cliente"
        title={hasSavedName ? 'Cambiar nombre' : 'Poner nombre'}
        style={{ border: 0, background: 'transparent', padding: 2, cursor: 'pointer', color: 'var(--ink-4)', display: 'inline-flex' }}>
        <Icon name="edit" size={13} />
      </button>
    </span>
  );
}
