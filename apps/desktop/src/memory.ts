/**
 * Estado anterior de una región para DESHACER un cambio del editor. Al cambiar la traducción, el motor y la pantalla pasan
 * la región a «editada»: se guarda también el estado previo para que deshacer lo restaure (antes la región quedaba
 * «editada» para siempre y el procesado y «Retraducir página» se la saltaban).
 */
export function undoSnapshot<R extends object, P extends object>(region: R, patch: P): Partial<R> {
  const out: Record<string, unknown> = {};
  const keys = Object.keys(patch);
  if ('translation' in patch && !('status' in patch)) keys.push('status');
  for (const k of keys) out[k] = structuredClone((region as Record<string, unknown>)[k]);
  return out as Partial<R>;
}
