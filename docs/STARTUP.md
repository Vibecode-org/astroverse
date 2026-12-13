# SQLite: запуск и восстановление

`docker compose up --build -d` открывает рабочую SQLite (`DiskCatalog`)
без сети, seed и `objects.json`.

## Хранение эфемерид

У офлайн-сборки есть два источника BSP. По умолчанию Docker берёт файлы
из `data/ephemeris`. Если нужны только контейнеры, можно оставить в рабочем
дереве 19 указателей Git LFS, а в локальном кэше — одну копию больших файлов.
Для обычного клона с каталогом `.git/lfs/objects` задайте в корневом `.env`
`ASTROVERSE_LFS_OBJECTS=.git/lfs/objects`. Передавайте только каталог объектов,
поскольку Docker получает его как дополнительный контекст сборки.

```bash
git lfs fetch origin HEAD              # при отсутствии объектов в кэше
python3 deploy/kernels.py compact      # Python 3.11+, из корня проекта
docker compose up --build -d --wait
```

Скрипт сверяет размер и SHA-256 исходника и резервной копии с указателем
из индекса Git до замены файлов. Изменённый BSP или неполный кэш останавливает
операцию. Сборка восстанавливает файлы внутри образов физики и тестов.
После обновления ветки используйте `git lfs fetch origin HEAD` для новых объектов.
Для запуска физических расчётов напрямую из Python верните файлы командой
`git lfs checkout`. Базовый DE440s, малые тела и научные эталоны остаются
в поставке. При сборке из кэша не удаляйте объекты Git LFS.

Если есть опубликованный [релиз SQLite и SPK](PLANET_VISUALS.md#отдельный-релиз-sqlite-и-spk),
можно клонировать с `GIT_LFS_SKIP_SMUDGE=1` и запустить удалённый режим.
Он хранит проверенные файлы в контейнерах. Для первого запуска нужен доступ к хранилищу.

## Жизненный цикл и поставка

Рабочий том `catalog-runtime` сохранён для совместимости с существующими установками.
Сервис `backend` открывает `/app/data/runtime/catalog.sqlite`. Сервис `physics`
обслуживает отдельную SQLite в `/app/data/runtime/physical`. Каждый процесс
проверяет свою публикацию при запуске. При явном импорте физический writer
может читать карточки из каталога для проверки `card_id`.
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
запуске `physics` устанавливает её в `/app/data/runtime/physical` в том же
именованном томе. Перезапуск и новый образ сохраняют активную пользовательскую
публикацию. `catalog.sqlite` и физический комплект обновляются независимо.
`ASTROVERSE_PHYSICAL_PATH` задаёт путь к комплекту внутри контейнера.
Закреплённый remote-режим и явно указанный старый временной индекс сохраняют
свой путь поставки.

Подготовьте `/tmp/ceres-candidate` по инструкции к SPK Цереры. В ней
закреплено решение JPL#48. [Подготовка кандидата](../data/ephemeris/README.md#horizons-small-body-kernels)

В новой записи укажите подтверждённые NAIF/MPC, родителя, алиасы, цепочку SPK
и интервалы покрытия. Неизвестные значения сохраняются как `null`. Записи
вне манифеста сохраняются. Чтобы убрать модель и сохранить карточку с
подтверждёнными идентификаторами, задайте `model: null`, `body.model_id: null`,
пустой `coverage` и опустите `chain`.

Указывайте `card_id` только для проверенной связи. Writer разрешает
каноническое тело по подтверждённым идентификаторам и проверяет существование
карточки в выбранной SQLite. Он читает согласованный снимок через тот же
reader, что и API, с учётом зафиксированных изменений в WAL. Связь из
[проверенной таблицы малых тел](../data/ephemeris/pilot-card-identities.json) допустима, если поля идентичности и
происхождения в карточке совпадают с закреплённой поставкой.
Альтернативное доказательство даёт числовой
NAIF-идентификатор с совпадающим ID или подтверждённый MPC-номер пилотного
тела с provenance импорта SBDB. Например, `ceres` и `1_ceres` связываются
с одним центром Цереры.
Если проверенной карточки нет, укажите `card_id: null`. Неизвестная, чужая
или неоднозначная связь отклоняет весь импорт до переключения `CURRENT`.

```bash
docker compose run --rm --no-deps -w /app physics \
  python -m data.physical_publication verify
docker compose run --rm --no-deps -w /app \
  -v /tmp/ceres-candidate:/candidate:ro physics \
  python -m data.physical_publication publish --import /candidate/manifest.json \
  --expect-revision "$previous_revision"
docker compose restart physics
docker compose run --rm --no-deps -w /app physics \
  python -m data.physical_publication verify
```

`previous_revision` берётся из поля `registry_revision` первого `verify`.
Для воспроизведения импорта с нуля нужны backend-зависимости и пустой
каталог. Все четыре манифеста и закреплённые ресурсы входят в образ.
Для обновления тома с 467 центрами достаточно последнего импорта
с `--expect-revision` по схеме выше.

```bash
python -m data.real_temporal build /tmp/solar-baseline.sqlite
python -m data.physical_publication --root /tmp/physical-replay publish \
  --baseline /tmp/solar-baseline.sqlite --import data/ephemeris/pilot.json
python -m data.physical_publication --root /tmp/physical-replay publish \
  --import data/ephemeris/pilot-add-hygiea.json
python -m data.physical_publication --root /tmp/physical-replay publish \
  --import data/ephemeris/pilot-update-ceres.json
python -m data.physical_publication --root /tmp/physical-replay publish \
  --import data/ephemeris/pilot-add-belt.json
```

Повтор последнего вызова сообщает `changed: false`. Для нового тела
передайте его подготовленный манифест в `publish --import`.
`install --bootstrap /path` устанавливает сразу готовый комплект.
Сборка production-образа проверяет этот комплект и включает его в поставку CI.

Под блокировкой writer проверяет БД и SPK, выполняет fsync, атомарно заменяет
`CURRENT` и синхронизирует каталог. Сбой до замены сохраняет активную ревизию.
Резервная копия включает каталог `physical`, базовые BSP образа и версию
приложения. [Комплект ревизии и открытые readers](PHYSICAL_STREAMING.md#публикация-и-кадр)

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
docker compose stop backend physics frontend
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
Храните копию до проверки. Если остался только JSON, явно подготовьте
кандидат. [Команда подготовки SQLite](SECTORS.md#подготовка-и-публикация)

Обновления/лимиты — [SECTORS](SECTORS.md). Проверки, замеры и acceptance-команды —
[TEST_COVERAGE](TEST_COVERAGE.md), [tests/README](../tests/README.md).
