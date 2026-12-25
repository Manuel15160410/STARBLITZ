/** Palabras en negrita dentro de un globo: maquetación y dibujo por tramos. */
import { beforeAll, describe, expect, it } from 'vitest';
import { emphasisChoices, MARK, toggleEmphasis } from '../src/typeset/emphasis';
import { drawRegion, layoutRegion } from '../src/typeset/render';
import type { Region } from '../src/types';

const widthOf = (t: string, font: string) => t.length * parseFloat(font.match(/([\d.]+)px/)![1]) * (font.includes('700 ') ? 0.7 : 0.5);
class FakeCtx { font = '10px x'; measureText(t: string) { return { width: widthOf(t, this.font) }; } }
beforeAll(() => { (globalThis as Record<string, unknown>).OffscreenCanvas = class { getContext() { return new FakeCtx(); } }; });

const region = (translation: string, emphasis: string[], width = 900, style = {}, height = 200) => ({
  id: 'r', translation, emphasis, layout_box: [0, 0, width, height], bubble: null, line_size: 20,
  style: { font: 'dialogue', size: null, align: 'center', color: '#111111', stroke_color: '#ffffff', stroke_width: 0, bold: false, italic: false, uppercase: false, line_height: 1.1, letter_spacing: 0, rotation: 0, ...style },
}) as unknown as Region;

function painted(r: Region) {
  const layout = layoutRegion(r, { height: 2000 });
  const out: { text: string; font: string; x: number }[] = [];
  drawRegion({ save() {}, restore() {}, measureText: FakeCtx.prototype.measureText, fillText(text: string, x: number) { out.push({ text, x, font: this.font }); }, font: '' } as never, r, layout);
  return { layout, out };
}

describe('negrita por palabra', () => {
  it('pinta solo la palabra destacada en negrita, sin solapes y con el ancho medido', () => {
    const { layout, out } = painted(region('¡No te acerques, AHORA!', ['ahora']));
    expect(layout.lines.map((l) => l.text).join(' ')).toBe('¡No te acerques, AHORA!');
    expect(out.map((o) => [o.text, o.font.includes('700 ')])).toEqual([['¡No te acerques,', false], ['AHORA!', true]]);
    const line = layout.lines[0], last = out[1];
    expect(out[0].x).toBeCloseTo(line.x - line.width / 2);
    expect(last.x + widthOf(last.text, last.font)).toBeCloseTo(line.x + line.width / 2);
    expect(last.x).toBeGreaterThan(out[0].x + widthOf(out[0].text, out[0].font));
  });

  it('sin palabras destacadas se pinta la línea entera como siempre', () => {
    const { layout, out } = painted(region('Hola, ¿qué tal?', []));
    expect(out).toHaveLength(1);
    expect(layout.lines[0].runs).toBeUndefined();
  });

  it('una palabra destacada que se parte sigue destacada en los dos renglones', () => {
    const { layout, out } = painted(region('extraordinariamente', ['extraordinariamente'], 110, { size: 14 }));
    expect(layout.lines.length).toBeGreaterThan(1);
    expect(out.every((o) => o.font.includes('700 ') && !o.text.includes(MARK))).toBe(true);
  });

  it('si con negrita no cabe, se rotula sin destacar antes que devolver el original', () => {
    const fits = (w: number, e: string[]) => layoutRegion(region('EXTRAORDINARIAMENTE', e, w, { font: 'narration' }, 40), { height: 2000 });
    const width = [100, 110, 120, 130, 140, 150, 160, 170, 180, 190, 200].find((w) => fits(w, []).fits)!;
    expect(fits(width, ['extraordinariamente'])).toMatchObject({ fits: true, emphasis: false });
  });

  it('en una tipografía de un solo grosor se inclina', () => {
    const { out } = painted(region('¡No te vayas!', ['vayas'], 900, { font: 'shout' }));
    expect(out.map((o) => o.font.startsWith('italic'))).toEqual([false, true]);
  });

  it('elegir palabras en el editor conserva las demás y limpia las que ya no están', () => {
    const r = region('¡Vete, vete ya!', ['ya', 'antigua']);
    expect(emphasisChoices(r)).toEqual([{ key: 'vete', label: 'Vete', on: false }, { key: 'ya', label: 'ya', on: true }]);
    expect(toggleEmphasis(r, 'vete')).toEqual(['vete', 'ya']);
    expect(toggleEmphasis(r, 'ya')).toEqual([]);
  });
});
