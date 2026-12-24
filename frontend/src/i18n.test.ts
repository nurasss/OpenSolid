import { describe, expect, it } from 'vitest';
import { DICTS, formatDateAlmaty, formatLocaleNumber, parseLocaleNumber } from './i18n';

const KAZAKH_CHARS = ['Ә', 'Ғ', 'Қ', 'Ң', 'Ө', 'Ұ', 'Ү', 'Һ', 'І'];

describe('OpenSolid i18n & localization', () => {
  it('contains all 9 Kazakh special glyphs in kk dictionary', () => {
    const joined = Object.values(DICTS.kk).join(' ');
    for (const ch of KAZAKH_CHARS) {
      expect(joined).toContain(ch);
    }
  });

  it('uses decimal comma for ru and kk and dot for en', () => {
    expect(formatLocaleNumber(48000.5, 'ru', 1)).toContain(',');
    expect(formatLocaleNumber(48000.5, 'kk', 1)).toContain(',');
    expect(formatLocaleNumber(48000.5, 'en', 1)).toContain('.');
  });

  it('parses decimal comma and dot cleanly', () => {
    expect(parseLocaleNumber('12,5')).toBeCloseTo(12.5);
    expect(parseLocaleNumber('12.5')).toBeCloseTo(12.5);
  });

  it('formats UTC dates into Asia/Almaty timezone (+05:00)', () => {
    const out = formatDateAlmaty('2026-12-24T10:00:00Z', 'ru');
    // 10:00 UTC == 15:00 Asia/Almaty
    expect(out).toContain('15:00:00');
  });
});
