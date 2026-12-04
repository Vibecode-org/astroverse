# Координатная иерархия

`data/physical_hierarchy.py` добавляет `physical-hierarchy/1` к `positions/1`;
`frontend/src/physical/hierarchy.js` проверяет граф, считает относительные векторы.
Трансляции sector→system→body: параллельные оси, без вращений.

| Поля | Значение |
|---|---|
|`version`, `revision`, `jd_tdb`, `evaluated_at`|Схема, ревизия и момент родительского ответа|
|`reference_system`, `origin`, `unit`, `time_scale`|ICRF, solar_system_barycenter, km, TDB|
|`sectors[]`|`id, origin_km` в канонической системе|
|`systems[]`|`id, sector_id, offset_km` относительно сектора|
|`bodies[]`|`id, system_id, offset_km` относительно системы|

Система сектора имеет ID `<sector_id>:ssb` и начало в SSB `[0,0,0]`.
`objects[].position` содержит канонический вектор. Физический родитель тела
указан в `sources/1` через `parent_id`. Неизвестные `system_id`, `offset_km`
и `accuracy` имеют значение `null`. Суффикс ревизии — `hierarchy1-ssb1`.

## Проверки и преобразования frontend

Совпадают время/ревизия/frame; ID уникальны, родители существуют, body ID
соответствуют objects, векторы конечны. Лимиты decoder:128секторов/512систем/
4096 тел, ID до 512 символов. Плоский `positions/1` поддержан, ошибочная
явная иерархия отклоняется.

По каждой оси `sector.origin + system.offset + body.offset` совпадает с canonical
в пределах `8×Number.EPSILON×max(1, сумма модулей слагаемых и canonical)`.
Null не превращается в ноль; overflow отвергается. Относительный вектор —
разность компонентов от ближайшего общего уровня до сложения больших начал.
Заданные sub-ULP offsets сохраняются; утраченная точность не восстанавливается.
[Координаты и GPU-преобразование](COORDINATES.md) · [Временной индекс](PHYSICAL_STREAMING.md)
