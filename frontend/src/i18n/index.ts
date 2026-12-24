export type Locale = 'ru' | 'kk' | 'en';

export interface Dict {
  appSubtitle: string;
  modeSolid: string;
  modeSketch: string;
  modeAssembly: string;
  modeSection: string;
  btnSave: string;
  btnExportPkg: string;
  btnNewDemo: string;
  btnEmptyProject: string;
  btnRebuild: string;
  btnConfirmContour: string;
  btnSplitFace: string;
  btnRunCommand: string;
  btnOffline: string;
  btnOnline: string;
  btnCancel: string;
  btnRebind: string;
  btnExportStep: string;
  btnExportStl: string;
  btnExportDxf: string;
  btnExportAudit: string;
  treeTitle: string;
  treeFeatures: string;
  treeFaces: string;
  treeOccurrences: string;
  tabProps: string;
  tabBom: string;
  tabRoutes: string;
  tabRevs: string;
  tabAudit: string;
  labelVolume: string;
  labelSurface: string;
  labelLoops: string;
  labelSolids: string;
  labelStatus: string;
  labelDof: string;
  labelUnits: string;
  labelRole: string;
  labelSaveState: string;
  labelSaved: string;
  labelAutosaved: string;
  labelOfflineQueue: string;
  labelJobs: string;
  emptyTitle: string;
  emptyBody: string;
  emptyCta: string;
  cmdPlaceholder: string;
  errorCause: string;
  errorSafety: string;
  errorNext: string;
  releaseBlocked: string;
  contourConfirmed: string;
  contourUnconfirmed: string;
  bomNote: string;
  bomArticle: string;
  bomMaterial: string;
  bomRev: string;
  bomQty: string;
  bomMass: string;
  bomHidden: string;
  rebindTitle: string;
  rebindBody: string;
  noCentroidWarning: string;
  impactTitle: string;
  conflictTitle: string;
  lwwForbiddenNote: string;
  kkGlyphSample: string;
  syncStatusOnline: string;
  syncStatusOffline: string;
  roleReader: string;
  roleCommenter: string;
  roleEditor: string;
  roleReviewer: string;
  rolePublisher: string;
  roleAdmin: string;
  roleAuditor: string;
}

export const RU: Dict = {
  appSubtitle: 'Параметрические детали и сборки • Волна 5',
  modeSolid: '3D Тело',
  modeSketch: '2D Эскиз',
  modeAssembly: 'Сборка',
  modeSection: 'Сечение',
  btnSave: 'Сохранить',
  btnExportPkg: 'Пакет ZIP',
  btnNewDemo: 'Демо S01/S02',
  btnEmptyProject: 'Пустой проект',
  btnRebuild: 'Перестроить',
  btnConfirmContour: 'Подтвердить контур',
  btnSplitFace: 'Разделить грань (N01)',
  btnRunCommand: 'Выполнить',
  btnOffline: 'Автономно',
  btnOnline: 'В сети',
  btnCancel: 'Отмена',
  btnRebind: 'Перепривязать грань',
  btnExportStep: 'Экспорт STEP',
  btnExportStl: 'Экспорт STL',
  btnExportDxf: 'Экспорт DXF',
  btnExportAudit: 'Экспорт журнала',
  treeTitle: 'Дерево объектов',
  treeFeatures: 'Операции',
  treeFaces: 'Грани (топология)',
  treeOccurrences: 'Вхождения сборки',
  tabProps: 'Свойства',
  tabBom: 'Состав',
  tabRoutes: 'Маршруты',
  tabRevs: 'Ревизии',
  tabAudit: 'Журнал',
  labelVolume: 'Объём',
  labelSurface: 'Площадь',
  labelLoops: 'Петли',
  labelSolids: 'Тела',
  labelStatus: 'Статус',
  labelDof: 'Степени свободы',
  labelUnits: 'Ед.',
  labelRole: 'Роль',
  labelSaveState: 'Запись',
  labelSaved: 'Сохранено',
  labelAutosaved: 'Автосохранение ≤ 30 с',
  labelOfflineQueue: 'Очередь',
  labelJobs: 'Задачи',
  emptyTitle: 'Пустой проект',
  emptyBody: 'Первый шаг: создайте базовый прямоугольный эскиз 100 × 50 мм и выдавите его на 10 мм.',
  emptyCta: 'Создать базовую деталь (SLD-S01)',
  cmdPlaceholder: 'Команда с клавиатуры: rect 100x50 | extrude 10 | cut 20,20 10x10 | height 12 | split | confirm | dxf',
  errorCause: 'Причина',
  errorSafety: 'Сохранность данных',
  errorNext: 'Следующее действие',
  releaseBlocked: 'Выпуск заблокирован',
  contourConfirmed: 'Контур подтверждён',
  contourUnconfirmed: 'Требуется подтверждение',
  bomNote: 'Скрытие вида не меняет состав. Группировка по артикулу, материалу и ревизии.',
  bomArticle: 'Артикул',
  bomMaterial: 'Материал',
  bomRev: 'Рев.',
  bomQty: 'Кол-во',
  bomMass: 'Масса, кг',
  bomHidden: 'Скрыто',
  rebindTitle: 'Повторная привязка опорной грани (SLD-N01)',
  rebindBody: 'Опорная грань была разделена или удалена. Автовыбор по близости центра запрещён.',
  noCentroidWarning: 'Выберите новую грань явно и пересчитайте зависимые операции.',
  impactTitle: 'Проверка влияния новой ревизии (REV-03)',
  conflictTitle: 'Конфликт версий (SYNC-13)',
  lwwForbiddenNote: 'Перезапись последней записью (LWW) для модели, состава и контура запрещена.',
  kkGlyphSample: 'RU / ҚАЗ (Ә Ғ Қ Ң Ө Ұ Ү Һ І)',
  syncStatusOnline: 'В сети',
  syncStatusOffline: 'Вне сети',
  roleReader: 'Читатель',
  roleCommenter: 'Комментатор',
  roleEditor: 'Редактор',
  roleReviewer: 'Проверяющий',
  rolePublisher: 'Издатель',
  roleAdmin: 'Администратор',
  roleAuditor: 'Аудитор',
};

export const KK: Dict = {
  appSubtitle: 'Параметрлік бөлшектер мен құрастырулар • 5-толқын',
  modeSolid: '3D Дене',
  modeSketch: '2D Эскиз',
  modeAssembly: 'Құрастыру',
  modeSection: 'Қима',
  btnSave: 'Сақтау',
  btnExportPkg: 'Пакет ZIP',
  btnNewDemo: 'Демо S01/S02',
  btnEmptyProject: 'Бос жоба',
  btnRebuild: 'Қайта құру',
  btnConfirmContour: 'Контурды растау',
  btnSplitFace: 'Жақты бөлу (N01)',
  btnRunCommand: 'Орындау',
  btnOffline: 'Желісіз',
  btnOnline: 'Желіде',
  btnCancel: 'Бас тарту',
  btnRebind: 'Жақты қайта байлау',
  btnExportStep: 'STEP экспорты',
  btnExportStl: 'STL экспорты',
  btnExportDxf: 'DXF экспорты',
  btnExportAudit: 'Журналды экспорттау',
  treeTitle: 'Нысандар ағашы',
  treeFeatures: 'Операциялар',
  treeFaces: 'Жақтар (топология)',
  treeOccurrences: 'Құрастыру даналары',
  tabProps: 'Қасиеттер',
  tabBom: 'Құрам',
  tabRoutes: 'Бағыттар',
  tabRevs: 'Нұсқалар',
  tabAudit: 'Журнал',
  labelVolume: 'Көлем',
  labelSurface: 'Ауданы',
  labelLoops: 'Тұйықтар',
  labelSolids: 'Денелер',
  labelStatus: 'Күйі',
  labelDof: 'Еркіндік дәрежесі',
  labelUnits: 'Өлш.',
  labelRole: 'Рөлі',
  labelSaveState: 'Жазба',
  labelSaved: 'Сақталды',
  labelAutosaved: 'Автосақтау ≤ 30 с',
  labelOfflineQueue: 'Кезек',
  labelJobs: 'Тапсырмалар',
  emptyTitle: 'Бос жоба',
  emptyBody: 'Бірінші қадам: 100 × 50 мм тіктөртбұрыш эскизін жасап, 10 мм-ге созыңыз.',
  emptyCta: 'Негізгі бөлшекті құру (SLD-S01)',
  cmdPlaceholder: 'Пернетақта пәрмені: rect 100x50 | extrude 10 | cut 20,20 10x10 | height 12 | split | confirm | dxf',
  errorCause: 'Себебі',
  errorSafety: 'Деректер сақталуы',
  errorNext: 'Келесі әрекет',
  releaseBlocked: 'Шығарылым бұғатталған',
  contourConfirmed: 'Контур расталды',
  contourUnconfirmed: 'Растау қажет',
  bomNote: 'Көріністі жасыру құрамды өзгертпейді. Артикул, материал және нұсқа бойынша топтастырылады.',
  bomArticle: 'Артикул',
  bomMaterial: 'Материал',
  bomRev: 'Нұсқа',
  bomQty: 'Саны',
  bomMass: 'Салмағы, кг',
  bomHidden: 'Жасырылған',
  rebindTitle: 'Тірек жағын қайта байлау (SLD-N01)',
  rebindBody: 'Тірек жағы бөлінген немесе өшірілген. Ортасына жақындығы бойынша автотаңдауға тыйым салынған.',
  noCentroidWarning: 'Жаңа жақты айқын таңдап, тәуелді өлшемдерді қайта есептеңіз.',
  impactTitle: 'Жаңа нұсқаның әсерін тексеру (REV-03)',
  conflictTitle: 'Нұсқалар қақтығысы (SYNC-13)',
  lwwForbiddenNote: 'Соңғы жазбамен қайта жазуға (LWW) тыйым салынған.',
  kkGlyphSample: 'Ә Ғ Қ Ң Ө Ұ Ү Һ І — қазақша әліпби толық қолданылады',
  syncStatusOnline: 'Желіде',
  syncStatusOffline: 'Желісіз',
  roleReader: 'Оқырман',
  roleCommenter: 'Пікірші',
  roleEditor: 'Редактор',
  roleReviewer: 'Тексеруші',
  rolePublisher: 'Шығарушы',
  roleAdmin: 'Әкімші',
  roleAuditor: 'Аудитор',
};

export const EN: Dict = {
  appSubtitle: 'Parametric Parts & Assemblies • Wave 5',
  modeSolid: '3D Solid',
  modeSketch: '2D Sketch',
  modeAssembly: 'Assembly',
  modeSection: 'Section',
  btnSave: 'Save',
  btnExportPkg: 'Export ZIP',
  btnNewDemo: 'Demo S01/S02',
  btnEmptyProject: 'Empty Project',
  btnRebuild: 'Rebuild',
  btnConfirmContour: 'Confirm Contour',
  btnSplitFace: 'Split Face (N01)',
  btnRunCommand: 'Run',
  btnOffline: 'Offline',
  btnOnline: 'Online',
  btnCancel: 'Cancel',
  btnRebind: 'Rebind Face',
  btnExportStep: 'Export STEP',
  btnExportStl: 'Export STL',
  btnExportDxf: 'Export DXF',
  btnExportAudit: 'Export Audit Log',
  treeTitle: 'Object Tree',
  treeFeatures: 'Features',
  treeFaces: 'Faces (Topology)',
  treeOccurrences: 'Occurrences',
  tabProps: 'Properties',
  tabBom: 'BOM',
  tabRoutes: 'Routes',
  tabRevs: 'Revisions',
  tabAudit: 'Audit',
  labelVolume: 'Volume',
  labelSurface: 'Area',
  labelLoops: 'Loops',
  labelSolids: 'Solids',
  labelStatus: 'Status',
  labelDof: 'DOF',
  labelUnits: 'Units',
  labelRole: 'Role',
  labelSaveState: 'Save',
  labelSaved: 'Saved',
  labelAutosaved: 'Autosave ≤ 30s',
  labelOfflineQueue: 'Queue',
  labelJobs: 'Jobs',
  emptyTitle: 'Empty Project',
  emptyBody: 'First step: create a 100 × 50 mm rectangle sketch and extrude it 10 mm.',
  emptyCta: 'Create Base Part (SLD-S01)',
  cmdPlaceholder: 'Keyboard command: rect 100x50 | extrude 10 | cut 20,20 10x10 | height 12 | split | confirm | dxf',
  errorCause: 'Cause',
  errorSafety: 'Data Safety',
  errorNext: 'Next Action',
  releaseBlocked: 'Release Blocked',
  contourConfirmed: 'Contour Confirmed',
  contourUnconfirmed: 'Confirmation Needed',
  bomNote: 'Hiding views does not change BOM. Grouped by article, material, and revision.',
  bomArticle: 'Article',
  bomMaterial: 'Material',
  bomRev: 'Rev',
  bomQty: 'Qty',
  bomMass: 'Mass, kg',
  bomHidden: 'Hidden',
  rebindTitle: 'Rebind Support Face (SLD-N01)',
  rebindBody: 'Support face was split or deleted. Nearest-centroid auto-selection is disabled.',
  noCentroidWarning: 'Explicitly select the replacement face and recalculate dependents.',
  impactTitle: 'Revision Impact Review (REV-03)',
  conflictTitle: 'Version Conflict (SYNC-13)',
  lwwForbiddenNote: 'Last-write-wins (LWW) auto-resolution is forbidden for model, BOM, and contour.',
  kkGlyphSample: 'RU / KK (Ә Ғ Қ Ң Ө Ұ Ү Һ І) / EN',
  syncStatusOnline: 'Online',
  syncStatusOffline: 'Offline',
  roleReader: 'Reader',
  roleCommenter: 'Commenter',
  roleEditor: 'Editor',
  roleReviewer: 'Reviewer',
  rolePublisher: 'Publisher',
  roleAdmin: 'Admin',
  roleAuditor: 'Auditor',
};

export const DICTS: Record<Locale, Dict> = { ru: RU, kk: KK, en: EN };

export function formatLocaleNumber(val: number, locale: Locale, decimals = 2): string {
  const safe = Number.isFinite(val) ? val : 0;
  if (locale === 'en') {
    return new Intl.NumberFormat('en-US', {
      minimumFractionDigits: decimals,
      maximumFractionDigits: decimals,
    }).format(safe);
  }
  // Both ru and kk require decimal comma (TZ p. 10) even if Chromium ICU kk-KZ differs
  return new Intl.NumberFormat('ru-RU', {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  }).format(safe);
}

export function parseLocaleNumber(raw: string): number {
  const norm = raw.trim().replace(/\u00a0|\s/g, '').replace(',', '.');
  const v = Number(norm);
  if (!Number.isFinite(v)) {
    throw new Error(`Invalid number: ${raw}`);
  }
  return v;
}

export function formatDateAlmaty(isoUtc: string, locale: Locale): string {
  const d = new Date(isoUtc);
  if (Number.isNaN(d.getTime())) return isoUtc;
  const intlLoc = locale === 'en' ? 'en-GB' : locale === 'kk' ? 'kk-KZ' : 'ru-RU';
  return new Intl.DateTimeFormat(intlLoc, {
    timeZone: 'Asia/Almaty',
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
  }).format(d);
}
