/** Mismos casos que engine/tests/test_series.py (paridad). */
import { describe, expect, it } from 'vitest';
import { applyEdits, joinMemory } from '../src/series';

const term = (source: string, target: string, locked = false) => ({ source, target, note: '', locked });
const pairs = (items: { source: string; target: string }[]) => items.map((g) => [g.source, g.target]);

describe('memoria de una serie', () => {
  it('aplica los cambios propios sin deshacer los de otro capítulo', () => {
    const base = [term('Kaito', 'Kaito'), term('Mizu', 'Agua'), term('Viejo', 'X')];
    const edited = [term('Kaito', 'Kaito el Grande'), term('Mizu', 'Agua'), term('Nuevo', 'N')];
    const latest = [term('Kaito', 'Kaito'), term('Mizu', 'Agua Sagrada'), term('Viejo', 'X'), term('Ren', 'Ren')];
    expect(pairs(applyEdits(latest, base, edited))).toEqual([['Kaito', 'Kaito el Grande'], ['Mizu', 'Agua Sagrada'], ['Nuevo', 'N'], ['Ren', 'Ren']]);
  });

  it('no resucita lo que otro capítulo borró', () => {
    const base = [term('A', 'a'), term('B', 'b')];
    expect(pairs(applyEdits([term('B', 'b')], base, base))).toEqual([['B', 'b']]);
  });

  it('ignora filas vacías y mayúsculas', () => {
    expect(pairs(applyEdits([], [], [term('', ''), term('KAITO', '1'), term('kaito ', '2')]))).toEqual([['KAITO', '1']]);
  });

  it('al entrar manda la serie, salvo lo que la persona fijó en el capítulo', () => {
    const series = [term('A', 'serie'), term('B', 'serie', true)];
    const own = [term('a', 'capítulo', true), term('B', 'capítulo', true), term('C', 'capítulo')];
    expect(pairs(joinMemory(series, own))).toEqual([['a', 'capítulo'], ['B', 'serie'], ['C', 'capítulo']]);
  });
});
