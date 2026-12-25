/** Color de la letra original. Los mismos casos y resultados que engine/tests/test_ink_color.py (paridad). */
import { describe, expect, it } from 'vitest';
import { inkColor } from '../../src/engine/vision/ink';

type Rgb = [number, number, number];

function sample(paper: Rgb, ink: Rgb, width = 60, height = 20) {
  const data = new Uint8Array(width * height * 3), mask = new Uint8Array(width * height);
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const k = x % 10, i = y * width + x;
      const rgb = k >= 5 && k <= 7 ? ink : k === 4 || k === 8 ? paper.map((p, c) => Math.floor((p + ink[c]) / 2)) : paper;
      for (let c = 0; c < 3; c++) data[i * 3 + c] = rgb[2 - c]; // BGR, como la imagen del motor
      mask[i] = k >= 4 && k <= 8 ? 255 : 0;
    }
  }
  return { data, mask };
}
const bgr = (c: Rgb) => [c[2], c[1], c[0]];

const CASES: [string, Rgb, Rgb, string | null][] = [
  ['rojo sobre blanco', [255, 255, 255], [200, 20, 30], '#c8141e'],
  ['azul sobre papel envejecido', [240, 225, 190], [20, 40, 160], '#1428a0'],
  ['amarillo sobre negro', [10, 10, 10], [250, 220, 40], '#fadc28'],
  ['negro de imprenta pardusco: negro limpio', [240, 225, 190], [45, 35, 30], '#111111'],
  ['blanco sucio sobre negro: blanco limpio', [10, 10, 10], [235, 230, 220], '#ffffff'],
  ['amarillo sobre blanco no se lee', [255, 255, 255], [250, 240, 120], null],
  ['casi igual que el papel', [200, 200, 200], [180, 180, 180], null],
];

describe('inkColor', () => {
  it.each(CASES)('%s', (_name, paper, ink, expected) => {
    const { data, mask } = sample(paper, ink);
    expect(inkColor(data, mask, bgr(paper))).toBe(expected);
  });

  it('no adivina con colores mezclados ni con muy pocos píxeles', () => {
    const mixed = sample([255, 255, 255], [200, 20, 30]);
    for (let i = mixed.mask.length / 2; i < mixed.mask.length; i++) if (mixed.mask[i]) mixed.data.set([160, 40, 20], i * 3);
    expect(inkColor(mixed.data, mixed.mask, [255, 255, 255])).toBeNull();
    const few = sample([255, 255, 255], [200, 20, 30], 10, 5);
    expect(inkColor(few.data, few.mask, [255, 255, 255])).toBeNull();
  });
});
