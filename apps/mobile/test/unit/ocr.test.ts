/**
 * Mejoras del motor de OCR del móvil (espejo de `engine/tests/test_ocr_motor.py`), en pruebas
 * PURAS: sin ONNX ni OpenCV.js, solo las funciones ya exportadas más la lógica nueva.
 */
import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { OCR_SUSPECT_CONFIDENCE, OCR_SUSPECT_FLAG, OCR_SUSPECT_NOTE, markOcrSuspect } from '../../src/engine/vision/ocr/base';
import { ctcDecode, joinLines } from '../../src/engine/vision/ocr/ppocr';
import { bannedTokens, beamSearch, decodeTokens, postProcess } from '../../src/engine/vision/ocr/mangaOcr';
import { CJK_RATIO, HANGUL_RATIO, KANA_RATIO, LATIN_RATIO, MIN_LETTERS, directionFor, guessFromBlocks, guessFromText, scriptCounts } from '../../src/engine/vision/langid';
import type { DetectedBlock } from '../../src/engine/vision/types';

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), '../../../..');

const block = (langHint: 'ja' | 'eng' | 'unknown', w = 60, h = 200, vertical = true, confidence = 0.9): DetectedBlock =>
  ({ bbox: [0, 0, w, h], lines: [], vertical, confidence, langHint, lineSize: 20 });

// -- 1) marca ocr_suspect por confianza -----------------------------------------------------------
describe('marca ocr_suspect por confianza', () => {
  it('usa el mismo umbral y los mismos textos que el motor Python', () => {
    expect(OCR_SUSPECT_CONFIDENCE).toBe(0.7);
    expect(OCR_SUSPECT_FLAG).toBe('ocr_suspect');
    expect(OCR_SUSPECT_NOTE).toBe('Posible error de lectura: confianza baja. Revisa el texto antes de traducir.');
  });

  it('marca la región cuando la confianza no llega al umbral', () => {
    const [flags, note] = markOcrSuspect([], '', '働き者の母親を持つと', 0.62);
    expect(flags).toEqual(['ocr_suspect']);
    expect(note).toBe(OCR_SUSPECT_NOTE);
  });

  it('no pisa otras marcas ni las repite', () => {
    const [flags, note] = markOcrSuspect(['ocr_suspect', 'refused'], 'nota previa', '何か', 0.1);
    expect(flags).toEqual(['ocr_suspect', 'refused']);
    expect(note).toBe(OCR_SUSPECT_NOTE);
  });

  it('no marca con confianza suficiente', () => {
    expect(markOcrSuspect(['refused'], '', '働き者', 0.7)).toEqual([['refused'], '']);
    expect(markOcrSuspect([], '', '働き者', 0.95)).toEqual([[], '']);
  });

  it('el texto vacío no se marca aquí: eso es ocr_empty', () => {
    expect(markOcrSuspect([], '', '', 0)).toEqual([[], '']);
    expect(markOcrSuspect([], '', '   ', 0.3)).toEqual([[], '']);
  });
});

// -- 2) detección de idioma zh/ko ------------------------------------------------------------------
describe('detección de idioma', () => {
  it('cuenta las escrituras igual que Python', () => {
    expect(scriptCounts('こんにちは abc 漢字 한')).toEqual({ kana: 5, han: 2, hangul: 1, latin: 3 });
  });

  it('el hangul es coreano', () => {
    expect(scriptCounts('안녕하세요').hangul).toBeGreaterThanOrEqual(5);
    expect(guessFromText(['안녕하세요', '반가워요'])).toBe('ko');
    expect(guessFromText(['너는 정말 못됐다', '이게 마지막이야'])).toBe('ko');
  });

  it('el hanzi sin kana es chino', () => {
    expect(guessFromText(['你好世界', '你好朋友'])).toBe('zh');
    expect(guessFromText(['这是日语文章汉字'])).toBe('zh');
    expect(guessFromText(['我们说的是汉语', '一起吃饭吧'])).toBe('zh');
  });

  it('distingue el chino tradicional cuando puede', () => {
    expect(guessFromText(['我們是朋友', '一起吃飯吧'])).toBe('zh-hant');
    expect(guessFromText(['這個問題', '怎麼辦呢'])).toBe('zh-hant');
  });

  it('la kana manda: japonés aunque haya hanzi', () => {
    expect(guessFromText(['何を言ってるんだ、お前は！', 'やれやれ…'])).toBe('ja');
    expect(guessFromText(['仕事の母親だと', '大変ですね'])).toBe('ja');
  });

  it('el latino es inglés y lo demasiado corto no concluye', () => {
    expect(guessFromText(['What are you doing here?', 'Get out!'])).toBe('en');
    expect(guessFromText(['ok'])).toBeNull();
    expect(guessFromText(['...'])).toBeNull();
    expect(guessFromText([''])).toBeNull();
  });

  it('guessFromBlocks separa el CJK con los textos ya leídos', () => {
    const bloques = [block('ja'), block('ja')];
    expect(guessFromBlocks(bloques).lang).toBe('ja'); // sin texto: como siempre
    expect(guessFromBlocks(bloques, ['你好世界', '一起吃飯吧']).lang).toBe('zh-hant');
    expect(guessFromBlocks(bloques, ['안녕하세요', '반가워요']).lang).toBe('ko');
  });

  it('no se inventa un idioma con poco texto', () => {
    expect(guessFromBlocks([block('ja', 10, 10)], ['한글'])).toEqual({ lang: null, confidence: 0 });
    expect(guessFromBlocks([block('eng', 120, 40)], ['Hi', 'There']).lang).toBeNull();
  });

  it('la dirección de lectura sigue al idioma', () => {
    expect(directionFor('ja')).toBe('rtl');
    expect(directionFor('zh')).toBe('rtl');
    expect(directionFor('zh-hant')).toBe('rtl');
    expect(directionFor('ko')).toBe('ltr');
    expect(directionFor('en')).toBe('ltr');
  });
});

// -- funciones puras de PP-OCR ---------------------------------------------------------------------
describe('PP-OCR: decodificación CTC y unión de líneas', () => {
  it('ctcDecode colapsa repeticiones y descarta el blanco', () => {
    const chars = ['blank', 'a', 'b', 'c'];
    const data = new Float32Array([
      0.1, 0.9, 0.0, 0.0, // t=0 → 'a'
      0.2, 0.8, 0.0, 0.0, // t=1 → 'a' repetido: se colapsa
      0.9, 0.1, 0.0, 0.0, // t=2 → blanco: se descarta
    ]);
    const res = ctcDecode(data, 0, 3, 4, chars);
    expect(res.text).toBe('a');
    expect(res.score).toBeCloseTo(0.9, 5); // solo cuenta el instante que emite carácter
  });

  it('ctcDecode devuelve texto vacío si todo es blanco', () => {
    const chars = ['blank', 'a'];
    const data = new Float32Array(2).fill(0.9);
    data[1] = 0.1;
    expect(ctcDecode(data, 0, 1, 2, chars)).toEqual({ text: '', score: 0 });
  });

  it('joinLines junta sin espacios en CJK y con guion partido en latín', () => {
    expect(joinLines(['働き', '者の'], true)).toBe('働き者の');
    expect(joinLines(['HEL', 'LO'], true)).toBe('HELLO');
    expect(joinLines(['HEL-', 'lo'], false)).toBe('HELlo');
    expect(joinLines(['HEL', 'LO'], false)).toBe('HEL LO');
    expect(joinLines(['  A  ', 'B'], false)).toBe('A B');
  });
});

// -- funciones puras de Manga OCR ------------------------------------------------------------------
describe('Manga OCR: haz, tokens y post-procesado', () => {
  it('bannedTokens respeta el tamaño del n-grama', () => {
    expect(bannedTokens([], 3)).toEqual([]);
    expect(bannedTokens([2, 7], 3)).toEqual([]);
    expect(bannedTokens([2, 7, 8, 7], 3)).toEqual([]);
    expect(bannedTokens([2, 7, 8, 7, 8], 3)).toEqual([7]);
  });

  it('decodeTokens salta los especiales y une las piezas BERT', () => {
    const vocab = ['[PAD]', '[UNK]', '[CLS]', '[SEP]', '[MASK]', 'か', '##ら', 'い'];
    expect(decodeTokens([2, 5, 6, 7, 3], vocab, new Set([2, 3, 0]))).toBe('からい');
  });

  it('postProcess hace lo mismo que manga-ocr', () => {
    expect(postProcess('A b…12')).toBe('Ａｂ．．．１２');
  });

  it('beamSearch decodifica con las reglas de generación', async () => {
    // 0..4 especiales, 5='か', 6='ら', 7='い', 8=EOS
    const vocab = ['[PAD]', '[UNK]', '[CLS]', '[SEP]', '[MASK]', 'か', 'ら', 'い', '[EOS]'];
    const startId = 2, eosId = 8;
    const guion = [5, 6, 7];
    const logits = (seqs: number[][]): Promise<Float32Array[]> => {
      const step = seqs[0].length - 1;
      const next = step < guion.length ? guion[step] : eosId;
      return Promise.resolve(seqs.map(() => {
        const row = new Float32Array(vocab.length).fill(-20);
        row[next] = 20;
        return row;
      }));
    };
    const { tokens, score } = await beamSearch(logits, { startId, eosId, maxLength: 10, noRepeat: 3, lengthPenalty: 2.0, numBeams: 4 });
    expect(decodeTokens(tokens, vocab, new Set([startId, eosId]))).toBe('からい');
    expect(score).toBeLessThanOrEqual(0); // log-probabilidad media por token
  });
});

// -- paridad de constantes con el motor Python ----------------------------------------------------
describe('paridad de constantes Python ↔ TypeScript', () => {
  const leer = async (rel: string) => readFile(resolve(ROOT, rel), 'utf8');

  it('los umbrales de escritura coinciden', async () => {
    const py = await leer('engine/starblitz_engine/vision/langid.py');
    const valor = (nombre: string) => Number(new RegExp(`^${nombre} = ([\\d.]+)$`, 'm').exec(py)![1]);
    expect(MIN_LETTERS).toBe(valor('MIN_LETTERS'));
    expect(HANGUL_RATIO).toBe(valor('HANGUL_RATIO'));
    expect(LATIN_RATIO).toBe(valor('LATIN_RATIO'));
    expect(CJK_RATIO).toBe(valor('CJK_RATIO'));
    expect(KANA_RATIO).toBe(valor('KANA_RATIO'));
  });

  it('la lista de caracteres tradicionales coincide', async () => {
    const py = await leer('engine/starblitz_engine/vision/langid.py');
    const literal = /_TRADITIONAL_MARKERS = set\(\s*((?:"[^"]*"\s*)+)\)/.exec(py)![1];
    const pySet = new Set(Array.from(literal.replace(/"/g, '').replace(/\s+/g, '')));
    const ts = await leer('apps/mobile/src/engine/vision/langid.ts');
    const tsLiteral = /const TRADITIONAL_MARKERS = new Set\(Array\.from\(\s*'([^']*)',?\s*\)\)/.exec(ts)![1];
    expect(new Set(Array.from(tsLiteral))).toEqual(pySet);
  });

  it('el umbral y la nota de lectura sospechosa coinciden', async () => {
    const py = await leer('engine/starblitz_engine/vision/ocr/base.py');
    expect(OCR_SUSPECT_CONFIDENCE).toBe(Number(/^OCR_SUSPECT_CONFIDENCE = ([\d.]+)$/m.exec(py)![1]));
    expect(OCR_SUSPECT_NOTE).toBe(/^OCR_SUSPECT_NOTE = "([^"]+)"$/m.exec(py)![1]);
    expect(OCR_SUSPECT_FLAG).toBe(/^OCR_SUSPECT_FLAG = "([^"]+)"$/m.exec(py)![1]);
  });
});