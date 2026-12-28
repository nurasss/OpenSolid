/** Texts of the assembly screen (SLD-F04) */
export interface MateDict {
  mode: string;
  title: string;
  assembly: string;
  newAssembly: string;
  noAssembly: string;
  addPart: string;
  add: string;
  occurrences: string;
  grounded: string;
  partRev: string;
  visible: string;
  list: string;
  none: string;
  newMate: string;
  editMate: string;
  kind: string;
  kinds: Record<string, string>;
  side: string;
  occurrence: string;
  face: string;
  chooseFace: string;
  axis: string;
  pick: string;
  picking: string;
  wrongFace: string;
  params: Record<string, string>;
  apply: string;
  edit: string;
  remove: string;
  incomplete: string;
  sameOccurrence: string;
  badNumber: string;
  brokenPart: string;
  unconfirmed: string;
  reasons: Record<string, string>;
  use: string;
  solve: string;
  status: { SOLVED: string; CONFLICT: string };
  conflicting: string;
  conflictKept: string;
  positions: string;
  applyPositions: string;
  dof: string;
  clashes: string;
  noClashes: string;
  volume: string;
  depth: string;
  save: string;
  saved: string;
  discard: string;
  unsaved: string;
  queued: string;
  serverChanged: string;
  readOnly: string;
}

export const MATES_RU: MateDict = {
  mode: 'Сборка',
  title: 'Сопряжения сборки',
  assembly: 'Сборка',
  newAssembly: 'Новая сборка',
  noAssembly: 'В проекте нет сборки',
  addPart: 'Добавить деталь',
  add: 'Добавить',
  occurrences: 'Вхождения',
  grounded: 'Закреплено',
  partRev: 'Ревизия детали',
  visible: 'Показывать',
  list: 'Сопряжения',
  none: 'Сопряжений нет',
  newMate: 'Новое сопряжение',
  editMate: 'Правка сопряжения',
  kind: 'Вид',
  kinds: {
    coincident_plane: 'Совпадение плоскостей',
    offset_plane: 'Плоскости с отступом',
    parallel_plane: 'Параллельность',
    coaxial: 'Соосность',
    distance: 'Расстояние',
    limit_translation: 'Ограничение хода',
  },
  side: 'Сторона',
  occurrence: 'Вхождение',
  face: 'Грань',
  chooseFace: '— выберите грань —',
  axis: 'Ось детали',
  pick: 'Выбрать на модели',
  picking: 'Щёлкните грань на модели. Escape — отмена.',
  wrongFace: 'Эта грань не подходит: для соосности нужна цилиндрическая, для остальных видов — плоская.',
  params: { offsetMm: 'Отступ, мм', distanceMm: 'Расстояние, мм', minMm: 'Минимум, мм', maxMm: 'Максимум, мм' },
  apply: 'Готово',
  edit: 'Изменить',
  remove: 'Удалить',
  incomplete: 'Выберите вхождение и грань для обеих сторон.',
  sameOccurrence: 'Стороны должны принадлежать разным вхождениям.',
  badNumber: 'Параметр должен быть числом.',
  brokenPart: 'У этой ревизии детали есть ошибки построения: грани выбрать нельзя.',
  unconfirmed: 'Грань не подтверждена',
  reasons: {
    NO_EVIDENCE: 'нет записи о том, какую грань выбирали',
    CHANGED: 'деталь меняли на месте после выбора',
    AMBIGUOUS: 'имя могло означать разные грани',
    MISSING: 'такой грани в детали нет',
    SPLIT: 'грань разделена',
    DELETED: 'грань удалена',
    MISMATCH: 'грань не совпадает с выбранной',
    NORMAL_CHANGED: 'проверьте знак отступа',
    PART_BROKEN: 'деталь не строится',
    PART_MISSING: 'деталь или её ревизия не найдена',
    OTHER_PART: 'грань выбиралась на другой детали',
    INVALID: 'ссылка повреждена',
    UNPROVEN_SAVE: 'грань приписана позже без проверки',
    NO_DIRECTION: 'у грани нет ни плоскости, ни оси',
  },
  use: 'Взять',
  solve: 'Рассчитать',
  status: { SOLVED: 'Решено', CONFLICT: 'Конфликт' },
  conflicting: 'Конфликтующие сопряжения',
  conflictKept: 'Прежние положения сохранены.',
  positions: 'Новые положения',
  applyPositions: 'Применить положения',
  dof: 'Степени свободы',
  clashes: 'Пересечения',
  noClashes: 'Пересечений нет',
  volume: 'объём, мм³',
  depth: 'глубина, мм',
  save: 'Сохранить новую ревизию',
  saved: 'Сборка сохранена',
  discard: 'Отменить правки',
  unsaved: 'Есть несохранённые правки',
  queued: 'Правка сборки ждёт отправки и показана здесь. Новую можно сделать после отправки.',
  serverChanged: 'Сборка на сервере изменилась. Сохранение откроет сравнение версий.',
  readOnly: 'Роль не позволяет менять сборку.',
};

export const MATES_KK: MateDict = {
  mode: 'Құрастыру',
  title: 'Құрастыру түйіндесулері',
  assembly: 'Құрастыру',
  newAssembly: 'Жаңа құрастыру',
  noAssembly: 'Жобада құрастыру жоқ',
  addPart: 'Бөлшек қосу',
  add: 'Қосу',
  occurrences: 'Даналар',
  grounded: 'Бекітілген',
  partRev: 'Бөлшек нұсқасы',
  visible: 'Көрсету',
  list: 'Түйіндесулер',
  none: 'Түйіндесу жоқ',
  newMate: 'Жаңа түйіндесу',
  editMate: 'Түйіндесуді түзету',
  kind: 'Түрі',
  kinds: {
    coincident_plane: 'Жазықтықтардың беттесуі',
    offset_plane: 'Шегінісі бар жазықтықтар',
    parallel_plane: 'Параллельдік',
    coaxial: 'Біліктестік',
    distance: 'Қашықтық',
    limit_translation: 'Жүрісті шектеу',
  },
  side: 'Тарап',
  occurrence: 'Дана',
  face: 'Жақ',
  chooseFace: '— жақты таңдаңыз —',
  axis: 'Бөлшек осі',
  pick: 'Модельден таңдау',
  picking: 'Модельдегі жақты басыңыз. Escape — болдырмау.',
  wrongFace: 'Бұл жақ сәйкес емес: біліктестікке цилиндрлік, басқа түрлерге жазық жақ керек.',
  params: { offsetMm: 'Шегініс, мм', distanceMm: 'Қашықтық, мм', minMm: 'Ең аз, мм', maxMm: 'Ең көп, мм' },
  apply: 'Дайын',
  edit: 'Өзгерту',
  remove: 'Жою',
  incomplete: 'Екі тараптың да данасы мен жағын таңдаңыз.',
  sameOccurrence: 'Тараптар әртүрлі даналарға тиесілі болуы керек.',
  badNumber: 'Параметр сан болуы керек.',
  brokenPart: 'Бөлшектің бұл нұсқасында құру қателері бар: жақ таңдау мүмкін емес.',
  unconfirmed: 'Жақ расталмаған',
  reasons: {
    NO_EVIDENCE: 'қай жақ таңдалғаны жазылмаған',
    CHANGED: 'бөлшек таңдаудан кейін орнында өзгертілген',
    AMBIGUOUS: 'атау әртүрлі жақтарды білдіруі мүмкін еді',
    MISSING: 'бөлшекте мұндай жақ жоқ',
    SPLIT: 'жақ бөлінген',
    DELETED: 'жақ жойылған',
    MISMATCH: 'жақ таңдалғанға сәйкес емес',
    NORMAL_CHANGED: 'шегініс таңбасын тексеріңіз',
    PART_BROKEN: 'бөлшек құрылмайды',
    PART_MISSING: 'бөлшек немесе оның нұсқасы табылмады',
    OTHER_PART: 'жақ басқа бөлшектен таңдалған',
    INVALID: 'сілтеме бүлінген',
    UNPROVEN_SAVE: 'жақ кейін тексерусіз қосылған',
    NO_DIRECTION: 'жақтың жазықтығы да, осі де жоқ',
  },
  use: 'Алу',
  solve: 'Есептеу',
  status: { SOLVED: 'Шешілді', CONFLICT: 'Қақтығыс' },
  conflicting: 'Қақтығысатын түйіндесулер',
  conflictKept: 'Бұрынғы орындар сақталды.',
  positions: 'Жаңа орындар',
  applyPositions: 'Орындарды қолдану',
  dof: 'Еркіндік дәрежелері',
  clashes: 'Қиылысулар',
  noClashes: 'Қиылысу жоқ',
  volume: 'көлем, мм³',
  depth: 'тереңдік, мм',
  save: 'Жаңа нұсқаны сақтау',
  saved: 'Құрастыру сақталды',
  discard: 'Түзетулерден бас тарту',
  unsaved: 'Сақталмаған түзетулер бар',
  queued: 'Құрастыру түзетуі жіберілуді күтіп тұр және осында көрсетілген. Жаңасын жіберілгеннен кейін жасауға болады.',
  serverChanged: 'Сервердегі құрастыру өзгерген. Сақтау нұсқаларды салыстыруды ашады.',
  readOnly: 'Рөл құрастыруды өзгертуге мүмкіндік бермейді.',
};

export const MATES_EN: MateDict = {
  mode: 'Assembly',
  title: 'Assembly mates',
  assembly: 'Assembly',
  newAssembly: 'New assembly',
  noAssembly: 'The project has no assembly',
  addPart: 'Add a part',
  add: 'Add',
  occurrences: 'Occurrences',
  grounded: 'Grounded',
  partRev: 'Part revision',
  visible: 'Show',
  list: 'Mates',
  none: 'No mates',
  newMate: 'New mate',
  editMate: 'Edit mate',
  kind: 'Kind',
  kinds: {
    coincident_plane: 'Coincident planes',
    offset_plane: 'Offset planes',
    parallel_plane: 'Parallel planes',
    coaxial: 'Coaxial',
    distance: 'Distance',
    limit_translation: 'Travel limit',
  },
  side: 'Side',
  occurrence: 'Occurrence',
  face: 'Face',
  chooseFace: '— choose a face —',
  axis: 'Part axis',
  pick: 'Pick on the model',
  picking: 'Click a face on the model. Escape cancels.',
  wrongFace: 'This face does not fit: a coaxial mate needs a cylindrical one, the other kinds a planar one.',
  params: { offsetMm: 'Offset, mm', distanceMm: 'Distance, mm', minMm: 'Minimum, mm', maxMm: 'Maximum, mm' },
  apply: 'Done',
  edit: 'Edit',
  remove: 'Delete',
  incomplete: 'Choose an occurrence and a face on both sides.',
  sameOccurrence: 'The sides have to belong to different occurrences.',
  badNumber: 'A parameter has to be a number.',
  brokenPart: 'This part revision has rebuild errors: its faces cannot be chosen.',
  unconfirmed: 'Face not confirmed',
  reasons: {
    NO_EVIDENCE: 'there is no record of which face was picked',
    CHANGED: 'the part was edited in place after the pick',
    AMBIGUOUS: 'the name may have meant different faces',
    MISSING: 'the part has no such face',
    SPLIT: 'the face was split',
    DELETED: 'the face was deleted',
    MISMATCH: 'the face differs from the picked one',
    NORMAL_CHANGED: 'check the sign of the offset',
    PART_BROKEN: 'the part does not rebuild',
    PART_MISSING: 'the part or its revision is missing',
    OTHER_PART: 'the face was picked on another part',
    INVALID: 'the reference is damaged',
    UNPROVEN_SAVE: 'the face was attached later without proof',
    NO_DIRECTION: 'the face has neither a plane nor an axis',
  },
  use: 'Use',
  solve: 'Solve',
  status: { SOLVED: 'Solved', CONFLICT: 'Conflict' },
  conflicting: 'Conflicting mates',
  conflictKept: 'Previous positions are kept.',
  positions: 'New positions',
  applyPositions: 'Apply positions',
  dof: 'Degrees of freedom',
  clashes: 'Interferences',
  noClashes: 'No interferences',
  volume: 'volume, mm³',
  depth: 'depth, mm',
  save: 'Save a new revision',
  saved: 'Assembly saved',
  discard: 'Discard changes',
  unsaved: 'There are unsaved changes',
  queued: 'An edit of this assembly is waiting to be sent and is shown here. The next one can be made after that.',
  serverChanged: 'The assembly changed on the server. Saving will open a comparison of versions.',
  readOnly: 'The role does not allow changing the assembly.',
};
