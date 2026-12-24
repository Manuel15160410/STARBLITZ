/** Negrita por palabra: mismos casos que engine/tests/test_emphasis.py (paridad con `emphasis.json`). */
import { describe, expect, it } from 'vitest';
import type { Region } from '@starblitz/shared';
import fixture from '../fixtures/emphasis.json';
import { CancelledError } from '../../src/engine/core/errors';
import { applyEmphasis, locate } from '../../src/engine/translate/emphasis';
import { emphasizedWords } from '../../src/engine/vision/emphasis';

function inkOf(c: { ink: string; width: number }): Uint8Array {
  const bytes = Buffer.from(c.ink, 'base64');
  const n = Math.floor((bytes.length * 8) / c.width) * c.width;
  return Uint8Array.from({ length: n }, (_, i) => (bytes[i >> 3] >> (7 - (i & 7))) & 1);
}
const region = (translation: string, emphasis_source: string[], emphasis: string[] = []) => ({ translation, emphasis_source, emphasis }) as unknown as Region;
const never = async () => { throw new Error('no hacía falta preguntar'); };

describe('detección en el original', () => {
  it.each(fixture.cases)('$name', (c) => {
    expect(emphasizedWords(inkOf(c), c.width, c.text, false)).toEqual(c.expected);
  });

  it('ante la duda no destaca nada', () => {
    const c = fixture.cases.find((x) => x.expected.length)!;
    expect(emphasizedWords(inkOf(c), c.width, c.text + ' EXTRA WORDS HERE', false)).toEqual([]);
    expect(emphasizedWords(inkOf(c), c.width, c.text, true)).toEqual([]);
    expect(emphasizedWords(null, c.width, c.text, false)).toEqual([]);
  });
});

describe('traslado a la traducción', () => {
  it('los nombres y el glosario no necesitan modelo', async () => {
    const a = region('¡Soy Kaito, idiota!', ['KAITO']), b = region('Ahora mismo usaré contra ti el Corte Celestial.', ['Heaven Slash']);
    await applyEmphasis([a, b], [{ source: 'heaven slash', target: 'Corte Celestial' }], never);
    expect([a.emphasis, b.emphasis]).toEqual([['kaito'], ['corte', 'celestial']]);
  });

  it('solo acepta palabras que están en la traducción', async () => {
    const r = region('¿Este es el INCREÍBLE Hombre Araña? Esperaba algo más.', ['AMAZING']);
    await applyEmphasis([r], [], async () => [['increíbles', 'fantástico']]);
    expect(r.emphasis).toEqual(['increíble']);
  });

  it('un fallo deja el texto sin destacar; cancelar sí detiene', async () => {
    const r = region('Vete ahora.', ['NOW'], ['viejo']);
    await applyEmphasis([r], [], async () => { throw new Error('respuesta rota'); });
    expect(r.emphasis).toEqual([]);
    await expect(applyEmphasis([r], [], async () => { throw new CancelledError(); })).rejects.toBeInstanceOf(CancelledError);
  });

  it('descarta destacarlo casi todo y respeta lo puesto a mano', async () => {
    const r = region('Vete ahora.', ['NOW']), manual = region('Vete ahora mismo.', [], ['ahora', 'nunca']);
    await applyEmphasis([r], [], async () => [['Vete ahora']]);
    await applyEmphasis([manual], [], never);
    expect([r.emphasis, manual.emphasis]).toEqual([[], ['ahora']]);
  });

  it('las partículas no arrastran a otras', () => {
    const words = ['no', 'toques', 'la', 'espada', 'de', 'la', 'reina'];
    expect(locate('la espada', words)).toEqual(['espada']);
    expect(locate('la', words)).toEqual(['la', 'la']);
  });
});
