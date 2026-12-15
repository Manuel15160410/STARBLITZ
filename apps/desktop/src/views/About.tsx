import { formatUpdateSize } from '@starblitz/shared';
import { useState } from 'react';
import { useUpdater } from '../hooks';
import { useApp } from '../store';

const CREDITS = [
  ['comic-text-detector', 'Detección de texto y globos', 'GPL-3.0'],
  ['PP-OCRv6 Manga (experimental, opcional)', 'Detección de líneas de texto', 'Apache-2.0'],
  ['Manga OCR (kha-white)', 'OCR japonés especializado', 'Apache-2.0'],
  ['PaddleOCR PP-OCR vía RapidOCR', 'OCR multilingüe', 'Apache-2.0'],
  ['LaMa (Samsung AI)', 'Reconstrucción de fondos', 'Apache-2.0'],
  ['Ollama', 'Ejecución local de modelos de lenguaje', 'MIT'],
  ['Hy-MT2 / Hy-MT3 (Tencent Hunyuan)', 'Modelos de traducción dedicados', 'Apache-2.0'],
  ['ONNX Runtime', 'Inferencia en GPU (DirectML) y CPU', 'MIT'],
  ['Shantell Sans, Comic Neue, Bangers, Patrick Hand, Barlow, Sora, Manrope', 'Tipografías', 'SIL OFL 1.1'],
];

export function About() {
  const system = useApp((s) => s.system);
  return (
    <div className="page about">
      <img src="./splash.svg" alt="STARBLITZ" className="about-art" />
      <p className="lead">Versión {system?.version ?? '—'}. Todo el procesamiento ocurre en tu equipo: sin cuentas, sin suscripciones y sin enviar tus archivos a ningún servidor.</p>
      <UpdateCard />
      <h2>Componentes de código abierto</h2>
      <div className="table table-3 credits" role="table">
        <div className="tr th" role="row"><span>Proyecto</span><span>Uso</span><span>Licencia</span></div>
        {CREDITS.map(([name, use, lic]) => (
          <div className="tr" role="row" key={name}><span>{name}</span><span className="muted">{use}</span><span className="mono small">{lic}</span></div>
        ))}
      </div>
    </div>
  );
}

/** Tarjeta «Nueva actualización disponible» (FASE 8): solo aparece si el proceso principal tiene una oferta verificada. */
function UpdateCard() {
  const { canUpdate, snapshot, install, postpone } = useUpdater();
  const [showNotes, setShowNotes] = useState(false);
  const offer = snapshot?.offer;
  const phase = snapshot?.phase;
  const show = phase === 'available' || phase === 'downloading' || phase === 'ready' || phase === 'error';
  if (!canUpdate || !offer || !snapshot || !show) return null;
  return (
    <section className="stack" aria-live="polite">
      <div className="section-head">
        <h2>Nueva actualización disponible</h2>
        {phase === 'ready' && <span className="small muted">descarga verificada (SHA-256)</span>}
      </div>
      <dl className="specs">
        <dt>Versión actual</dt><dd>{snapshot.currentVersion}</dd>
        <dt>Versión nueva</dt><dd>{offer.version}{offer.channel === 'beta' ? ' (beta)' : ''}</dd>
        <dt>Tamaño</dt><dd>{formatUpdateSize(offer.size)}</dd>
      </dl>
      {phase === 'downloading' && snapshot.progress && (
        <div className="progress"><i style={{ width: `${snapshot.progress.percent}%` }} /></div>
      )}
      {phase === 'error' && <p className="small" style={{ color: 'var(--warn)' }}>{snapshot.error}</p>}
      <div className="row">
        <button className="btn btn-primary" disabled={phase === 'downloading'} onClick={() => install()}>
          {phase === 'ready' ? 'Instalar ahora' : 'Actualizar ahora'}
        </button>
        <button className="btn" disabled={phase === 'downloading'} onClick={() => postpone()}>Recordármelo después</button>
        <button className="btn btn-ghost" onClick={() => setShowNotes(!showNotes)}>{showNotes ? 'Ocultar cambios' : 'Ver cambios'}</button>
      </div>
      {showNotes && (offer.notes
        ? <p className="small" style={{ whiteSpace: 'pre-wrap' }}>{offer.notes}</p>
        : <p className="small muted">Esta versión no incluye notas de cambios.</p>)}
      <p className="small faint">La descarga se comprueba con la firma del manifiesto y su huella SHA-256; la instalación la confirmas tú y Windows pedirá permiso (UAC). Si algo falla, tu instalación y tus datos quedan como estaban.</p>
    </section>
  );
}
