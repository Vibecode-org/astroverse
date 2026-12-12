"""Accept the real small-body registry through the ordinary Chrome WebGL UI."""

import argparse
import json
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import urlopen

from browser_mcp import MCP
from browser_real_temporal_mcp import INIT
from browser_solar_publication_mcp import input_value


BODIES = {
    'ceres': ('1 Ceres', 'Церера'),
    'pallas': ('2 Pallas', 'Паллада'),
    'juno': ('3 Juno', 'Юнона'),
    'vesta': ('4 Vesta', 'Веста'),
    'astraea': ('5 Astraea', 'Астрея'),
    'hygiea': ('10 Hygiea', 'Гигея'),
    'jupiter': ('jupiter', 'Jupiter'),
}
SELECTED_AT = '2020-04-05T12:00:01'
RACE_AT = '2021-10-28T04:00:00'
SETUP = INIT + """
window.pilotErrors=[];
window.pilotTrace=[];
window.armPilotConflict=false;
addEventListener('error', e => window.pilotErrors.push(e.message));
addEventListener('unhandledrejection', e => window.pilotErrors.push(String(e.reason)));
const wireFetch=window.fetch.bind(window);
window.fetch=async(input,options)=>{
  const url=new URL(typeof input==='string'?input:input.url,location.href);
  const result=await wireFetch(input,options);
  const nearby=url.pathname==='/api/positions/v1/nearby';
  const sector=url.pathname.startsWith('/api/positions/v1/sectors/');
  if (nearby || sector) {
    window.pilotTrace.push({kind:nearby?'nearby':'sector',status:result.status,
      pin:url.searchParams.get('revision')});
  }
  if (!nearby || !window.armPilotConflict || !result.ok) return result;
  window.armPilotConflict=false;
  const manifest=await result.json();
  manifest.revision='audit-previous-'+manifest.revision;
  manifest.coordinates.revision=manifest.revision;
  manifest.sectors.forEach(sector=>{sector.revision=manifest.revision;});
  const headers=new Headers(result.headers);
  headers.delete('content-encoding');
  headers.delete('content-length');
  return new Response(JSON.stringify(manifest),{status:200,headers});
};
window.pilotSnapshot=(id,at,now=false,checkCard=false)=>{
  const state=window.probeState(), frame=state?.props?.frame;
  if (!state || !frame || state.pendingDisplay || state.props.centerId!==id
      || state.displayedAt!==frame.evaluated_at) return null;
  const time=Date.parse(state.displayedAt), age_ms=Date.now()-time;
  if (at && time!==Date.parse(at+'Z')) return null;
  const status=document.querySelector('.physicalStatus')?.textContent;
  if (!status?.includes('Положения вычислены') || (now && (!status.includes('· Сейчас') || age_ms<0 || age_ms>15000))) {
    return null;
  }
  const layer=state.layer.inspect(), lod=state.layer.timing().l2;
  const row=layer.rows.find(row=>row.id===id);
  const model=state.props.bodyModels?.get(id);
  if (!row || !model) return null;
  const details={};
  if (checkCard) {
    const body=state.props.bodies.find(body=>body.id===id);
    const panel=document.querySelector('.infoPanel');
    const xyz='ICRF XYZ, км: '+row.position.map(v=>v.toFixed(3)).join(', ');
    if (state.props.selectedId!==id || !body?.verifiedRegistry || body.registryRevision!==frame.registry_revision
        || !panel?.textContent.includes('Координаты каталога:')
        || !panel.textContent.includes(xyz)
        || (now && !panel.textContent.includes('Момент положения UTC: '+state.displayedAt))) return null;
    details.card={title:panel.querySelector('h1')?.textContent,card_id:body.card_id,target:body.target};
  }
  const info=state.renderer.info;
  return {...details,at:state.displayedAt,age_ms,position:row.position,origin:layer.origin,
    revision:frame.revision,temporal_revision:frame.temporal_revision,registry_revision:frame.registry_revision,
    radius_km:lod.bodies.find(body=>body.id===id)?.radiusKm??null,
    meshes:lod.meshes,visible_meshes:lod.visible,texture_loads:lod.textureLoads,
    textures:info.memory.textures,geometries:info.memory.geometries,calls:info.render.calls,
    canvases:document.querySelectorAll('.physicalApp canvas').length,
    renderer_unchanged:state.renderer===window.pilotRenderer,
    resident:layer.rows.length,resident_ids:layer.rows.map(row=>row.id),metadata:state.props.bodies.length};
};
"""


def select(browser, query, name):
    input_value(browser, 'Поиск по всему каталогу', query)
    matches = ("[...document.querySelectorAll('.objectRow')].filter(row=>"
               f"row.querySelector('.objectName')?.textContent==={json.dumps(name)})")
    browser.wait(f"{matches}.length===1")
    browser.evaluate(f"()=>{{{matches}[0].click();return true;}}")


def snapshot(browser, body, at=None, now=False, check_card=False):
    args = json.dumps([body, at, now, check_card])
    return browser.evaluate("""async()=>{
      const deadline=performance.now()+42000;
      while(performance.now()<deadline){
        const value=window.pilotSnapshot(...ARGS);
        if(value)return value;
        await new Promise(resolve=>setTimeout(resolve,40));
      }
      throw Error('No accepted WebGL frame '+JSON.stringify(ARGS)+' '
        +document.querySelector('.physicalStatus')?.textContent+' '
        +document.querySelector('.sidebar [role=alert]')?.textContent);
    }""".replace('ARGS', args))


def pinned_position(base, oid, sample):
    params = {key:sample[key] for key in ('revision', 'temporal_revision')}
    params['at'] = sample['at']
    url = f"{base}/api/positions/v1/objects/{quote(oid, safe='')}?{urlencode(params)}"
    with urlopen(url, timeout=12) as response:
        payload = json.loads(response.read(262145))
    assert payload['registry_revision'] == sample['registry_revision'], (oid, payload)
    assert payload['evaluated_at'] == sample['at'], (oid, payload)
    row, = payload['objects']
    assert row['id'] == oid and row['status'] == 'computed' and row['position'] == sample['position'], (sample, row)
    assert sample['origin'] == row['position'] and sample['renderer_unchanged'], (oid, sample)
    assert sample['canvases'] == 1 and sample['resident'] <= 2048 and sample['meshes'] <= 16, sample


def run(base, bodies, report_path):
    report = {'base':base, 'complete':False, 'checks':[], 'samples':{}, 'now_samples':{}}

    def passed(label):
        report['checks'].append(label)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print('PASS', label, flush=True)

    with MCP(slow=True) as browser:
        browser.call('navigate_page', url=base+'/', timeout=45000, initScript=SETUP)
        browser.wait("!!window.firstRealFrame && !!window.probeState()?.props?.bodyModels?.get('earth')")
        report['browser'] = browser.evaluate("""()=>{
          const s=window.probeState();
          window.pilotRenderer=s.renderer;
          const gl=s.renderer.getContext(), debug=gl.getExtension('WEBGL_debug_renderer_info');
          const requests=performance.getEntriesByType('resource')
            .filter(entry=>entry.name.includes('/api/')).map(entry=>new URL(entry.name));
          return {user_agent:navigator.userAgent,viewport:[innerWidth,innerHeight],dpr:devicePixelRatio,
            webgl:debug?gl.getParameter(debug.UNMASKED_RENDERER_WEBGL):gl.getParameter(gl.VERSION),
            first_usable:window.firstRealFrame,requests:requests.map(url=>url.pathname+url.search),
            metadata_rows:s.props.bodies.length};
        }""")
        requests = report['browser']['requests']
        assert all('/visuals/v1/solar-system' not in path and '/api/objects' not in path for path in requests), requests
        source_requests = [path for path in requests if path.startswith('/api/sources/v1/')]
        listings = [path for path in source_requests if 'id=' not in path]
        assert 1 <= len(listings) <= 2 and all('offset=' not in path for path in listings), source_requests
        assert any('revision=' in path and 'id=earth' in path for path in source_requests), source_requests
        assert report['browser']['metadata_rows'] < 200, report['browser']
        passed('Startup loads the first registry page and requests resident visual records by revision')

        browser.click('Пауза')
        input_value(browser, 'Дата UTC', SELECTED_AT)
        initial = snapshot(browser, 'earth', SELECTED_AT)
        browser.click('Обзор системы')
        overview = snapshot(browser, 'sun', SELECTED_AT)
        pinned_position(base, 'sun', overview)
        report['overview'] = browser.evaluate("""()=>{
          const frame=window.probeState().props.frame;
          return {local_window:!!frame.localOverview,
            sky_ids:Object.keys(frame.skyPositionsKm??frame.sky_positions_km??{}).sort()};
        }""")
        assert report['overview']['sky_ids'] == [
            'earth', 'jupiter', 'mars', 'mercury', 'moon', 'neptune', 'saturn', 'uranus', 'venus']
        browser.click('Окрестность тела')
        snapshot(browser, 'earth', SELECTED_AT)
        passed('Overview retains the nine sky references and returns to the focused local frame')
        select(browser, 'Титан', 'Titan')
        titan = snapshot(browser, 'moon-saturn-vi', SELECTED_AT)
        pinned_position(base, 'moon-saturn-vi', titan)
        browser.wait("document.querySelector('.infoPanel')?.textContent.includes('Координаты каталога:')")
        report['samples']['moon-saturn-vi'] = titan
        passed('Russian Titan alias opens the legacy card and focuses the verified physical moon')
        for oid in bodies:
            alias, name = BODIES[oid]
            select(browser, alias, name)
            number = int(alias.split()[0])
            expected_card = {'title': name, 'target': 20000000 + number,
                             'card_id': 'ceres' if oid == 'ceres' else f'{number}_{oid}'}
            value = snapshot(browser, oid, SELECTED_AT, check_card=True)
            pinned_position(base, oid, value)
            assert value['card'] == expected_card, (oid, value)
            assert value['radius_km'] > 0, (oid, value)
            report['samples'][oid] = value
            browser.click('Сейчас')
            live = snapshot(browser, oid, now=True, check_card=True)
            pinned_position(base, oid, live)
            assert live['card'] == expected_card, (oid, live)
            assert live['position'] != value['position'], (oid, value, live)
            report['now_samples'][oid] = live
            browser.click('Пауза')
            input_value(browser, 'Дата UTC', SELECTED_AT)
            passed(f'{oid}: alias, card, focus, selected date and Now agree with positions/1')

        select(browser, *BODIES['ceres'])
        ceres = snapshot(browser, 'ceres', SELECTED_AT)
        browser.wait("document.querySelector('.infoPanel')?.textContent.includes('Координаты каталога:')")
        browser.evaluate("""()=>{
          document.querySelector('.infoPanel .close').click();
          const el=document.querySelector('.viewport'), rect=el.getBoundingClientRect();
          el.dispatchEvent(new MouseEvent('click',{button:0,bubbles:true,
            clientX:rect.left+rect.width/2,clientY:rect.top+rect.height/2}));
          return true;
        }""")
        browser.wait("document.querySelector('.infoPanel h1')?.textContent==='Церера'")
        assert snapshot(browser, 'ceres', SELECTED_AT)['position'] == ceres['position']
        passed('Centered WebGL picking selects the same canonical Ceres and keeps its legacy card')

        select(browser, *BODIES['jupiter'])
        jupiter = snapshot(browser, 'jupiter', SELECTED_AT)
        pinned_position(base, 'jupiter', jupiter)
        browser.wait("document.querySelector('.infoPanel')?.textContent.includes('Координаты каталога:')")
        assert 'ceres' not in jupiter['resident_ids'] and 'ceres' not in jupiter['visible_meshes'], jupiter
        select(browser, *BODIES['ceres'])
        again = snapshot(browser, 'ceres', SELECTED_AT)
        assert again['position'] == ceres['position'] and 'jupiter' not in again['resident_ids'], again
        assert 'jupiter' not in again['visible_meshes'], again
        assert again['textures'] <= max(initial['textures'], ceres['textures'], 3), again
        report['transition'] = {'jupiter':jupiter, 'ceres':again}
        passed('Ceres and Jupiter transition on one WebGL renderer with evicted detail resources')

        browser.evaluate("""()=>{
          const speed=document.querySelector('#time-rate');
          speed.value='86400';
          speed.dispatchEvent(new Event('change',{bubbles:true}));
          document.querySelector('button[title="Обратный ход времени"]').click();
          return true;
        }""")
        browser.click('Продолжить')
        browser.wait(f"Date.parse(window.probeState()?.displayedAt)<Date.parse('{SELECTED_AT}Z')-1000")
        browser.click('Пауза')
        reverse = snapshot(browser, 'ceres')
        pinned_position(base, 'ceres', reverse)
        assert reverse['at'] < ceres['at'] and reverse['position'] != ceres['position'], reverse
        browser.click('Сейчас')
        now = snapshot(browser, 'ceres', now=True)
        pinned_position(base, 'ceres', now)
        report['time'] = {'reverse':reverse, 'now':now}
        passed('Reverse playback and Now submit new Ceres positions at the displayed instant')

        browser.click('Пауза')
        snapshot(browser, 'ceres')
        browser.evaluate("()=>{window.pilotTrace=[];window.armPilotConflict=true;return true;}")
        input_value(browser, 'Дата UTC', RACE_AT)
        recovered = snapshot(browser, 'ceres', RACE_AT)
        pinned_position(base, 'ceres', recovered)
        trace = browser.evaluate('()=>window.pilotTrace')
        assert sum(row['kind']=='nearby' for row in trace) >= 2, trace
        assert any(row['kind']=='sector' and row['status']==409 and row['pin'].startswith('audit-previous-') for row in trace), trace
        assert any(row['kind']=='sector' and row['status']==200 and row['pin']==recovered['revision'] for row in trace), trace
        report['conflict'] = {'frame':recovered, 'requests':trace}
        passed('Real HTTP 409 on a stale sector pin triggers discovery and a coherent successor frame')

        report['disposal'] = browser.evaluate("""()=>{
          const s=window.probeState();
          s.stellar.dispose();s.layer.dispose();s.renderer.render(s.scene,s.camera);
          return {geometries:s.renderer.info.memory.geometries,textures:s.renderer.info.memory.textures,
            slots:s.layer.timing().slots,errors:window.pilotErrors};
        }""")
        assert report['disposal'] == {'geometries':0,'textures':0,'slots':0,'errors':[]}, report['disposal']
        report['complete'] = True
        passed('Teardown frees geometry, textures and slots without uncaught JavaScript errors')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='http://localhost:5173')
    parser.add_argument('--body', action='append', choices=tuple(BODIES)[:-1],
                        help='Repeat to specify the small bodies present in the deployed revision')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    run(args.base.rstrip('/'), args.body or ['ceres','pallas','vesta'], args.report)
