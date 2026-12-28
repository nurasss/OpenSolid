import { facePlace, type LengthUnit } from '../lib/faceSelection';
import type { FaceSummary } from '../lib/types';

import { MATES_EN, MATES_KK, MATES_RU, type MateDict } from './mates';

import { UI_EN, UI_KK, UI_RU, type UiDict } from './ui';

export type Locale = 'ru' | 'kk' | 'en';

export interface ConflictDict {
  none: string;
  author: string;
  unknownAuthor: string;
  editedFrom: string;
  comparedWith: string;
  stale: string;
  refresh: string;
  identical: string;
  base: string;
  mine: string;
  server: string;
  absent: string;
  mm: string;
  dropLocal: string;
  merge: string;
  saveCopy: string;
  undecided: string;
  copyHint: string;
  waiting: string;
  preserved: string;
  compare: string;
  resend: string;
  discard: string;
  discardConfirm: string;
  indicator: string;
  kept: string;
  keptNext: string;
  notStored: string;
  notStoredNext: string;
  damaged: string;
  damagedSave: string;
  closed: string;
  merged: string;
  copied: string;
  /** Names of model fields; a missing one is shown as is */
  fields: Record<string, string>;
}

/** Edits waiting in the queue */
export interface RetryDict {
  next: string;
  serverPause: string;
  inOrder: string;
  session: string;
  gaveUp: string;
  kept: string;
  notStarted: string;
  role: string;
}

export interface FaceDict {
  notPicked: string;
  pickFirst: string;
  picked: string;
  hint: string;
  byContour: string;
  operation: string;
  position: string;
  facesUp: string;
  facesDown: string;
  curved: string;
  changed: string;
  changedNext: string;
  noContour: string;
  noContourNext: string;
}

export interface Dict {
  ui: UiDict;
  face: FaceDict;
  retry: RetryDict;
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
  conflict: ConflictDict;
  mates: MateDict;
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
  ui: UI_RU,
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
  face: {
    notPicked: 'Грань не выбрана',
    pickFirst: 'Щёлкните нужную грань на модели или в списке граней, затем повторите. Подсвеченная грань — только подсказка.',
    picked: 'Выбрана',
    hint: 'Подсказка',
    byContour: 'Подтверждённый контур',
    operation: 'Операция',
    position: 'Положение',
    facesUp: 'вверх',
    facesDown: 'вниз',
    curved: 'криволинейная',
    changed: 'Деталь изменилась, пока создавался файл',
    changedNext: 'Файл не сохранён. Проверьте деталь, выберите грань заново и повторите экспорт.',
    noContour: 'Контур текущей ревизии не подтверждён',
    noContourNext: 'Выберите грань, проверьте её и подтвердите контур.',
  },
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
  retry: {
    next: 'Следующая попытка',
    serverPause: 'Сервер попросил подождать до',
    inOrder: 'Ждёт своей очереди',
    session: 'Сеанс закончился. Отправка продолжится после нового входа этого же пользователя.',
    gaveUp: 'Сервер несколько раз ответил ошибкой, автоматические повторы остановлены.',
    kept: 'Правка сохранена в очереди. Повтор не применит её дважды.',
    notStarted: 'Ничего не изменено и не отправлено.',
    role: 'Выберите роль с правом изменения. Правки в очереди сохранены и ждут.',
  },
  mates: MATES_RU,
  conflict: {
    none: 'Открытых конфликтов нет',
    author: 'Автор правки',
    unknownAuthor: 'не записан',
    editedFrom: 'Правка сделана от',
    comparedWith: 'сравнение с',
    stale: 'На сервере появилась новая версия. Нужно новое сравнение, ваша правка сохранена.',
    refresh: 'Сравнить заново',
    identical: 'Версии совпадают. Подтвердите, чтобы закрыть конфликт.',
    base: 'Было',
    mine: 'Моя правка',
    server: 'На сервере',
    absent: 'нет',
    mm: 'мм',
    dropLocal: 'Я не переношу ни одной своей правки и оставляю версию сервера',
    merge: 'Сохранить выбранное',
    saveCopy: 'Сохранить мою версию копией',
    undecided: 'Осталось выбрать',
    copyHint: 'Копия создаёт отдельную деталь с моей версией и не меняет текущую.',
    waiting: 'Правка ожидает отправки',
    preserved: 'Правка сохранена и не применена',
    compare: 'Сравнить с сервером',
    resend: 'Отправить снова',
    discard: 'Удалить правку',
    discardConfirm: 'Удалить без возможности вернуть',
    indicator: 'Конфликты',
    kept: 'Ваша правка сохранена в очереди. Данные на сервере не изменены.',
    keptNext: 'Сравните версии во вкладке ревизий и выберите, что сохранить.',
    notStored: 'Правка не записана в хранилище браузера и пропадёт при закрытии окна.',
    notStoredNext: 'Освободите место в хранилище и не закрывайте окно.',
    damaged: 'Записи очереди, которые не удалось прочитать, отложены отдельно и не отправляются',
    damagedSave: 'Сохранить в файл',
    closed: 'Конфликт уже закрыт в другом окне',
    merged: 'Слияние сохранено',
    copied: 'Копия сохранена',
    fields: {
      distance: 'высота',
      radius: 'радиус',
      profile: 'профиль',
      kind: 'тип операции',
      parentIds: 'зависимости',
      sketchId: 'эскиз',
      suppressed: 'подавлена',
      order: 'порядок операций',
      throughAll: 'насквозь',
    },
  },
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
  ui: UI_KK,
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
  face: {
    notPicked: 'Жақ таңдалмаған',
    pickFirst: 'Модельден немесе жақтар тізімінен қажетті жақты басыңыз, содан кейін қайталаңыз. Бояп көрсетілген жақ — тек нұсқау.',
    picked: 'Таңдалды',
    hint: 'Нұсқау',
    byContour: 'Расталған контур',
    operation: 'Операция',
    position: 'Орны',
    facesUp: 'жоғары',
    facesDown: 'төмен',
    curved: 'қисық бет',
    changed: 'Файл жасалып жатқанда бөлшек өзгерді',
    changedNext: 'Файл сақталмады. Бөлшекті тексеріп, жақты қайта таңдап, экспортты қайталаңыз.',
    noContour: 'Ағымдағы ревизияның контуры расталмаған',
    noContourNext: 'Жақты таңдап, тексеріп, контурды растаңыз.',
  },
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
  retry: {
    next: 'Келесі әрекет',
    serverPause: 'Сервер мына уақытқа дейін күтуді сұрады',
    inOrder: 'Өз кезегін күтуде',
    session: 'Сеанс аяқталды. Осы пайдаланушы қайта кіргеннен кейін жіберу жалғасады.',
    gaveUp: 'Сервер бірнеше рет қате қайтарды, автоматты қайталау тоқтатылды.',
    kept: 'Түзету кезекте сақталды. Қайталау оны екі рет қолданбайды.',
    notStarted: 'Ештеңе өзгертілген жоқ және жіберілген жоқ.',
    role: 'Өзгерту құқығы бар рөлді таңдаңыз. Кезектегі түзетулер сақталған және күтуде.',
  },
  mates: MATES_KK,
  conflict: {
    none: 'Ашық қақтығыс жоқ',
    author: 'Түзету авторы',
    unknownAuthor: 'жазылмаған',
    editedFrom: 'Түзету негізі',
    comparedWith: 'салыстырылған нұсқа',
    stale: 'Серверде жаңа нұсқа пайда болды. Қайта салыстыру қажет, түзетуіңіз сақталған.',
    refresh: 'Қайта салыстыру',
    identical: 'Нұсқалар бірдей. Қақтығысты жабу үшін растаңыз.',
    base: 'Бұрын',
    mine: 'Менің түзетуім',
    server: 'Серверде',
    absent: 'жоқ',
    mm: 'мм',
    dropLocal: 'Өз түзетулерімнің ешқайсысын көшірмеймін, сервер нұсқасын қалдырамын',
    merge: 'Таңдалғанды сақтау',
    saveCopy: 'Менің нұсқамды көшірме етіп сақтау',
    undecided: 'Таңдау қажет',
    copyHint: 'Көшірме менің нұсқаммен бөлек бөлшек жасайды және ағымдағысын өзгертпейді.',
    waiting: 'Түзету жіберуді күтуде',
    preserved: 'Түзету сақталған, бірақ қолданылмаған',
    compare: 'Сервермен салыстыру',
    resend: 'Қайта жіберу',
    discard: 'Түзетуді жою',
    discardConfirm: 'Біржола жою',
    indicator: 'Қақтығыстар',
    kept: 'Түзетуіңіз кезекте сақталды. Сервердегі деректер өзгерген жоқ.',
    keptNext: 'Нұсқалар қойындысында салыстырып, не сақталатынын таңдаңыз.',
    notStored: 'Түзету браузер қоймасына жазылмады, терезе жабылса жоғалады.',
    notStoredNext: 'Қоймада орын босатыңыз және терезені жаппаңыз.',
    damaged: 'Оқылмаған кезек жазбалары бөлек сақталды және жіберілмейді',
    damagedSave: 'Файлға сақтау',
    closed: 'Қақтығыс басқа терезеде жабылған',
    merged: 'Біріктіру сақталды',
    copied: 'Көшірме сақталды',
    fields: {
      distance: 'биіктігі',
      radius: 'радиусы',
      profile: 'профилі',
      kind: 'операция түрі',
      parentIds: 'тәуелділіктері',
      sketchId: 'эскизі',
      suppressed: 'өшірілген',
      order: 'операциялар реті',
      throughAll: 'толық өтетін',
    },
  },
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
  ui: UI_EN,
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
  face: {
    notPicked: 'No face selected',
    pickFirst: 'Click the face on the model or in the face list, then try again. The highlighted face is only a hint.',
    picked: 'Selected',
    hint: 'Hint',
    byContour: 'Confirmed contour',
    operation: 'Feature',
    position: 'Position',
    facesUp: 'up',
    facesDown: 'down',
    curved: 'curved',
    changed: 'The part changed while the file was being made',
    changedNext: 'The file was not saved. Check the part, select the face again and repeat the export.',
    noContour: 'The contour of the present revision is not confirmed',
    noContourNext: 'Select a face, check it and confirm the contour.',
  },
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
  retry: {
    next: 'Next attempt',
    serverPause: 'The server asked to wait until',
    inOrder: 'Waiting for its turn',
    session: 'The session has ended. Sending continues after the same user signs in again.',
    gaveUp: 'The server answered with an error several times, automatic attempts have stopped.',
    kept: 'The edit is kept in the queue. Repeating it does not apply it twice.',
    notStarted: 'Nothing was changed or sent.',
    role: 'Choose a role that may edit. Queued edits are kept and waiting.',
  },
  mates: MATES_EN,
  conflict: {
    none: 'No open conflicts',
    author: 'Edited by',
    unknownAuthor: 'not recorded',
    editedFrom: 'Edit made from',
    comparedWith: 'compared with',
    stale: 'The server has a newer version. A new comparison is needed; your edit is kept.',
    refresh: 'Compare again',
    identical: 'The versions are identical. Confirm to close the conflict.',
    base: 'Was',
    mine: 'My edit',
    server: 'On the server',
    absent: 'none',
    mm: 'mm',
    dropLocal: 'I am not carrying over any of my edits and keep the server version',
    merge: 'Save selection',
    saveCopy: 'Save my version as a copy',
    undecided: 'Left to choose',
    copyHint: 'A copy creates a separate part with my version and leaves the current one unchanged.',
    waiting: 'Edit is waiting to be sent',
    preserved: 'Edit is kept but not applied',
    compare: 'Compare with server',
    resend: 'Send again',
    discard: 'Delete edit',
    discardConfirm: 'Delete permanently',
    indicator: 'Conflicts',
    kept: 'Your edit is kept in the queue. Server data is unchanged.',
    keptNext: 'Compare the versions in the revisions tab and choose what to save.',
    notStored: 'The edit was not written to browser storage and will be lost when the window closes.',
    notStoredNext: 'Free up storage space and keep this window open.',
    damaged: 'Queue records that could not be read are kept apart and are not sent',
    damagedSave: 'Save to a file',
    closed: 'The conflict was already closed in another window',
    merged: 'Merge saved',
    copied: 'Copy saved',
    fields: {
      distance: 'height',
      radius: 'radius',
      profile: 'profile',
      kind: 'operation type',
      parentIds: 'dependencies',
      sketchId: 'sketch',
      suppressed: 'suppressed',
      order: 'operation order',
      throughAll: 'through all',
    },
  },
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

/** Where a face is and where it looks, so that two faces called `top` can be told apart. */
export function faceText(face: FaceSummary, unit: LengthUnit, locale: Locale, dict: Dict): string {
  const place = facePlace(face, unit);
  const number = (v: number) =>
    new Intl.NumberFormat(locale === 'en' ? 'en-US' : 'ru-RU', { maximumFractionDigits: unit === 'mm' ? 2 : unit === 'cm' ? 3 : 5 }).format(v);
  if (!place.side) return `${face.isPlanar ? '' : `${dict.face.curved}, `}(${place.at.map(number).join('; ')}) ${unit}`;
  const side = place.side === '+z' ? ` ↑ ${dict.face.facesUp}` : place.side === '-z' ? ` ↓ ${dict.face.facesDown}` : ` → ${place.side}`;
  return `${place.side[1]} = ${number(place.at[0])} ${unit}${side}`;
}
