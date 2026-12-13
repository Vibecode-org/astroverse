# Astroverse

Браузерный 3D-планетарий на React, Three.js и FastAPI. Известные тела привязаны
к проверяемым источникам и интервалам покрытия. Неизвестные параметры хранятся как `null`.

## Запуск

Нужны Docker Compose v2 с BuildKit и браузер с WebGL2. Для обычной офлайн-сборки
установите Git LFS до клонирования. В существующем клоне с нескачанными ресурсами
выполните `git lfs pull` или выберите [сборку из кэша](docs/STARTUP.md#хранение-эфемерид).

```bash
docker compose up --build -d --wait    # http://localhost:5173
docker compose ps
docker compose logs -f backend physics
```

Настройки Compose и Vite собраны в корневом `.env`. Для новой установки
скопируйте [шаблон](.env.example), если нужны свои значения. Для доступа
только с этого компьютера задайте `ASTROVERSE_BIND=127.0.0.1`.
[Миграция и восстановление SQLite](docs/STARTUP.md) ·
[Запуск без локальных объектов LFS](docs/PLANET_VISUALS.md#отдельный-релиз-sqlite-и-spk)

## Сервисы

| Сервис | Задачи и точка входа | Проверка |
|---|---|---|
| `frontend` | React, Three.js и [nginx](frontend/nginx.conf). Единственный опубликованный порт | `/` |
| `backend` | [Каталог](backend/catalog.py), поиск, карточки, снимки `spatial/v1`, legacy Horizons | `/api/health` |
| `physics` | [Позиции на заданное время](backend/physics_api.py), реестр источников, визуальные параметры и звёзды | `/api/physics/health` |

Оба API слушают порт 8000 внутри своих контейнеров. Nginx отправляет
`/api/positions/`, `/api/sources/`, `/api/visuals/`, `/api/stellar-sky` и
проверку физики в `physics`, остальные запросы `/api/` — в `backend`.
Например, для обновления кода поиска достаточно `docker compose up -d --build backend`.
[Общее приложение](backend/app.py) оставлено для локальной разработки с Vite
и проверок одного процесса. Текстуры подключаются [отдельно](docs/PLANET_VISUALS.md).

## Сцена

- `/` показывает Солнце, 8 планет, 454 спутника и 6 малых тел на выбранную
  дату и в Now. Рабочий интервал UTC `[2000-01-01, 2027-06-28)`.
  Пробелы в эфемеридах перечислены в [дорожной карте](ROADMAP.md).
- Поиск доступен по 3471 справочной карточке и по физическому реестру.
  Маркер открывает карточку. «Наблюдать» переводит камеру к телу с известной позицией.
- В полёте W/S, A/D, R/F управляют движением, стрелки и мышь — поворотом,
  Q/E — креном, +/− — скоростью, пробел — остановкой. [Управление](docs/NAVIGATION.md)
- `/?scene=legacy` открывает прежнюю иллюстративную сцену с текстурами через CDN.
  [Планетные диски и карты](docs/PLANET_VISUALS.md) · [Звёздное небо](docs/STELLAR_SKY.md)

## Разработка

| Задача | Документ |
|---|---|
| Статус и приоритеты | [ROADMAP](ROADMAP.md) |
| Команды и результаты проверок | [tests/README](tests/README.md) · [TEST_COVERAGE](docs/TEST_COVERAGE.md) |
| Координаты и источники | [COORDINATES](docs/COORDINATES.md) · [SOURCES](docs/SOURCES.md) |
| Обзорные орбиты астероидов, пилот вне рабочей сцены | [Импорт JPL в SQLite](tests/README.md#пилот-обзорных-орбит-sbdb) · [Замеры на 1,4 млн орбит](docs/TEST_COVERAGE.md#пилот-обзорных-орбит) |
| Физическая сцена | [PHYSICAL_STREAMING](docs/PHYSICAL_STREAMING.md) · [HIERARCHY](docs/HIERARCHY.md) · [PHYSICAL_LOD](docs/PHYSICAL_LOD.md) · [S100K](docs/S100K.md) |
| Справочный каталог | [SECTORS](docs/SECTORS.md) · [BINARY_CATALOG](docs/BINARY_CATALOG.md) |
| Работа с репозиторием | [AGENTS](AGENTS.md) |
