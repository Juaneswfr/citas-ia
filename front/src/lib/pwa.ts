/** Registra el service worker (solo producción, https y fuera de /zmanager). Falla en silencio. */
export function registerServiceWorker(): void {
  if (typeof window === 'undefined' || !('serviceWorker' in navigator)) return;
  if (!import.meta.env.PROD) return;
  if (window.location.pathname.startsWith('/zmanager')) return;
  navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(() => {});
}
