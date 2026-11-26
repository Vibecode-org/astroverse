# Источники и `sources/1`

`data/source_registry.py` читает закреплённый SQLite-реестр 463 центров.
Пять исходных центров используют DE440s: Солнце 10, Земля 399, Луна 301,
Меркурий 199, Венера 299. Остальные берутся из явных цепочек планетных SPK.
Планетные центры и барицентры NAIF 0…9 имеют разные идентичности. Реестр
фиксирует `id`, `target`, `parent_id`, `identity_type` и модель. Для модели
указаны поставщик, solver, URL, хеш файла, frame, origin, unit, time scale
и интервалы. `provider_revision` закрепляет SHA-256 актива.
`source_epoch` и абсолютная `accuracy` остаются `null`.
[Покрытие и версии по телам](reports/solar_system_verified_publication.json)

`GET /api/sources/v1/objects` возвращает `version`, `revision`, `objects`,
`models`, `total`, `next_offset` (`null` на последней странице). Параметры
`limit` 1…128, `offset` 0…1000000, `q` до 128 символов (подстрока ID или имени
без учёта регистра), `revision` до 64. `total` относится ко всему реестру.
Страница до 256 KiB, объект до 1024 Б, модель до 8192 Б, до 128 моделей.
Неверные параметры дают 422, превышение размера 413, конфликт ревизии 409
до проверки ETag. Positions revision связывает SHA реестра с `hierarchy1-ssb1`.
`positions/1` публикует ссылку на capabilities и ограниченное превью ID.
[Контракты координат](COORDINATES.md)

## Численная сверка и время

[100 векторов Horizons DE441](../tests/fixtures/horizons_centers.json) содержат
20 дат на каждый из первых пяти центров. Параметры ICRF/`500@0`/KM-S/TDB,
`VEC_CORR=NONE`, `REF_PLANE=FRAME`. Максимальное 3D-расхождение DE440s с ними
составило 0,002420538 км при регрессионном допуске 1 км. Для расширенной
публикации проверено 1928 векторов Horizons и один отдельный центр по CSPICE.
[Приёмка](TEST_COVERAGE.md)

UTC ограничен `[2000-01-01, 2027-06-28)` по таблице високосных секунд Skyfield
1.53 и сроку действия таблицы IERS. IERS C72 исключает вставку в декабре
2026. JD TDB ограничен `[2451544.5, 2462502.5)`.
[Бюллетень](https://hpiers.obspm.fr/iers/bul/bulc/bulletinc.72) ·
[Таблица IERS](https://hpiers.obspm.fr/iers/bul/bulc/Leap_Second.dat) ·
[Зафиксированные даты и offsets](../tests/fixtures/utc_leap_support.json)

## Справочные источники

| Источник seed (аудит 2026-11-06, всего 3471) | Пробел |
|---|---|
| NASA Exoplanet Archive, 2733 | RA/Dec и расстояние системы, без полной астрометрии и орбиты планеты |
| NASA JPL SBDB, 400 | `a` и `per`, без полного набора элементов и эпохи |
| Messier / Caldwell, 110 / 109 | Без первичной строки с frame, эпохой и ошибкой |
| NASA JPL Horizons, 80 | Справочные метки без сохранённого timed vector |
| Остальные, 39 | Атрибуции или записи без подтверждённой астрометрии |

`data/import_sbdb.py` проверяет полноту одного ограниченного ответа и пишет
карточки с provenance в SQLite. `full_name`, `pdes`, `a`, `per`, `diameter`
дают имя, identity, AU, days и km. При повторе ответ читается с начала.
Неполные элементы сохраняют `null`. Учёт обновлений ведётся по ревизии,
доступному и импортированному объёму, фильтрам, пробелам и алиасам.
[SBDB API](https://ssd-api.jpl.nasa.gov/doc/sbdb_query.html) ·
[Поля NEA](https://exoplanetarchive.ipac.caltech.edu/docs/API_PS_columns.html) ·
[Публикация](SECTORS.md) · [Звёздный каталог](STELLAR_SKY.md)
