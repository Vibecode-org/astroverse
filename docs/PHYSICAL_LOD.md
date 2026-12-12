# Физический LOD и CPU/GPU-бюджеты

`physical/sectorFrame.js` — проверка/сборка кадра; `sectorManager.js` —
HTTP/admission/отмена; `physicalLayer.js` — GPU slots/LOD/picking.
LOD сохраняет центры [`positions/1`](HIERARCHY.md).
Legacy использует `scene/lodController.js`, `lodPicking.js`, `lodDetailedMeshes.js`.

## Маркеры synthetic

Штатная сцена использует [угловой размер и модели SQLite](PLANET_VISUALS.md).

L0 — диск5CSSpx, L1 — кольцо15CSSpx с учётом DPR: маркеры, не измеренные радиусы.
L1 enter≤20render units(2e6km), exit≥28(2.8e6km),
selected приоритетен; ≤32L1, остальные L0. Циклически≤128LOD checks/RAF:
при4096 до32кадров. Загруженные computed centers не скрываются радиусом LOD.

Один Points/material/geometry, ≤1draw call. Capacity8…4096 степенями2,
XYZ/color/level Float32=28B/slot, ≤114688B. ID удерживает слот; свободные
переиспользуются, holes отбрасываются shader. Рост disposes старую geometry,
сохраняя renderer/material/Points; textures нет. Log-depth chunks включены.
Picking≤4096проекций: screen distance, при равенстве≤1e−6CSSpx — view depth,
затем lexical ID. Drag>5CSSpx/cancel/secondary pointer не выбирают.

## Пределы обычного кадра

Manager допускает до 4096 строк, 4 MiB HTTP-ответов и 32 MiB по оценке
декодированных данных суммарно для resident, staging и in-flight. В работе
до четырёх запросов, в очереди до 128. До fetch резервируются байты
и `manifest.object_count` при наличии. Затем учитывается фактическая
стоимость, включая decode и 512 B/строку для merge. RSS и память драйвера
измеряются отдельно.
[Лимиты HTTP и solver](PHYSICAL_STREAMING.md)

В Continuous Now два набора и резерв ответов делят лимит. Известное
переполнение отклоняется до fetch и изменения счётчиков, отменяет соседние
запросы и очищает сцену до явной смены контекста. Явная дата или область
освобождает старый набор. Новый admission ждёт завершения отменённых workers.
Частичный кадр и fallback запрещены.

Apply синхронно меняет весь кадр. Бюджеты p95/max: apply 16/50 мс (decode,
slots, transforms и rebase), LOD 1/8 мс, ready → возврат render 250/1000 мс
(включая RAF и React). [Допуски камеры](NAVIGATION.md)

[Отдельный профиль synthetic S-100k](S100K.md) · [Измерения](TEST_COVERAGE.md)
