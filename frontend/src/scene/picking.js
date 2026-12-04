import * as THREE from 'three';
import { objectScale } from '../bodies/index.js';

/** Click-to-select by raycasting against the catalog meshes.
 *
 * Returns a `detach()` that removes every listener it added — the caller wires
 * that into the effect cleanup, alongside renderer teardown.
 */
export function attachPicking({ domElement, camera, meshes, catalogByMesh, onPick, lod }) {
  const raycaster = new THREE.Raycaster();
  raycaster.params.Points = { threshold: 1.2 };
  const pointer = new THREE.Vector2();

  // Отсекаем клик от перетаскивания камеры: без этого orbit-проводка
  // заканчивается «выделением» объекта, мимо которого тянули.
  let press = null;

  const onPointerDown = event => {
    if (event.isPrimary === false) {
      press = null; // A multi-pointer camera gesture consumes the press.
    } else if (event.button === 0) {
      press = {id:event.pointerId,x:event.clientX,y:event.clientY};
    }
  };

  const ownsPress = event => press && event.pointerId === press.id;
  const moved = event => Math.hypot(event.clientX - press.x, event.clientY - press.y) > 5;
  const onPointerMove = event => {
    if (ownsPress(event) && moved(event)) press = null;
  };
  const onPointerCancel = event => {
    if (ownsPress(event)) press = null;
  };
  const onBlur = () => { press = null; };

  const onPointerUp = (event) => {
    if (!ownsPress(event)) return;
    const click = event.button === 0 && event.isPrimary !== false && !moved(event);
    press = null;
    if (!click) return;

    const rect = domElement.getBoundingClientRect();
    // Клик за пределами canvas даёт rect.width = 0 и, без этой проверки,
    // деление на ноль -> Infinity/NaN в координатах луча.
    if (!rect.width || !rect.height) return;
    pointer.x = ((event.clientX - rect.left) / rect.width) * 2 - 1;
    pointer.y = -((event.clientY - rect.top) / rect.height) * 2 + 1;
    raycaster.setFromCamera(pointer, camera);

    // Прячем объекты невидимой группы: иначе клик по «окрестностям Солнца»
    // попадает в планету, лежащую в невидимой солнечной системе.
    const candidates = [];
    for (const m of meshes.values()) {
      let visible = m.visible;
      let parent = m.parent;
      while (parent) { visible = visible && parent.visible; parent = parent.parent; }
      if (visible) candidates.push(m);
    }

    const hit = raycaster.intersectObjects(candidates, true)[0];
    if (hit) {
      // Groups (nebula, galaxy, black hole) are hit on a child, so walk up
      // until the owning catalog object is found.
      let mesh = hit.object;
      while (mesh && !catalogByMesh.has(mesh)) mesh = mesh.parent;
      const obj = catalogByMesh.get(mesh);
      if (obj) onPick(obj, objectScale(obj));
      return;
    }

    // Deep-sky objects rendered as L0 points or L1 instances have no visible
    // detailed mesh to raycast against.
    if (lod) {
      const obj = lod.pick(event.clientX, event.clientY);
      if (obj) onPick(obj, objectScale(obj));
    }
  };

  domElement.addEventListener('pointerdown', onPointerDown);
  domElement.addEventListener('pointermove', onPointerMove);
  domElement.addEventListener('pointerup', onPointerUp);
  domElement.addEventListener('pointercancel', onPointerCancel);
  domElement.addEventListener('lostpointercapture', onPointerCancel);
  window.addEventListener('blur', onBlur);

  return function detach() {
    domElement.removeEventListener('pointerdown', onPointerDown);
    domElement.removeEventListener('pointermove', onPointerMove);
    domElement.removeEventListener('pointerup', onPointerUp);
    domElement.removeEventListener('pointercancel', onPointerCancel);
    domElement.removeEventListener('lostpointercapture', onPointerCancel);
    window.removeEventListener('blur', onBlur);
  };
}
