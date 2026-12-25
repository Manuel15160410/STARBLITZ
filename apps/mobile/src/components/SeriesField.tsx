import type { SeriesSummary } from '@starblitz/shared';
import { useEffect, useState } from 'react';
import { engine } from '../state/app';

/** Id de la serie escrita (se crea si no existe). Vacío = sin serie. */
export async function resolveSeries(name: string): Promise<string> {
  return name.trim() ? (await engine().createSeries(name)).id : '';
}

/** Nombre de la serie: se elige una existente tocándola o se escribe una nueva. */
export function SeriesField({ value, onChange, onCommit }: { value: string; onChange: (name: string) => void; onCommit?: (name: string) => void }) {
  const [known, setKnown] = useState<SeriesSummary[]>([]);
  useEffect(() => { engine().series().then(setKnown).catch(() => undefined); }, []);
  return (
    <div className="field"><span className="label">Serie (opcional)</span>
      <input className="input" aria-label="Serie" value={value} maxLength={120} placeholder="Nombre de la obra"
        onChange={(e) => onChange(e.target.value)} onBlur={(e) => onCommit?.(e.target.value)} />
      {known.length > 0 && (
        <div className="m-chips" role="group" aria-label="Series existentes">
          {known.map((s) => <button key={s.id} type="button" className={`m-chip ${s.name === value ? 'on' : ''}`} aria-pressed={s.name === value}
            onPointerDown={(e) => e.preventDefault()} onClick={() => { const next = s.name === value ? '' : s.name; onChange(next); onCommit?.(next); }}>{s.name}</button>)}
        </div>
      )}
      <span className="small faint">Los capítulos de una misma serie comparten personajes y glosario.</span>
    </div>
  );
}
