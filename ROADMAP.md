# ROADMAP — Astroverse

2026-11-27. `[x]` проверено, `[~]` частично, `[ ]` открыто.
Результаты — [TEST_COVERAGE](docs/TEST_COVERAGE.md), команды — [tests/README](tests/README.md).

## Цель и порядок

Все известные на дату обновления астрономические тела; coverage/gaps источников
учитываются. Миллион записей и S-100k — рубежи, не предел каталога. Рабочие
данные тел/моделей — в обновляемой БД; JSON допустим для API/fixtures/tooling.
Startup/offline SQLite и backup/restore приняты. Реестр физических моделей
доступен с пилотными SPK; расширение на другие источники открыто.

**Расширение физической Солнечной системы (3.3, 10.0.1 и 10.4).** Штатная сцена
публикует 467 центров в 19 секторах. К Солнцу, восьми планетам и 454 спутникам
добавлены Церера, Паллада, Веста и Гигея. Дисковый реестр и R-tree образуют
согласованную ревизию с научными ресурсами. Гигея добавлена через данные;
актив Цереры затем обновлён тем же способом. Работают поиск, карточки, фокус,
выбранная дата, реверс и Now. [Команды обновления](docs/STARTUP.md) ·
[Приёмка](docs/TEST_COVERAGE.md)

В официальной сверке 2026-11-18 465 тел, включая 456 спутников. Для
`S/2009 S 1` подтверждённой эфемериды нет на всём рабочем диапазоне. Для
Дафниса прямые векторы Horizons заканчиваются в январе 2018 года. Кандидат
SAT393 имеет скачки между дугами. Оба тела остаются в перечне с описанием
пробелов и пропущены в публикации полного интервала.
[Исходная сверка и данные источников](docs/reports/solar_system_acceptance.json)

В дальнейшем остаются массовые реальные позиции и physical streaming
(3.3), инфраструктурная приёмка (3.9/6), расширение источников и моделей
(10.0.1/10.3/10.4), реальный S-100k, поверхности и релиз. Полёт и synthetic
S-100k — параллельная продуктовая ветка. Вне v1.0 остаются VR, моды,
multiplayer, полная процедурная вселенная, редактор планет и N-body.

Для v1.0 нужны: Docker macOS/Linux/LAN без ручных шагов; найти→подлететь→
облететь→поверхность→галактика без перезагрузки/рывков; миллион записей без
полной стартовой загрузки; реальные положения/ориентации выбранной даты/Now;
аппаратные60+fps/1080p на M1/GTX1060,<50draw calls; HTTPS/security/health,
проверенные обновление/откат/backup БД+config+научных ресурсов.

**S-100k:** при открытии frontend видны100000 объектов, каждый интерактивен
(picking/search/card/refocus/time, включая перекрытия),60+fps. Synthetic и
реальная сцена — отдельная приёмка. Фиксировать cold-interactive latency,
resident/submitted/in-frustum,CPU/GPU/RAM/frame distributions/pauses и оборудование.
Headless Metal stress принят при пользовательском p95≤16.8ms вместо исходных
16.667ms; monitor presentation/аппаратные60+fps и реальный S-100k открыты.
[Профиль](docs/S100K.md), [измерения](docs/reports/s100k_report.json).

## Отложенные замечания ревью

Ревью от 2026-12-04 по `d1a27c0`. Этот код вошёл в `main` через
[PR #4](https://github.com/Vibecode-org/astroverse/pull/4).

Замечания закрыты в рамках этапа «Стабилизация API и обновления физической
публикации». [Проверки и ограничения](docs/reports/physical_publication_stabilization.json)

- [x] **P1 · 9.3 · Доступность `/api/live-ephemeris`.** При пустом или
  просроченном кэше одновременные обращения запускали дублирующие обновления.
  Блокирующие обращения к Horizons занимали общий пул синхронных обработчиков,
  от которого зависят и другие маршруты. Риск воспроизведён. Критерий
  приёмки — одна операция обновления за раз, ограниченное ожидание и
  доступность health и каталога при медленном или недоступном Horizons.
  Изолированный HTTP-прогон подтвердил один слот, ожидание до 2 с на сервере
  и сохранение доступности health, каталога, поиска и `positions/1`.
  [Маршрут](backend/app.py) · [Обновление кэша](backend/legacy_ephemeris.py)
- [x] **P2 · 3.9/9.5 · Восстановление сцены после отката реестра.** Если после
  конфликта A → B загрузка страницы B уже завершилась, а в B у опорного тела
  отсутствовала позиционная модель, после отката B → A сцена продолжала
  отбрасывать валидные кадры A. Критерий приёмки — после завершённой загрузки
  B клиент подтверждает возвращённую ревизию, показывает новые кадры и
  восстанавливает фокус. Два реальных переключения `CURRENT` в Chrome
  подтвердили возвращение выбранной Цереры, новые XYZ и один WebGLRenderer.
  [Клиент](frontend/src/physical/PhysicalApp.jsx) ·
  [Существующий тест отката во время загрузки](frontend/tests/physical-app.test.jsx#L329)
- [x] **P2 · 10.0.1 · Проверка привязки карточки в физическом импорте.**
  Импорт принимал синтаксически допустимый `card_id` другого тела. Такая
  привязка может подменить результат поиска и открыть чужую карточку.
  Сценарий подтверждён на копии SQLite. Критерий приёмки — ошибочная или
  неоднозначная привязка отклоняется до публикации. Корректная привязка и
  отсутствие карточки (`card_id: null`) остаются допустимыми. Проверки
  подтвердили целостность `CURRENT`, API и ранее открытого reader после отказа,
  поиск и чтение обеих карточек Цереры, повторную публикацию с `changed: false`.
  [Валидация импорта](data/physical_import.py) ·
  [Связывание результатов поиска](frontend/src/physical/catalogIdentity.js#L50)

Для старого локального `main` (`c1f3b0e`) отдельно отмечались разбор CSV
Horizons, расчёт гравитации экзопланет с подставным радиусом, возможность
случайно добавить локальный `.env.textures` в Git и сбой Compose из-за
отсутствующего `compose.textures.yml`. В проверенной версии парсер читает CSV,
для `eps Eri b` радиус и гравитация в поставляемой БД равны `null`,
`.env.textures` игнорируется, файл Compose входит в репозиторий.

## Обязательные ограничения K-1…K-10

Points/InstancedMesh и единичные detail meshes; typed SoA core24–40B/объект
не равен full v2. Физика отделена от камеры/GPU: только линейные transforms,
без сжатия расстояний/раздвигания центров/ID-фаз. Unknown=null, synthetic явно отмечен.
ID-seed допустим для оформления. Shared ресурсы не мутируют, scene принадлежит appRef;
изменяемые global singletons запрещены. Приёмка численная+реальный
WebGL+пользовательский сценарий. Frame/origin/unit/epoch/time/source/accuracy
объявлены; рабочий каталог в БД, startup без полного objects.json.
[Физический контракт](docs/COORDINATES.md), [источники](docs/SOURCES.md).

## 0–2. Legacy-база

- [x] 0.1–0.7 Диагностика, иллюстративные орбиты, время/реверс, визуальная проверка/свет.
- [x] 1.1–1.13 L0/L1/L2,picking,hysteresis/dispose,shared resources,CPU LOD/WeakMap.
- [~] 2.1–2.9 Python/JS binary v1/v2,gzip/ETag/SQLite search проверены; full v2≈130MB/млн
  при цели≈30MB; нужны compact metadata/streaming, GPU-орбиты отложены.

## 3. Индекс и streaming `[~]`

- [x] 3.0 Snapshot/physics контракты раздельны; snapshot `at` всегда422.
- [x] 3.1 SQLite R-tree/grid/octree,parent families,frames/null.
- [x] 3.2 Bounded nearby/page/locate,snapshot pin/409,ETag; limits до304.
- [~] 3.3 Дисковый R-tree выбирает запрошенные сектора по времени и положению.
  Штатная публикация использует 19 секторов при лимите 16 на запрос.
  Synthetic affine 100k/1 млн проверены через тот же отбор. Массовые реальные
  положения и эксплуатационная нагрузка открыты. [Контракт и бюджеты](docs/PHYSICAL_STREAMING.md)
- [~] 3.4 Ограниченные CPU/GPU budgets/cache/residency проверены; общий GPU manager открыт.
- [x] 3.5 DiskCatalog,streaming JSON→SQLite на seed/100k/1млн; старый online builder списочный.
- [x] 3.6 Separate sector/filtered caches8MiB,full BLOB chunks64KiB.
- [~] 3.7 A:bounded SBDB import/staging/manifest/atomic publication принят.
  Ограниченный B:local card/graph/search/cell updates,no-op/split/merge/old readers/
  concurrent writers/crash проверены. Copy/hash/integrity/legacy остаются O(N),
  full imports не локальный patch; весь B остаётся открытым.
  Pinned SQLite,offline volume lifecycle,явная migration,backup/restore
  приняты отдельно. [Контракт](docs/SECTORS.md), [lifecycle](docs/STARTUP.md).
- [~] 3.8 Штатная солнечная сцена использует угловой LOD, глубину эллипсоидов
  и ограниченное резидентное множество карт. Диски всех восьми планет проверены
  в Chrome. Солнечный диск виден за пределами ближнего окна по положению из
  принятого кадра. Проверены проекция, частичное и полное перекрытие Землёй,
  видимость дробного диска у Нептуна и сохранение ID при переходе в обзор.
  Восемь планет и Луна проецируются в поле зрения за пределами окна резидентности.
  Измеренная астрометрия и фотометрия 12 192 звёзд дают отдельный небесный
  слой с проекцией по позе камеры и окклюзией планетами.
  Общий LOD дальних объектов остаётся открытым.
  [Приёмка Солнца и Земли](docs/reports/sun_earth_acceptance.json)
  [Звёздная публикация и модель](docs/STELLAR_SKY.md)
- [~] 3.9 Unit/HTTP/Chrome/numeric/отказы текущего этапа приняты; общая нагрузочная
  приёмка/deep-sky positions открыты.

## 4. Координатная иерархия `[~]`

- [ ] 4.1 Убрать physical-искажающее сжатие legacy `equatorialXYZ` при миграции.
- [~] 4.2 Sector→system→body/Float64/local deltas проверены для5centers/synthetic;
  полный каталог/галактика открыты.
- [ ] 4.3 Устранить причины53legacy-пересечений, сохраняя реальные сближения/проекции.
- [~] 4.4 Frame/origin/unit/time/transitions+100Horizons проверены для минимума;
  согласование остальных источников открыто. [HIERARCHY](docs/HIERARCHY.md).

## 5–6. Графика и нагрузка `[ ]`

5.1–5.4: black-hole lensing,Doppler,photon ring,jets после координатного/ресурсного
минимума. Четыре карточки не подтверждают положения/эффекты.
6.1–6.3: секторная выдача/pages/cache на миллионе,рост N/плотности/конкуренции;
фиксированные limits ограничивают ответы/RAM. Полные экспорты O(N);
snapshots и positions испытываются отдельно. Второй backend не строить.

[x] Ограниченная snapshot/API приёмка6.1–6.3 (2026-11-17):100k/1млн,
конкуренция1/4/16,18перезапусков,288384timed requests,два300s окна.
Лимиты/пагинация/revision/publication проверены. Исправлены filtered304 bypass,
frontend stale-cache/large-family cards,повторная сборка одинаковых cold pages
и повторный поиск (общий прежний8MiB cache,ключ с ревизией).
Прежние diagnostic p95 failures — в отчёте; новый max239.0ms≤500ms,
это не принятый SLA. Backend coverage/frontend tests/build/production+test
Docker/Chrome прошли. Новые substring queries — O(N); общий этап6
и массовый physical streaming открыты. [Отчёт](docs/reports/api_load_report.json).

## 7. Воспроизводимость `[~]`

- [~] 7.1 Import provenance/hashes/versions есть; общий lock источников открыт.
- [~] 7.2 Offline/published SQLite,pinned bootstrap+сохранение patches приняты;
  общая source/UI-lock схема открыта; получение данных не их эпоха.
- [x] 7.3 Schema/validation/backward compatibility.
- [x] 7.4 Backend/frontend/HTTP/numeric/Chrome regressions.
- [x] 7.5 package-lock/npm ci.
- [x] 7.6 CI coverage/build (backend≥95%,sectors100%); remote result подтверждать отдельно.
- [x] 7.7 Playwright stack3471/stack100k по фактическому health.

## 8. Полёт и непрерывный масштаб `[ ]`

- [~] 8.1 Ограниченный6DoF/selection/refocus на5centers/synthetic принят.
- [~] 8.2 Float64 origin/rebase/log depth минимум принят; галактический диапазон открыт.
- [~] 8.3 Угловой переход маркер↔диск без разрыва кадра проверен для штатной
  сцены. Повторный замер изолированного диска дал погрешность до 0,55 CSS px
  при допуске 1. При движении камеры p95 на Metal до 16,8 мс, в SwiftShader
  два сценария вышли за 80 мс. [Приёмка](docs/reports/planet_visuals_acceptance.json)
- [ ] 8.4 Surface/terrain/normal maps/landing/horizon.
- [~] 8.5 Основные кольца Сатурна A/B/C и деление Кассини в физической сцене.
  Атмосферы, тени, затмения и остальные кольца открыты.
- [~] 8.6 Flight hints/speed/input isolation готовы; полный contextual UI/autocomplete открыт.
- [ ] 8.7 Аппаратные60+fps/1080p,S-100k.
- [ ] 8.8 Screenshot regressions ключевых сценариев.

## 9. Публичный деплой `[ ]`

Дата/масштаб не заданы. SQLite исходно; PostgreSQL по измеренной потребности.
Источники обновляет отдельный процесс; startup научные данные не скачивает.
9.1 TLS/VPS/domain;9.2 backend закрыт,наружу80/443;9.3 security/rate/body limits;
9.4 logs/metrics/alerts;9.5 zero-downtime update+rollback;9.6 backups DB/config;
9.7 tagged images CI/CD;9.8 restore DB/config/scientific versions на отдельном
окружении с согласованными периодичностью/допустимой потерей;9.9 separate
health/readiness,migration/data+app rollback/отказы зависимостей;9.10 pinned BSP/
resources и source freshness/import/solver/workers/disk/backup metrics.
Локальные SQLite backup/restore приняты; эксплуатационная фаза открыта.

## 10. Физическая достоверность `[~]`

- [~] 10.0 `visuals/1` в SQLite задаёт форму, размер, ориентацию, карту
  и фотометрию с отдельными источниками и `null` для пробелов. Элементы и
  эпохи других орбитальных моделей остаются открыты.
- [~] 10.0.1 Дисковый реестр публикует идентичности, алиасы, связи, SPK-модели,
  визуальные данные и покрытие. Добавление тела проверено без изменений
  scene/solver. Расширение источников и форматов открыто.
- [~] 10.1 UTC/TDB,pause/reverse/same-date return5centers приняты; общая ориентация,
  legacy time-state и ±100лет открыты. Состояние — функция времени без накопления.
- [~] 10.2 59 моделей IAU PCK с периодическими членами проверены по CSPICE
  на действующем интервале TDB. Поворот Земли на шести кадрах, включая
  возврат к дате, отдельно сверён с CSPICE. Высокоточные модели вращения
  Земли и Луны и абсолютная точность положения деталей карт остаются открыты.
- [ ] 10.3 Kepler/elements+rates/full phase/orientation/epoch,body-center/barycenter,
  lunar node precession. Неполное экзопланетное решение не requested-time position.
- [~] 10.4 Приняты 463 центра по DE440s и планетным SPK и четыре малых тела
  по Horizons SPK type 21. Для двух спутников Сатурна остаются пробелы.
  [Солнечные регрессии](docs/reports/solar_system_verified_publication.json) ·
  [Пилот CSPICE](docs/reports/pilot_ephemerides.json)
- [~] 10.5 Float64/floating origin/linear transforms5centers приняты; массовая
  hierarchy/LOD открыта. Проекции сохраняют направления из одной точки наблюдения.
- [~] 10.6 39 записей фотометрии, ламбертова фаза и освещение от Солнца того
  же кадра. Экспозиция зависит от положения наблюдателя. Измеренные фазовые
  кривые и абсолютная фотометрия открыты.
- [ ] 10.7 Shadow/eclipse/transit geometry, после отдельного расширения UTC.
- [~] 10.8 Штатная сцена читает 14 карт с SHA‑256 из отдельного RustFS во
  внутренней сети Compose. Доступен настраиваемый URL чтения S3/CDN.
  Отдельный remote-образ загружает SPK и неизменяемые SQLite в проверяемый
  временный кэш. Remote-образ проверен через HTTP-зеркало.
  Публичный origin, расширение до 30–50 тел и калиброванное альбедо
  остаются открыты. В RustFS опубликована карта Земли NASA Blue Marble
  в WGS 84. Геопривязка проверена по 18 опорным участкам береговой линии,
  а UV и экранные положения проверены в Chrome. Абсолютная погрешность
  всей карты остаётся неизвестной. [Поставка](docs/PLANET_VISUALS.md)
- [~] 10.9 100Horizons vectors/numeric/HTTP/Chrome5centers приняты;
  orientation/events/other-source validation и прозрачная accuracy открыты.

Будущая приёмка (не выполнена): Horizons planets≤1″/Moon≤5″ на1900–2100,
20дат/согласованный observer; meridians Earth/Mars/Jupiter≤0.5° на2026-10-31;
retrograde Venus/Uranus, lunar synchronous/±7.9°libration,node18.6y/inclination5.145°;
Mercury/Pluto eccentricity0.206/0.249,датированный Earth–Moon barycenter;
±100лет→та же дата без дрейфа;Venus phase≤1° на2026-10-31;
eclipse2027-08-02/Mercury transit2032-11-13 после time extension;
100stars colorΔT≤200K;идеализированная BH photon sphere1.5r_s/shadow2.6r_s;
offline resources и отсутствие random physics. Допуски не равны абсолютной точности DE440.

Positions/1 geometric `NONE`; observable LT/aberration/light deflection требуют
отдельного контракта, не объявляются невидимыми. Координатный минимум4/10.0/10.5
предшествует новым моделям;10.6–10.8 согласуются с8.4/8.5. N-body/столкновения/
приливы/тектоника и прочая relativistic physics вне текущего объёма.
