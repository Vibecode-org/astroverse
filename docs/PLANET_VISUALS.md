# Визуальные модели Солнечной системы

Клиент сверяет SQLite-публикацию `visuals/1` с `sources/1` по ревизии и парам
`id/target`. Для 463 тел опубликованы 74 формы, 50 средних радиусов,
59 ориентаций, 39 записей фотометрии и 14 карт. У каждого значения свой
источник, при пробеле значение `null`. [Хеши и атрибуция карт](../data/visual/surface-sources.json)

## Геометрия и свет

- Масштаб линейный. При неизвестном повороте трёхосного тела используется
  сфера среднего или объёмно-эквивалентного радиуса. `pck00011` задаёт поворот
  на `jd_tdb` с периодическими членами и ретроградными знаками. IAU_EARTH
  работает без EOP/UT1. Абсолютная точность поворота остаётся `null`.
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
- Солнечный диск радиусом 695 700 км проверяется по глубине и при
  дробнопиксельной проекции. Свет использует `max(N·L, 0)` и обратный
  квадрат расстояния. Множитель экспозиции — квадрат расстояния камеры
  до Солнца в а.е., ограниченный 1/64×…1024×. Маркеры используют доступную
  V-величину или альбедо с ламбертовой фазой. [Опоры для дальних дисков](PHYSICAL_STREAMING.md#публикация-и-кадр)
- L2 включается от 8 CSS px углового радиуса и выключается ниже 5.
  Фокус вмещает модель в 62% узкой стороны кадра. Диски перекрывают дальние
  точки по глубине и пересечению эллипсоида. JPEG до 2048×1024, 4 MiB на
  ответ, четыре загрузки и 48 MiB RGBA8+mip с учётом незавершённой отмены.
  При отказе карты остаётся диск. Рельеф, атмосферы и тени открыты.

## Карты через RustFS или HTTPS

`ASTROVERSE_TEXTURE_ORIGIN` задаёт URL чтения без завершающего `/`, query
и credentials. Nginx проксирует `/planet-textures/<sha256>/<id>.jpg` в origin
или отвечает 503 без origin. Origin отдаёт `image/jpeg` без перекодирования.
Клиент до декодирования проверяет SHA-256 и размеры. При публикации проверьте
HEAD и SHA-256 по GET для каждого объекта.

`compose.textures.yml` добавляет RustFS с томом `texture-objects`. Ключи
загрузки берутся из корневого `.env` и передаются только в `texture-store` и
`texture-publisher`. При миграции перенесите обе существующие строки `RUSTFS_*`
из прежнего `.env.textures`. Сохраните их значения и установите права 600 на `.env`.
S3 и анонимное чтение доступны во
внутренней сети, консоль отключена.

```bash
# Только для нового хранилища. Существующие ключи оставьте без изменений.
(umask 077; touch .env && chmod 600 .env &&
  if ! grep -q '^RUSTFS_' .env; then
    printf '\nRUSTFS_ACCESS_KEY=astroverse-%s\nRUSTFS_SECRET_KEY=%s\n' \
      "$(openssl rand -hex 8)" "$(openssl rand -hex 32)" >> .env
  fi)
stage="$(mktemp -d /tmp/astroverse-textures.XXXXXXXX)"
python3 tests/stage_visual_objects.py "$stage"
docker compose -f docker-compose.yml -f compose.textures.yml up -d --wait texture-store
docker compose -f docker-compose.yml -f compose.textures.yml run --rm -T \
  --volume "$stage:/textures:ro" texture-publisher
docker compose -f docker-compose.yml -f compose.textures.yml up --build -d --wait
```

Для повторных запусков RustFS задайте `COMPOSE_FILE=docker-compose.yml:compose.textures.yml`
в `.env`. С внешним HTTPS-origin используйте основной Compose и загрузите
`$stage` под префикс чтения. Скрипт требует Python ≥3.11 и сверяет хеши
исходника и результата.
Нормализация Земли и Юпитера проверена с ImageMagick 7.1.2-34 Q16-HDRI и
libjpeg-turbo 3.2.0. `--existing /tmp/normalized-maps` принимает готовые
проверенные `<id>.jpg`. После загрузки временное дерево можно удалить.

## Отдельный релиз SQLite и SPK

Оба сервиса собираются из цели `remote` без встроенных научных файлов.
Каждый проверяет SHA-256 общего манифеста и загружает свою часть. У каталога
четыре файла из `data/bootstrap`. Физика получает базовый реестр, проверенные
BSP, визуальные данные и звёзды. Для действующего выпуска нужны также
`data/physical/CURRENT`, указанная им SQLite, связанные BSP из `assets`
и две таблицы привязок карточек. Генератор выбирает только активную ревизию
и исключает прежний временной индекс. Для старых выпусков без `CURRENT`
поддерживается `data/runtime/solar-temporal.sqlite` или его построение из SPK.

На машине подготовки с распакованными BSP соберите манифест в отдельном
каталоге с поддеревом `data/`. Можно использовать содержимое офлайн-образа
`physics` без рабочего тома. В хранилище публикуйте только перечисленные
в манифесте файлы с исходными путями и сам `manifest.json`.

```bash
python3 -m data.remote_release /tmp/astroverse-release-stage
```

После публикации под неизменяемым HTTPS-префиксом укажите в корневом `.env`
адрес и напечатанный SHA-256. При смене выпуска изменяйте оба значения вместе.

```dotenv
COMPOSE_FILE=docker-compose.yml:compose.remote.yml
ASTROVERSE_RELEASE_BASE_URL=https://objects.example/release
ASTROVERSE_RELEASE_MANIFEST_SHA256=<64 символа SHA-256>
```

Запуск выполняется командой `docker compose up --build -d --wait --wait-timeout 480`.
Кэши находятся внутри контейнеров и создаются заново при их пересоздании.
Рабочий том здесь не подключён. Возврат к офлайн-режиму сохраняет его содержимое.
Для своего хранилища карт добавьте `:compose.textures.yml` в конец `COMPOSE_FILE`.

Локальное HTTP-зеркало для тестов требует `ASTROVERSE_RELEASE_ALLOW_HTTP=1`
и `ASTROVERSE_TEXTURE_ALLOW_HTTP=1`. Проверенный холодный выпуск загружал
около 1,42 ГБ. [Результаты](TEST_COVERAGE.md)
