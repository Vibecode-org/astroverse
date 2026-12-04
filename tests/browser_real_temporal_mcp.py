"""Measure local and overview requested-time frames in the ordinary physical UI.

Run the same workload against the baseline and selective production deployments.
Each repeat gets a fresh isolated Chrome process. Backend/filesystem caches may
be warm. Times end after WebGL submission (plus at most one RAF observation).
"""
import argparse
from datetime import datetime, timedelta
import json
from math import ceil
from pathlib import Path

from browser_mcp import MCP
from browser_sectors_mcp import CAPTURE


INIT = """
performance.setResourceTimingBufferSize(4096);
window.probeState = () => {
  const el=document.querySelector('.viewport');
  const key=Object.keys(el||{}).find(k=>k.startsWith('__reactFiber'));
  let fiber=key && el[key];
  while(fiber && !fiber.memoizedProps?.sceneRef) fiber=fiber.return;
  return fiber?.memoizedProps?.sceneRef?.current;
};
window.coldLongTasks=[];
if(PerformanceObserver.supportedEntryTypes.includes('longtask')){
  const observer=new PerformanceObserver(list=>{
    for(const e of list.getEntries())window.coldLongTasks.push({start:e.startTime,ms:e.duration});
  });
  observer.observe({type:'longtask',buffered:true});
}
requestAnimationFrame(function detect(){
  const s=window.probeState();
  if(s?.displayedAt && s.layer.timing().slots){
    window.firstRealFrame={ms:performance.now(),at:s.displayedAt,resident:s.layer.timing().slots};
  }else requestAnimationFrame(detect);
});
"""
# In one page-side call, start immediately before native UI input and finish
# on the RAF that observes the matching scene's submitted frame.
MEASURE = """async(at)=>{
  const s=window.probeState(),el=document.querySelector('[aria-label="Дата UTC"]');
  const expected=new Date(at+'Z').toISOString();
  const started=performance.now();
  Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(el,at);
  el.dispatchEvent(new Event('input',{bubbles:true}));
  while(Date.parse(s.displayedAt)!==Date.parse(expected)){
    if(performance.now()-started>12000)throw Error('Frame timed out: '+expected+'; displayed '+s.displayedAt+'; '+document.querySelector('[role=status]')?.textContent);
    await new Promise(resolve=>requestAnimationFrame(resolve));
  }
  const ms=performance.now()-started,frame=s.props.frame,layer=s.layer.inspect();
  const timing=s.layer.timing(),info=s.renderer.info;
  const http=performance.getEntriesByType('resource').filter(e=>
    e.startTime>=started && e.name.includes('/api/positions/v1/')).map(e=>({
      path:new URL(e.name).pathname,elapsed_ms:e.duration,decoded_bytes:e.decodedBodySize,
      transfer_bytes:e.transferSize,server_ms:e.serverTiming?.[0]?.duration??null}));
  return {ms,at:expected,http,rows:layer.rows,area:s.neighborhood,anchor:s.props.centerId,
    revision:frame.revision,temporal_revision:frame.temporal_revision,jd_tdb:frame.jd_tdb,
    residents:timing.slots,buffer_bytes:timing.bufferBytes,points:info.render.points,
    geometries:info.memory.geometries,textures:info.memory.textures,programs:info.programs.length};
}"""


def distribution(values):
    ordered = sorted(values)
    return {**{name: ordered[max(0, ceil(len(ordered)*p)-1)]
               for name, p in [('p50', .50), ('p95', .95), ('p99', .99)]},
            'count': len(values), 'max': max(values)}


def run(base, samples, diagnostics, expanded):
    with MCP() as browser:
        browser.call('navigate_page', url=base+'/', timeout=45000, initScript=INIT)
        browser.wait("!!window.firstRealFrame")
        result = browser.evaluate("""()=>{
          const gl=window.probeState().renderer.getContext();
          const debug=gl.getExtension('WEBGL_debug_renderer_info');
          return {first_usable:window.firstRealFrame,user_agent:navigator.userAgent,
            renderer:debug?gl.getParameter(debug.UNMASKED_RENDERER_WEBGL):null,
            viewport:[innerWidth,innerHeight],dpr:devicePixelRatio};
        }""")
        browser.click('Пауза')
        if diagnostics:
            browser.evaluate(CAPTURE)
            browser.evaluate("""()=>{
              const s=window.__sectorStage, orbit=s.flight.updateOrbit, render=s.renderer.render;
              let start=null;
              window.frameCPU=[];
              s.flight.updateOrbit=(...args)=>{start=performance.now();return orbit.apply(s.flight,args);};
              s.renderer.render=(...args)=>{
                const result=render.apply(s.renderer,args);
                if(start!==null)window.frameCPU.push(performance.now()-start);
                start=null;return result;
              };
            }""")
        result['samples'] = []
        for phase in ['earth_local', 'overview', 'mercury_local']:
            if phase == 'overview':
                browser.click('Обзор системы')
            elif phase == 'mercury_local':
                browser.click('Меркурий')
            # Every scenario gets different epochs to avoid warm HTTP cache hits
            # from the direct numerical oracle or the previous scenario.
            for i in range(samples):
                step = i//2+1 if i % 2 == 0 else -i//2
                date = datetime(2020, 4, 5) + timedelta(days=step, seconds=len(result['samples']))
                sample = browser.evaluate('()=>('+MEASURE+')('+json.dumps(date.isoformat())+')')
                oracle = browser.evaluate("""()=> (async(expanded)=> {
                  const url='/api/positions/v1/', at=encodeURIComponent(window.probeState().displayedAt);
                  const get=async path=>{
                    const response=await fetch(url+path);
                    if(!response.ok)throw Error(path+' '+response.status);
                    return response.json();
                  };
                  const sectors=expanded ? (await get('nearby?anchor=sun&dx=0&dy=0&dz=0&radius=5e9&at='+at))
                    .sectors.map(s=>s.id) : ['solar:verified'];
                  const frames=[];
                  for(const id of sectors)frames.push(await get('sectors/'+id+'?at='+at));
                  const f=frames[0];
                  return {rows:frames.flatMap(f=>f.objects),jd_tdb:f.jd_tdb,revision:f.revision,
                    temporal_revision:f.temporal_revision};
                })("""+json.dumps(expanded)+")")
                all_rows = {r['id']: r['position'] for r in oracle['rows']}
                if not expanded:
                    assert set(all_rows) == {'sun', 'moon', 'earth', 'mercury', 'venus'}
                assert all(sample[k] == oracle[k] for k in ('revision', 'temporal_revision', 'jd_tdb'))
                actual = {r['id']: r['position'] for r in sample.pop('rows')}
                assert actual and all(pos == all_rows[k] for k, pos in actual.items()), sample
                area = sample['area']
                origin = area['origin'] if 'origin' in area else all_rows[sample['anchor']]
                center = [v+d for v, d in zip(origin, area['offset'])]
                inside = {k for k, pos in all_rows.items()
                          if sum((a-b)**2 for a,b in zip(pos, center)) <= area['radius']**2}
                assert inside <= actual.keys(), (phase, inside, actual, sample)
                sample.update(phase=phase, candidates=sorted(actual), inside=sorted(inside))
                result['samples'].append(sample)
        result['long_tasks'] = browser.evaluate('()=>window.coldLongTasks')
        if diagnostics:
            result['manager'] = browser.evaluate('()=>window.__sectorManager.inspect()')
            result['orbit_to_render_submit_cpu_ms'] = distribution(browser.evaluate('()=>window.frameCPU'))
        result['disposal'] = browser.evaluate("""()=>{
          const s=window.probeState(),renderer=s.renderer;
          s.stellar?.dispose();s.layer.dispose();renderer.render(s.scene,s.camera);
          return {geometries:renderer.info.memory.geometries,textures:renderer.info.memory.textures,slots:s.layer.timing().slots};
        }""")
        assert all(v == 0 for v in result['disposal'].values()),result['disposal']
        return result


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='http://localhost:5173')
    parser.add_argument('--samples', type=int, default=12)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--diagnostics', action='store_true',
                        help='Collect manager counters and instrument orbit update through render submission')
    parser.add_argument('--expanded', action='store_true', help='Include every published solar center in the oracle')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    assert args.samples >= 2 and args.repeats >= 1
    runs = []
    for i in range(args.repeats):
        runs.append(run(args.base, args.samples, args.diagnostics, args.expanded))
        print(f'Completed Chrome process {i+1}/{args.repeats}',flush=True)
    summary = {'first_usable_ms': distribution([r['first_usable']['ms'] for r in runs])}
    for phase in ['earth_local', 'overview', 'mercury_local']:
        samples = [s for r in runs for s in r['samples'] if s['phase'] == phase]
        summary[phase] = {'input_to_display_ms': distribution([s['ms'] for s in samples]),
                          'resident_objects': distribution([s['residents'] for s in samples]),
                          'http_requests': distribution([len(s['http']) for s in samples]),
                          'decoded_http_bytes': distribution([sum(e['decoded_bytes'] for e in s['http']) for s in samples])}
    args.report.write_text(json.dumps(dict(summary=summary,runs=runs), indent=2)+'\n')
    print(json.dumps(summary))
