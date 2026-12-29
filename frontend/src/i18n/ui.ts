/** Labels of the panels, the sketch and the messages of actions, the three languages side by side */

export interface UiDict {
  notSent: string;
  modes: string;
  language: string;
  project: string;
  newPartPlaceholder: string;
  newPartTitle: string;
  parts: string;
  projectParts: string;
  workspace: string;
  openSketch: string;
  sectionCuts: string;
  milliseconds: string;
  viewport: string;
  inspector: string;
  inspectorSections: string;
  heightMm: string;
  preview: string;
  immutable: string;
  newDraft: string;
  featureTitle: string;
  deleteFeature: string;
  kind: string;
  unit: string;
  addFeature: string;
  newKind: string;
  profileShape: string;
  profileX: string;
  profileY: string;
  profileW: string;
  profileH: string;
  profileR: string;
  filletRadius: string;
  featureDistance: string;
  through: string;
  add: string;
  planar: string;
  curved: string;
  addOccurrence: string;
  partToAdd: string;
  partRevision: string;
  hide: string;
  show: string;
  accept: string;
  stub: string;
  toReview: string;
  approve: string;
  publish: string;
  archive: string;
  rejectPlaceholder: string;
  returned: string;
  reject: string;
  revisions: string;
  draftRev: string;
  signed: string;
  rebindFeature: string;
  empty: string;
  rect: string;
  lShape: string;
  circle: string;
  solve: string;
  conflictGroup: string;
  sketchConflict: string;
  canvas: string;
  primitives: string;
  pointX: string;
  pointY: string;
  fix: string;
  point: string;
  line: string;
  lineStart: string;
  lineEnd: string;
  circleCenter: string;
  circleRadius: string;
  constraints: string;
  constraintKind: string;
  entity1: string;
  entity2: string;
  value: string;
  constraintUnit: string;
  deg: string;
  deleteConstraint: string;
  fromSketch: string;
  profiles: string;
  dist: string;
  extrudeToPart: string;
  cutToPart: string;
  safetyKept: string;
  safetyLocal: string;
  checkAndRetry: string;
  createdProject: string;
  openPackage: string;
  importedProject: string;
  importMissingLinks: string;
  importReleases: string;
  imported: string;
  createdPart: string;
  previewed: string;
  rebound: string;
  rebindUndo: string;
  rebindRedo: string;
  rebindUndone: string;
  rebindRedone: string;
  enterByHand: string;
  exported: string;
  visibility: string;
  addedOccurrence: string;
  proposedRoute: string;
  loadedSample: string;
  unknownCommand: string;
  /** Names of feature, profile and constraint kinds */
  kinds: Record<string, string>;
  /** Names of states and statuses that come as codes */
  states: Record<string, string>;
}

export const UI_RU: UiDict = {
  notSent: "Есть неотправленные изменения, они записаны на этом устройстве",
  modes: "Режимы работы",
  language: "Язык",
  project: "Текущий проект",
  newPartPlaceholder: "Название детали...",
  newPartTitle: "Название новой детали",
  parts: "Детали",
  projectParts: "Детали проекта",
  workspace: "Рабочая область модели",
  openSketch: "Открыть 2D-эскиз",
  sectionCuts: "Рассечено вхождений",
  milliseconds: "мс",
  viewport: "Трёхмерный вид тела",
  inspector: "Свойства и диагностика",
  inspectorSections: "Разделы инспектора",
  heightMm: "высота (мм)",
  preview: "Показать",
  immutable: "Неизменяемая ревизия",
  newDraft: "+ Новый черновик ревизии",
  featureTitle: "Операция",
  deleteFeature: "Удалить операцию",
  kind: "тип",
  unit: "единица",
  addFeature: "+ Добавить операцию",
  newKind: "Тип новой операции",
  profileShape: "Форма профиля",
  profileX: "Профиль X",
  profileY: "Профиль Y",
  profileW: "Ширина профиля",
  profileH: "Высота профиля",
  profileR: "Радиус профиля",
  filletRadius: "Радиус скругления",
  featureDistance: "Размер операции",
  through: "Насквозь",
  add: "Добавить",
  planar: "ПЛОСКАЯ",
  curved: "КРИВАЯ",
  addOccurrence: "+ Добавить вхождение",
  partToAdd: "Деталь для добавления",
  partRevision: "Ревизия детали",
  hide: "Скрыть",
  show: "Показать",
  accept: "Принять",
  stub: "ЗАГЛУШКА",
  toReview: "→ На проверку",
  approve: "→ Утвердить",
  publish: "→ Опубликовать",
  archive: "→ В архив",
  rejectPlaceholder: "Причина отклонения...",
  returned: "Возвращено на доработку",
  reject: "Отклонить",
  revisions: "Ревизии",
  draftRev: "+ Черновик",
  signed: "подписана",
  rebindFeature: "Операция",
  empty: "Пустой",
  rect: "Прямоугольник",
  lShape: "Уголок",
  circle: "Окружность",
  solve: "Решить",
  conflictGroup: "Конфликтующие ограничения",
  sketchConflict: "Ограничения противоречат друг другу. Удалите или измените одно из них.",
  canvas: "Холст параметрического эскиза",
  primitives: "Точки / отрезки / окружности",
  pointX: "X точки",
  pointY: "Y точки",
  fix: "Закрепить",
  point: "Точка",
  line: "Отрезок",
  lineStart: "Начало отрезка",
  lineEnd: "Конец отрезка",
  circleCenter: "Центр окружности",
  circleRadius: "Радиус окружности",
  constraints: "Ограничения",
  constraintKind: "Тип ограничения",
  entity1: "Первый элемент",
  entity2: "Второй элемент",
  value: "Значение",
  constraintUnit: "Единица значения",
  deg: "град",
  deleteConstraint: "Удалить ограничение",
  fromSketch: "Операция из эскиза",
  profiles: "профилей",
  dist: "Размер (мм)",
  extrudeToPart: "Выдавить в деталь",
  cutToPart: "Вырезать из детали",
  safetyKept: "Последняя годная ревизия не изменена.",
  safetyLocal: "Локальные данные сохранены.",
  checkAndRetry: "Проверьте ввод и повторите.",
  createdProject: "Создан пустой проект",
  openPackage: "Открыть пакет",
  importedProject: "Открыта копия проекта из пакета",
  importMissingLinks: "ссылок без цели",
  importReleases: "внешних передач не перенесено",
  imported: "перенесено",
  createdPart: "Создана деталь",
  previewed: "Предпросмотр, не сохранено",
  rebound: "Ссылка переназначена",
  rebindUndo: "Отменить перепривязку",
  rebindRedo: "Повторить перепривязку",
  rebindUndone: "Перепривязка отменена",
  rebindRedone: "Перепривязка повторена",
  enterByHand: "Деталь не изменяется, внесите размер вручную.",
  exported: "Выгружено",
  visibility: "Видимость изменена, спецификация та же",
  addedOccurrence: "Добавлено вхождение",
  proposedRoute: "Передача предложена",
  loadedSample: "Загружен контрольный образец",
  unknownCommand: "Неизвестная команда",
  kinds: {"extrude": "выдавливание", "cut": "вырез", "fillet": "скругление", "chamfer": "фаска", "rect": "прямоугольник", "circle": "окружность", "horizontal": "горизонтальность", "vertical": "вертикальность", "perpendicular": "перпендикулярность", "parallel": "параллельность", "length": "длина", "distance": "расстояние", "radius": "радиус", "diameter": "диаметр", "equal_length": "равные длины", "angle": "угол", "coincident": "совпадение"},
  states: {"READY": "ГОТОВ", "EMPTY": "ПУСТО", "CONFLICT": "КОНФЛИКТ", "UNDER_CONSTRAINED": "НЕ ОПРЕДЕЛЁН", "FULLY_CONSTRAINED": "ОПРЕДЕЛЁН", "OVER_CONSTRAINED": "ПЕРЕОПРЕДЕЛЁН", "VALID": "ИСПРАВНА", "INVALID": "ОШИБКА", "BROKEN_REF": "ПОТЕРЯНА ССЫЛКА", "SUPPRESSED": "ОТКЛЮЧЕНА", "draft": "черновик", "in_review": "на проверке", "approved": "утверждена", "published": "опубликована", "archived": "в архиве", "proposed": "предложена", "accepted": "принята", "rejected": "отклонена", "ok": "успешно", "denied": "отказано", "error": "ошибка"},
};

export const UI_KK: UiDict = {
  notSent: "Жіберілмеген өзгерістер бар, олар осы құрылғыда жазылған",
  modes: "Жұмыс режимдері",
  language: "Тіл",
  project: "Ағымдағы жоба",
  newPartPlaceholder: "Бөлшек атауы...",
  newPartTitle: "Жаңа бөлшектің атауы",
  parts: "Бөлшектер",
  projectParts: "Жоба бөлшектері",
  workspace: "Модельдің жұмыс аймағы",
  openSketch: "2D эскизді ашу",
  sectionCuts: "Қиылған кірістер",
  milliseconds: "мс",
  viewport: "Дененің үш өлшемді көрінісі",
  inspector: "Қасиеттер мен диагностика",
  inspectorSections: "Инспектор бөлімдері",
  heightMm: "биіктігі (мм)",
  preview: "Алдын ала көру",
  immutable: "Өзгермейтін нұсқа",
  newDraft: "+ Жаңа нұсқа жобасы",
  featureTitle: "Операция",
  deleteFeature: "Операцияны жою",
  kind: "түрі",
  unit: "бірлік",
  addFeature: "+ Операция қосу",
  newKind: "Жаңа операцияның түрі",
  profileShape: "Профиль пішіні",
  profileX: "Профиль X",
  profileY: "Профиль Y",
  profileW: "Профиль ені",
  profileH: "Профиль биіктігі",
  profileR: "Профиль радиусы",
  filletRadius: "Дөңгелектеу радиусы",
  featureDistance: "Операция өлшемі",
  through: "Тесіп өту",
  add: "Қосу",
  planar: "ЖАЗЫҚ",
  curved: "ҚИСЫҚ",
  addOccurrence: "+ Кірісті қосу",
  partToAdd: "Қосылатын бөлшек",
  partRevision: "Бөлшек нұсқасы",
  hide: "Жасыру",
  show: "Көрсету",
  accept: "Қабылдау",
  stub: "БІТЕУІШ",
  toReview: "→ Тексеруге",
  approve: "→ Бекіту",
  publish: "→ Жариялау",
  archive: "→ Мұрағатқа",
  rejectPlaceholder: "Қабылдамау себебі...",
  returned: "Пысықтауға қайтарылды",
  reject: "Қабылдамау",
  revisions: "Нұсқалар",
  draftRev: "+ Жоба",
  signed: "қол қойылған",
  rebindFeature: "Операция",
  empty: "Бос",
  rect: "Тіктөртбұрыш",
  lShape: "Бұрыштама",
  circle: "Шеңбер",
  solve: "Шешу",
  conflictGroup: "Қайшы шектеулер",
  sketchConflict: "Шектеулер бір-біріне қайшы. Біреуін жойыңыз немесе өзгертіңіз.",
  canvas: "Параметрлік эскиз кенебі",
  primitives: "Нүктелер / кесінділер / шеңберлер",
  pointX: "Нүктенің X мәні",
  pointY: "Нүктенің Y мәні",
  fix: "Бекіту",
  point: "Нүкте",
  line: "Кесінді",
  lineStart: "Кесінді басы",
  lineEnd: "Кесінді соңы",
  circleCenter: "Шеңбер центрі",
  circleRadius: "Шеңбер радиусы",
  constraints: "Шектеулер",
  constraintKind: "Шектеу түрі",
  entity1: "Бірінші элемент",
  entity2: "Екінші элемент",
  value: "Мәні",
  constraintUnit: "Мән бірлігі",
  deg: "град",
  deleteConstraint: "Шектеуді жою",
  fromSketch: "Эскизден операция",
  profiles: "профиль",
  dist: "Өлшем (мм)",
  extrudeToPart: "Бөлшекке созу",
  cutToPart: "Бөлшектен ою",
  safetyKept: "Соңғы жарамды нұсқа өзгертілген жоқ.",
  safetyLocal: "Жергілікті деректер сақталды.",
  checkAndRetry: "Енгізуді тексеріп, қайталаңыз.",
  createdProject: "Бос жоба жасалды",
  openPackage: "Пакетті ашу",
  importedProject: "Пакеттегі жобаның көшірмесі ашылды",
  importMissingLinks: "мақсаты жоқ сілтемелер",
  importReleases: "көшірілмеген сыртқы тасымалдар",
  imported: "көшірілген",
  createdPart: "Бөлшек жасалды",
  previewed: "Алдын ала көру, сақталмаған",
  rebound: "Сілтеме қайта байланыстырылды",
  rebindUndo: "Қайта байлауды болдырмау",
  rebindRedo: "Қайта байлауды қайталау",
  rebindUndone: "Қайта байлау болдырылмады",
  rebindRedone: "Қайта байлау қайталанды",
  enterByHand: "Бөлшек өзгермейді, өлшемді қолмен енгізіңіз.",
  exported: "Экспортталды",
  visibility: "Көріну өзгерді, ерекшелік сол күйі",
  addedOccurrence: "Кіріс қосылды",
  proposedRoute: "Тасымал ұсынылды",
  loadedSample: "Бақылау үлгісі жүктелді",
  unknownCommand: "Белгісіз пәрмен",
  kinds: {"extrude": "созу", "cut": "ою", "fillet": "дөңгелектеу", "chamfer": "фаска", "rect": "тіктөртбұрыш", "circle": "шеңбер", "horizontal": "көлденеңдік", "vertical": "тікелік", "perpendicular": "перпендикулярлық", "parallel": "параллельдік", "length": "ұзындық", "distance": "қашықтық", "radius": "радиус", "diameter": "диаметр", "equal_length": "тең ұзындық", "angle": "бұрыш", "coincident": "беттесу"},
  states: {"READY": "ДАЙЫН", "EMPTY": "БОС", "CONFLICT": "ҚАЙШЫЛЫҚ", "UNDER_CONSTRAINED": "АНЫҚТАЛМАҒАН", "FULLY_CONSTRAINED": "АНЫҚТАЛҒАН", "OVER_CONSTRAINED": "АРТЫҚ АНЫҚТАЛҒАН", "VALID": "ЖАРАМДЫ", "INVALID": "ҚАТЕ", "BROKEN_REF": "СІЛТЕМЕ ЖОҒАЛҒАН", "SUPPRESSED": "ӨШІРІЛГЕН", "draft": "жоба", "in_review": "тексерілуде", "approved": "бекітілген", "published": "жарияланған", "archived": "мұрағатта", "proposed": "ұсынылған", "accepted": "қабылданған", "rejected": "қабылданбаған", "ok": "сәтті", "denied": "бас тартылды", "error": "қате"},
};

export const UI_EN: UiDict = {
  notSent: "Unsent changes, stored on this device",
  modes: "Workspace modes",
  language: "Language",
  project: "Active project",
  newPartPlaceholder: "New part name...",
  newPartTitle: "New part title",
  parts: "Parts",
  projectParts: "Project parts",
  workspace: "Primary CAD workspace",
  openSketch: "Open 2D Sketch Editor",
  sectionCuts: "Section cuts",
  milliseconds: "ms",
  viewport: "3D parametric solid viewport",
  inspector: "Properties and diagnostics inspector",
  inspectorSections: "Inspector sections",
  heightMm: "distance (mm)",
  preview: "Preview",
  immutable: "Immutable rev",
  newDraft: "+ New Draft Revision",
  featureTitle: "Feature (TZ Schema)",
  deleteFeature: "Delete feature",
  kind: "kind",
  unit: "unit",
  addFeature: "+ Add 3D Feature",
  newKind: "New feature kind",
  profileShape: "Profile shape",
  profileX: "Profile X",
  profileY: "Profile Y",
  profileW: "Profile W",
  profileH: "Profile H",
  profileR: "Profile radius",
  filletRadius: "Fillet radius",
  featureDistance: "Feature distance",
  through: "Through",
  add: "Add",
  planar: "PLANAR",
  curved: "CURVED",
  addOccurrence: "+ Add Occurrence",
  partToAdd: "Part to add",
  partRevision: "Part revision",
  hide: "Hide",
  show: "Show",
  accept: "Accept",
  stub: "STUB",
  toReview: "→ In Review",
  approve: "→ Approve",
  publish: "→ Publish",
  archive: "→ Archive",
  rejectPlaceholder: "Rejection reason...",
  returned: "Returned for changes",
  reject: "Reject",
  revisions: "Revisions",
  draftRev: "+ Draft Rev",
  signed: "signed",
  rebindFeature: "Feature",
  empty: "Empty",
  rect: "Rect",
  lShape: "L-Polygon",
  circle: "Circle",
  solve: "Solve",
  conflictGroup: "MUS Conflict Group",
  sketchConflict: "",
  canvas: "Arbitrary 2D parametric sketch canvas",
  primitives: "Points / Lines / Circles",
  pointX: "Point X",
  pointY: "Point Y",
  fix: "Fix",
  point: "Pt",
  line: "Line",
  lineStart: "Line start point",
  lineEnd: "Line end point",
  circleCenter: "Circle center",
  circleRadius: "Circle radius",
  constraints: "Constraints",
  constraintKind: "Constraint kind",
  entity1: "Constraint entity 1",
  entity2: "Constraint entity 2",
  value: "Constraint value",
  constraintUnit: "Constraint unit",
  deg: "deg",
  deleteConstraint: "Delete constraint",
  fromSketch: "3D Feature From Sketch",
  profiles: "profiles",
  dist: "Dist (mm)",
  extrudeToPart: "Extrude → Part",
  cutToPart: "Cut → Part",
  safetyKept: "Last valid revision preserved untouched.",
  safetyLocal: "Local workspace preserved.",
  checkAndRetry: "Verify inputs and retry.",
  createdProject: "Created empty project",
  openPackage: "Open package",
  importedProject: "Opened a copy of the project from the package",
  importMissingLinks: "links without a target",
  importReleases: "external transfers not carried over",
  imported: "carried over",
  createdPart: "Created part",
  previewed: "Preview, not saved",
  rebound: "Rebound",
  rebindUndo: "Undo rebind",
  rebindRedo: "Redo rebind",
  rebindUndone: "Rebind undone",
  rebindRedone: "Rebind redone",
  enterByHand: "The part does not change, enter the size by hand.",
  exported: "Exported",
  visibility: "Visibility toggled, BOM unchanged",
  addedOccurrence: "Added occurrence",
  proposedRoute: "Proposed route",
  loadedSample: "Loaded sample",
  unknownCommand: "Unknown command",
  kinds: {"extrude": "extrude", "cut": "cut", "fillet": "fillet", "chamfer": "chamfer", "rect": "rect", "circle": "circle", "horizontal": "horizontal", "vertical": "vertical", "perpendicular": "perpendicular", "parallel": "parallel", "length": "length", "distance": "distance", "radius": "radius", "diameter": "diameter", "equal_length": "equal_length", "angle": "angle", "coincident": "coincident"},
  states: {"READY": "READY", "EMPTY": "EMPTY", "CONFLICT": "CONFLICT", "UNDER_CONSTRAINED": "UNDER_CONSTRAINED", "FULLY_CONSTRAINED": "FULLY_CONSTRAINED", "OVER_CONSTRAINED": "OVER_CONSTRAINED", "VALID": "VALID", "INVALID": "INVALID", "BROKEN_REF": "BROKEN_REF", "SUPPRESSED": "SUPPRESSED", "draft": "draft", "in_review": "in_review", "approved": "approved", "published": "published", "archived": "archived", "proposed": "proposed", "accepted": "accepted", "rejected": "rejected", "ok": "ok", "denied": "denied", "error": "error"},
};
