# SQLite: запуск и восстановление

`docker compose up --build -d` открывает рабочую SQLite (`DiskCatalog`)
без сети, seed и `objects.json`.

## Жизненный цикл и поставка

Default: `/app/data/runtime/catalog.sqlite`, named volume `catalog-runtime`.
Пустой volume получает проверенную поставку; существующая БД сохраняется
при restart/recreate/новом образе. `down` сохраняет volume; его удаление теряет patches.

`offline` — default; `published` требует существующий `ASTROVERSE_SECTOR_PATH`.
Отсутствующий явно заданный путь, повреждение/несовместимость и режимы
`online/existing` дают ошибку без fallback. `ASTROVERSE_CATALOG_PATH` —
JSON tooling, рабочую БД не обновляет.

Docker без JSON-каталога проверяет готовые `data/bootstrap/catalog.sqlite`,
`.manifest.json`, `.sha256`, `release.json` из репозитория.
Pinned release фиксирует SHA исходного fixture и SQLite, semantic revision,
3471 карточку, schema2, `streaming/1`, `incremental_schema=1`, coordinates.
Доверие к образу/репозиторию, не цифровая подпись.

Воспроизводимость (тестовое окружение Python3.12/SQLite3.46.1):

```bash
make test-build
make unit ARGS='run --rm unit python -m data.bootstrap_catalog prepare data/catalog_seed.json /tmp/catalog.sqlite'
```

`prepare`: проверка закреплённого fixture и точных байтов; смена release требует review.
Тёплый startup выполняет один полный integrity/FK check; холодный также
проверяет поставку и копию. Это O(N), без нормализации карточек.

## Публикация физических моделей

Штатный образ содержит проверенную поставку `data/physical`. При первом
запуске backend устанавливает её в `/app/data/runtime/physical` в том же
именованном томе. Перезапуск и новый образ сохраняют активную пользовательскую
публикацию. `catalog.sqlite` и физический комплект обновляются независимо.
`ASTROVERSE_PHYSICAL_PATH` задаёт путь к комплекту внутри контейнера.
Закреплённый remote-режим и явно указанный старый временной индекс сохраняют
свой путь поставки.

Отдельная команда получает SPK по проверенной записи источника. Пример
обновления актива Цереры с сохранением номера орбитального решения JPL:

```bash
python -m tests.prepare_horizons_spk --template data/ephemeris/pilot.json \
  --body ceres --start 1999-01-01 --stop 2032-01-01 \
  --output /tmp/ceres-candidate --expect-solution 'Horizons_SPK:JPL#48'
```

В шаблоне новой записи указываются подтверждённые NAIF/MPC, родитель, алиасы,
цепочка SPK и интервалы покрытия. Установленный образ включает локальные
кандидаты `pilot.json`, `pilot-add-hygiea.json` и `pilot-update-ceres.json`
для воспроизведения без сети. Подготовка неизвестного значения сохраняет
`null`. Отсутствующие записи не меняются. Убрать модель выбранного тела
можно явной записью с `model: null`, `body.model_id: null`, пустым coverage
и без `chain`. Карточка и подтверждённые идентификаторы сохраняются.

Указывайте `card_id` только для проверенной связи. Writer разрешает
каноническое тело по подтверждённым идентификаторам и проверяет существование
карточки в выбранной SQLite. Он читает согласованный снимок через тот же
reader, что и API, с учётом зафиксированных изменений в WAL. Связь из
проверенной таблицы соответствий допустима, если поля идентичности и
происхождения в карточке совпадают с закреплённой поставкой.
Альтернативное доказательство даёт числовой
NAIF-идентификатор с совпадающим ID или подтверждённый MPC-номер пилотного
тела с provenance импорта SBDB. Например, `ceres` и `1_ceres` связываются
с одним центром Цереры.
Если проверенной карточки нет, укажите `card_id: null`. Неизвестная, чужая
или неоднозначная связь отклоняет весь импорт до переключения `CURRENT`.

```bash
docker compose run --rm --no-deps -w /app backend \
  python -m data.physical_publication verify
docker compose run --rm --no-deps -w /app \
  -v /tmp/ceres-candidate:/candidate:ro backend \
  python -m data.physical_publication publish --import /candidate/manifest.json \
  --expect-revision "$previous_revision"
docker compose restart backend
docker compose run --rm --no-deps -w /app backend \
  python -m data.physical_publication verify
```

`previous_revision` берётся из поля `registry_revision` первого `verify`.
В изолированном окружении с backend-зависимостями и закреплёнными ресурсами
воспроизведите первую публикацию, добавление Гигеи и обновление Цереры:

```bash
python -m data.real_temporal build /tmp/solar-baseline.sqlite
python -m data.physical_publication --root /tmp/physical-replay publish \
  --baseline /tmp/solar-baseline.sqlite --import data/ephemeris/pilot.json
python -m data.physical_publication --root /tmp/physical-replay publish \
  --import data/ephemeris/pilot-add-hygiea.json
python -m data.physical_publication --root /tmp/physical-replay publish \
  --import data/ephemeris/pilot-update-ceres.json
```

Повтор последнего вызова сообщает `changed: false`. Для нового тела
передайте его подготовленный манифест в `publish --import`.
`install --bootstrap /path` устанавливает сразу готовый комплект.
Сборка production-образа проверяет этот комплект и включает его в поставку CI.

Writer под блокировкой проверяет БД и SPK, выполняет fsync и атомарно заменяет
`CURRENT`. Сбой до замены сохраняет активную ревизию. Успешное завершение
после замены требует fsync каталога. Старые файлы и ресурсы остаются на диске
для текущих читателей. Для резервного копирования сохраняйте каталог
`physical`, базовые BSP образа и версию приложения. [Комплект ревизии](PHYSICAL_STREAMING.md)

## Backup и restore рабочей публикации

Весь bundle хранить вне рабочего volume; backups доступен container uid10001.
Имя bundle — новое.

```bash
docker compose run --rm --no-deps -w /app -v "$PWD/backups:/backups" backend \
  python -m data.catalog_backup backup /app/data/runtime/catalog.sqlite /backups/working-01
docker compose run --rm --no-deps -w /app -v "$PWD/backups:/backups:ro" backend \
  python -m data.catalog_backup restore /backups/working-01 /app/data/runtime/catalog.sqlite --replace
```

Без `--replace` target должен отсутствовать; восстановить до запуска API.
Bundle: побайтная SQLite и `manifest.json` (`astroverse-backup/1`, ≤1MiB)
с checksum, compatibility и полной metadata. Порядок, null, revisions, manifests, patches
и v1/v2 сохраняются.
Внешние BSP/модели/конфиги и версию приложения сохранять отдельно.

Backup фиксирует ревизию под общим writer lock. Restore проверяет хеш,
совместимость, metadata и SQLite integrity/FK до fsync и атомарной замены.
Проверки, копирование и хеширование — O(N). Требуется место для кандидата
и прежней БД, пока открыты её readers. Учитывайте условия
[публикации SQLite](SECTORS.md#подготовка-и-публикация).

## Переход прежней установки

До recreate остановить API/writers, сохранить последнюю SQLite старого
контейнера (`objects.runtime.sqlite` либо фактический `ASTROVERSE_SECTOR_PATH`):

```bash
docker compose stop backend frontend
docker compose cp backend:/app/data/objects.runtime.sqlite ./data/previous.runtime.sqlite
docker compose build backend
docker compose run --rm --no-deps -w /app \
  -v "$PWD/data/previous.runtime.sqlite:/tmp/previous.sqlite:ro" backend \
  python -m data.bootstrap_catalog migrate /tmp/previous.sqlite /app/data/runtime/catalog.sqlite
```

`migrate` требует пустой target и совместимую standalone DELETE-journal БД;
проверяет копию до atomic rename; байты и исходник сохраняются. Удалённый слой
контейнера восстановить нельзя. Перед запуском убрать старый путь из `.env` /overrides;
выбрать `offline` либо `published` с новым persistent path.
Копию хранить до проверки. Если остался только JSON —
явно подготовить кандидат: `python -m backend.prepare_runtime SOURCE TARGET`;
startup его не ищет, несовместимую schema не перестраивает.

Обновления/лимиты — [SECTORS](SECTORS.md). Проверки, замеры и acceptance-команды —
[TEST_COVERAGE](TEST_COVERAGE.md), [tests/README](../tests/README.md).
