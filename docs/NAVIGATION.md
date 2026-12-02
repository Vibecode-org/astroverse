# Свободная камера

`frontend/src/physical/flight.js` — ввод/6DoF;
`PhysicalScene.jsx` — Float64 опора, rebase и область загрузки.

## Управление

- W/S, A/D, R/F — движение по локальным осям; стрелки — yaw/pitch, Q/E — roll;
  левый drag — yaw/pitch, клик≤5CSSpx — выбор. Диагональ нормализована.
- +/− меняют скорость×2: 1…1e9km/s, начальная100000; поворот1rad/s.
  Время камеры реальное, независимо от simulation pause/multiplier/reverse.
- Отпускание/Space/«Стоп» останавливают без инерции; повтор keydown не отменяет
  Stop. Blur/hidden/editable focus/pointercancel/смена режима очищают ввод.
  dt<0 или>250ms отбрасывается без догоняния.
- Выбор в полёте открывает карточку без перемещения. «Наблюдать» — явный refocus
  и следование поддержанному центру; неизвестный возвращает к прежней опоре.
  Выход сохраняет позу/крен, orbit target впереди; «Наблюдать» сбрасывает крен.

После выхода idle OrbitControls.update ждёт настоящего change/autoRotate,
сохраняя точные позы у полюсов; drag/wheel возвращают damping.

## Время, координаты и загрузка

Опора камеры включает фиксированный путь sector/system/body и смещение в км.
При локальном удалении более 100 единиц рендера смещение переносится в опору,
а camera/target/layer получают противоположную трансляцию до отрисовки.
Поворот камеры и центры сохраняются. [Преобразования](HIERARCHY.md)

Охват при входе `max(3e6km,2×distance(camera,orbit target))`; сохраняется при
rebase/выходе, может расти при orbit zoom-out; refocus начинает новый.
Выборка обновляется при сдвиге более radius/8. Commit компенсирует rebase,
случившийся во время staging, общей линейной трансляцией для GPU и picking.
[Запрос области и смена кадра](PHYSICAL_STREAMING.md)

## Допуски и бюджеты до итоговых измерений

Paused canonical centers побитово неизменны. CPU continuity≤1e−6km;
GPU roundoff≤max(1e−6render units, |value|×1e−7); rebase≤0.05CSSpx.
Camera/apply/LOD p95, max≤1/8, 16/50, 1/8ms. Camera исключает перепроекцию;
apply включает decode, slots, transforms и rebase.
Команды — [tests/README](../tests/README.md), результаты — [TEST_COVERAGE](TEST_COVERAGE.md).
