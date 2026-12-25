/**
 * Fusión de la memoria (personajes y glosario) que comparten los capítulos de una serie. Igual que `projects/series.py`.
 *
 * Cada capítulo trabaja con una copia. Al guardar solo se llevan a la serie los cambios hechos desde que se abrió: así, guardar una
 * copia antigua no deshace lo que mientras tanto se cambió desde otro capítulo.
 */
type Entry = { source: string; locked: boolean };

function byKey<T extends Entry>(items: T[]): Map<string, T> {
  const out = new Map<string, T>();
  for (const e of items) {
    const key = e.source.trim().toLowerCase();
    if (key && !out.has(key)) out.set(key, e);
  }
  return out;
}

const same = (a: object, b: object): boolean => {
  const x = a as Record<string, unknown>, y = b as Record<string, unknown>;
  return [...new Set([...Object.keys(x), ...Object.keys(y)])].every((k) => x[k] === y[k]);
};

/** `latest` con los cambios que van de `base` a `edited`: altas, bajas y modificaciones. */
export function applyEdits<T extends Entry>(latest: T[], base: T[], edited: T[]): T[] {
  const now = byKey(latest), before = byKey(base), mine = byKey(edited);
  const out: T[] = [];
  for (const [key, e] of mine) {
    const old = before.get(key);
    if (!old || !same(e, old)) out.push(e); // añadido o cambiado aquí
    else if (now.has(key)) out.push(now.get(key)!); // sin cambios aquí: vale lo que haya en la serie (si otro lo borró, no vuelve)
  }
  for (const [key, e] of now) if (!mine.has(key) && !before.has(key)) out.push(e);
  return out;
}

/** Al entrar en una serie: manda la serie, salvo lo que la persona fijó en el capítulo y en la serie no estaba fijado. */
export function joinMemory<T extends Entry>(series: T[], own: T[]): T[] {
  const theirs = byKey(series), mine = byKey(own);
  const out = [...theirs].map(([k, e]) => (mine.get(k)?.locked && !e.locked ? mine.get(k)! : e));
  return [...out, ...[...mine].filter(([k]) => !theirs.has(k)).map(([, e]) => e)];
}
