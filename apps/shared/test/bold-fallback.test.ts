/** La negrita ocupa más: si por eso no cabe el texto, se rotula sin negrita antes que devolver el original. */
import { beforeAll, describe, expect, it } from 'vitest';
import { drawRegion, layoutRegion } from '../src/typeset/render';
import type { Region } from '../src/types';

class FakeCtx {
  font = '10px x';
  measureText(t: string) { return { width: t.length * parseFloat(this.font.match(/([\d.]+)px/)![1]) * (this.font.includes('700 ') ? 0.7 : 0.5) }; }
}
beforeAll(() => { (globalThis as Record<string, unknown>).OffscreenCanvas = class { getContext() { return new FakeCtx(); } }; });

const region = (width: number, bold: boolean) => ({
  id: 'r', translation: 'EXTRAORDINARIAMENTE', layout_box: [0, 0, width, 40], bubble: null, line_size: 20,
  style: { font: 'narration', size: null, align: 'center', color: '#111111', stroke_color: '#ffffff', stroke_width: 0, bold, italic: false, uppercase: false, line_height: 1.1, letter_spacing: 0, rotation: 0 },
}) as unknown as Region;

describe('negrita que no cabe', () => {
  it('se rotula sin negrita y el dibujo usa esa misma letra', () => {
    const width = [100, 110, 120, 130, 140, 150, 160, 170, 180, 190, 200].find((w) => layoutRegion(region(w, false), { height: 2000 }).fits)!;
    const layout = layoutRegion(region(width, true), { height: 2000 });
    expect(layout).toMatchObject({ fits: true, bold: false });
    const fonts: string[] = [];
    const ctx = { save() {}, restore() {}, fillText() { fonts.push(this.font); }, font: '' };
    drawRegion(ctx as never, region(width, true), layout);
    expect(fonts[0]).toMatch(/^500 /);
  });

  it('si cabe, conserva la negrita', () => {
    const layout = layoutRegion(region(900, true), { height: 2000 });
    expect(layout.fits).toBe(true);
    expect(layout.bold).toBeUndefined();
  });
});
