"""Paired ordinary Compose/WebGL Sun visibility and Earth surface checks."""
import argparse
from hashlib import sha256
import json
from math import cos, dist, hypot, pi, radians, sin
from pathlib import Path
from shutil import copyfile
import subprocess
from tempfile import TemporaryDirectory

from browser_navigation_mcp import browser
from browser_planet_visuals_mcp import ACTIVE_PROBE, DATE, pose, target
from browser_real_temporal_mcp import INIT, distribution
from browser_sectors_mcp import CAPTURE
from browser_solar_publication_mcp import input_value
from solar_projection_oracle import (KM_PER_RENDER_UNIT, SUN_RADIUS_KM, angle_rad, camera_space,
                                     focal_css, ray_direction_render, ray_ellipsoid_distance,
                                     ray_sphere_distance, render_position, rotate,
                                     solar_scan_limits, solar_silhouette)


BUDGET = {
    'center_css_px': 0.5, 'diameter_css_px': 1, 'center_km': 0.001,
    'earth_coordinate_deg': 0.5, 'earth_uv_deg': 0.5, 'earth_rotation_rad': 1e-6,
    'texture_color_channel': 48, 'subpixel_linear_area_device_px2': 0.01,
    'sun_direction_rad': 1e-6,
    'overview_draw_calls': 3, 'local_draw_calls': 11,
    'active_p95_ms': {'hardware': 16.8, 'swiftshader': 80},
    'texture_mip_bytes': 48 * 1024 * 1024, 'texture_wait_ms': 8000,
}
DATES = ('2000-01-01T12:00:00', '2010-01-01T06:00:00', '2024-03-20T03:06:00',
         '2026-11-25T12:34:56', '2026-11-25T18:34:56', '2026-11-25T12:34:56')
SUN_CAMERA = """input=>{
  const [mode,dx=0,dy=0]=Array.isArray(input)?input:[input];
  const s=window.probeState(), {camera,controls}=s;
  const vector=(x,y,z)=>camera.position.clone().set(x,y,z);
  const [x,y,z]=s.props.frame.sunPositionKm.map((v,i)=>v-s.layer.inspect().origin[i]);
  const sun=vector(x,z,-y).multiplyScalar(1e-5), axis=sun.clone().normalize();
  const side=vector(0,1,0).cross(axis).normalize();
  const setback=5*s.props.bodyModels.get(s.props.centerId).shape.axes_km[0]/100000;
  camera.position.copy(axis).multiplyScalar(-setback);
  if (mode==='partial') camera.position.addScaledVector(side, 6367/100000);
  if (mode==='clear' || mode==='offscreen') camera.position.copy(side).multiplyScalar(setback);
  controls.target.copy(camera.position).add(sun.clone().sub(camera.position).normalize());
  if (mode==='offscreen') controls.target.copy(camera.position).addScaledVector(axis,-1);
  camera.up.set(0,1,0);
  controls.update();
  if(dx||dy){
    const focal=s.renderer.domElement.clientHeight*camera.projectionMatrix.elements[5]/2;
    controls.target.add(vector(dx/focal,dy/focal,0).applyQuaternion(camera.quaternion));
    controls.update();
  }
  return camera.position.toArray();
}"""
EARTH_CAMERA = """([lon,lat,radii=5])=>{
  const s=window.probeState(), {camera,controls}=s;
  const mesh=s.scene.getObjectByName('physical-body:earth');
  if(!mesh)throw Error('Earth mesh missing');
  const longitude=lon*Math.PI/180, latitude=lat*Math.PI/180;
  const normal=camera.position.clone().set(Math.cos(latitude)*Math.cos(longitude),
    Math.sin(latitude),-Math.cos(latitude)*Math.sin(longitude)).applyQuaternion(mesh.quaternion);
  camera.position.copy(normal).multiplyScalar(radii*6378.1366/100000).add(mesh.position);
  camera.up.set(0,1,0).applyQuaternion(mesh.quaternion);
  controls.target.copy(mesh.position);
  controls.update();
  return camera.position.toArray();
}"""
STATE = """()=>{
  const s=window.probeState(), {camera,controls,renderer,layer}=s, frame=s.props.frame;
  const inspected=layer.inspect(), stats=layer.stats(), gl=renderer.getContext();
  const rect=renderer.domElement.getBoundingClientRect();
  const row=inspected.rows.find(r=>r.id==='sun'), sun=frame.sunPositionKm || row?.position;
  let sunRender=null, sunPixel=null, sunPick=null, sunClip=null, pixels=null;
  const index=inspected.rows.findIndex(r=>r.id==='sun');
  if(index>=0) sunRender=inspected.render.slice(3*index,3*index+3);
  if(sun){
    const [x,y,z]=sun.map((v,i)=>(v-inspected.origin[i])/100000);
    const projected=camera.position.clone().set(x,z,-y).project(camera);
    sunClip=projected.toArray();
    sunPixel=[(projected.x+1)*rect.width/2,(1-projected.y)*rect.height/2];
    if(Math.abs(projected.z)<=1 && sunPixel[0]>=0 && sunPixel[0]<rect.width
        && sunPixel[1]>=0 && sunPixel[1]<rect.height){
      sunPick=layer.pick(camera,...sunPixel,rect.width,rect.height);
      renderer.render(s.scene,camera);
      const w=gl.drawingBufferWidth,h=gl.drawingBufferHeight,size=19,half=(size-1)/2;
      const cx=Math.floor(sunPixel[0]*w/rect.width),cy=Math.floor((rect.height-sunPixel[1])*h/rect.height);
      if(cx>=half && cx+half<w && cy>=half && cy+half<h){
        const bytes=new Uint8Array(size*size*4);
        gl.readPixels(cx-half,cy-half,size,size,gl.RGBA,gl.UNSIGNED_BYTE,bytes);
        pixels={size, lower_left:[cx-half,cy-half], rgb:Array.from(bytes).filter((_,i)=>i%4!==3)};
      }
    }
  }
  const focal=camera.projectionMatrix.elements[5]*rect.height/2;
  const budget=window.__sectorManager.inspect();
  const {objects, hierarchy, ...binding}=frame;
  return {
    displayed_at:s.displayedAt, binding, object_ids:objects.map(r=>r.id),
    sector_ids:hierarchy?.sectors?.map(r=>r.id) ?? (frame.sector?[frame.sector]:[]),
    rows:objects.filter(r=>r.id==='sun'||r.id===s.props.centerId||r.id==='earth'||r.id==='moon'),
    camera_position:camera.position.toArray(), camera_target:controls.target.toArray(),
    camera_quaternion:camera.quaternion.toArray(), camera_up:camera.up.toArray(), fov_deg:camera.fov,
    near:camera.near, far:camera.far, focal_css_px:focal,
    viewport:[rect.width,rect.height], framebuffer:[gl.drawingBufferWidth,gl.drawingBufferHeight],
    dpr:renderer.getPixelRatio(), origin_km:inspected.origin, neighborhood:s.neighborhood,
    center_id:s.props.centerId, selected_id:s.props.selectedId, overview:s.props.overview,
    sun_render:sunRender, sun_screen_css_px:sunPixel, sun_pick:sunPick, sun_pixels:pixels,
    sun_clip:sunClip, solar_mesh_count:s.scene.children.filter(o=>o.name==='physical-body:sun').length,
    sun_body:stats.l2.bodies.find(o=>o.id==='sun') ?? null,
    sun_representatives:inspected.rows.filter(r=>r.id==='sun').length,
    sun_assignment:stats.assignments.find(r=>r.id==='sun') ?? null,
    body_models:Object.fromEntries(['earth','sun'].map(id=>[id,s.props.bodyModels.get(id)])),
    l2:stats.l2, slots:stats.slots, capacity:stats.capacity, layer_buffer_bytes:stats.bufferBytes,
    sky_ids:(inspected.skyRows??[]).map(row=>row.id), stellar:s.stellar?.inspect()??null,
    manager:budget, renderer_stable:renderer===window.__originalRenderer, calls:renderer.info.render.calls,
    memory:renderer.info.memory, programs:renderer.info.programs.length,
  };
}"""
SOLAR_MASK = """()=>{
  const s=window.probeState(), {renderer,camera,scene}=s, gl=renderer.getContext();
  const sun=scene.getObjectByName('physical-body:sun'), earth=scene.getObjectByName('physical-body:earth');
  if(!sun)return null;
  const w=gl.drawingBufferWidth,h=gl.drawingBufferHeight, size=21;
  const p=sun.position.clone().project(camera),half=(size-1)/2;
  const x=Math.floor((p.x+1)*w/2)-half, y=Math.floor((p.y+1)*h/2)-half;
  if(x<0||y<0||x+size>w||y+size>h)return null;
  const visible=scene.children.filter(o=>o.visible&&o!==sun&&o!==earth);
  const background=scene.background;
  const save=mesh=>mesh&&{
    tint:mesh.material.uniforms.tint.value.clone(), map:mesh.material.uniforms.hasMap?.value,
    emissive:mesh.material.uniforms.emissive?.value, visible:mesh.visible,
  };
  const sunState=save(sun), earthState=save(earth);
  function mask(mesh, value){
    if(!mesh)return;
    const u=mesh.material.uniforms;
    u.tint.value.setRGB(value,value,value);
    if(u.hasMap)u.hasMap.value=false;
    if(u.emissive)u.emissive.value=true;
  }
  function restore(mesh, value){
    if(!mesh)return;
    const u=mesh.material.uniforms;
    u.tint.value.copy(value.tint);
    if(u.hasMap)u.hasMap.value=value.map;
    if(u.emissive)u.emissive.value=value.emissive;
    mesh.visible=value.visible;
  }
  function pixels(){
    renderer.render(scene,camera);
    const rgba=new Uint8Array(size*size*4);
    gl.readPixels(x,y,size,size,gl.RGBA,gl.UNSIGNED_BYTE,rgba);
    return Array.from(rgba.filter((_,i)=>i%4===0));
  }
  try{
    visible.forEach(o=>{o.visible=false;});
    scene.background=background.clone().setRGB(0,0,0);
    mask(sun,1);mask(earth,0);
    const withEarth=pixels();
    if(earth)earth.visible=false;
    return {size, lower_left:[x,y], with_earth:withEarth, isolated:pixels(),
      samples:gl.getParameter(gl.SAMPLES)};
  }finally{
    restore(sun,sunState);restore(earth,earthState);
    scene.background=background;visible.forEach(o=>{o.visible=true;});
    renderer.render(scene,camera);
  }
}"""
EARTH_UV = """([lon,lat])=>{
  const s=window.probeState(), {camera,renderer,scene}=s, gl=renderer.getContext();
  const mesh=scene.getObjectByName('physical-body:earth'), material=mesh.material;
  const tex=material.uniforms.surface.value;
  if(!tex?.image)throw Error('Expected uploaded Earth texture');
  const radians=Math.PI/180, l=lon*radians, b=lat*radians;
  const n=mesh.position.clone().set(Math.cos(b)*Math.cos(l),Math.sin(b),-Math.cos(b)*Math.sin(l));
  const scaled=n.clone().multiply(mesh.scale);
  const surface=scaled.clone().multiply(mesh.scale).divideScalar(scaled.length())
    .applyQuaternion(mesh.quaternion).add(mesh.position);
  const projected=surface.clone().project(camera);
  const w=gl.drawingBufferWidth,h=gl.drawingBufferHeight;
  const x=Math.floor((projected.x+1)*w/2),y=Math.floor((projected.y+1)*h/2);
  if(x<1||x>=w-1||y<1||y>=h-1)throw Error('Off-screen landmark');
  const capture=()=>{
    renderer.render(scene,camera);
    const rgba=new Uint8Array(4);
    gl.readPixels(x,y,1,1,gl.RGBA,gl.UNSIGNED_BYTE,rgba);
    return Array.from(rgba.slice(0,3));
  };
  const standardMap=material.uniforms.emissive.value;
  const hidden=scene.children.filter(o=>o.visible&&o!==mesh);
  let probe=window.earthUvMaterial;
  if(!probe){
    probe=window.earthUvMaterial=material.clone();
    probe.uniforms=material.uniforms;
    probe.fragmentShader=`#include <logdepthbuf_pars_fragment>
      varying vec2 surfaceUv;
      void main(){
        #include <logdepthbuf_fragment>
        vec2 code=floor(clamp(surfaceUv,0.,1.)*4095.+.5);
        gl_FragColor=vec4(floor(code.x/16.),mod(code.x,16.)*16.+floor(code.y/256.),
          mod(code.y,256.),255.)/255.;
      }`;
  }
  try{
    hidden.forEach(o=>{o.visible=false;});
    material.uniforms.emissive.value=true;
    const rendered=capture();
    mesh.material=probe;
    const [r,g,b]=capture();
    const uv=[(r*16+Math.floor(g/16))/4095,((g%16)*256+b)/4095];
    const canvas=document.createElement('canvas');
    const {width,height}=tex.image;
    canvas.width=width;canvas.height=height;
    const ctx=canvas.getContext('2d',{willReadFrequently:true});
    ctx.drawImage(tex.image,0,0);
    // WebGL's sRGB internal format decodes samples before bilinear filtering.
    const linear=byte=>{
      const value=byte/255;
      return value<=0.04045 ? value/12.92 : ((value+0.055)/1.055)**2.4;
    };
    const srgb=value=>255*(value<=0.0031308 ? 12.92*value : 1.055*value**(1/2.4)-0.055);
    const sx=uv[0]*width-.5, sy=uv[1]*height-.5;
    const ix=Math.floor(sx), iy=Math.floor(sy), fx=sx-ix, fy=sy-iy;
    const rgb=[0,0,0];
    for(const [dx,wx] of [[0,1-fx],[1,fx]]){
      for(const [dy,wy] of [[0,1-fy],[1,fy]]){
        const pixel=ctx.getImageData((ix+dx+width)%width,Math.max(0,Math.min(height-1,iy+dy)),1,1).data;
        for(let i=0;i<3;i++)rgb[i]+=linear(pixel[i])*wx*wy;
      }
    }
    return {mesh:centerBinding(mesh),camera:camera.position.toArray(),
      camera_quaternion:camera.quaternion.toArray(), axes:mesh.scale.toArray(),
      viewport:[renderer.domElement.clientWidth,renderer.domElement.clientHeight], fov_deg:camera.fov,
      screen_point:[(projected.x+1)*w/2,(1-projected.y)*h/2], sampled_pixel:[x,h-1-y],
      uv, rendered_rgb:rendered, texture_rgb:rgb.map(v=>Math.round(srgb(v))), texture_dimensions:[width,height],
      material:{longitudeSign:material.uniforms.longitudeSign.value,
        longitudeOffset:material.uniforms.longitudeOffset.value,
        northAtTop:material.uniforms.northAtTop.value, graphicLatitude:material.uniforms.graphicLatitude.value},
      repeat_wrap_s:tex.wrapS===1000};
  }finally{
    material.uniforms.emissive.value=standardMap;
    mesh.material=material;hidden.forEach(o=>{o.visible=true;});
    renderer.render(scene,camera);
  }
  function centerBinding(object){
    return {center:object.position.toArray(), quaternion:object.quaternion.toArray()};
  }
}"""
SETTLE = '''async()=>{
  const s=window.probeState(), deadline=performance.now()+8000;
  await new Promise(requestAnimationFrame);
  while(s.pendingDisplay || !s.displayedAt || window.__sectorManager.current){
    if(performance.now()>deadline)throw Error('Frame presentation deadline');
    await new Promise(requestAnimationFrame);
  }
  for(let i=0;i<4;i++)await new Promise(requestAnimationFrame);
  return true;
}'''
WAIT_EARTH = """async()=>{
  const start=performance.now();
  while(performance.now()-start<8000){
    const earth=window.probeState().layer.timing().l2.bodies.find(b=>b.id==='earth');
    if(earth?.visible&&earth.texture==='loaded')return performance.now()-start;
    if(earth?.texture==='failed')throw Error('Earth texture failure: '+earth.textureError);
    await new Promise(requestAnimationFrame);
  }
  throw Error('Earth texture deadline');
}"""


def validate_sun(label, state, mask, occluder_id='earth'):
    sun = state['binding']['sunPositionKm']
    center = render_position(sun, state['origin_km'])
    eye, quaternion = state['camera_position'], state['camera_quaternion']
    geometry = camera_space(center, eye, quaternion)
    assert state['body_models']['sun']['shape']['axes_km'] == [SUN_RADIUS_KM]*3
    body = state['sun_body']
    error_km = dist(center, body['center'])*KM_PER_RENDER_UNIT
    assert error_km <= BUDGET['center_km']
    assert state['sun_representatives'] == 0, 'Display-only Sun leaked into sector residency'
    if label == 'offscreen':
        assert geometry[2] < 0 and state['solar_mesh_count'] == 0 and state['sun_pick'] is None
        return {'distance_km': hypot(*geometry)*KM_PER_RENDER_UNIT, 'camera_depth_render': geometry[2],
                'center_error_km': error_km}

    assert state['solar_mesh_count'] == 1 and body['solarRepresentation'] == 'compact'
    width, height = state['viewport']
    geometry = tuple(v*KM_PER_RENDER_UNIT for v in geometry)
    fov = state['fov_deg']
    silhouette = solar_silhouette(geometry, (width, height), fov)
    center_error = dist(silhouette['center_css'], state['sun_screen_css_px'])
    assert center_error <= BUDGET['center_css_px'], (label, center_error)
    diameter_error = abs(body['radiusPx']*2 - silhouette['diameter_css'][0])
    assert diameter_error <= BUDGET['center_css_px'], (label, diameter_error)
    fw, fh = state['framebuffer']
    px_w, px_h = width/fw, height/fh
    x, y = mask['lower_left']
    n = mask['size']
    c_x, c_y = silhouette['center_css']
    j = int((height-c_y)/px_h)-y
    i = int(c_x/px_w)-x
    horizontal = solar_scan_limits(geometry, (width, height), fov, height-(y+j+.5)*px_h,
                                   horizontal=True)
    vertical = solar_scan_limits(geometry, (width, height), fov, (x+i+.5)*px_w,
                                 horizontal=False)
    expected_chords = [bounds[1]-bounds[0] if bounds else 0 for bounds in (horizontal, vertical)]
    isolated = mask['isolated']
    diameters = [sum(isolated[j*n:(j+1)*n])/255*px_w, sum(isolated[i::n])/255*px_h]
    diameter_errors = [abs(a-b) for a,b in zip(diameters, expected_chords, strict=True)]
    assert max(diameter_errors) <= BUDGET['diameter_css_px'], (label, diameter_errors)
    coverage = sum(isolated)/255
    assert coverage > 0, label
    raster_center = [
        sum((x+t%n+.5)*px_w*v for t,v in enumerate(isolated))/sum(isolated),
        sum((height-(y+t//n+.5)*px_h)*v for t,v in enumerate(isolated))/sum(isolated),
    ]
    raster_center_error = dist(raster_center, silhouette['limb_center_css'])
    assert raster_center_error <= BUDGET['center_css_px'], (label, raster_center_error)
    earth = next(o for o in state['l2']['bodies'] if o['id'] == occluder_id)
    earth_axes = [v/KM_PER_RENDER_UNIT for v in earth['axesKm']]
    from_eye = tuple(v-d for v,d in zip(center, eye, strict=True))
    from_surface = tuple(v-d for v,d in zip(center, earth['center'], strict=True))
    light_error = angle_rad(from_surface, earth['sunDirection'])
    assert light_error <= BUDGET['sun_direction_rad']
    earth_hit_count = clear_count = 0
    unambiguous = {'visible': 0, 'occluded': 0}

    def behind_earth(css):
        ray = ray_direction_render(css, [width,height], fov, quaternion)
        solar_hit = ray_sphere_distance(from_eye, ray, SUN_RADIUS_KM/KM_PER_RENDER_UNIT)
        if solar_hit is None:
            return None
        earth_hit = ray_ellipsoid_distance(eye, ray, earth['center'], earth_axes, earth['quaternion'])
        return earth_hit is not None and earth_hit < solar_hit

    for t, value in enumerate(isolated):
        if value != 255:
            continue
        css = ((x+t%n+.5)*px_w, height-(y+t//n+.5)*px_h)
        blocked = behind_earth(css)
        assert blocked is not None
        if blocked:
            earth_hit_count += 1
        else:
            clear_count += 1
        edges = {behind_earth((css[0]+dx*px_w, css[1]+dy*px_h))
                 for dx in (-.5,.5) for dy in (-.5,.5)}
        if edges == {True}:
            assert mask['with_earth'][t] == 0
            unambiguous['occluded'] += 1
        elif edges == {False}:
            assert mask['with_earth'][t] == 255
            unambiguous['visible'] += 1
    visible = sum(mask['with_earth'])/255
    if label == 'clear':
        assert earth_hit_count == 0 and visible == coverage and state['sun_pick'] == 'sun'
    elif label == 'partial':
        assert earth_hit_count >= 2 and clear_count >= 2 and 2 <= visible <= coverage-2
        assert min(unambiguous.values()) >= 2
    else:
        assert clear_count == 0 and visible == 0 and state['sun_pick'] == 'earth'
    return {**silhouette, 'center_error_css_px': center_error, 'center_error_km': error_km,
            'lod_diameter_error_css_px': diameter_error,
            'solar_light_direction_error_rad':light_error,
            'raster_center_error_css_px': raster_center_error, 'raster_chords_css_px': diameters,
            'raster_chord_error_css_px': diameter_errors, 'isolated_pixel_coverage': coverage,
            'visible_pixel_coverage': visible, 'oracle_clear_pixel_centers': clear_count,
            'oracle_occluded_pixel_centers': earth_hit_count, 'unambiguous_pixel_matches': unambiguous}


def validate_subpixel_sun(state, mask):
    assert state['solar_mesh_count'] == 1 and state['sun_body']['solarRepresentation'] == 'subpixel'
    assert state['sun_representatives'] == 0 and state['sun_pick'] == 'sun'
    center = render_position(state['binding']['sunPositionKm'], state['origin_km'])
    assert dist(center, state['sun_body']['center'])*KM_PER_RENDER_UNIT <= BUDGET['center_km']
    camera_xyz = camera_space(center, state['camera_position'], state['camera_quaternion'])
    width,height = state['viewport']
    fw,fh = state['framebuffer']
    silhouette = solar_silhouette([v*KM_PER_RENDER_UNIT for v in camera_xyz], (width,height), state['fov_deg'])
    a,b = silhouette['diameter_css']
    area = pi*a*b/4 * fw/width * fh/height
    assert max(a*fw/width, b*fh/height) < 1
    assert abs(state['sun_body']['solarCoverageAreaPx2']-area) <= 1e-6

    def linear(value):
        value /= 255
        return value/12.92 if value <= 0.04045 else ((value+0.055)/1.055)**2.4

    weights = [linear(value) for value in mask['isolated']]
    visible = sum(weights)
    assert 0 < sum(value>0 for value in weights) <= 4
    assert mask['isolated'] == mask['with_earth']
    error = abs(visible-area)
    assert error <= BUDGET['subpixel_linear_area_device_px2'], (visible, area)
    x,y = mask['lower_left']
    n = mask['size']
    centroid = (sum((x+i%n+.5)*value for i,value in enumerate(weights))/visible * width/fw,
                height-sum((y+i//n+.5)*value for i,value in enumerate(weights))/visible * height/fh)
    center_error = dist(centroid, silhouette['center_css'])
    assert center_error <= BUDGET['center_css_px'], center_error
    return {**silhouette,'linear_area_device_px2':visible,'expected_area_device_px2':area,
            'area_error_device_px2':error,'raster_center_error_css_px':center_error,
            'nonzero_device_pixels':sum(value>0 for value in weights)}


def validate_earth_uv(control, measured):
    lon, lat = control['reference_lon_lat_deg']
    l, b = radians(lon), radians(lat)
    normal = (cos(b)*cos(l), sin(b), -cos(b)*sin(l))
    axes = measured['axes']
    length = hypot(*(n*a for n,a in zip(normal, axes, strict=True)))
    foot = tuple(n*a*a/length for n,a in zip(normal, axes, strict=True))
    world = tuple(a+b for a,b in zip(rotate(foot, measured['mesh']['quaternion']),
                                      measured['mesh']['center'], strict=True))
    x, y, z = camera_space(world, measured['camera'], measured['camera_quaternion'])
    width, height = measured['viewport']
    focal = focal_css((width, height), measured['fov_deg'])
    pixel = (width/2+x*focal/z, height/2-y*focal/z)
    error_px = dist(pixel, measured['screen_point'])
    u, v = measured['uv']
    error_uv = [abs((360*u-180-lon+180)%360-180), abs(180*v-90-lat)]
    color_error = max(abs(a-b) for a,b in zip(measured['texture_rgb'], measured['rendered_rgb'], strict=True))
    assert error_px <= BUDGET['center_css_px'] and max(error_uv) <= BUDGET['earth_uv_deg'], (control, measured)
    assert color_error <= BUDGET['texture_color_channel'], (control, measured)
    assert measured['texture_dimensions'] == [2048, 1024] and measured['repeat_wrap_s']
    assert measured['material'] == {'longitudeSign':1,'longitudeOffset':-0.5,
                                    'northAtTop':True,'graphicLatitude':True}
    return {**measured, 'control': control['name'], 'reference_lon_lat_deg': [lon,lat],
            'projected_css_px': pixel, 'screen_error_css_px': error_px,
            'lon_lat_error_deg': error_uv, 'rgb_channel_error':color_error}


def run(output, phase, gpu, base, landmarks):
    output.mkdir(parents=True, exist_ok=True)
    report = {'phase': phase, 'gpu': gpu, 'budgets': BUDGET, 'scenes': {}}

    def write():
        (output / 'metrics.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')

    with browser(window_size='1440,1087', software=gpu == 'swiftshader') as (m, debug_url):
        m.call('navigate_page', url=base+'/', timeout=45000, initScript=INIT)
        m.wait('!!window.firstRealFrame && window.probeState()?.props?.bodies?.length===463 && !!window.probeState()?.props?.bodyModels?.size')
        m.evaluate(CAPTURE)
        report['environment'] = m.evaluate('''()=>{
          const gl=window.probeState().renderer.getContext(), debug=gl.getExtension('WEBGL_debug_renderer_info');
          return {renderer:debug?gl.getParameter(debug.UNMASKED_RENDERER_WEBGL):null,
            user_agent:navigator.userAgent, first_frame:window.firstRealFrame};
        }''')
        renderer = report['environment']['renderer']
        assert renderer and ('swiftshader' in renderer.lower()) == (gpu == 'swiftshader'), renderer
        m.click('Пауза')
        input_value(m, 'Дата UTC', DATE)
        m.wait(f'window.probeState()?.displayedAt?.startsWith({json.dumps(DATE)})')
        names = m.evaluate('()=>Object.fromEntries(window.probeState().props.bodies.map(b=>[b.id,b.name]))')

        def call(function, arg):
            return m.evaluate(f'()=>({function})({json.dumps(arg)})')

        def save(label, paired=False, screenshot=True):
            m.evaluate(SETTLE)
            state = m.evaluate(STATE)
            assert state['renderer_stable'], label
            assert state['displayed_at'] == state['binding']['evaluated_at'], label
            assert len(state['object_ids']) == state['manager']['residentObjects']
            assert state['slots'] == len(state['object_ids']) + len(state['sky_ids'])
            assert state['capacity'] <= 4096 and state['l2']['textureLoads']['reservedBytes'] <= BUDGET['texture_mip_bytes']
            if screenshot:
                shot = output / (label + '.png')
                with TemporaryDirectory() as directory:
                    temporary = Path(directory) / shot.name
                    m.call('take_screenshot', filePath=str(temporary.resolve()))
                    copyfile(temporary, shot)
                state['screenshot'] = {'file': shot.name, 'sha256': sha256(shot.read_bytes()).hexdigest()}
            if paired:
                active = m.evaluate(ACTIVE_PROBE)
                assert active['drawn_frame_count'] == active['frame_count'] == 36, active
                active['raf_ms'] = distribution(active.pop('intervals')[1:])
                state['active'] = active
            report['scenes'][label] = state
            write()
            print(label, state['slots'], state['calls'], state['sun_pick'],
                  state.get('active', {}).get('raf_ms', {}).get('p95'), flush=True)
            return state

        m.click('Обзор системы')
        m.wait('window.probeState()?.props?.overview && window.probeState()?.props?.frame?.objects?.length===463')
        save('overview', paired=True)
        target(m, 'earth', names)
        m.evaluate(WAIT_EARTH)
        save('earth-focus', paired=True)
        pose(m, 12)
        save('earth-moon-system', paired=True)
        for label, lon, lat in [('earth-greenwich', 0, 25), ('earth-east', 120, -25),
                                ('earth-dateline', 180, -25), ('earth-west', -100, 20)]:
            call(EARTH_CAMERA, [lon, lat])
            save(label)
        for mode in ('clear', 'partial', 'full', 'offscreen'):
            call(SUN_CAMERA, mode)
            state = save('sun-'+mode)
            assert 'sun' not in state['object_ids'] and state['binding']['sunPositionKm'], mode
            if phase == 'before':
                assert state['sun_representatives'] == 0, mode
            else:
                mask = m.evaluate(SOLAR_MASK)
                state['solar_mask'] = mask
                state['oracle'] = validate_sun(mode, state, mask)
                write()
        for body in ('jupiter', 'saturn'):
            target(m, body, names)
            m.wait(f'window.probeState().layer.timing().l2.bodies.some(o=>o.id==={json.dumps(body)}&&o.visible&&o.texture==="loaded")')
            save(body+'-focus', paired=True)
        if phase == 'after':
            assert report['scenes']['overview']['sun_pick'] == 'sun'
            def solar_subpixel(label, offset):
                call(SUN_CAMERA, ['clear', *offset])
                state = save(label)
                state['solar_mask'] = m.evaluate(SOLAR_MASK)
                state['oracle'] = validate_subpixel_sun(state, state['solar_mask'])
                write()

            solar_subpixel('near-saturn-sun', [0,0])
            target(m, 'neptune', names)
            solar_subpixel('near-neptune-sun', [0,0])
            solar_subpixel('near-neptune-sun-offset', [.42,-.33])
            target(m, 'earth', names)
            call(SUN_CAMERA, 'clear')
            m.evaluate(SETTLE)
            coords = m.evaluate('''()=>{
              const r=window.probeState().renderer.domElement.getBoundingClientRect();
              return [r.left+r.width/2,r.top+r.height/2];
            }''')
            subprocess.run(['node', str(Path(__file__).with_name('chrome_hold.mjs')), debug_url,
                            'Click', json.dumps(coords)], check=True, timeout=10)
            m.wait('window.probeState()?.props?.centerId==="sun" && window.probeState()?.props?.selectedId==="sun"')
            focussed = save('picked-sun-focus')
            m.click('Обзор системы')
            m.wait('window.probeState()?.props?.overview && window.probeState()?.props?.frame?.objects?.length===463')
            overview = save('selected-sun-overview')
            assert focussed['selected_id'] == overview['selected_id'] == 'sun'
            assert overview['sun_pick'] == 'sun'
            local = report['scenes']['sun-clear']
            for state in (focussed, overview):
                assert state['solar_mesh_count'] == state['sun_representatives'] == 1, state['l2']
                binding = state['binding']
                for key in ('jd_tdb', 'revision', 'temporal_revision', 'registry_revision'):
                    assert binding[key] == local['binding'][key], key
                barycentric = next(row['position'] for row in state['rows'] if row['id'] == 'sun')
                assert barycentric == local['binding']['sunPositionKm']
                assert dist(render_position(barycentric, state['origin_km']), state['sun_body']['center']
                            )*KM_PER_RENDER_UNIT <= BUDGET['center_km']
            target(m, 'sun', names)
            target(m, 'earth', names)
            m.evaluate(WAIT_EARTH)
            save('sun-to-earth')
            target(m, 'moon', names)
            moon = save('earth-to-moon')
            assert moon['center_id'] == moon['selected_id'] == 'moon'
            target(m, 'earth', names)
            m.evaluate(WAIT_EARTH)
            if landmarks:
                controls = [c for c in json.loads(landmarks.read_text())['controls'] if c['status'] == 'passed']
                controls += [{'name':'Seam east', 'reference_lon_lat_deg':[179.75,-18]},
                             {'name':'Seam west', 'reference_lon_lat_deg':[-179.75,-18]}]
                report['earth_uv'] = []
                for control in controls:
                    lon, lat = control['reference_lon_lat_deg']
                    call(EARTH_CAMERA, [lon+6,lat+3,2])
                    m.evaluate(SETTLE)
                    report['earth_uv'].append(validate_earth_uv(control, call(EARTH_UV, [lon,lat])))
                    write()
                m.evaluate('()=>{window.earthUvMaterial.dispose();delete window.earthUvMaterial;return true;}')
                write()
            report['orientation_poses'] = []
            for date in DATES:
                input_value(m, 'Дата UTC', date)
                m.wait(f'window.probeState()?.displayedAt?.startsWith({json.dumps(date)})')
                report['orientation_poses'].append(m.evaluate('''()=>{
                  const s=window.probeState(), frame=s.props.frame;
                  const earth=s.scene.getObjectByName('physical-body:earth');
                  return {at_utc:s.displayedAt,jd_tdb:frame.jd_tdb,quaternion:earth.quaternion.toArray()};
                }'''))
            write()
            target(m, 'jupiter', names)
            m.evaluate('''()=>{
              const fetchMap=window.fetch.bind(window);
              window.originalTextureFetch=fetchMap;
              window.earthRequestMode='hold';
              window.fetch=(url, options)=>{
                if(typeof url!=='string'||!url.startsWith('/planet-textures/')||!url.endsWith('/earth.jpg'))
                  return fetchMap(url,options);
                if(window.earthRequestMode==='fail')return Promise.resolve(new Response('',{status:503}));
                return new Promise(resolve=>{
                  window.releaseEarthMap=async()=>{
                    resolve(await fetchMap(url,{...options,signal:undefined}));
                    window.earthResponseReleased=true;
                  };
                });
              };
              return true;
            }''')
            target(m, 'earth', names)
            m.wait('!!window.releaseEarthMap')
            held = save('earth-map-pending', screenshot=False)
            earth_body = lambda state: next(o for o in state['l2']['bodies'] if o['id'] == 'earth')
            assert earth_body(held)['visible'] and earth_body(held)['texture'] == 'loading'
            target(m, 'jupiter', names)
            await_receipt = m.evaluate('async()=>{await window.releaseEarthMap();return window.earthResponseReleased;}')
            assert await_receipt
            dropped = save('earth-map-delivered-after-eviction', screenshot=False)
            assert 'earth' not in dropped['object_ids']
            assert not any(o['id'] == 'earth' and o['visible'] for o in dropped['l2']['bodies'])
            assert dropped['l2']['textureLoads']['reservedBytes'] <= BUDGET['texture_mip_bytes']
            m.evaluate('()=>{window.earthRequestMode="fail";return true;}')
            target(m, 'earth', names)
            m.wait('window.probeState().layer.timing().l2.bodies.some(o=>o.id==="earth"&&o.texture==="failed")')
            failed = save('earth-map-http-503')
            assert earth_body(failed)['visible'] and '503' in earth_body(failed)['textureError']
            m.evaluate('()=>{window.fetch=window.originalTextureFetch;return true;}')
            target(m, 'jupiter', names)
            target(m, 'earth', names)
            m.evaluate(WAIT_EARTH)
            save('earth-map-recovered')
        report['dispose'] = m.evaluate('''()=>{
          const {renderer,layer,stellar}=window.probeState(), before={...renderer.info.memory};
          const programsBefore=renderer.info.programs.length;
          stellar?.dispose();
          layer.dispose();
          const programsAfterLayer=renderer.info.programs.length;
          renderer.dispose();
          return {before,after:renderer.info.memory,slots:layer.timing().slots,
            textures:layer.timing().l2.resources.textures,programs_before:programsBefore,
            programs_after_layer:programsAfterLayer,programs_after_renderer:renderer.info.programs.length};
        }''')
        assert report['dispose']['after'] == {'geometries': 0, 'textures': 0}
        assert report['dispose']['slots'] == report['dispose']['textures'] == 0
        write()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--phase', choices=('before', 'after'), required=True)
    parser.add_argument('--gpu', choices=('swiftshader', 'hardware'), required=True)
    parser.add_argument('--base', default='http://localhost:5173')
    parser.add_argument('--landmarks', type=Path, help='Independent Earth raster control report')
    args = parser.parse_args()
    run(args.output, args.phase, args.gpu, args.base, args.landmarks)
