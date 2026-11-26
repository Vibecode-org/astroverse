"""Verify the ordinary solar scene against a verified HTTP publication receipt."""
import argparse
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from urllib.parse import quote, urlencode
from urllib.request import urlopen

from browser_mcp import MCP
from browser_real_temporal_mcp import INIT


PLANETS = ('mercury', 'venus', 'earth', 'mars', 'jupiter', 'saturn', 'uranus', 'neptune')
SOLAR_INIT = INIT + """
window.solarErrors=[];
window.solarFailedHttp=[];
addEventListener('error', e => window.solarErrors.push(e.message));
addEventListener('unhandledrejection', e => window.solarErrors.push(String(e.reason)));
const originalSolarFetch=window.fetch.bind(window);
window.fetch=async(...args)=>{
  const start=performance.now();
  const response=await originalSolarFetch(...args);
  if (!response.ok && response.status!==304) {
    const record={path:new URL(response.url).pathname,status:response.status,
      retry_after:response.headers.get('Retry-After'),elapsed_ms:performance.now()-start,
      code:null,read_error:null};
    if (response.headers.get('Content-Type')?.includes('application/json')) {
      try { record.code=(await response.clone().json()).detail?.code??null; }
      catch (error) { record.read_error=error.name; }
    }
    window.solarFailedHttp.push(record);
  }
  return response;
};
window.solarSample = (at, anchor, objectCount, now = false) => {
  const s=window.probeState();
  const frame=s?.props?.frame;
  const status=document.querySelector('.physicalStatus')?.textContent;
  if (!s?.displayedAt || !frame || s.pendingDisplay || s.displayedAt!==frame.evaluated_at
      || s.props.centerId!==anchor || (at && Date.parse(s.displayedAt)!==Date.parse(at))
      || !status?.includes('Положения вычислены')) return null;
  const ageMs=Date.now()-Date.parse(s.displayedAt);
  if (now && (!status.includes('· Сейчас') || ageMs<0 || ageMs>15000)) return null;
  const layer=s.layer.inspect(), gpu=s.layer.stats(), info=s.renderer.info;
  if (!layer.rows.some(row=>row.id===anchor) || (objectCount && layer.rows.length!==objectCount)) return null;
  const view=s.camera.matrixWorldInverse.elements, projection=s.camera.projectionMatrix.elements;
  const inFrustum=[];
  for (let i=0; i<layer.rows.length; i++) {
    const [x,y,z]=layer.render.slice(3*i,3*i+3);
    const a=view[0]*x+view[4]*y+view[8]*z+view[12];
    const b=view[1]*x+view[5]*y+view[9]*z+view[13];
    const c=view[2]*x+view[6]*y+view[10]*z+view[14];
    const w=-c;
    if (w>0 && Math.abs(projection[0]*a)<=w && Math.abs(projection[5]*b)<=w
        && c<=-s.camera.near && c>=-s.camera.far) inFrustum.push(layer.rows[i].id);
  }
  return {at:s.displayedAt, age_ms:ageMs, jd_tdb:frame.jd_tdb, revision:frame.revision,
    temporal_revision:frame.temporal_revision, registry_revision:frame.registry_revision,
    anchor, origin:layer.origin, rows:layer.rows, sky_rows:layer.skyRows??[], in_frustum:inFrustum, assignments:gpu.assignments,
    slots:gpu.slots, capacity:gpu.capacity, buffer_bytes:gpu.bufferBytes, points:info.render.points,
    calls:info.render.calls, geometries:info.memory.geometries, textures:info.memory.textures,
    selection_visible:s.scene.getObjectByName('physical-selection')?.visible===true,
    solar_meshes:s.scene.children.filter(o=>o.name==='physical-body:sun'&&o.visible).length,
    stellar_points:s.stellar?.inspect()?.visible?s.stellar.inspect().count:0,
    programs:info.programs.length, canvases:document.querySelectorAll('.physicalApp canvas').length,
    same_renderer:window.solarRenderer===s.renderer};
};
"""


def sample(browser, at, anchor, count=None, now=False):
    args = json.dumps([at, anchor, count, now], ensure_ascii=False)
    return browser.evaluate("""async () => {
      const deadline=performance.now()+42000;
      while(performance.now()<deadline){
        const value=window.solarSample(...ARGS);
        if(value)return value;
        await new Promise(resolve=>requestAnimationFrame(resolve));
      }
      throw Error('Waiting for solar frame '+JSON.stringify(ARGS)+': '+
        document.querySelector('.physicalStatus')?.textContent);
    }""".replace('ARGS', args))


def assert_sample(value, receipt, expected, overview=False):
    for key, revision in {**receipt['pin'], 'registry_revision': receipt['registry_revision']}.items():
        assert value[key] == revision, (key, revision, value[key])
    rows = {row['id']: row['position'] for row in value['rows']}
    sky = {row['id']: row['position'] for row in value['sky_rows']}
    assert rows and len(rows) == len(value['rows']) and len(rows) + len(sky) == value['slots'], value['anchor']
    assert sky.keys().isdisjoint(rows) and all(position == expected[oid] for oid, position in sky.items()), value['anchor']
    assert rows.keys() <= expected.keys(), rows.keys() - expected.keys()
    assert all(position == expected[oid] for oid, position in rows.items()), value['anchor']
    assert value['origin'] == rows[value['anchor']], value['anchor']
    assert value['same_renderer'] and value['canvases'] == 1, value['anchor']
    assert value['slots'] <= value['capacity'] <= 4096 and 0 < value['calls'] <= 8, value['anchor']
    assert {row['id'] for row in value['assignments']} == rows.keys() | sky.keys(), value['anchor']
    if overview:
        assert rows.keys() == expected.keys() == set(value['in_frustum']), (
            value['anchor'], expected.keys() - rows.keys(), rows.keys() - set(value['in_frustum']))
        assert value['solar_meshes'] <= 1
        assert value['points'] == value['slots'] + value['stellar_points']
        assert value['calls'] == 1 + value['selection_visible'] + value['solar_meshes'] + bool(value['stellar_points']), value['anchor']
    return rows


def compact(value):
    return {**{key: val for key, val in value.items() if key not in ('rows', 'in_frustum', 'assignments')},
            'ids': sorted(row['id'] for row in value['rows']), 'in_frustum_count': len(value['in_frustum'])}


def read_positions(base, value, receipt):
    pin = receipt['pin']

    def request(path, params):
        url = f'{base}/api/positions/v1/{path}?{urlencode(params)}'
        with urlopen(url, timeout=12) as response:
            raw = response.read(262145)
        assert len(raw) <= 262144, url
        result = json.loads(raw)
        for key in ('revision', 'temporal_revision', 'registry_revision', 'jd_tdb'):
            assert value[key] == result[key], (url, key, value[key], result[key])
        assert datetime.fromisoformat(value['at']) == datetime.fromisoformat(result['evaluated_at']), url
        return result

    params = dict(at=value['at'], **pin)
    nearby = request('nearby', dict(**params, radius=5e9, anchor='sun', dx=0, dy=0, dz=0))
    rows = {}
    for sector in nearby['sectors']:
        result = request('sectors/' + quote(sector['id'], safe=''), params)
        assert len(result['objects']) == sector['object_count'], sector['id']
        for row in result['objects']:
            assert row['id'] not in rows and row['status'] == 'computed', row['id']
            rows[row['id']] = row['position']
    assert set(rows) == {body['id'] for body in receipt['bodies']}
    return rows


def input_value(browser, label, value):
    browser.evaluate("""()=>{
      const args=ARGS, input=document.querySelector(`input[aria-label="${args[0]}"]`);
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,args[1]);
      input.dispatchEvent(new Event('input',{bubbles:true}));
      return input.value;
    }""".replace('ARGS', json.dumps([label, value], ensure_ascii=False)))


def focus(browser, oid, name):
    label = json.dumps(name, ensure_ascii=False)
    input_value(browser, 'Поиск по всему каталогу', oid)
    row = ("[...document.querySelectorAll('.objectRow')].find(row=>"
           f"row.querySelector('.objectName')?.textContent==={label})")
    browser.wait(f'!!{row}')
    browser.evaluate(f'()=>{{ {row}.click(); return true; }}')


def run(base, receipt, inventory, report_path):
    bodies = {body['id']: body for body in receipt['bodies']}
    source_rows = {body['id']: body for body in inventory['bodies']}
    assert receipt['published'] == len(bodies) and set(PLANETS) | {'sun', 'moon'} <= bodies.keys()
    selected_at = datetime.fromisoformat(receipt['epochs']['selected']['at'])
    selected_rows = {oid: body['epochs']['selected'] for oid, body in bodies.items()}
    report = {'complete': False, 'published': len(bodies), 'pin': receipt['pin'], 'systems': {}, 'checks': []}

    def passed(name):
        report['checks'].append(name)
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
        print('PASS', name, flush=True)

    with MCP() as browser:
        browser.call('navigate_page', url=base+'/', timeout=45000, initScript=SOLAR_INIT)
        browser.wait("!!window.firstRealFrame && document.querySelector('.physicalApp canvas')")
        browser.wait(f'window.probeState()?.props?.bodies?.length === {len(bodies)}')
        setup = browser.evaluate("""()=>{
          const s=window.probeState(); window.solarRenderer=s.renderer;
          const gl=s.renderer.getContext(), ext=gl.getExtension('WEBGL_debug_renderer_info');
          return {names:Object.fromEntries(s.props.bodies.map(row=>[row.id,row.name])),
            hardware:ext?gl.getParameter(ext.UNMASKED_RENDERER_WEBGL):null,
            user_agent:navigator.userAgent, viewport:[innerWidth,innerHeight], dpr:devicePixelRatio,
            first_usable:window.firstRealFrame};
        }""")
        names = setup.pop('names')
        assert names.keys() == bodies.keys(), (names.keys() - bodies.keys(), bodies.keys() - names.keys())
        report['browser'] = setup
        browser.click('Пауза')
        input_value(browser, 'Дата UTC', selected_at.strftime('%Y-%m-%dT%H:%M:%S'))
        local = sample(browser, selected_at.isoformat(), 'earth')
        initial = assert_sample(local, receipt, selected_rows)
        assert {'earth', 'moon'} <= initial.keys() < bodies.keys()
        report['earth_local'] = compact(local)
        passed('Default physical view and explicit UTC match the HTTP receipt')

        browser.click('Обзор системы')
        overview = sample(browser, selected_at.isoformat(), 'sun', len(bodies))
        assert_sample(overview, receipt, selected_rows, overview=True)
        report['overview'] = compact(overview)
        passed('Every published center matches the receipt and is inside the submitted overview')

        browser.click('+1 день')
        tomorrow = (selected_at + timedelta(days=1)).isoformat()
        forward = sample(browser, tomorrow, 'sun', len(bodies))
        after = assert_sample(forward, receipt, read_positions(base, forward, receipt), overview=True)
        assert after != selected_rows
        browser.click('−1 день')
        back = sample(browser, selected_at.isoformat(), 'sun', len(bodies))
        assert_sample(back, receipt, selected_rows, overview=True)
        report['time_steps'] = [compact(forward), compact(back)]
        passed('Forward and reverse UTC steps reproduce the requested-time coordinates')

        browser.click('Окрестность тела')
        restored = sample(browser, selected_at.isoformat(), 'earth')
        assert assert_sample(restored, receipt, selected_rows) == initial

        for planet in PLANETS:
            focus(browser, planet, names[planet])
            planet_sample = sample(browser, selected_at.isoformat(), planet)
            assert_sample(planet_sample, receipt, selected_rows)
            assert planet_sample['slots'] < len(bodies), planet
            system = {'planet': compact(planet_sample)}
            moons = [row for oid, row in source_rows.items() if oid in bodies and row['parent_id'] == planet]
            if moons:
                # Prefer a published provisional moon, then the most recent designation.
                moon = max(moons, key=lambda row: (
                    bool(row['provisional_designation']) and not row['iau_name'],
                    row['provisional_designation'] or '', row['id']))
                oid = moon['id']
                focus(browser, oid, names[oid])
                moon_sample = sample(browser, selected_at.isoformat(), oid)
                assert_sample(moon_sample, receipt, selected_rows)
                parent_card = 'Родительское тело: '+names[planet]
                browser.wait("document.querySelector('.infoPanel')?.textContent.includes("+
                             json.dumps(parent_card, ensure_ascii=False)+") && "
                             "document.querySelector('.infoPanel')?.textContent.includes('ICRF XYZ, км:')")
                system['moon'] = compact(moon_sample)
                system['moon_card'] = {'id': oid, 'provisional_designation': moon['provisional_designation'],
                                       'parent': planet, 'parent_label': parent_card}
            else:
                system['moon_skip'] = 'No verified natural satellite in this publication'
            report['systems'][planet] = system
            passed(f'{planet} focus and {system.get("moon_card", {}).get("id", "no published moon")}')

        browser.click('Обзор системы')
        recovered = sample(browser, selected_at.isoformat(), 'sun', len(bodies))
        assert_sample(recovered, receipt, selected_rows, overview=True)
        for key in ('capacity', 'buffer_bytes', 'points', 'textures'):
            assert recovered[key] == overview[key], (key, recovered[key], overview[key])
        assert recovered['geometries'] <= overview['geometries'] + 2, recovered['geometries']

        browser.evaluate('''()=>{document.querySelector('button[title="Обратный ход времени"]').click();return true;}''')
        browser.click('Продолжить')
        anchor_epoch = json.dumps(selected_at.isoformat())
        browser.wait(f"Date.parse(window.probeState()?.displayedAt)<Date.parse({anchor_epoch})")
        reverse = sample(browser, None, 'sun', len(bodies))
        assert datetime.fromisoformat(reverse['at']) < selected_at
        # Pause and let that selection settle before the independent client
        # queries the same four-slot solver pool for the captured epoch.
        browser.click('Пауза')
        sample(browser, None, 'sun', len(bodies))
        assert_sample(reverse, receipt, read_positions(base, reverse, receipt), overview=True)
        report['reverse_playback'] = compact(reverse)
        input_value(browser, 'Дата UTC', selected_at.strftime('%Y-%m-%dT%H:%M:%S'))
        restored = sample(browser, selected_at.isoformat(), 'sun', len(bodies))
        assert_sample(restored, receipt, selected_rows, overview=True)
        passed('Continuous reverse playback and manual return preserve the pinned centers')

        browser.click('Сейчас')
        now = sample(browser, None, 'sun', len(bodies), now=True)
        browser.click('Пауза')
        sample(browser, None, 'sun', len(bodies))
        assert_sample(now, receipt, read_positions(base, now, receipt), overview=True)
        report['now'] = compact(now)
        errors = browser.evaluate('()=>window.solarErrors')
        assert not errors, errors
        failed_http = browser.evaluate('()=>window.solarFailedHttp')
        assert all(response['status'] == 503 and response['code'] == 'position_busy'
                   and response['retry_after'] == '1' and response['path'].startswith('/api/positions/v1/')
                   for response in failed_http), failed_http
        report['position_backpressure'] = failed_http
        report['console'] = browser.call('list_console_messages', types=['error', 'warn'])
        console_errors = [line for line in report['console'].splitlines()
                          if re.search(r'\[error\]|\btype=error\b', line)]
        assert len(console_errors) <= len(failed_http) and all('status of 503' in line for line in console_errors), report['console']
        report['complete'] = True
        passed('Overview recovers after local focus, resources stay bounded and Now matches pinned HTTP')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base', default='http://localhost:5173')
    parser.add_argument('--receipt', type=Path, required=True)
    parser.add_argument('--inventory', type=Path, default=Path('docs/reports/solar_system_acceptance.json'))
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    receipt = json.loads(args.receipt.read_text())
    inventory_bytes = args.inventory.read_bytes()
    assert sha256(inventory_bytes).hexdigest() == receipt['source_inventory_sha256'], 'Receipt inventory mismatch'
    run(args.base.rstrip('/'), receipt, json.loads(inventory_bytes), args.report)
