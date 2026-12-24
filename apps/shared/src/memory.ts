/** Fusión de la memoria del proyecto (personajes y glosario) al guardar la pestaña «Memoria». */

const keyOf = (e: { source: string }) => e.source.trim().toLowerCase();

/**
 * Lista final al guardar: lo que la persona tiene en la pestaña MÁS lo que la IA añadió en el motor desde que se abrió
 * (`latest` menos `base`), salvo que la persona ya tenga esa entrada. Lo que la persona borró de `base` sigue borrado.
 */
export function mergeMemoryEdits<T extends { source: string }>(edited: T[], base: T[], latest: T[]): T[] {
  const known = new Set([...base, ...edited].map(keyOf));
  const added = latest.filter((e) => e.source.trim() && !known.has(keyOf(e)));
  return [...edited, ...added];
}
