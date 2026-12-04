# Физический LOD и CPU/GPU-бюджеты

`physical/sectorFrame.js` — проверка/сборка кадра; `sectorManager.js` —
HTTP/admission/отмена; `physicalLayer.js` — GPU slots/LOD/picking.
`positions/1` centers сохраняются; [единицы/иерархия](HIERARCHY.md).
Legacy `scene/lodController.js`, `lodPicking.js`, `lodDetailedMeshes.js` — отдельный путь.

Ниже приведён прежний режим маркеров, который используется для synthetic.
Штатная солнечная сцена использует угловой размер и модели SQLite.
[LOD, освещение и ресурсные пределы штатной сцены](PLANET_VISUALS.md).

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

Обычный manager: resident + staging + in-flight до 4096 строк, 4 MiB в байтах
ответов и 32 MiB по оценке декодированных данных. Четыре запроса в работе,
очередь до 128. [Лимиты HTTP и solver](PHYSICAL_STREAMING.md)
Резерв до fetch сменяется actual cost; manifest object_count резервирует rows,
без него rows проверяются после ответа; bytes покрывают decode, merge512B/row.
Оценка памяти используется для admission. RSS и память драйвера измеряются отдельно.

Continuous Now удерживает прежний набор в том же контексте: нужны два набора
и запас ответов. Известный oversubscription отклоняется до fetch/изменения
счётчиков; siblings отменяются, old scene очищается, ошибка terminal до явного
нового контекста. Explicit дата/область освобождает старый набор;
отменённые workers дренируются до нового admission. Partial/fallback нет.

Обычный apply синхронно меняет весь кадр. LOD меняет уровень отображения.
Бюджеты p95/max: apply 16/50 мс, LOD 1/8 мс, ready → возврат render
250/1000 мс, включая RAF и React. [Допуски камеры](NAVIGATION.md)

[Отдельный профиль synthetic S-100k](S100K.md) · [Измерения](TEST_COVERAGE.md)
