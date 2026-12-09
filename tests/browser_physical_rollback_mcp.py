"""Switch real disk publications under Chrome on the isolated stabilization stack."""

import argparse
import json
from pathlib import Path
import subprocess

from browser_mcp import MCP
from browser_physical_registry_mcp import SETUP, pinned_position, select, snapshot
from browser_solar_publication_mcp import input_value


PROJECT = 'astroverse-stabilization'
BASE = 'http://127.0.0.1:5174'
DATES = ('2020-04-05T12:00:01', '2021-10-28T04:00:00', '2024-04-08T18:17:00')
ORBIT_DISTANCE = 'window.probeState().camera.position.distanceTo(window.probeState().controls.target)'
STAGE = """
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from data.physical_publication import DEFAULT_ROOT, _read_pointer, _write_pointer, publish
from data.publication import publication_lock

action, *arguments = sys.argv[1:]
if action == 'current':
    result = _read_pointer(DEFAULT_ROOT)
elif action == 'switch':
    result = json.loads(arguments[0])
    with publication_lock(DEFAULT_ROOT / 'CURRENT'):
        _write_pointer(DEFAULT_ROOT, result)
else:
    fixture = json.loads(Path('data/ephemeris/pilot-update-ceres.json').read_text())
    body = fixture['records'][0]['body']
    body.pop('chain')
    body['model_id'] = None
    fixture = {
        'format': fixture['format'],
        'source': {**fixture['source'], 'selection': 'Isolated rollback QA with Ceres model removed'},
        'records': [{'body': body, 'model': None, 'coverage': []}],
    }
    with TemporaryDirectory() as directory:
        manifest = Path(directory) / 'no-ceres-model.json'
        manifest.write_text(json.dumps(fixture))
        registry, changed = publish(DEFAULT_ROOT, import_path=manifest, expected_revision=arguments[0])
        assert changed and registry.object('ceres')['model_id'] is None
    result = _read_pointer(DEFAULT_ROOT)
print(json.dumps(result))
"""
WIRE = r"""
window.rollbackTrace=[];
window.rollbackHold={};
window.rollbackDeferred={};
const observedFetch=window.fetch.bind(window);
window.fetch=async(input,options)=>{
  const url=new URL(typeof input==='string'?input:input.url,location.href);
  const pin=url.searchParams.get('revision'), q=url.searchParams.get('q');
  const source=url.pathname==='/api/sources/v1/objects';
  const nearby=url.pathname==='/api/positions/v1/nearby';
  const late=source && pin===window.rollbackHold.B && q===window.rollbackHold.query;
  // Deliver this particular real response even when the caller cancels it.
  const response=await observedFetch(input,late?{...options,signal:undefined}:options);
  if (!source && !nearby) return response;
  const report={source,nearby,pin,q,status:response.status,ids:url.searchParams.getAll('id')};
  if (source && response.ok) {
    const data=await response.clone().json();
    report.revision=data.revision;
    report.ceres=data.objects.find(row=>row.id==='ceres')?.model_id;
  }
  if (nearby && response.status===422) report.error=(await response.clone().json()).detail?.code;
  const gate = late?'B':(source && !pin && !q && window.rollbackHold.A
    && report.revision===window.rollbackHold.A?'A':null);
  if (gate) {
    report.gate=gate;
    await new Promise(resolve=>{
      (window.rollbackDeferred[gate]??=[]).push(resolve);
      window.rollbackTrace.push(report);
    });
    report.released=true;
  } else window.rollbackTrace.push(report);
  return response;
};
window.releaseRollback=(gate)=>{
  delete window.rollbackHold[gate];
  for (const resolve of window.rollbackDeferred[gate]??[]) resolve();
  delete window.rollbackDeferred[gate];
  return true;
};
"""


def publication(action, argument=None):
    cmd = ['docker', 'compose', '-p', PROJECT, 'exec', '-T', '-w', '/app', 'backend', 'python', '-', action]
    if argument is not None:
        cmd.append(argument)
    result = subprocess.run(cmd, input=STAGE, text=True, capture_output=True, check=False)
    if result.returncode:
        raise RuntimeError(result.stderr)
    return json.loads(result.stdout)


def literal(value):
    return json.dumps(value, ensure_ascii=False)


def run(report_path):
    original = publication('current')
    successor = None
    a = literal(original['registry_revision'])
    report = {'complete': False, 'original': original, 'cycles': []}

    def save():
        report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')

    try:
        successor = publication('stage', original['registry_revision'])
        b = literal(successor['registry_revision'])
        report['successor'] = successor
        publication('switch', json.dumps(original))
        save()
        with MCP(slow=True) as browser:
            browser.call('navigate_page', url=BASE+'/', timeout=45000, initScript=SETUP+WIRE)
            browser.wait("!!window.firstRealFrame")
            browser.evaluate("()=>{window.pilotRenderer=window.probeState().renderer;return true;}")
            browser.click('Пауза')
            input_value(browser, 'Дата UTC', DATES[0])
            select(browser, '1 Ceres', 'Церера')
            before = snapshot(browser, 'ceres', DATES[0])
            browser.wait("document.querySelector('.infoPanel')?.textContent.includes('Координаты каталога:')")
            pinned_position(BASE, 'ceres', before)
            report['initial'] = before
            report['browser'] = browser.evaluate("""()=>{
              const gl=window.pilotRenderer.getContext(), debug=gl.getExtension('WEBGL_debug_renderer_info');
              return {user_agent:navigator.userAgent, renderer:debug?gl.getParameter(debug.UNMASKED_RENDERER_WEBGL):gl.getParameter(gl.VERSION)};
            }""")
            save()

            for i, at in enumerate(DATES[1:], 1):
                cycle = {'cycle': i, 'at': at, 'before': before}
                report['cycles'].append(cycle)
                browser.evaluate("()=>{window.rollbackTrace=[];return true;}")
                publication('switch', json.dumps(successor))
                query = ('Ceres', 'Церера')[i-1]
                input_value(browser, 'Поиск по всему каталогу', query)
                browser.wait(f"window.rollbackTrace.some(r=>r.pin==={a}&&r.status===409)")
                input_value(browser, 'Дата UTC', at)
                browser.wait(f"""window.rollbackTrace.some(r=>r.revision==={b}&&!r.pin&&!r.q)
                  && window.rollbackTrace.some(r=>r.pin==={b}&&r.ids.includes('ceres')&&r.ceres===null)
                  && window.rollbackTrace.some(r=>r.nearby&&r.error==='anchor_position_unavailable')
                  && window.probeState()?.props?.bodies.some(r=>r.id==='ceres'&&r.registryRevision==={b}&&r.model_id===null)
                  && window.probeState()?.props?.bodyModels?.has('ceres')
                  && document.querySelector('.infoPanel')?.textContent.includes('Положение на выбранный момент неизвестно')
                  && !document.querySelector('.infoPanel')?.textContent.includes('ICRF XYZ, км:')""")
                blocked = browser.evaluate("()=>window.probeState()?.props?.frame?.registry_revision??null")
                assert blocked is None, blocked
                cycle['loaded_successor'] = True
                save()
                print(f'PASS cycle {i}: B page and resident Ceres metadata accepted, anchor unavailable', flush=True)

                late_query = ('A801 AA', '1_ceres')[i-1]
                browser.evaluate(f"()=>{{window.rollbackHold={{A:{a},B:{b},query:{literal(late_query)}}};return true;}}")
                input_value(browser, 'Поиск по всему каталогу', late_query)
                browser.wait("window.rollbackTrace.some(r=>r.gate==='B')")
                publication('switch', json.dumps(original))
                browser.wait("window.rollbackTrace.some(r=>r.gate==='A')")
                browser.wait(f"""!window.probeState()?.props?.frame
                  && window.probeState()?.props?.bodies.some(r=>r.id==='ceres'&&r.registryRevision==={b})
                  && !document.querySelector('.infoPanel')?.textContent.includes('ICRF XYZ, км:')""")
                cycle['withheld_original'] = True
                browser.evaluate("()=>window.releaseRollback('A')")
                recovered = snapshot(browser, 'ceres', at)
                pinned_position(BASE, 'ceres', recovered)
                assert recovered['registry_revision'] == original['registry_revision'], recovered
                assert recovered['position'] != before['position'], recovered
                browser.wait("""document.querySelector('.infoPanel h1')?.textContent==='Церера'
                  && document.querySelector('.infoPanel')?.textContent.includes('Координаты каталога:')
                  && document.querySelector('.infoPanel')?.textContent.includes('ICRF XYZ, км:')""")
                browser.click('Наблюдать Церера')
                browser.wait("window.probeState()?.bodyFocus?.oriented")
                focus_distance = browser.evaluate(f'()=>{ORBIT_DISTANCE}')
                browser.evaluate("""()=>{
                  const canvas=document.querySelector('.viewport canvas'), rect=canvas.getBoundingClientRect();
                  canvas.dispatchEvent(new WheelEvent('wheel',{deltaY:1000,bubbles:true,cancelable:true,
                    clientX:rect.left+rect.width/2,clientY:rect.top+rect.height/2}));
                  return true;
                }""")
                browser.wait(f'{ORBIT_DISTANCE}>{focus_distance}*1.1')
                zoom_distance = browser.evaluate(f'()=>{ORBIT_DISTANCE}')
                browser.click('Наблюдать Церера')
                assert snapshot(browser, 'ceres', at)['position'] == recovered['position']
                browser.wait(f'Math.abs({ORBIT_DISTANCE}-{focus_distance})<1e-8')
                cycle['camera_distances_render_units'] = {'focused': focus_distance, 'zoomed': zoom_distance}

                browser.evaluate("()=>window.releaseRollback('B')")
                browser.wait("window.rollbackTrace.some(r=>r.gate==='B'&&r.released)")
                browser.evaluate("""async()=>{
                  await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
                  return true;
                }""")
                browser.wait("[...document.querySelectorAll('.objectName')].some(row=>row.textContent==='Церера')")
                assert snapshot(browser, 'ceres', at)['position'] == recovered['position']
                assert browser.evaluate(f"""()=>window.probeState().props.bodies
                  .every(row=>row.registryRevision==={a})""")
                cycle.update(recovered=recovered, trace=browser.evaluate('()=>window.rollbackTrace'))
                errors = browser.evaluate('()=>window.pilotErrors')
                assert not errors, errors
                before = recovered
                save()
                print(f'PASS cycle {i}: confirmed A, displayed fresh XYZ, refocused and rejected late B', flush=True)

            report['complete'] = True
            save()
    finally:
        if successor is not None:
            publication('switch', json.dumps(original))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--report', type=Path, required=True)
    run(parser.parse_args().report)
