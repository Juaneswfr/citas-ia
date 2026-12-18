import { useState } from 'react';
import { Drawer } from 'vaul';
import { Icon } from '@/components/hilo/icons';
import { useInstallPrompt } from '@/hooks/use-install-prompt';
import styles from './InstallPrompt.module.css';

/** Botón «Instalar app» del menú móvil. Android: diálogo nativo. iPhone: hoja con los pasos. */
export function InstallPrompt({ onDone }: { onDone?: () => void }) {
  const { mode, install } = useInstallPrompt();
  const [help, setHelp] = useState(false);

  if (!mode) return null;

  const onClick = async () => {
    if (mode === 'native') {
      await install();
      onDone?.();
    } else {
      setHelp(true);
    }
  };

  return (
    <>
      <button type="button" className={styles.install} onClick={onClick}>
        <Icon name="phone" size={18} />
        <span className={styles.install__text}>
          <strong>Instalar app</strong>
          <small>Ábrela desde tu pantalla de inicio</small>
        </span>
      </button>

      <Drawer.Root open={help} onOpenChange={setHelp}>
        <Drawer.Portal>
          <Drawer.Overlay className={styles.sheet__overlay} />
          <Drawer.Content className={styles.sheet} aria-describedby={undefined}>
            <span className={styles.sheet__handle} />
            <Drawer.Title className={styles.sheet__title}>Instalar Zumit en tu iPhone</Drawer.Title>
            {mode === 'ios-other-browser' ? (
              <p className={styles.sheet__note}>
                En iPhone solo se puede instalar desde <strong>Safari</strong>. Abre esta misma dirección en Safari y repite este paso.
              </p>
            ) : (
              <ol className={styles.sheet__steps}>
                <li>Toca el botón <strong>Compartir</strong> (el cuadrado con la flecha hacia arriba) en la barra de Safari.</li>
                <li>Desliza y elige <strong>Agregar a pantalla de inicio</strong>.</li>
                <li>Toca <strong>Agregar</strong>. Zumit queda como una app más.</li>
              </ol>
            )}
            <button type="button" className={styles.sheet__ok} onClick={() => setHelp(false)}>Entendido</button>
          </Drawer.Content>
        </Drawer.Portal>
      </Drawer.Root>
    </>
  );
}
