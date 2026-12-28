import { describe, expect, it } from 'vitest';
import { explainProblem, explainStored } from './serverText';

describe('server text on the screen', () => {
  it('explains a reason code in the chosen language and keeps the code', () => {
    expect(explainStored('ru', '409 PRECONDITION_FAILED: Base revision has changed')).toBe(
      '409 PRECONDITION_FAILED: На сервере уже другая версия. Ваша правка сохранена, сравните изменения.',
    );
    expect(explainStored('kk', '422 SOMETHING_NEW: English words')).toBe('422 SOMETHING_NEW: Сервер әрекеттен бас тартты.');
    expect(explainProblem('en', 'GEOMETRY_INVALID', 'The server says so')).toBe('The server says so');
  });

  it('translates a lost connection and leaves the client own reasons alone', () => {
    expect(explainStored('ru', 'TypeError: Failed to fetch')).toBe('Нет связи с сервером.');
    expect(explainStored('ru', 'Конфликт уже закрыт')).toBe('Конфликт уже закрыт');
  });
});
