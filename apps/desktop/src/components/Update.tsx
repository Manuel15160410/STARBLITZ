import { formatUpdateSize } from '@starblitz/shared';
import { ShieldAlert } from 'lucide-react';
import { useState } from 'react';
import { useUpdater } from '../hooks';
import { Dialog } from './Dialog';

const CHANNELS = { stable: '', beta: ' (beta)', development: ' (desarrollo)' } as const;

function Offer({ notesOpen }: { notesOpen: boolean }) {
  const { snapshot } = useUpdater();
  const offer = snapshot?.offer;
  if (!snapshot || !offer) return null;
  return (
    <div aria-live="polite">
      {offer.critical && <p className="update-critical"><ShieldAlert aria-hidden />Corrige un fallo de seguridad importante. Instálala cuanto antes.</p>}
      <dl className="specs">
        <dt>Versión actual</dt><dd>{snapshot.currentVersion}</dd>
        <dt>Versión nueva</dt><dd>{offer.version}{CHANNELS[offer.channel]}</dd>
        <dt>Tamaño</dt><dd>{formatUpdateSize(offer.size)}</dd>
      </dl>
      {snapshot.phase === 'downloading' && snapshot.progress && (
        <div className="progress" role="progressbar" aria-label="Descarga de la actualización" aria-valuemin={0} aria-valuemax={100} aria-valuenow={snapshot.progress.percent}>
          <i style={{ width: `${snapshot.progress.percent}%` }} />
        </div>
      )}
      {snapshot.error && <p className="small text-warn" role="alert">{snapshot.error}</p>}
      {notesOpen && <p className="small update-notes">{offer.notes.replace(/^#+ */gm, '').replace(/^[-*] /gm, '• ') || 'Esta versión no incluye notas de cambios.'}</p>}
    </div>
  );
}

function Actions({ notesOpen, onNotes, onLater }: { notesOpen: boolean; onNotes: () => void; onLater?: () => void }) {
  const { snapshot, install, postpone } = useUpdater();
  const busy = snapshot?.phase === 'downloading';
  return (
    <>
      <button className="btn btn-ghost" onClick={onNotes}>{notesOpen ? 'Ocultar cambios' : 'Consultar cambios'}</button>
      <button className="btn" onClick={() => { if (!busy) void postpone(); onLater?.(); }}>{busy ? 'Seguir en segundo plano' : 'Recordármelo después'}</button>
      <button className="btn btn-primary" data-autofocus disabled={busy} onClick={() => install()}>
        {snapshot?.phase === 'ready' ? 'Reiniciar e instalar' : busy ? `Descargando… ${snapshot?.progress?.percent ?? 0} %` : 'Actualizar ahora'}
      </button>
    </>
  );
}

/** Tarjeta de «Acerca de»: solo aparece con una oferta ya autenticada. */
export function UpdateCard() {
  const { canUpdate, snapshot } = useUpdater();
  const [notes, setNotes] = useState(false);
  if (!canUpdate || !snapshot?.offer || snapshot.phase === 'idle' || snapshot.phase === 'checking') return null;
  return (
    <section className="stack">
      <h2>Nueva actualización disponible</h2>
      <Offer notesOpen={notes} />
      <div className="row"><Actions notesOpen={notes} onNotes={() => setNotes(!notes)} /></div>
      <p className="small faint">La app comprueba la firma y la huella SHA-256 antes de instalar. Si la versión nueva no arranca, se recupera la anterior con tus datos.</p>
    </section>
  );
}

/** Ventana «Nueva actualización disponible»: sale una vez por versión y se puede dejar para después. */
export function UpdatePrompt() {
  const { canUpdate, snapshot } = useUpdater();
  const [closed, setClosed] = useState('');
  const [notes, setNotes] = useState(false);
  const offer = snapshot?.offer;
  if (!canUpdate || !offer || offer.version === closed || !['available', 'downloading', 'ready'].includes(snapshot.phase)) return null;
  const close = () => setClosed(offer.version);
  return (
    <Dialog title="Nueva actualización disponible" onClose={close} actions={<Actions notesOpen={notes} onNotes={() => setNotes(!notes)} onLater={close} />}>
      <Offer notesOpen={notes} />
    </Dialog>
  );
}
