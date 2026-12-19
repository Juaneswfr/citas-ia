import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useAuth } from '@/lib/auth-context';
import { apiDownload } from '@/lib/api/client';
import type { MessageOut } from '@/lib/types/api';

/**
 * Foto, nota de voz o documento de un mensaje. La descarga exige el JWT, así que se baja como blob y se
 * muestra con una URL local. Solo se baja cuando la burbuja entra en pantalla y se guarda por mensaje:
 * el sondeo de 5 s del chat no vuelve a pedirla.
 */
export function MediaBubble({ msg }: { msg: MessageOut }) {
  const { workspaceId } = useAuth();
  const holder = useRef<HTMLDivElement>(null);
  const [visible, setVisible] = useState(false);
  const [zoom, setZoom] = useState(false);

  useEffect(() => {
    const el = holder.current;
    if (!el || typeof IntersectionObserver === 'undefined') { setVisible(true); return; }
    const io = new IntersectionObserver(([e]) => { if (e.isIntersecting) { setVisible(true); io.disconnect(); } });
    io.observe(el);
    return () => io.disconnect();
  }, []);

  const { data: blob, isError, isLoading } = useQuery({
    queryKey: ['chat-media', workspaceId, msg.id],
    queryFn: () => apiDownload(`/workspaces/${workspaceId}/conversations/${msg.conversation_id}/messages/${msg.id}/media`),
    enabled: !!workspaceId && visible,
    staleTime: Infinity,
    gcTime: 10 * 60_000,
    retry: false,
  });

  const [url, setUrl] = useState<string | null>(null);
  useEffect(() => {
    if (!blob) return;
    const u = URL.createObjectURL(blob);
    setUrl(u);
    return () => URL.revokeObjectURL(u);
  }, [blob]);

  const kind = msg.media_type ?? '';
  let body: React.ReactNode;
  if (isError) {
    body = <span style={{ opacity: 0.7 }}>El archivo ya no está disponible</span>;
  } else if (!url) {
    body = <span style={{ opacity: 0.7 }}>{isLoading || !visible ? 'Cargando archivo…' : ''}</span>;
  } else if (kind.startsWith('image/')) {
    body = (
      <>
        <img src={url} alt="Imagen del chat" onClick={() => setZoom(true)} loading="lazy"
          style={{ display: 'block', maxWidth: '100%', maxHeight: 260, borderRadius: 8, cursor: 'zoom-in' }} />
        {zoom && (
          <div role="dialog" aria-label="Imagen ampliada" onClick={() => setZoom(false)}
            style={{ position: 'fixed', inset: 0, zIndex: 1000, background: 'rgba(0,0,0,0.8)', display: 'grid',
              placeItems: 'center', padding: 16, cursor: 'zoom-out' }}>
            <img src={url} alt="Imagen ampliada" style={{ maxWidth: '100%', maxHeight: '100%', borderRadius: 8 }} />
          </div>
        )}
      </>
    );
  } else if (kind.startsWith('audio/')) {
    body = (
      <>
        <audio controls preload="metadata" src={url} style={{ width: 'min(260px, 100%)', height: 36 }} />
        <a href={url} download="audio" style={{ display: 'block', font: '400 11px/1.4 var(--font-sans)', color: 'inherit', opacity: 0.75, marginTop: 2 }}>
          Descargar audio
        </a>
      </>
    );
  } else {
    body = <a href={url} target="_blank" rel="noreferrer" style={{ color: 'inherit', textDecoration: 'underline' }}>Abrir archivo</a>;
  }

  return <div ref={holder} style={{ marginBottom: msg.content ? 6 : 0, minHeight: 20 }}>{body}</div>;
}
