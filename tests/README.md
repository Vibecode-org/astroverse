# Проверки Astroverse

Результаты — [TEST_COVERAGE](../docs/TEST_COVERAGE.md). Обычный compose — : 5173;
тестовые сервисы — [docker/compose.yml](docker/compose.yml).
`make` показывает команды. Требуются Docker Compose v2 и Make.

## Основные команды

```bash
python3 tests/check_gateway.py  # nginx, обе службы, ETag и распаковка gzip на :5173
make test                      # build + все backend unittest
make coverage                  # branches ≥95%, sectors 100%
make unit ARGS='run --rm unit python -m unittest tests.test_catalog_backup -v'
# Из frontend/: npm ci; npm run test:coverage; npm run build
```

Unit-контейнер читает fixtures из тестового образа и запускается без рабочего
тома. `unittest` не собирает `smoke_*.py`. Для runtime one-offs используйте `-w /app` и команду без `uvicorn`.
[Пороги CI](../docs/TEST_COVERAGE.md)

## Тестовые сцены

```bash
make scene SCENE=sectors        # 32×64 HTTP fixture
make scene SCENE=s100k          # 100×1000 physical synthetic
make scene SCENE=legacy         # подготовит отдельную legacy SQLite100k
make scene-down                # остановить сцену, сохранить test volumes
```

Сцена на http://localhost:5174, порт задаёт `ASTROVERSE_TEST_PORT`. `SCENE`
меняет активный тестовый сценарий, `scene-down` сохраняет тестовые тома.
Проекты `astroverse-tests`, `astroverse-scene` и `astroverse-acceptance`
изолированы от обычного :5173.

## Chrome / HTTP / численные проверки

Нужны системный Chrome и Chrome DevTools MCP. Для штатной физической сцены
используйте [проверки постраничного реестра](#disk-physical-registry).

```bash
python3 tests/browser_mcp.py --catalog 3471 --report /tmp/astroverse-legacy.json
python3 tests/browser_depth_mcp.py --report /tmp/astroverse-depth.json
```

`browser_physical_mcp.py`, `browser_navigation_mcp.py` и
`browser_stellar_sky_mcp.py` ожидают прежний обзор с фиксированным числом
центров. Дополнительные сценарии:

| Runner | Что проверяет |
|---|---|
| `browser_lod_mcp.py` | Picking, Retina, hysteresis |
| `browser_positions_recovery_mcp.py` | 409 и восстановление после ошибок |
| `browser_latency_mcp.py` | Now и jitter |
| `browser_time_bounds_mcp.py` | Границы UTC |
| `browser_navigation_regions_mcp.py` | Переход Земля → Меркурий |
| `browser_navigation_views_mcp.py` | Мобильные кнопки, задержанный кадр и полёт из обзора. Для изолированного Compose передайте `--url http://localhost:5174 --report /tmp/astroverse-navigation.json` |
| `browser_sectors_mcp.py` | Snapshot-сцена после `make scene SCENE=sectors` |

```bash
make scene SCENE=s100k
python3 tests/browser_s100k_mcp.py --report /tmp/astroverse-s100k-functional.json
python3 tests/browser_s100k_mcp.py --rebase-only --report /tmp/astroverse-rebase.json
python3 tests/browser_s100k_dynamic_mcp.py --hardware --seconds 5 --cycles 12 --report /tmp/astroverse-dynamic.json
python3 tests/report_s100k_dynamic.py /tmp/astroverse-dynamic.json
make scene-down
```

Замеряйте без параллельных сборок и сверяйте renderer. SwiftShader проверяет
функциональность. Headless RAF и CPU submission не измеряют GPU fence, вывод
на монитор или память драйвера. Полные scans выполняются вне timing windows.
Для PASS нужны завершённый прогон и выполненные [бюджеты](../docs/S100K.md).

`chrome_hold.mjs` удерживает клавиши и drag через CDP. При обновлении React
проверьте probes. Считайте renderer/resources/listeners. Для legacy baseline
дождитесь CDN loads/errors и GPU-прогрева всех масштабов. Скриншоты и логи
пишите во временный каталог.

Legacy Playwright: system Chrome, playwright/pytest во временном venv. `SMOKE_URL=http://localhost:5174 python -m pytest tests/browser_smoke/ -m stack100k -v`
проверяет isolated legacy; без переменной — : 5173/stack3471.
Markers сверяют health count; `SMOKE_HEADED=1` — headed Chrome.

## Offline startup и backup/restore acceptance

```bash
make acceptance-up             # seed-free runtime, network:none, отдельный test volume
make acceptance ARGS='exec runtime python /app/check_delivery_container.py --patch --save /backups/working.json'
make acceptance ARGS='exec runtime python -m data.catalog_backup backup /app/data/runtime/catalog.sqlite /backups/working-backup'
# Удаляется ТОЛЬКО volume фиксированного isolated проекта astroverse-acceptance:
make acceptance ARGS='down --volumes'
make acceptance ARGS='run --rm runtime python -m data.catalog_backup restore /backups/working-backup /app/data/runtime/catalog.sqlite'
make acceptance-up
make acceptance ARGS='exec runtime python /app/check_delivery_container.py --expect /backups/working.json'
make acceptance-down
```

`/backups` вне volume: host `ASTROVERSE_BACKUP_DIR`, default
`/tmp/astroverse-acceptance`. Каждый прогон — новый writable uid10001
каталог/bundle; existing backup не перезаписывается. `make acceptance-up`
создаёт каталог без изменения существующих прав. Здесь только synthetic patch.
Проверяются DB bytes, порядок/cards/metadata, 9 API responses, ETag, 5 DE440s центров.

Restart/recreate: повторить compare после `restart runtime` и
`up -d --force-recreate --wait`. Иной готовый runtime image:
`ASTROVERSE_DELIVERY_IMAGE=TAG make acceptance ARGS='up -d --force-recreate --wait'`;
Требуется другая pinned bootstrap (helper `tests.prepare_delivery_variant`)
с сохранением рабочей БД. Отдельный startup probe
`/app/check_startup_container.py patch|verify` — на свежем isolated volume
вместо delivery patch.
Операционные backup/restore/migration — [STARTUP](../docs/STARTUP.md).

## Benchmarks и fixtures

```bash
make unit ARGS='run --rm unit python -m tests.benchmark_backup --count 100000'
make unit ARGS='run --rm unit python -m tests.benchmark_incremental --count 1000000'
python3 -m tests.benchmark_incremental --assess docs/reports/incremental_budget_report.json
python3 tests/report_s100k_dynamic.py docs/reports/s100k_report.json
```

Каждый размер — свежий процесс; вывод/temporary данные вне repo. Entry points:
`tests.benchmark_startup` (readiness/peak/API RSS), `tests.benchmark_import`
(SBDB fixture/importer/API отдельно), `tests.benchmark_streaming`,
`tests.benchmark_backend`, `tests.benchmark_registry`,
`tests/benchmark_{hierarchy,physical_lod,sector_manager}.mjs`; параметры — `--help`/docstring.
Copy/hash/integrity/legacy O(N) — отдельно; sampled disk может пропустить
пик/unlinked files, SQLite integrity RSS не означает полный Python list.
Incremental `--baseline` годится только для pre-sprint writer4fe4263.

Сохранять `tests/fixtures/` (100 Horizons vectors, binary Python↔JS, hierarchy,
UTC leap support, SBDB units), BSP, lockfiles и test sources. `sector_provider`,
`s100k_provider`, `sbdb_fixture`, `import_http` нужны регрессиям, в runtime не входят.
Отчёты — [docs/reports](../docs/reports), с датой/версией/методом/ограничениями;
raw logs/screenshots/coverage не коммитить.

## SQLite/API 6.1–6.3 load acceptance

```bash
mkdir -p -m 777 /tmp/astroverse-api-load
make load                      # nonzero retains report on diagnostic budget failure
make load-verify               # untimed content oracles, same regenerated checksums
# Compact report: /tmp/astroverse-api-load/api_load_report.json
# Short diagnostic only (not acceptance):
make load LOAD_ARGS='--counts 15000 --concurrency 1 --repeats 1 --requests 8 --sustained-seconds 1'
```

Unit-образ запускает backend на временной SQLite. Матрица: 100k/1 млн,
конкуренция 1/4/16, search/card/nearby/page/locate, пустая, разреженная и плотная
выдача, большие семейства и пагинация. Cold означает новый backend с пустым
cache приложения при обычном OS page cache. Warm следует за пробным проходом.

Диагностические пороги: p95 ≤500 мс, p99 ≤1500 мс, max ≤10 с, RSS worker
≤512 MiB, разброс RSS во второй половине окна ≤32 MiB, readiness ≤60 с,
fixture ≤300 с, writer ≤180 с. При concurrency 16 измеряется отдельное окно
300 с для каждого размера. Учитывайте RSS driver/fixture отдельно и выделяйте
O(N) copy/hash/integrity/full exports. [Матрица, версии и измерения](../docs/reports/api_load_report.json)

`load-verify` пересоздаёт fixture с тем же SHA/revision, добавляет независимые
oracles для содержимого ответов и отдельно измеряет 32 последовательных
некэшированных запроса. Concurrent cache fills и eviction проверяются unit.
Контракт и лимиты — в [SECTORS](../docs/SECTORS.md). Этот прогон покрывает
snapshot/catalog API.

## Temporal physical streaming slice

Для воспроизведения проверок прежней солнечной публикации с 463 центрами
на стеке с явно закреплённым legacy temporal DB запустите из корня проекта:

```bash
python3 -m tests.verify_solar_publication --omit-id moon-s-2005-s-1 moon-s-2009-s-1 --report /tmp/solar-http.json
python3 tests/browser_solar_publication_mcp.py --receipt /tmp/solar-http.json --report /tmp/solar-chrome.json
python3 tests/browser_real_temporal_mcp.py --expanded --samples 6 --repeats 1 --diagnostics --report /tmp/solar-timing.json
```

HTTP сверяет все ID, родительские связи, координаты и общий кадр. Chrome
проверяет восемь планетных систем. С `spiceypy==8.4.0` доступны
`python -m tests.verify_solar_candidate_sweep` (те же исключения и `--report`),
а также `tests.verify_solar_vectors` для CSPICE, Horizons и швов.
[Версии и допуски](../docs/reports/solar_system_verified_publication.json)

Для synthetic affine 100k/1 млн используется тот же временной отбор с
консервативными границами. [Контракт](../docs/PHYSICAL_STREAMING.md) ·
[Замеры](../docs/reports/physical_streaming_report.json)

```bash
make temporal                  # 100k/1M; 3 fresh processes each; 180s final window
# Optional short diagnostic, not acceptance:
make temporal TEMPORAL_ARGS='--counts 100000 --repeats 1 --requests 8 --seconds 0'
# Build the actual production manager/layer WebGL harness outside the repo:
frontend/node_modules/.bin/esbuild tests/benchmark_temporal_streaming.mjs --bundle --format=iife --outfile=/tmp/astroverse-temporal/temporal-harness.js
make scene SCENE=temporal      # isolated :5174; existing ordinary :5173 retained
python3 tests/browser_temporal_mcp.py --count 100000 --seconds 120 --report /tmp/astroverse-temporal/browser-100000.json
ASTROVERSE_TEMPORAL_COUNT=1000000 make scene SCENE=temporal
python3 tests/browser_temporal_mcp.py --count 1000000 --seconds 120 --report /tmp/astroverse-temporal/browser-1000000.json
python3 -m tests.benchmark_temporal_streaming --directory /tmp/astroverse-temporal --merge-browser /tmp/astroverse-temporal/browser-100000.json /tmp/astroverse-temporal/browser-1000000.json
make scene-down
```

Для браузерного harness установите зависимости через `npm ci` во `frontend/`.
`ASTROVERSE_TEMPORAL_DIR` задаёт общий путь к fixture, harness и отчётам
(по умолчанию `/tmp/astroverse-temporal`). Это отдельный тестовый mount.
Dense broad phase с >16 кандидатами возвращает 413 до точной фильтрации.

Раздельно замеряются генерация, integrity/fsync, публикация, readiness,
API, decode, apply, LOD/submission и RAF. Browser harness проверяет
manager→API→Float64→WebGL по affine oracle в трёх циклах ресурсов.
Cold outliers сохраняются вместе с распределениями устойчивой фазы.
Численные регрессии — `tests.test_positions` и `tests.test_temporal_physics`.

## Disk physical registry

Передайте URL работающего frontend. Для проверки всех 469 центров
используйте [HTTP-команду с манифестами](#стабилизация-api-и-откат-физического-реестра).
[Команды публикации](../docs/STARTUP.md#публикация-физических-моделей)

```bash
python3 -m tests.benchmark_disk_temporal build /tmp/physical-100k.sqlite --count 100000
python3 -m tests.benchmark_disk_temporal query /tmp/physical-100k.sqlite
python3 -m tests.benchmark_disk_temporal build /tmp/physical-1m.sqlite --count 1000000
python3 -m tests.benchmark_disk_temporal query /tmp/physical-1m.sqlite
python3 tests/browser_physical_registry_mcp.py --base http://localhost:5173 \
  --body ceres --body pallas --body juno --body vesta --body astraea --body hygiea --report /tmp/pilot-chrome.json
python3 -m tests.verify_pilot_ephemerides data/ephemeris/pilot.json \
  data/ephemeris/pilot-add-hygiea.json data/ephemeris/pilot-update-ceres.json \
  data/ephemeris/pilot-add-belt.json --publication data/physical \
  --base http://localhost:5173 --report /tmp/pilot-cspice.json
```

The CSPICE oracle requires `spiceypy==8.4.0` in addition to backend dependencies.
The synthetic benchmark measures SQLite selection and affine evaluations
locally and records cold-connection page cache misses when the SQLite CLI
is available. HTTP response limits are checked separately.

### Переход с 467 на 469 центров

Для точного повтора сохранены прежний [CURRENT](fixtures/physical-before-belt.json)
и SQLite в `data/physical/revisions`. В одноразовом контейнере первый импорт
должен дать `changed: true`, второй — `false`. Сверьте хеш в имени SQLite
с `database_sha256` в [поставке](../data/physical/CURRENT). Сборка с нуля
может изменить порядок идентификаторов в поисковой строке старых записей
и хеш реестра.

```bash
docker compose -f docker-compose.yml -p av104-belt-release build physics
docker compose -f docker-compose.yml -p av104-belt-release run --rm --no-deps -T -w /app \
  -v "$PWD/tests/fixtures/physical-before-belt.json:/app/data/physical/CURRENT:ro" physics sh -ec '
  python -m data.physical_publication --root /tmp/replay install
  python -m data.physical_publication --root /tmp/replay publish --import data/ephemeris/pilot-add-belt.json
  python -m data.physical_publication --root /tmp/replay publish --import data/ephemeris/pilot-add-belt.json
  python -m data.physical_publication --root /tmp/replay verify
'
```

Для HTTP-сравнения используйте отдельный QA-том с прежней публикацией.
Запустите команду `verify_solar_publication` ниже без `pilot-add-belt.json`,
с `--expected-sectors 19 --report /tmp/solar-before.json`. После
[импорта](../docs/STARTUP.md#публикация-физических-моделей) повторите полную
команду с `--compare-report /tmp/solar-before.json`. Она использует тот же
момент Now, сравнивает все прежние XYZ и проверяет переход 16 → 17 по
огибающим. После 413 область разбивается на восемь частей до полного отбора.

## Стабилизация API и откат физического реестра

Используйте отдельный Compose-проект `astroverse-stabilization` на loopback
`:5174`. Сначала освободите порт, если на нём запущена тестовая сцена. Скрипт
отката переключает `CURRENT` только в этом проекте и восстанавливает исходную
ревизию при выходе. Ему нужны установленные Chrome и `chrome-devtools-mcp`.

```bash
mkdir -p /tmp/astroverse-stabilization
ASTROVERSE_BIND=127.0.0.1 ASTROVERSE_PORT=5174 \
  docker compose -p astroverse-stabilization up --build -d --wait
python3 -m tests.verify_solar_publication --base http://127.0.0.1:5174 \
  --registry-extension --omit-id moon-s-2005-s-1 moon-s-2009-s-1 \
  --pilot-manifest data/ephemeris/pilot.json \
  --pilot-manifest data/ephemeris/pilot-add-hygiea.json \
  --pilot-manifest data/ephemeris/pilot-add-belt.json \
  --expected-sectors 21 --report /tmp/astroverse-stabilization/solar-http.json
python3 tests/browser_physical_registry_mcp.py --base http://127.0.0.1:5174 \
  --body ceres --body pallas --body juno --body vesta --body astraea --body hygiea \
  --report /tmp/astroverse-stabilization/chrome-registry.json
python3 tests/browser_physical_rollback_mcp.py \
  --report /tmp/astroverse-stabilization/chrome-rollback.json
docker compose -p astroverse-stabilization down --volumes
```

HTTP обходит все страницы и проверяет 469 центров в 21 секторе на восьми
датах. Chrome дважды выполняет A → B → A с задержанными ответами реестра и
поиска и сверяет XYZ с отдельным запросом `positions/1`.

```bash
make coverage
make unit ARGS='run --rm unit python -m tests.check_live_ephemeris_http --report /tmp/live-http.json'
make unit ARGS='run --rm unit python -m unittest -v tests.test_positions'
(cd frontend && npm run test:coverage && npm run build)
```

Legacy HTTP поднимает Uvicorn и fake Horizons на случайных loopback-портах
одного контейнера. Он проверяет общий refresh, разрыв TCP, позднее завершение,
отказ upstream и доступность API. Отчёт печатается в stdout.

## Baseline DE440s temporal envelopes

Legacy-индекс — `data/runtime/temporal.sqlite`. Для восстановления соберите
и проверьте новый файл, задайте его путь внутри physics через
`ASTROVERSE_REAL_TEMPORAL_PATH` и пересоздайте physics.

```bash
docker compose run --rm --no-deps -w /app physics python -m data.real_temporal build /app/data/runtime/temporal-rebuilt.sqlite
docker compose run --rm --no-deps -w /app physics python -m data.real_temporal verify /app/data/runtime/temporal-rebuilt.sqlite
docker compose cp physics:/app/data/runtime/temporal.sqlite /tmp/de440-temporal.sqlite
python3 -m tests.verify_de440_envelopes /tmp/de440-temporal.sqlite
make coverage
(cd frontend && npm run test:coverage && npm run build)
python3 tests/browser_real_temporal_mcp.py --report /tmp/de440-chrome.json
python3 tests/browser_real_temporal_mcp.py --diagnostics --samples 6 --repeats 1 --report /tmp/de440-chrome-diagnostics.json
```

Verifier сверяет все границы по SPK с точной рациональной арифметикой.
Chrome сверяет локальные кадры Земли, Меркурия и обзор с `solar:verified`.
[Ревизия, численные и браузерные бюджеты](../docs/reports/de440_temporal_report.json)

## Визуальные диски и object origin

Для прежней 463-центровой публикации сначала выполните [HTTP и Chrome](#temporal-physical-streaming-slice).
Для текущего дискового реестра используйте [проверки пилота](#disk-physical-registry).
Фиксируйте UTC, FOV и позу. Автофокус замеряйте отдельно.
[Схема карт](../docs/PLANET_VISUALS.md)

```bash
python3 tests/browser_planet_visuals_mcp.py --baseline --output /tmp/planet-baseline
python3 tests/browser_planet_visuals_mcp.py --active --output /tmp/planet-after-swiftshader
python3 tests/browser_planet_visuals_mcp.py --active --browser-url http://127.0.0.1:19223 --output /tmp/planet-after-gpu
```

`--baseline` требует образов до визуальных изменений. Для аппаратной
проверки подключите запущенный Chrome через `--browser-url` и сверяйте renderer,
canvas и DPR. `--active` поворачивает камеру на ±0,03 рад за 36 кадров, требует
отправки всех 36 и записывает отдельные p95. `--body uranus` или `--body sun`
сужает прогон. Оценки буферов и текстур исключают память драйвера и ОС.

Диаметр вычисляется по суммарному MSAA-покрытию вдоль центральных осей
белого диска на чёрном фоне. Эталон — непрерывные хорды проекции эллипсоида
при том же FOV и положении. Допуск 1 CSS px. PNG снимается в исходной сцене.

Для воспроизведения с временным зеркалом подготовьте карты командой из
[PLANET_VISUALS](../docs/PLANET_VISUALS.md) в `/tmp/astroverse-textures`.
В отдельном терминале запустите зеркало на loopback и подключите временный
frontend к сети уже работающего обычного Compose. Передайте браузерному
скрипту `--base http://127.0.0.1:5175`.

```bash
python3 -m http.server 18483 --bind 127.0.0.1 --directory /tmp/astroverse-textures
docker compose run --no-deps --rm -d -p 127.0.0.1:5175:8080 \
  -e ASTROVERSE_TEXTURE_ORIGIN=http://host.docker.internal:18483 \
  -e ASTROVERSE_TEXTURE_ALLOW_HTTP=1 --name astroverse-visual-recheck frontend
```

После прогона остановите временный frontend командой
`docker stop astroverse-visual-recheck`, затем завершите HTTP-зеркало.

## Солнечный диск и привязка карты Земли

Парная проверка использует обычный Compose на 5173 и фиксированный
момент 2020-04-05 12:00 UTC. Прогон `before` требует образов до спринта.
Данные принятых кадров, список секторов, камеры, допуски, измерения и
хеши снимков собраны в [отчёте](../docs/reports/sun_earth_acceptance.json).

```bash
python3 tests/stage_visual_objects.py /tmp/astroverse-earth-stage --body earth
python3 tests/verify_earth_georeference.py --source /tmp/earth-nasa.tif \
  --image /tmp/earth-published.jpg --coastline /tmp/ne_10m_coastline.zip \
  --negative-controls --report /tmp/earth-controls.json
python3 tests/browser_sun_earth_mcp.py --phase after --gpu hardware \
  --landmarks /tmp/earth-controls.json --output /tmp/astroverse-sun-earth-metal
python3 tests/browser_sun_earth_mcp.py --phase after --gpu swiftshader \
  --landmarks /tmp/earth-controls.json --output /tmp/astroverse-sun-earth-swiftshader
```

URL и SHA-256 исходного GeoTIFF, JPEG, Natural Earth, NAIF PCK, LSK и
бинарного PCK Земли приведены в отчёте. Для сверки ориентации используйте
`spiceypy==8.4.0` и передайте в скрипт шесть `orientation_poses` из
браузерных метрик.

```bash
jq '.orientation_poses' /tmp/astroverse-sun-earth-metal/metrics.json > /tmp/earth-poses.json
python3 tests/verify_earth_orientation.py --pck /tmp/pck00011.tpc \
  --lsk /tmp/naif0012.tls --itrf93 /tmp/earth-itrf93.bpc \
  --base http://localhost:5173 --browser-poses /tmp/earth-poses.json
make scene SCENE=sectors
python3 tests/browser_sectors_mcp.py --report /tmp/sun-earth-sector-regression.json
make scene-down
```

Chrome проверяет центр, диаметр, глубину солнечного диска и UV шейдером
сцены. Для диска меньше пикселя замеряется сумма линейных вкладов
RGBA8. Береговая сверка и поворот относительно CSPICE принимаются по
раздельным численным допускам.


## Пилот обзорных орбит SBDB

Используйте Python 3.12 с `ijson==3.3.0` из [зависимостей backend](../backend/requirements.txt).
Команды выполняются из корня проекта в Bash. SQLite и отчёт сохраняются
во временном каталоге. База пилота содержит только полученную выборку.
Запуск существующего API не меняется.

```bash
stage="$(mktemp -d /tmp/astroverse-orbit-pilot.XXXXXXXX)"
download_orbit_sample() {
  curl --fail --silent --show-error --compressed --max-time 300 --max-filesize 536870912 \
    --get 'https://ssd-api.jpl.nasa.gov/sbdb_query.api' \
    --data-urlencode 'fields=spkid,pdes,orbit_id,epoch,equinox,a,e,i,om,w,ma,n' \
    --data-urlencode 'sb-kind=a' --data-urlencode 'sb-class=MBA' \
    --data-urlencode 'full-prec=1' --data-urlencode 'sort=spkid' \
    --data-urlencode "limit=$1" --output "${2:-$stage/$1.json}"
}
download_orbit_sample 12
python3 -m data.orbit_catalog "$stage/12.json" "$stage/orbits.sqlite"
python3 -m tests.verify_kepler_pilot "$stage/orbits.sqlite" --report "$stage/report.json"
python3 -m unittest tests.test_kepler tests.test_orbit_catalog tests.test_kepler_pilot
```

Horizons может обновлять номера решений между запросами. Сверка останавливается
при несовпадении номера с SBDB. Для повтора с новой ревизией используйте новый
каталог. Проверка обращается к Horizons последовательно, по одному запросу на
тело, максимум 24 тела. Для отчёта нужен свободный путь.

Чтобы записать только SQLite без промежуточного JSON, передайте ответ
по стандартному вводу. В примере база создаётся в отдельном файле,
а незавершённый JSON не проходит проверку перед публикацией.

```bash
set -o pipefail
download_orbit_sample 2000000 - | python3 -m data.orbit_catalog - "$stage/belt.sqlite"
```

Для сверки `full_sample_epoch_summary` из [отчёта](../docs/reports/orbit_catalog_scale.json)
считайте возраст от самой поздней эпохи элементов в этой выборке. При обновлении
SBDB проверьте SHA-256 ответа, состав выборки и эпохи могут измениться.

```bash
sqlite3 -readonly -header "$stage/belt.sqlite" <<'SQL'
WITH latest AS (SELECT max(epoch) AS jd FROM orbits WHERE status = 'modeled')
SELECT min(epoch) AS min_jd_tdb, max(epoch) AS max_jd_tdb,
       count(DISTINCT epoch) AS distinct_epochs,
       sum(epoch = jd) AS at_latest, sum(epoch < jd) AS earlier,
       sum(epoch < jd - 365) AS older_than_365_days,
       sum(epoch < jd - 1826) AS older_than_1826_days
FROM orbits CROSS JOIN latest WHERE status = 'modeled';
SQL
```

Замер объёма и памяти выполняйте в той же оболочке. Каждый процесс создаёт
временную SQLite и удаляет её при выходе. Исходные ответы остаются в `$stage`.

```bash
for limit in 100000 1000000 2000000; do
  download_orbit_sample "$limit" || break
  python3 -m tests.benchmark_orbit_catalog "$stage/$limit.json" > "$stage/$limit-result.json" || break
done
```

Импорт принимает один ответ до 512 МиБ и двух миллионов строк. Предел запроса
может превышать число совпадений. Проверяйте `returned` и `matching_count`.
При повторной публикации все писатели должны использовать `publication_lock`.
Базы с WAL или файлами журнала заменять нельзя.
[Измерения](../docs/TEST_COVERAGE.md#пилот-обзорных-орбит)
