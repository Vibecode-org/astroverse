# Astroverse

Браузерный 3D-планетарий на React, Three.js и FastAPI. Известные тела привязаны
к проверяемым источникам и интервалам покрытия. Неизвестные параметры хранятся как `null`.

## Запуск

Нужны Git LFS, Docker Compose v2 и браузер с WebGL2. Выполните `git lfs install`
перед клонированием или `git lfs pull` в существующем клоне после обновления ветки.

```bash
docker compose up --build -d    # http://localhost:5173
docker compose logs -f
```

Штатный контейнер читает SQLite из рабочего тома или устанавливает закреплённый
комплект на пустом томе. SPK доступны локально. Порт и LAN задаются через
[.env.example](.env.example). Для старой установки выполните миграцию перед
пересозданием контейнеров. [Запуск, миграция и восстановление](docs/STARTUP.md)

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
| Физическая сцена | [PHYSICAL_STREAMING](docs/PHYSICAL_STREAMING.md) · [HIERARCHY](docs/HIERARCHY.md) · [PHYSICAL_LOD](docs/PHYSICAL_LOD.md) · [S100K](docs/S100K.md) |
| Справочный каталог | [SECTORS](docs/SECTORS.md) · [BINARY_CATALOG](docs/BINARY_CATALOG.md) |
| Работа с репозиторием | [AGENTS](AGENTS.md) |
