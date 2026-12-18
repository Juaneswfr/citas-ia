import { useCallback, useEffect, useState } from 'react';

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: 'accepted' | 'dismissed' }>;
}

const DISMISS_KEY = 'zumit_install_dismissed';
const DISMISS_DAYS = 14;

export type InstallMode = 'native' | 'ios' | 'ios-other-browser' | null;

function isStandalone(): boolean {
  return (
    window.matchMedia('(display-mode: standalone)').matches ||
    (navigator as Navigator & { standalone?: boolean }).standalone === true
  );
}

function iosMode(): InstallMode {
  const ua = navigator.userAgent;
  const ipadOs = navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1;
  if (!/iPhone|iPad|iPod/.test(ua) && !ipadOs) return null;
  const isSafari = !/CriOS|FxiOS|EdgiOS|OPiOS|GSA/.test(ua);
  return isSafari ? 'ios' : 'ios-other-browser';
}

/** Estado de instalación de la PWA: Android/Chrome (evento nativo) o instrucciones en iPhone. */
export function useInstallPrompt() {
  const [event, setEvent] = useState<BeforeInstallPromptEvent | null>(null);
  const [ios, setIos] = useState<InstallMode>(null);
  const [installed, setInstalled] = useState(false);
  const [dismissed, setDismissed] = useState(false);

  useEffect(() => {
    setInstalled(isStandalone());
    setIos(iosMode());
    const ts = Number(localStorage.getItem(DISMISS_KEY) || 0);
    setDismissed(ts > 0 && Date.now() - ts < DISMISS_DAYS * 86_400_000);

    const onPrompt = (e: Event) => {
      e.preventDefault();
      setEvent(e as BeforeInstallPromptEvent);
    };
    const onInstalled = () => { setInstalled(true); setEvent(null); };
    window.addEventListener('beforeinstallprompt', onPrompt);
    window.addEventListener('appinstalled', onInstalled);
    return () => {
      window.removeEventListener('beforeinstallprompt', onPrompt);
      window.removeEventListener('appinstalled', onInstalled);
    };
  }, []);

  const install = useCallback(async () => {
    if (!event) return;
    await event.prompt();
    const { outcome } = await event.userChoice;
    if (outcome === 'accepted') setInstalled(true);
    setEvent(null);
  }, [event]);

  const dismiss = useCallback(() => {
    localStorage.setItem(DISMISS_KEY, String(Date.now()));
    setDismissed(true);
  }, []);

  const mode: InstallMode = installed ? null : event ? 'native' : ios;
  return { mode, install, dismiss, dismissed };
}
