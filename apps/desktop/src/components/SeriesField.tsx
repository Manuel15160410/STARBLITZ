import type { SeriesSummary } from '@starblitz/shared';
import { useEffect, useState } from 'react';
import { client } from '../store';

/** Id de la serie escrita (se crea si no existe). Vacío = sin serie. */
export async function resolveSeries(name: string): Promise<string> {
  return name.trim() ? (await client().createSeries(name.trim())).id : '';
}

/** Nombre de la serie: se elige una existente o se escribe una nueva. */
export function SeriesField({ id, value, onChange }: { id: string; value: string; onChange: (name: string) => void }) {
  const [known, setKnown] = useState<SeriesSummary[]>([]);
  useEffect(() => { client().series().then(setKnown).catch(() => undefined); }, []); // sin la lista se puede escribir igualmente
  return (
    <>
      <input id={id} className="input" list={`${id}-list`} maxLength={120} value={value} placeholder="Ninguna: el capítulo es independiente"
        onChange={(e) => onChange(e.target.value)} />
      <datalist id={`${id}-list`}>{known.map((s) => <option key={s.id} value={s.name} />)}</datalist>
      <span className="hint">Los capítulos de una misma serie comparten personajes y glosario. Elige una o escribe un nombre nuevo.</span>
    </>
  );
}
