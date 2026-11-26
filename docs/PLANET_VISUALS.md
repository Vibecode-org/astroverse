# Визуальные модели Солнечной системы

`visuals/1` из SQLite сверяется с `sources/1` по ревизии и парам `id/target`.
Для 463 тел опубликованы 74 формы, 50 средних радиусов, 59 ориентаций,
39 записей фотометрии и 14 карт. Каждое поле имеет свой источник, пробелы
сохраняются как `null`. [Хеши и атрибуция карт](../data/visual/surface-sources.json)

## Геометрия и свет

- Масштаб линейный. При неизвестном повороте трёхосного тела используется
  сфера со средним или объёмно-эквивалентным радиусом. PCK `pck00011`
  задаёт поворот на `jd_tdb`, включая периодические члены и ретроградные знаки.
  IAU_EARTH работает без EOP/UT1. Абсолютная точность поворота остаётся `null`.
  [NAIF PCK](https://naif.jpl.nasa.gov/pub/naif/generic_kernels/pck/pck00011.tpc)
- Земля использует NASA Blue Marble за июль 2004, Plate Carrée WGS 84,
  PixelIsArea. Геодезическая широта вычисляется по нормали к эллипсоиду.
  `u=0.5` в Гринвиче, восток вправо, `v=1` на севере. Горизонтальная
  адресация повторяется на антимеридиане. Растр 5400×2700 уменьшен до 2048×1024
  без сдвига и поворота. Глобальная погрешность неизвестна.
  [Исходный растр](https://eoimages.gsfc.nasa.gov/images/imagerecords/74000/74343/readme.pdf) ·
  [Численная сверка](reports/sun_earth_acceptance.json)
- Юпитер использует мозаику Cassini ISS System III, с −180° восточной долготы
  слева и севером сверху. Рисунок облаков относится к эпохе съёмки. Для карт
  без опубликованного меридиана используется номинальная развёртка.
  [Карта NASA](https://science.nasa.gov/photojournal/cassinis-best-maps-of-jupiter-cylindrical-map/)
- Кольца Сатурна лежат в экваторе IAU_SATURN. Радиусы C 74 658–91 975 км,
  B 91 975–117 507 км и A 122 340–136 780 км. Деление Кассини прозрачно.
  Цвет и пропускание приближённые. Фокус учитывает внешнюю границу кольца.
  [Радиусы NASA NSSDC](https://nssdc.gsfc.nasa.gov/planetary/factsheet/satringfact.html)
- `include_sun=true` поставляет центр `sun` того же кадра. Солнечный диск
  радиусом 695 700 км участвует в проверке глубины, включая дробнопиксельную
  проекцию. Секторная запись того же ID приоритетна. Свет использует
  `max(N·L, 0)` и обратный квадрат расстояния. Экспозиция умножается на
  квадрат расстояния камеры до Солнца в а.е., ограниченный 1/64×…1024×.
  Для маркеров используются доступные V-величина или альбедо с ламбертовой
  фазой. [Дальние опоры и звёзды](STELLAR_SKY.md)
- L2 включается от 8 CSS px углового радиуса и выключается ниже 5.
  Фокус вмещает модель в 62% узкой стороны кадра. Диски перекрывают дальние
  точки по глубине и пересечению эллипсоида. JPEG до 2048×1024, 4 MiB на
  ответ, четыре загрузки и 48 MiB RGBA8+mip с учётом незавершённой отмены.
  При отказе карты остаётся диск. Рельеф, атмосферы и тени открыты.

## Карты через RustFS или HTTPS

`ASTROVERSE_TEXTURE_ORIGIN` задаёт URL чтения без завершающего `/`, query и
credentials. Браузер запрашивает `/planet-textures/<sha256>/<id>.jpg`, nginx
проксирует в origin. SHA-256 и размеры JPEG проверяются до декодирования.
Origin должен отдавать `image/jpeg` без перекодирования. Проверьте HEAD и
SHA-256 по GET для каждого объекта. Без origin прокси отвечает 503.

`compose.textures.yml` добавляет RustFS с отдельным томом `texture-objects`
и внутренней сетью. Публикация использует ключи из `.env.textures`. Анонимное
чтение доступно внутри сети, S3 и консоль на хосте не публикуются.

```bash
# Создайте файл один раз, с запретом перезаписи.
(umask 077; set -C; printf 'RUSTFS_ACCESS_KEY=astroverse-%s\nRUSTFS_SECRET_KEY=%s\n' \
  "$(openssl rand -hex 8)" "$(openssl rand -hex 32)" > .env.textures)
stage="$(mktemp -d /tmp/astroverse-textures.XXXXXXXX)"
python3 tests/stage_visual_objects.py "$stage"
docker compose -f docker-compose.yml -f compose.textures.yml up -d --wait texture-store
docker compose -f docker-compose.yml -f compose.textures.yml run --rm -T \
  --volume "$stage:/textures:ro" texture-publisher
docker compose -f docker-compose.yml -f compose.textures.yml up --build -d --wait
```

Для следующих запусков RustFS укажите `COMPOSE_FILE=docker-compose.yml:compose.textures.yml`
в `.env`. Для внешнего HTTPS-origin используйте основной Compose и выгрузите
содержимое `$stage` под префиксом чтения. Скрипт сверяет хеш исходника и
результата. Python ≥3.11, нормализация Земли и Юпитера проверена с ImageMagick
7.1.2-34 Q16-HDRI и libjpeg-turbo 3.2.0. Вариант `--existing /tmp/normalized-maps`
принимает готовые проверенные `<id>.jpg`. После загрузки временное дерево можно удалить.

## Отдельный релиз SQLite и SPK

Remote backend строится без научных активов и проверяет манифест, размер и
SHA-256 файлов до публикации во временном кэше. В дереве выпуска сохраните
пути `data/bootstrap/{catalog.sqlite,catalog.sqlite.manifest.json,catalog.sqlite.sha256,release.json}`,
`data/ephemeris/{de440s.bsp,solar-registry.sqlite,solar-*.bsp}` и
`data/visual/solar-visuals.sqlite`. Добавьте `data/stellar/bright-stars.sqlite`
для звёздного слоя. `data/runtime/solar-temporal.sqlite` опционален, индекс
может строиться из SPK. Рабочий том SQLite обычного Compose здесь не монтируется.

```bash
python3 -m data.remote_release /tmp/astroverse-release-stage
```

Загрузите `data/` и `manifest.json` под неизменяемый HTTPS-префикс. Проверьте
HEAD файлов и SHA-256 манифеста по GET. При смене выпуска меняйте URL и хеш
вместе, сохраняя предыдущий префикс для отката.

```bash
ASTROVERSE_RELEASE_BASE_URL=https://objects.example/release \
ASTROVERSE_RELEASE_MANIFEST_SHA256='<manifest-sha256>' \
ASTROVERSE_TEXTURE_ORIGIN=https://textures.example/astroverse \
  docker compose -f docker-compose.yml -f compose.remote.yml up --build -d --wait --wait-timeout 480
```

Локальное HTTP-зеркало для тестов требует `ASTROVERSE_RELEASE_ALLOW_HTTP=1`
и `ASTROVERSE_TEXTURE_ALLOW_HTTP=1`. Проверенный холодный выпуск загружал
около 1,42 ГБ. [Результаты](TEST_COVERAGE.md)
