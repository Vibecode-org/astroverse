"""Real UI regressions for physical view switches and overview flight."""
import argparse
import json
import math
from pathlib import Path

from browser_navigation_mcp import browser, READ
from browser_sectors_mcp import CAPTURE, LISTENERS


def check_view_switches(m, report):
    def hit_test(label):
        return m.evaluate('''() => {
          const button = [...document.querySelectorAll('button')].find(e => e.textContent === LABEL);
          const r = button.getBoundingClientRect();
          return button.contains(document.elementFromPoint(r.x+r.width/2, r.y+r.height/2));
        }'''.replace('LABEL', json.dumps(label)))

    for viewport in ('375x812x1', '360x640x1'):
        m.call('emulate', viewport=viewport+',mobile,touch')
        m.wait("document.querySelector('.objectRow')")
        m.click('Земля')
        m.wait("document.querySelector('.infoPanel h1')?.textContent === 'Земля'")
        assert m.evaluate('''() => {
          const nav = document.querySelector('.navigationHelp').getBoundingClientRect();
          const card = document.querySelector('.infoPanel').getBoundingClientRect();
          const scene = document.elementFromPoint(nav.x + nav.width/2, (nav.bottom + card.top)/2);
          return innerWidth === document.documentElement.clientWidth && nav.bottom < card.top
            && !!scene?.closest('.viewport');
        }'''), viewport
        for label in ('Обзор системы', 'Окрестность тела', 'Наблюдать Земля', '×'):
            assert hit_test(label), (viewport, label)
            if label in ('Обзор системы', 'Окрестность тела'):
                m.click(label)
                assert m.evaluate('()=>document.querySelector(".infoPanel h1").textContent') == 'Земля'
    report['checks'].append('Both view buttons, refocus and card close remain reachable with a selected body at 375×812 and 360×640')
    m.call('emulate', viewport='568x320x1,mobile,touch')
    m.wait("""[...document.querySelectorAll('.infoPanel .panelBody p')]
      .some(p => p.textContent.startsWith('ICRF XYZ, км:'))""")
    assert m.evaluate('''() => {
      const card = document.querySelector('.infoPanel');
      const xyz = [...card.querySelectorAll('.panelBody p')]
        .find(p => p.textContent.startsWith('ICRF XYZ, км:'));
      const bounds = card.getBoundingClientRect();
      card.scrollTop += xyz.getBoundingClientRect().top - bounds.top - 4;
      const line = xyz.getBoundingClientRect();
      const x = line.left + 4, y = line.top + Math.min(8, line.height / 2);
      return card.scrollTop > 0 && y > bounds.top && y < bounds.bottom
        && xyz.contains(document.elementFromPoint(x, y));
    }''')
    report['checks'].append('The selected card scrolls to XYZ at 568×320')
    m.call('emulate', viewport='1440x1000x1')
    m.wait("document.querySelector('.objectRow') && document.querySelector('canvas')")
    m.click('Земля')
    m.evaluate(CAPTURE)

    at = '2020-04-05T12:00:01'
    m.evaluate('''() => {
      const input = document.querySelector('[aria-label="Дата UTC"]');
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(input, AT);
      input.dispatchEvent(new Event('input', {bubbles:true}));
    }'''.replace(' AT)', ' '+json.dumps(at)+')'))
    m.wait('window.__sectorStage.displayedAt?.startsWith("'+at+'") && window.__sectorStage.props.frame?.query?.anchor === "earth"')
    report['registry_revision'] = m.evaluate('()=>window.__sectorStage.props.frame.registry_revision')
    m.evaluate('''() => {
      const original = window.fetch;
      let held = null;
      window.__switchRequests = [];
      window.__holdSun = () => {
        held = {};
        held.ready = new Promise(resolve => { held.release = resolve; });
      };
      window.__releaseSun = () => { const last = held; held = null; last.release(); };
      window.__restoreFetch = () => { window.fetch = original; };
      window.fetch = async (input, options) => {
        const url = new URL(input, location.href);
        if (url.pathname !== '/api/positions/v1/nearby') return original(input, options);
        const anchor = url.searchParams.get('anchor');
        const block = anchor === 'sun' ? held : null;
        const request = {anchor, fixed:url.searchParams.has('ox'), held:!!block, status:null};
        window.__switchRequests.push(request);
        if (block) await block.ready;
        const response = await original(input, options);
        request.status = response.status;
        return response;
      };
    }''')
    try:
        m.evaluate('()=>{window.__holdSun();return true;}')
        m.click('Обзор системы')
        m.wait('window.__switchRequests.some(r=>r.held) && !window.__sectorStage.displayedAt')
        assert m.evaluate('''() => {
          const button = [...document.querySelectorAll('button')].find(e=>e.textContent==='Свободный полёт');
          button.click();
          return button.disabled && !window.__sectorStage.flight.enabled && !window.__sectorStage.reference;
        }''')
        m.evaluate('()=>{window.__releaseSun();return true;}')
        m.wait('window.__sectorStage.displayedAt?.startsWith("'+at+'") && window.__sectorStage.props.frame?.localOverview')
        report['checks'].append('Delayed Sun admission blocks entry into flight from the previous Earth chart')

        before = m.evaluate(READ)
        m.click('Свободный полёт')
        m.wait('window.__sectorStage.flight.enabled && window.__sectorStage.props.frame?.query?.origin_km && window.__sectorStage.displayedAt')
        after = m.evaluate(READ)
        assert math.dist(before['eye'], after['eye']) <= report['tolerance_km']
        fixed = m.evaluate('''() => {
          const f = window.__sectorStage.props.frame;
          return {at:f.evaluated_at, radius:f.query.radius_km, sun:f.sunPositionKm, sky:f.skyPositionsKm,
                  statuses:window.__switchRequests.filter(r=>r.fixed && r.status!==null).map(r=>r.status)};
        }''')
        assert fixed['at'].startswith(at) and fixed['radius'] == 3e6
        assert fixed['sun'] == before['origin'] and len(fixed['sky']) == 9
        assert fixed['statuses'] and set(fixed['statuses']) == {200}
        visible = {r['id']:r['position'] for r in after['layer']['rows'] + after['layer']['skyRows']}
        assert all(visible[body] == vector for body, vector in fixed['sky'].items())
        assert any(body['id'] == 'sun' for body in after['stats']['l2']['bodies'])
        m.click('Завершить полёт')
        m.wait('window.__sectorStage.controls.enabled && !window.__sectorStage.flight.enabled')
        m.call('emulate', viewport='1280x900x1')
        end = m.evaluate(READ)
        assert math.dist(after['eye'], end['eye']) <= report['tolerance_km']
        assert end['layer']['rows'] == after['layer']['rows']
        assert end['renderer'] and m.evaluate('()=>document.querySelectorAll("canvas").length') == 1
        assert not m.evaluate('()=>!!document.querySelector(".physicalStatus [role=alert]")')
        report['overview_flight'] = {'radius_km':fixed['radius'], 'sky_references':len(fixed['sky']),
            'entry_jump_km':math.dist(before['eye'], after['eye']), 'exit_resize_jump_km':math.dist(after['eye'], end['eye'])}
        report['checks'].append('Full overview enters and exits flight at identical XYZ, with a successful bounded fixed-origin request')

        m.click('Окрестность тела')
        m.click('Солнце')
        m.click('Обзор системы')
        m.wait('window.__sectorStage.props.frame?.localOverview && window.__sectorStage.displayedAt')
        m.evaluate('()=>{window.__switchRequests.length=0;window.__holdSun();return true;}')
        m.click('Окрестность тела')
        m.wait('window.__switchRequests.some(r=>r.held)')
        assert m.evaluate('''() => !window.__sectorStage.props.frame && !window.__sectorStage.displayedAt
          && !document.querySelector('.physicalStatus').textContent.includes('ближайшие к Солнцу секторы')''')
        m.evaluate('()=>{window.__releaseSun();return true;}')
        m.wait('window.__sectorStage.displayedAt?.startsWith("'+at+'") && window.__sectorStage.props.frame?.query?.anchor === "sun"')
        assert not m.evaluate('()=>!!window.__sectorStage.props.frame.localOverview')
        report['checks'].append('With Sun selected, overview is evicted during a delayed switch back to its neighborhood')
    finally:
        m.evaluate('()=>{window.__restoreFetch();return true;}')


def run(url):
    report = {'complete':False, 'checks':[], 'tolerance_km':1e-6,
              'environment':'Chrome / SwiftShader'}
    with browser() as (m, _):
        m.call('navigate_page', url=url+'/', timeout=45000, initScript=LISTENERS)
        m.wait("document.querySelector('.objectRow') && document.querySelector('canvas')")
        check_view_switches(m, report)
        report['complete'] = True
    return report


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--url', default='http://localhost:5173')
    parser.add_argument('--report', type=Path, required=True)
    args = parser.parse_args()
    result = run(args.url)
    payload = json.dumps(result, ensure_ascii=False, indent=2)
    args.report.write_text(payload+'\n')
    print(payload)
