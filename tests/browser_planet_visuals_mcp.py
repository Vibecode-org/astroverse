"""Paired ordinary-scene measurements at fixed UTC, viewport and camera poses."""
import argparse
from hashlib import sha256
import json
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from browser_mcp import MCP
from browser_real_temporal_mcp import INIT, distribution
from browser_solar_publication_mcp import PLANETS, focus, input_value


DATE = '2020-04-05T12:00:00'
RADII = dict(zip(PLANETS, (2440.53, 6051.8, 6378.1366, 3396.19, 71492, 60268, 25559, 24764)))
BUDGET = {'overview_draw_calls': 3, 'local_draw_calls': 11, 'point_capacity': 4096,
          'texture_mip_bytes': 48*1024*1024, 'visual_frame_p95_ms': 80,
          'overview_frame_p95_ratio': 1.75, 'position_deadline_ms': 8000,
          'texture_wait_ms': 8000, 'center_render_abs_km': 0.001,
          'disk_model_px': 1.0, 'sun_direction_rad': 1e-6}
PROBE = """async()=>{
  const s=window.probeState(), deltas=[];
  const drawCount=()=>s.drawnFrames ?? s.renderer.info.render.frame;
  let last=performance.now();const first=s.frames,firstDraw=drawCount();
  for(let i=0;i<36;i++) { const t=await new Promise(requestAnimationFrame); deltas.push(t-last); last=t; }
  const frames=s.frames-first, drawnFrames=drawCount()-firstDraw;
  const data=s.layer.inspect(), stats=s.layer.stats(), info=s.renderer.info;
  const objects=Object.fromEntries(s.scene.children.filter(o=>o.isPoints || o.name?.startsWith('physical-body:')).map((o,i)=>[o.name||`points:${i}`, {visible:o.visible,scale:o.scale.toArray(),geometry:o.geometry?.attributes.position?.count ?? null}]));
  const buffers=new Set(), used=new Set();
  let textureBytes=0;
  s.scene.traverse(o=>{
    const g=o.geometry;
    for(const a of [...Object.values(g?.attributes||{}),g?.index].filter(Boolean))buffers.add(a.isInterleavedBufferAttribute?a.data.array:a.array);
    const t=o.material?.uniforms?.surface?.value || o.material?.map;
    if(t?.image?.width && !used.has(t)){used.add(t);textureBytes+=Math.ceil(t.image.width*t.image.height*4*(t.generateMipmaps?4/3:1));}
  });
  const {width,height}=s.renderer.domElement.getBoundingClientRect();
  const gl=s.renderer.getContext(), model=s.props.bodyModels?.get(s.props.centerId);
  const byId=new Map(stats.assignments.map(row=>[row.id,row]));
  const metrics=stats.l2?.bodies || [];
  const projections=data.rows.map((row,i)=>{
    const v=s.camera.position.clone().fromArray(data.render,3*i), assignment=byId.get(row.id);
    const body=metrics.find(b=>b.id===row.id), distance=v.distanceTo(s.camera.position);
    const projected=v.project(s.camera), clip=[projected.x,projected.y,projected.z];
    const marker=assignment.diameterPx ?? (assignment.level===1?15:5);
    return {id:row.id,position:row.position,clip,level:assignment.level,distance_km:distance*100000,
      marker_diameter_px:assignment.level===2?0:marker,marker_brightness:assignment.brightness??null,
      lod_diameter_bound_px:body?.visible?body.radiusPx*2:0,
      body:body||null};
  });
  let crossSection=null;
  const anchor=projections.find(row=>row.id===s.props.centerId);
  if (model?.shape && anchor?.body?.visible && anchor.body.quaternion
      && anchor.body.solarRepresentation !== 'subpixel') {
    const camera=s.camera, inverse=camera.quaternion.clone().fromArray(anchor.body.quaternion).invert();
    const center=camera.position.clone().fromArray(anchor.body.center);
    const axes=camera.position.clone().fromArray(model.shape.axes_km);
    [axes.y,axes.z]=[axes.z,axes.y]; axes.divideScalar(100000);
    const start=camera.position.clone().sub(center).applyQuaternion(inverse).divide(axes);
    const origin=start.lengthSq()-1;
    const w=gl.drawingBufferWidth,h=gl.drawingBufferHeight;
    const cx=Math.floor((anchor.clip[0]+1)*w/2),cy=Math.floor((anchor.clip[1]+1)*h/2);
    const bodyMesh=s.scene.getObjectByName('physical-body:'+anchor.id);
    const centerColor=new Uint8Array(4);
    s.renderer.render(s.scene,camera);
    gl.readPixels(cx,cy,1,1,gl.RGBA,gl.UNSIGNED_BYTE,centerColor);
    const scan=(length, cssLength, horizontal)=>{
      const rgba=new Uint8Array(length*4);
      gl.readPixels(horizontal?0:cx,horizontal?cy:0,horizontal?w:1,horizontal?1:h,gl.RGBA,gl.UNSIGNED_BYTE,rgba);
      const intersects=sample=>{
        const x=horizontal?sample:cx+.5,y=horizontal?cy+.5:sample;
        const ray=center.clone().set(x*2/w-1,y*2/h-1,0).unproject(camera)
          .sub(camera.position).applyQuaternion(inverse).divide(axes);
        const slope=start.dot(ray);
        return slope<0 && slope*slope-ray.lengthSq()*origin>=0;
      };
      const midpoint=(horizontal?cx:cy)+.5;
      if (!intersects(midpoint)) return null;
      const tangent=edge=>{
        if (intersects(edge)) return edge;
        let outside=edge, inside=midpoint;
        for(let i=0;i<28;i++) {
          const middle=(inside+outside)/2;
          if(intersects(middle))inside=middle;else outside=middle;
        }
        return (inside+outside)/2;
      };
      const ratio=cssLength/length;
      const measured=rgba.reduce((sum,value,index)=>sum+(index%4===0?value:0),0)/255;
      return {expected:(tangent(length)-tangent(0))*ratio, measured:measured*ratio,
        brightness_at_center:Array.from(centerColor.slice(0,3))};
    };
    // Render the actual production geometry and depth shader as a white mask.
    // Resolved MSAA intensity represents fractional coverage, including both tangents.
    const {uniforms}=bodyMesh.material, background=s.scene.background;
    const tint=uniforms.tint.value.clone(), hasMap=uniforms.hasMap.value, emissive=uniforms.emissive.value;
    const hidden=s.scene.children.filter(object=>object!==bodyMesh && object.visible);
    let horizontal,vertical;
    try {
      hidden.forEach(object=>{object.visible=false;});
      s.scene.background=background.clone().setRGB(0,0,0);
      uniforms.tint.value.setRGB(1,1,1);
      uniforms.hasMap.value=false;
      uniforms.emissive.value=true;
      s.renderer.render(s.scene,camera);
      horizontal=scan(w,width,true);
      vertical=scan(h,height,false);
    } finally {
      hidden.forEach(object=>{object.visible=true;});
      s.scene.background=background;
      uniforms.tint.value.copy(tint);
      uniforms.hasMap.value=hasMap;
      uniforms.emissive.value=emissive;
      s.renderer.render(s.scene,camera);
    }
    const sun=s.props.frame.sunPositionKm;
    let lightError=null;
    if (sun && anchor.body.sunDirection) {
      const a=anchor.position, expected=center.clone().set(sun[0]-a[0],sun[2]-a[2],a[1]-sun[1]).normalize();
      const actual=center.clone().fromArray(anchor.body.sunDirection).normalize();
      lightError=Math.atan2(expected.clone().cross(actual).length(),expected.dot(actual));
    }
    crossSection={horizontal,vertical,sun_direction_error_rad:lightError,
      antialias:gl.getContextAttributes().antialias, samples:gl.getParameter(gl.SAMPLES)};
  }
  return {at:s.displayedAt, jd_tdb:s.props.frame.jd_tdb, revision:s.props.frame.revision,
    temporal_revision:s.props.frame.temporal_revision,renderer_stable:s.renderer===window.initialRenderer,
    viewport:[width,height],dpr:s.renderer.getPixelRatio(),fov_deg:s.camera.fov,
    camera:s.camera.position.toArray(),camera_target:s.controls.target.toArray(),origin:data.origin,
    calls:info.render.calls,triangles:info.render.triangles,points:info.render.points,
    gpu_resources:{geometries:info.memory.geometries,textures:info.memory.textures,programs:info.programs.length},
    gpu_buffer_bytes_estimate:[...buffers].reduce((a,b)=>a+b.byteLength,0),
    texture_mip_bytes_estimate:textureBytes, js_heap_bytes:performance.memory?.usedJSHeapSize ?? null,
    frame_count:frames,drawn_frame_count:drawnFrames,frame_intervals_ms:deltas,slots:stats.slots,capacity:stats.capacity,
    layer_buffer_bytes:stats.bufferBytes,layer_lod_ms:stats.lodMs,texture_cache:stats.l2?.textureLoads ?? null,
    objects, projections,cross_section:crossSection};
}"""

ACTIVE_PROBE = """async()=>{
  const s=window.probeState(), {camera,controls}=s;
  const saved=camera.position.clone(), offset=saved.clone().sub(controls.target);
  const up=camera.up.clone().normalize(), deltas=[];
  const drawCount=()=>s.drawnFrames ?? s.renderer.info.render.frame;
  let last=await new Promise(requestAnimationFrame);
  const firstFrame=s.frames, firstDraw=drawCount();
  try {
    for(let i=1;i<=36;i++) {
      camera.position.copy(offset).applyAxisAngle(up,.03*Math.sin(i*Math.PI/18)).add(controls.target);
      controls.update();
      const time=await new Promise(requestAnimationFrame);
      deltas.push(time-last);
      last=time;
    }
  } finally {
    camera.position.copy(saved);
    controls.update();
  }
  return {intervals:deltas, frame_count:s.frames-firstFrame, drawn_frame_count:drawCount()-firstDraw};
}"""

SURFACE_REFLECTANCE = """()=>{
  const {camera,renderer,scene,props}=window.probeState();
  const mesh=scene.getObjectByName('physical-body:'+props.centerId);
  const {hasMap,fallbackReflectance}=mesh.material.uniforms;
  if(!hasMap.value || !(fallbackReflectance.value>0))throw Error('Expected a mapped globe with known reflectance');
  const originalReflectance=fallbackReflectance.value;
  const gl=renderer.getContext(), center=mesh.position.clone().project(camera);
  const x=Math.floor((center.x+1)*gl.drawingBufferWidth/2);
  const y=Math.floor((center.y+1)*gl.drawingBufferHeight/2);
  const pixel=()=>{
    renderer.render(scene,camera);
    const bytes=new Uint8Array(4);
    gl.readPixels(x,y,1,1,gl.RGBA,gl.UNSIGNED_BYTE,bytes);
    return Array.from(bytes.slice(0,3));
  };
  try {
    const mapped=pixel();
    fallbackReflectance.value=0;
    const mappedAtZero=pixel();
    hasMap.value=false;
    const fallbackAtZero=pixel();
    fallbackReflectance.value=originalReflectance;
    return {mapped,mappedAtZero,fallbackAtZero,fallback:pixel()};
  } finally {
    hasMap.value=true;
    fallbackReflectance.value=originalReflectance;
    renderer.render(scene,camera);
  }
}"""


def target(browser, body, names):
    browser.evaluate('()=>{window.visualStart=performance.now();return true}')
    focus(browser, body, names[body])
    browser.wait(f'window.probeState()?.props?.centerId==={json.dumps(body)} && !!window.probeState().displayedAt && !window.probeState().pendingDisplay')
    return browser.evaluate('()=>performance.now()-window.visualStart')


def pose(browser, distance):
    browser.evaluate('''()=>{
      const s=window.probeState();
      const earth=s.camera.position.clone().set(0,8,12).normalize();
      const target=s.controls.target;
      if (!target) throw Error('No orbit target');
      s.camera.position.copy(earth.multiplyScalar(DISTANCE)).add(target);
      s.controls.update(); return true;
    }'''.replace('DISTANCE', str(distance)))


def run(output, baseline, browser_url, base, active=False, only_body=None):
    output.mkdir(parents=True, exist_ok=True)
    report = {'phase': 'baseline' if baseline else 'after', 'budgets': BUDGET, 'scenes': {}}
    planets = ('jupiter', 'earth', 'saturn') if baseline else PLANETS
    if only_body:
        planets = (only_body,) if only_body in PLANETS else ()
    with MCP(slow=True,browser_url=browser_url) as browser:
        browser.call('navigate_page', url=base+'/', timeout=45000, initScript=INIT)
        browser.wait('!!window.firstRealFrame && window.probeState()?.props?.bodies?.length === 463')
        report['environment'] = browser.evaluate('''()=>{
          const s=window.probeState(),gl=s.renderer.getContext(),e=gl.getExtension('WEBGL_debug_renderer_info');
            window.initialRenderer=s.renderer;
          return {renderer:e?gl.getParameter(e.UNMASKED_RENDERER_WEBGL):null, agent:navigator.userAgent,
            first_real_frame:window.firstRealFrame};
        }''')
        browser.click('Пауза')
        input_value(browser, 'Дата UTC', DATE)
        browser.wait(f'window.probeState()?.displayedAt?.startsWith({json.dumps(DATE)})')
        names = browser.evaluate('()=>Object.fromEntries(window.probeState().props.bodies.map(o=>[o.id,o.name]))')

        def wait_for_map(body):
            return browser.evaluate('''async()=>{
              const start=performance.now();
              while(performance.now()-start<DEADLINE){
                const value=window.probeState()?.layer.timing().l2.bodies.find(o=>o.id===ID);
                if(value?.visible && value.texture==='loaded')return performance.now()-start;
                if(value?.visible && value.texture==='failed')throw Error('Failed map '+ID);
                await new Promise(requestAnimationFrame);
              }
              throw Error('Map timeout: '+ID+' '+JSON.stringify(window.probeState()?.layer.timing().l2));
            }'''.replace('DEADLINE', str(BUDGET['texture_wait_ms'])).replace('ID', json.dumps(body)))

        def save(label, latency=None, map_body=None):
            texture_wait = wait_for_map(map_body) if map_body else None
            metrics = browser.evaluate(PROBE)
            deltas = metrics.pop('frame_intervals_ms')
            metrics['raf_ms'] = distribution(deltas[1:])
            metrics['target_search_to_frame_ms'] = latency
            if texture_wait is not None:
                metrics['additional_texture_wait_ms'] = texture_wait
            shot = output / f'{label}.png'
            with TemporaryDirectory() as tmp:
                image = Path(tmp) / shot.name
                browser.call('take_screenshot', filePath=str(image.resolve()))
                copyfile(image, shot)
            metrics['screenshot'] = {'path': shot.name, 'sha256':sha256(shot.read_bytes()).hexdigest()}
            if active:
                sweep = browser.evaluate(ACTIVE_PROBE)
                sweep['raf_ms'] = distribution(sweep.pop('intervals')[1:])
                assert sweep['drawn_frame_count'] == sweep['frame_count'] == 36, (label, sweep)
                metrics['active_camera_sweep'] = sweep
            report['scenes'][label] = metrics
            (output/'metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')
            print(label, metrics['calls'], metrics['raf_ms'], flush=True)

        browser.click('Обзор системы')
        browser.wait('window.probeState()?.layer.timing().slots===463 && !!window.probeState().displayedAt')
        save('overview')
        for body in planets:
            latency = target(browser, body, names)
            save(body+'-focus', latency, None if baseline else body)
            if not baseline:
                colors = browser.evaluate(SURFACE_REFLECTANCE)
                assert colors['mapped'] == colors['mappedAtZero'] and any(colors['mapped']), (body, colors)
                assert colors['fallbackAtZero'] == [0, 0, 0] and any(colors['fallback']), (body, colors)
            pose(browser, (12 if body == 'earth' else 30))
            save(body+'-system')
            pose(browser, 5*RADII[body]/100000)
            save(body+'-close', map_body=None if baseline else body)
        if only_body == 'sun':
            save('sun-focus', target(browser, 'sun', names), None if baseline else 'sun')
        if not baseline and only_body is None:
            for body in ('moon', 'moon-jupiter-i', 'moon-jupiter-ii', 'moon-jupiter-iii', 'moon-jupiter-iv', 'sun'):
                save(body+'-focus', target(browser, body, names), body)
            target(browser, 'jupiter', names)
            wait_for_map('jupiter')
            report['occlusion'] = browser.evaluate('''async()=>{
              const s=window.probeState(),layer=s.layer.inspect();
              const moonIndex=layer.rows.findIndex(row=>row.id==='moon-jupiter-i');
              if(moonIndex<0)throw Error('Io is not in the Jupiter selection');
              const moon=s.camera.position.clone().fromArray(layer.render,3*moonIndex);
              s.camera.position.copy(moon.normalize().multiplyScalar(-2.5));
              s.controls.update(); await new Promise(requestAnimationFrame);
              const w=s.renderer.domElement.clientWidth,h=s.renderer.domElement.clientHeight;
              const pick=s.layer.pick(s.camera,w/2,h/2,w,h);
              if(pick!=='jupiter')throw Error('The body in front should receive the pick: '+pick);
              return {foreground:pick,background:'moon-jupiter-i',camera:s.camera.position.toArray()};
            }''')
            save('jupiter-occultation', map_body='jupiter')
            target(browser, 'moon-jupiter-ix', names)
            save('jupiter-weak-moon-focus')
            target(browser, 'earth', names)
            report['lod_zoom'] = browser.evaluate('''async()=>{
              const s=window.probeState(),height=s.renderer.domElement.clientHeight;
              const radius=Math.max(...s.props.bodyModels.get('earth').shape.axes_km)/100000;
              const focal=height*s.camera.projectionMatrix.elements[5]/2;
              const result=[];
              for (const px of [4, 6, 9, 7, 5.1, 4.9, 6, 9]) {
                s.camera.position.set(0,0,Math.hypot(radius,radius*focal/px));
                s.controls.update();
                await new Promise(requestAnimationFrame);await new Promise(requestAnimationFrame);
                const state=s.layer.stats().assignments.find(entry=>entry.id==='earth');
                result.push({px,level:state?.level??null,selected:s.props.selectedId});
              }
              if (result.map(row=>Number(row.level===2)).join('')!=='00111001'
                  || result.some(row=>row.selected!=='earth'))throw Error('Unexpected LOD: '+JSON.stringify(result));
              return result;
            }''')
            browser.click('Обзор системы')
            browser.wait('window.probeState()?.layer.timing().slots===463 && !!window.probeState().displayedAt')
            save('overview-return')
            browser.evaluate('''()=>{
              const original=window.fetch;
              window.restoreTextureFetch=()=>{window.fetch=original;};
              window.fetch=(path,options)=>typeof path==='string' && path.startsWith('/planet-textures/') && path.endsWith('/moon.jpg')
                ? Promise.resolve(new Response('',{status:503})) : original(path,options);
              return true;
            }''')
            target(browser, 'moon', names)
            browser.wait("window.probeState().layer.timing().l2.bodies.some(o=>o.id==='moon' && o.visible && o.texture==='failed')")
            browser.evaluate('()=>{window.restoreTextureFetch();return true}')
            target(browser, 'jupiter', names)
            target(browser, 'moon', names)
            wait_for_map('moon')
            report['texture_recovery'] = {'body':'moon', 'failed_map_preserved_disk':True, 'reentry_loaded':True}
        report['dispose'] = browser.evaluate('''async()=>{
          const s=window.probeState();
          const before={...s.renderer.info.memory};
          s.stellar?.dispose();s.layer.dispose();s.renderer.dispose();
          return {before,after:{...s.renderer.info.memory},slots:s.layer.timing().slots,
            textures:s.layer.timing().l2.resources.textures,method:'production layer and renderer dispose'};
        }''')
    (output/'metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--baseline', action='store_true')
    parser.add_argument('--browser-url')
    parser.add_argument('--base', default='http://localhost:5173')
    parser.add_argument('--active', action='store_true', help='Also measure intervals while changing the camera every frame')
    parser.add_argument('--body', '--planet', choices=(*PLANETS, 'sun'), help='Repeat only the overview and selected body poses')
    args = parser.parse_args()
    run(args.output, args.baseline, args.browser_url, args.base, args.active, args.body)
