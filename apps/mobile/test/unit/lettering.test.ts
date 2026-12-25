/** Tipografía parecida a la original: mismas medidas y misma elección que el motor de Python. */
import { describe, expect, it } from 'vitest';
import { closestFace, matchLettering, measureLettering } from '../../src/engine/vision/lettering';
import fixture from '../fixtures/lettering.json';

function unpack(b64: string): Uint8Array {
  const bytes = Buffer.from(b64, 'base64');
  return Uint8Array.from({ length: bytes.length * 8 }, (_, i) => (bytes[i >> 3] >> (7 - (i & 7))) & 1);
}
const plain = { font: 'dialogue', bold: false, italic: false };

describe('tipografía parecida (paridad con Python)', () => {
  it.each(fixture.cases.map((c) => [c.name, c] as const))('%s', (_name, c) => {
    const packed = unpack(c.ink), ink = packed.subarray(0, Math.floor(packed.length / c.width) * c.width);
    const m = measureLettering(ink, c.width)!;
    expect(m.weight).toBeCloseTo(c.measure[0], 5);
    expect(m.slant).toBe(c.measure[1]);
    expect(m.width).toBeCloseTo(c.measure[2], 5);
    expect(matchLettering(ink, c.width, c.text, false, 'dialogue')).toEqual(c.face);
  });

  it('no compara otros alfabetos, texto vertical ni muy pocas letras', () => {
    const c = fixture.cases[0], ink = unpack(c.ink);
    expect(matchLettering(ink, c.width, '先輩、待って!', false, 'dialogue')).toBeNull();
    expect(matchLettering(ink, c.width, c.text, true, 'dialogue')).toBeNull();
    expect(matchLettering(ink, c.width, 'NO!', false, 'dialogue')).toBeNull();
    expect(matchLettering(null, c.width, c.text, false, 'dialogue')).toBeNull();
  });

  it('si la habitual es casi igual de buena, no la cambia', () => {
    expect(closestFace({ weight: 0.126, slant: 0, width: 0.77 }, true, 'dialogue')).toEqual(plain);
    expect(closestFace({ weight: 0.166, slant: 0, width: 0.83 }, true, 'dialogue')).toEqual({ ...plain, bold: true });
    expect(closestFace({ weight: 0.156, slant: 0.2, width: 0.68 }, false, 'dialogue').font).not.toBe('shout');
  });
});
