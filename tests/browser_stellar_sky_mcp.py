"""Matched Saturn light and measured sky checks in the ordinary Chrome scene."""
import argparse
from hashlib import sha256
import json
from math import asin, cos, dist, hypot, pi, radians, sin
from pathlib import Path
import sqlite3
from shutil import copyfile
from statistics import median
from tempfile import TemporaryDirectory

from browser_navigation_mcp import browser
from browser_planet_visuals_mcp import DATE, target
from browser_real_temporal_mcp import INIT
from browser_sectors_mcp import CAPTURE
from browser_solar_publication_mcp import focus, input_value

SATURN_POSE = """(sign)=>{
  const s=window.probeState(), {camera,controls,scene}=s;
  const entry=s.layer.timing().l2.bodies.find(o=>o.id==='saturn');
  const center=camera.position.clone().fromArray(entry.center);
  const light=camera.position.clone().fromArray(entry.sunDirection);
  s.bodyFocus=null;
  camera.position.copy(center).addScaledVector(light, sign * 5);
  controls.target.copy(center);
  controls.update();
  return true;
}"""

SATURN_SAMPLE = """async()=>{
  await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
  const s=window.probeState(), {camera,controls,renderer,layer,scene}=s, gl=renderer.getContext();
  const origin=layer.inspect(0).origin;
  const frame=s.props.frame, saturn=frame.objects.find(row=>row.id==='saturn');
  const sun=frame.objects.find(row=>row.id==='sun')?.position ?? frame.sunPositionKm;
  const body=layer.timing().l2.bodies.find(o=>o.id==='saturn');
  const mesh=scene.getObjectByName('physical-body:saturn');
  const rings=scene.getObjectByName('physical-rings:saturn');
  const width=gl.drawingBufferWidth, height=gl.drawingBufferHeight;
  const pixels=(x,y,size)=>{
    const bytes=new Uint8Array(size*size*4);
    gl.readPixels(Math.floor(x)-(size-1)/2,Math.floor(y)-(size-1)/2,
                  size,size,gl.RGBA,gl.UNSIGNED_BYTE,bytes);
    return Array.from(bytes).filter((_,i)=>i%4!==3);
  };
  renderer.render(scene,camera);
  // Measure the middle of the B ring along its apparent major axis, outside the globe.
  const ansa=camera.position.clone().fromArray(body.rings.normal)
    .cross(camera.position.clone().sub(mesh.position)).normalize();
  const band=body.rings.bands.find(band=>band.id==='b');
  const ringRadius=(band.inner_radius_km+band.outer_radius_km)/(2*1e5);
  const ring=mesh.position.clone().addScaledVector(ansa,ringRadius).project(camera);
  const p=camera.position, t=controls.target;
  return {center:s.props.centerId, selected:s.props.selectedId, overview:s.props.overview,
    date:s.displayedAt, revision:frame.revision, saturn:saturn.position, sun,
    eye:[origin[0]+1e5*p.x,origin[1]-1e5*p.z,origin[2]+1e5*p.y],
    target:[origin[0]+1e5*t.x,origin[1]-1e5*t.z,origin[2]+1e5*t.y],
    orientation:camera.quaternion.toArray(), fov:camera.fov,
    exposure:layer.timing().l2.exposure, irradiance:body.irradianceAt1Au,
    phase:body.phase, direction:body.sunDirection, texture:body.texture,
    incident:mesh.material.uniforms.incidentLight.value,
    ring_incident:rings.material.uniforms.directLight.value, rings:body.rings,
    rgb:pixels(width/2,height/2,9), ring_rgb:pixels((1+ring.x)*width/2,(1+ring.y)*height/2,5)};
}"""

STAR_PROBE = """async({id,index,occluded})=>{
  const s=window.probeState(), {camera,controls,renderer,scene}=s, gl=renderer.getContext();
  const stars=scene.getObjectByName('physical-stellar-sky');
  const earth=s.layer.timing().l2.bodies.find(body=>body.id==='earth');
  const attrs=stars.geometry.attributes, u=stars.material.uniforms, p=camera.position;
  const xyz=(attr)=>p.clone().fromArray(attr.array,index*3);
  const direction=xyz(attrs.position).addScaledVector(xyz(attrs.motion),u.elapsedYears.value).normalize()
    .addScaledVector(u.observerAU.value,-attrs.parallax.array[index]).normalize();
  p.fromArray(earth.center).addScaledVector(direction,occluded ? -0.35 : 0.35);
  s.bodyFocus=null;
  controls.target.copy(p).add(direction);
  controls.update();
  await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
  const w=gl.drawingBufferWidth,h=gl.drawingBufferHeight;
  const x=Math.floor(w/2)-5,y=Math.floor(h/2)-5,size=11;
  const bytes=new Uint8Array(size*size*4);
  const capture=()=>{
    renderer.render(scene,camera);
    gl.readPixels(x,y,size,size,gl.RGBA,gl.UNSIGNED_BYTE,bytes);
    return Array.from(bytes).filter((_,i)=>i%4!==3);
  };
  const normal=capture();
  stars.visible=false;
  const without=capture();
  stars.visible=true;
  const bulk=new Uint8Array(w*h*4);
  renderer.render(scene,camera);
  gl.readPixels(0,0,w,h,gl.RGBA,gl.UNSIGNED_BYTE,bulk);
  let excessPixels=0;
  for(let i=0;i<bulk.length;i+=4) if(bulk[i]>8 && bulk[i+1]>8 && bulk[i+2]>8) excessPixels++;
  return {id,index,occluded, normal,without, size, framebuffer:[w,h], excessPixels,
    direction:direction.toArray(), observerAU:u.observerAU.value.toArray(), years:u.elapsedYears.value,
    pointStyle:Array.from(attrs.style.array.slice(index*2,index*2+2)),
    calls:renderer.info.render.calls};
}"""

BUDGET = {'pose_km': 0.00001, 'quaternion': 1e-8, 'solar_incident': 0.000002,
          'rgb_channel': 2, 'star_position_rad': 2e-7, 'min_sky_pixels': 300,
          'max_calls': 11}
AU_KM = 149597870.7


def assert_same_saturn_pose(expected, actual):
    for key in ('eye', 'target'):
        assert dist(expected[key], actual[key]) <= BUDGET['pose_km'], key
    assert dist(expected['orientation'], actual['orientation']) <= BUDGET['quaternion']
    for key in ('date', 'revision', 'fov', 'saturn', 'sun'):
        assert expected[key] == actual[key], key
    assert dist(expected['direction'], actual['direction']) < 1e-12


def assert_same_saturn_lighting(expected, actual):
    assert_same_saturn_pose(expected, actual)
    for key in ('incident', 'ring_incident'):
        assert abs(expected[key] - actual[key]) < 1e-10, key
    for key in ('rgb', 'ring_rgb'):
        assert max(abs(a-b) for a,b in zip(expected[key], actual[key])) <= BUDGET['rgb_channel'], key


def stellar_direction(source, years, observer):
    _, ra, dec, _, pm_ra, pm_dec, parallax, sigma = source
    a, d = radians(ra), radians(dec)
    direction = (cos(d)*cos(a), cos(d)*sin(a), sin(d))
    def unit(vector):
        return tuple(value/hypot(*vector) for value in vector)
    mas = pi/(180*3600*1000)
    if pm_ra is not None and pm_dec is not None:
        east = (-sin(a), cos(a), 0)
        north = (-sin(d)*cos(a), -sin(d)*sin(a), cos(d))
        direction = unit([value + years*mas*(pm_ra*e + pm_dec*n)
                          for value,e,n in zip(direction,east,north)])
    x,y,z = direction
    render = (x,z,-y)
    if parallax is not None and sigma and parallax/sigma >= 5:
        render = unit([value-mas*parallax*base for value,base in zip(render,observer)])
    return render


def run(base, phase, gpu, path, date=DATE):
    report = {'phase': phase, 'gpu': gpu, 'date_utc': date + 'Z', 'tolerances': BUDGET}
    with browser(window_size='1440,1087', software=gpu == 'swiftshader') as (m, _):
        m.call('navigate_page', url=base+'/', timeout=45000, initScript=INIT)
        m.wait('!!window.firstRealFrame && window.probeState()?.props?.bodies?.length===463 && !!window.probeState()?.props?.bodyModels?.size')
        m.evaluate(CAPTURE)
        m.click('Пауза')
        input_value(m, 'Дата UTC', date)
        m.wait(f'window.probeState()?.displayedAt?.startsWith({json.dumps(date)})')
        names=m.evaluate('()=>Object.fromEntries(window.probeState().props.bodies.map(b=>[b.id,b.name]))')
        renderer=m.evaluate("""()=>{
          const g=window.probeState().renderer.getContext(), e=g.getExtension('WEBGL_debug_renderer_info');
          return g.getParameter(e.UNMASKED_RENDERER_WEBGL);
        }""")
        report['renderer']=renderer
        assert ('swiftshader' in renderer.lower()) == (gpu == 'swiftshader'), renderer
        def settle_saturn():
            m.wait("""(()=>{
                const s=window.probeState(), f=s.props.frame;
                return f && s.displayedAt===f.evaluated_at && !s.pendingDisplay
                    && f.objects.some(b=>b.id==='saturn') && s.layer.timing().l2.bodies
                        .some(b=>b.id==='saturn' && b.texture==='loaded' && b.rings);
            })()""")
            sample=m.evaluate(SATURN_SAMPLE)
            sample['median_rgb']=[median(sample['rgb'][i::3]) for i in range(3)]
            sample['median_ring_rgb']=[median(sample['ring_rgb'][i::3]) for i in range(3)]
            return sample

        m.click('Обзор системы')
        m.wait("window.probeState()?.props?.overview && window.probeState()?.layer.inspect().rows.length===463")
        m.evaluate('()=>('+SATURN_POSE+')(1)')
        overview=settle_saturn()
        assert overview['selected'] is None and overview['phase'] < 1e-6
        report['saturn']={'overview':overview}
        if phase == 'after':
            m.click('Свободный полёт')
            m.wait('window.probeState()?.flight.enabled && window.probeState()?.rebases>0')
            report['saturn']['flight']=settle_saturn()
            assert_same_saturn_lighting(overview, report['saturn']['flight'])
            focus(m,'saturn',names['saturn'])
            m.wait("window.probeState()?.props?.selectedId==='saturn'")
            report['saturn']['selected_in_flight']=settle_saturn()
            assert_same_saturn_lighting(overview, report['saturn']['selected_in_flight'])
            m.click('Наблюдать '+names['saturn'])
            m.wait("window.probeState()?.props?.centerId==='saturn' && !window.probeState()?.flight.enabled")
        else:
            target(m,'saturn',names)
        m.wait("""(()=>{
          const s=window.probeState(), f=s.props.frame;
          return f?.query?.anchor==='saturn' && s.displayedAt===f.evaluated_at && !s.pendingDisplay;
        })()""")
        m.evaluate('()=>('+SATURN_POSE+')(1)')
        focused=settle_saturn()
        assert_same_saturn_pose(overview, focused)
        sun_to_saturn=dist(overview['sun'], overview['saturn'])
        assert abs(overview['irradiance'] - (AU_KM/sun_to_saturn)**2) < 1e-12
        if phase == 'before':
            assert overview['incident'] < 0.02 and focused['incident'] > 0.95
        else:
            expected_incident=(dist(overview['sun'], overview['eye'])/sun_to_saturn)**2
            assert abs(overview['incident'] - expected_incident) < BUDGET['solar_incident']
            assert min(overview['median_rgb']) > 35, overview['median_rgb']
            if overview['ring_incident'] > 0.1:
                assert min(overview['median_ring_rgb']) > 10, overview['median_ring_rgb']
            assert_same_saturn_lighting(overview, focused)
        report['saturn']['focused']=focused
        m.evaluate('()=>('+SATURN_POSE+')(-1)')
        night=settle_saturn()
        assert night['phase'] > pi - 1e-6, night['phase']
        assert min(night['rgb']) == max(night['rgb']) == 0
        report['saturn']['night']=night
        print('Saturn identical-pose incident', focused['incident'], overview['incident'],
              'RGB', focused['median_rgb'], overview['median_rgb'], flush=True)
        if phase == 'after':
            target(m,'earth',names)
            m.wait("window.probeState().stellar.inspect()?.visible && window.probeState().layer.timing().l2.visible.includes('earth')")
            sky=m.evaluate("""()=>{
              const s=window.probeState(), f=s.props.frame, l=s.layer.inspect();
              return {stellar:s.stellar.inspect(), local_ids:l.rows.map(r=>r.id), distant:l.skyRows,
                supported:s.props.bodies.length, resident:window.__sectorManager.inspect().residentObjects,
                slots:s.layer.stats().slots, revision:f.revision, temporal_revision:f.temporal_revision,
                registry_revision:f.registry_revision, jd_tdb:f.jd_tdb,
                same_renderer:s.renderer===window.__originalRenderer};
            }""")
            assert sky['same_renderer'] and sky['stellar']['count']==12192 and sky['supported']==463, sky
            assert set(row['id'] for row in sky['distant'])=={'mercury','venus','mars','jupiter','saturn','uranus','neptune'}
            assert sky['slots']==sky['resident']+len(sky['distant'])==len(sky['local_ids'])+len(sky['distant'])
            report['earth_sky']=sky
            report['stars']={}
            with sqlite3.connect('data/stellar/bright-stars.sqlite') as db:
                indices=[row[0] for row in db.execute('SELECT id FROM stars ORDER BY id')]
                for label, sql, hidden in [('sirius', 'hip_id=32349', False),
                                           ('faint', 'g_mag>6.49 ORDER BY id LIMIT 1', False),
                                           ('sirius_hidden', 'hip_id=32349', True)]:
                    source=db.execute('SELECT id,ra_deg,dec_deg,g_mag,pm_ra_cos_dec_mas_yr,pm_dec_mas_yr,'
                                      'parallax_mas,parallax_error_mas FROM stars WHERE '+sql).fetchone()
                    ident,ra,dec,mag=source[:4]
                    probe=m.evaluate('()=>('+STAR_PROBE+')('+json.dumps({'id':ident,'index':indices.index(ident),
                                                                          'occluded':hidden})+')')
                    signal=sum(abs(x-y) for x,y in zip(probe.pop('normal'),probe.pop('without')))
                    if hidden: assert signal==0,probe
                    else: assert signal>0 and probe['excessPixels']>=BUDGET['min_sky_pixels'], probe
                    assert probe['calls']<=BUDGET['max_calls'], probe
                    expected=stellar_direction(source,probe['years'],probe['observerAU'])
                    error_rad=2*asin(dist(expected,probe['direction'])/2)
                    assert error_rad<=BUDGET['star_position_rad'],(label,error_rad)
                    report['stars'][label]=dict(probe,expected_catalog=[ra,dec,mag],signal=signal,
                                               direction_error_rad=error_rad)
                    print(label, 'RGB signal', signal, 'background pixels',probe['excessPixels'],flush=True)
                    if label=='sirius' and gpu=='hardware':
                        shot=path.with_name(path.stem+'.png')
                        with TemporaryDirectory() as directory:
                            temporary=Path(directory)/shot.name
                            m.call('take_screenshot', filePath=str(temporary.resolve()))
                            copyfile(temporary,shot)
                        report['screenshot']={'path':str(shot),'sha256':sha256(shot.read_bytes()).hexdigest()}
            assert report['stars']['sirius']['signal'] > 6*report['stars']['faint']['signal']
            report['dispose']=m.evaluate("""()=>{
              const s=window.probeState();
              s.stellar.dispose(); s.layer.dispose(); s.renderer.render(s.scene,s.camera);
              return {memory:s.renderer.info.memory, programs:s.renderer.info.programs.length,
                sky:s.stellar.inspect(), slots:s.layer.stats().slots};
            }""")
            assert report['dispose']=={'memory':{'geometries':0,'textures':0},'programs':0,'sky':None,'slots':0}
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n')


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base',default='http://localhost:5173')
    p.add_argument('--phase',choices=['before','after'],default='after')
    p.add_argument('--gpu',choices=['hardware','swiftshader'],default='hardware')
    p.add_argument('--date',default=DATE,help='UTC as YYYY-MM-DDTHH:MM:SS')
    p.add_argument('--report',type=Path,required=True)
    a=p.parse_args()
    run(a.base,a.phase,a.gpu,a.report,a.date)
