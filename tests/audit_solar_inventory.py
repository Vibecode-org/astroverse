"""Reconcile captured JPL and IAU sources for the 2026-11-18 planet/moon inventory.

Pass the directory containing the source files and the output path. Use
--download to fetch current source responses into that directory first.
This audit verifies body identities. Coverage is audited separately.
"""

import argparse
from collections import Counter
from email.utils import parsedate_to_datetime
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.request import Request, urlopen


AS_OF = '2026-11-18'
PLANET_COUNTS = dict(Mercury=0, Venus=0, Earth=1, Mars=2, Jupiter=115, Saturn=293, Uranus=29, Neptune=16)
CENTER_IDS = dict(zip(('Sun', *PLANET_COUNTS), (10, 199, 299, 399, 499, 599, 699, 799, 899)))
GROUPS = dict(js='Jupiter', ss='Saturn', us='Uranus', ns='Neptune')
SUPPORT_API = 'https://ssd.jpl.nasa.gov/api/horizons_support.api'
MPC_REQUEST = {
    'terms': ['S/%', '%SATURNIAN SATELLITE%', '%JOVIAN SATELLITE%', '%URANIAN SATELLITE%',
              '%NEPTUNIAN SATELLITE%', '%NATURAL SATELLITE%', '2026-U95', '2026-M19'],
    'issued_after': '2026-06-17', 'issued_before': '2026-11-19',
}
SOURCES = {
    'discovery.html': 'https://ssd.jpl.nasa.gov/sats/discovery.html',
    'planetary-names.html': 'https://planetarynames.wr.usgs.gov/Page/Planets',
    'satellite-ephem.html': 'https://ssd.jpl.nasa.gov/sats/ephem/',
    'satellite-elements.html': 'https://ssd.jpl.nasa.gov/sats/elem/',
    'ura117.cmt': 'https://naif.jpl.nasa.gov/pub/naif/generic_kernels/spk/satellites/a_old_versions/ura117.cmt',
    'mpc_late_2026.json': 'https://data.minorplanetcenter.net/api/mpecs',
    **{f'horizons_{group}.json': f'{SUPPORT_API}?time-span=1&www=1&list={group}'
       for group in ('planets', 'os', *GROUPS)},
    'horizons_u28_response.txt': 'https://ssd.jpl.nasa.gov/api/horizons.api?format=text&COMMAND=75052',
    'horizons_s2009_s1_lookup.json': 'https://ssd.jpl.nasa.gov/api/horizons_lookup.api?sstr=2009%20S1&group=sat',
}
SATURN_B_RING = 'S/2009 S 1'
URANUS_XXVIII = 'S/2025 U 1'
URA117_NAMES = {722: 'Francisco', 723: 'Margaret', 724: 'Ferdinand'}
EPHEMERIDES_LABEL_CONFLICTS = {627: 'Skadi', 722: 'Ferdinand', 723: 'Francisco', 724: 'Margaret'}
DESIGNATION = re.compile(r'(?:S/?)?(\d{4})[ _]?([JSUN])[ _]?0*([1-9][0-9]*)')
ROMAN = re.compile(r'[IVXLCDM]+')


class TableRows(HTMLParser):
    """Read data cells from the named table class or id."""

    def __init__(self, table, source):
        super().__init__()
        self.table = table
        self.active = False
        self.cell = None
        self.row = None
        self.rows = []
        self.feed(source)
        self.close()

    def handle_starttag(self, tag, attrs):
        if tag == 'table':
            attrs = dict(attrs)
            self.active = self.table in (attrs.get('id'), *attrs.get('class', '').split())
        if self.active and tag == 'tr':
            self.row = []
        if self.active and tag == 'td':
            self.cell = []

    def handle_endtag(self, tag):
        if not self.active:
            return
        if tag == 'td':
            self.row.append(' '.join(''.join(self.cell).split()))
            self.cell = None
        if tag == 'tr' and self.row:
            self.rows.append(self.row)
        if tag == 'table':
            self.active = False

    def handle_data(self, data):
        if self.cell is not None:
            self.cell.append(data)


def canonical_label(label):
    match = DESIGNATION.fullmatch(label)
    if match:
        year, planet, number = match.groups()
        return f'S/{year} {planet} {number}'
    return label.casefold()


def discoveries(source):
    parent = None
    declared = {}
    rows = []
    for cells in TableRows('sat-discovery', source).rows:
        if len(cells) == 1:
            match = re.fullmatch(r'Satellites of (?:Dwarf Planet )?(\w+): (\d+)', cells[0])
            if not match or match[1] in declared:
                raise ValueError(f'unexpected satellite header: {cells}')
            parent, count = match.groups()
            declared[parent] = int(count)
            continue
        iau_number, name, provisional, _, _, reference = cells
        if parent == 'Pluto':
            rows.append((parent, iau_number, name, (), reference))
            continue
        designations = tuple(canonical_label(value) for value in provisional.split(' = ') if value)
        if parent not in PLANET_COUNTS or any(
            not value.startswith('S/') or value[7] != parent[0] for value in designations
        ):
            raise ValueError(f'unexpected satellite or designation: {parent}, {cells}')
        if (not designations and not name) or (iau_number and not ROMAN.fullmatch(iau_number)):
            raise ValueError(f'incomplete satellite identity: {parent}, {cells}')
        rows.append((parent, iau_number, name, designations, reference))
    expected = {parent: count for parent, count in PLANET_COUNTS.items() if parent != 'Earth' and count}
    expected['Pluto'] = 5
    actual = Counter(row[0] for row in rows)
    if actual != expected or declared != expected:
        raise ValueError(f'unexpected discovery counts: {dict(actual)}, declared {declared}')
    moons = [('Earth', 'I', 'Moon', (), 'IAU WGPSN'), *(row for row in rows if row[0] != 'Pluto')]
    identities = [(parent, number) for parent, number, _, _, _ in moons if number]
    designations = [value for _, _, _, labels, _ in moons for value in labels]
    if len(identities) != len(set(identities)) or len(designations) != len(set(designations)):
        raise ValueError('duplicate IAU number or provisional designation')
    return moons


def verify_gazetteer(discovery, source):
    names = set()
    for cells in TableRows('planets_table', source).rows:
        match = re.fullmatch(r'(\w+) ([IVXLCDM]+) \((.*)\)', cells[0])
        if match and match[1] in PLANET_COUNTS and match[3] != 'unnamed':
            names.add(match.groups())
    expected = {(parent, number, name) for parent, number, name, _, _ in discovery if name}
    if expected != names:
        raise ValueError(f'Gazetteer mismatch: {sorted(expected ^ names)}')
    return len(names)


def horizons_objects(sources, group):
    result = json.loads(sources[f'horizons_{group}.json'])
    if result.get('code') != '200' or len(result.get('list', [])) != 1:
        raise ValueError(f'invalid Horizons group: {group}')
    rows = result['list'][0]['list']
    if any(row['kind'] != 'MB' for row in rows):
        raise ValueError(f'non-major body in Horizons group: {group}')
    names = {int(row['id']): row['name'] for row in rows}
    if len(names) != len(rows):
        raise ValueError(f'duplicate Horizons target: {group}')
    return names


def horizons_label(name):
    return re.split(r' [\[(]', name, maxsplit=1)[0]


def match_horizons(sources, discovery):
    groups = {parent: horizons_objects(sources, group) for group, parent in GROUPS.items()}
    other = horizons_objects(sources, 'os')
    groups['Earth'] = {target: label for target, label in other.items() if target == 301}
    groups['Mars'] = {target: label for target, label in other.items() if target in (401, 402)}
    unmatched = {parent: set(rows) for parent, rows in groups.items()}
    for parent, number, name, designations, _ in discovery:
        labels = {canonical_label(name), *designations}
        matches = [target for target, label in groups[parent].items()
                   if canonical_label(horizons_label(label)) in labels]
        if len(matches) != 1:
            if matches or designations not in ((SATURN_B_RING,), (URANUS_XXVIII,)):
                raise ValueError(f'unexpected Horizons identity match: {parent} {number} {labels} {matches}')
            yield None
            continue
        target = matches[0]
        label = groups[parent][target]
        number_hint = re.search(r' \([MJSUN]([IVXLCDM]+)\b', label)
        if number_hint and number_hint[1] != number and (target, number, number_hint[1]) != (550, 'L', 'XLXII'):
            raise ValueError(f'conflicting IAU number for Horizons target {target}: {label} / {number}')
        hints = re.findall(r'S\d{4}_[MJSUN]_?0*[1-9]\d*', label)
        if set(map(canonical_label, hints)) - set(designations):
            raise ValueError(f'conflicting provisional designation for Horizons target {target}: {label}')
        unmatched[parent].remove(target)
        yield target
    if any(unmatched.values()):
        raise ValueError(f'uncatalogued planetary satellite in Horizons: {unmatched}')


def body(oid, kind, parent_id, name, iau_name, iau_number, designations, target, horizons_target, reference):
    return dict(id=oid, kind=kind, parent_id=parent_id, name=name, iau_name=iau_name, iau_number=iau_number,
                provisional_designation=designations[0] if designations else None, provisional_aliases=list(designations[1:]),
                jpl_id=target, horizons_id=horizons_target, identity_reference=reference)


def verify_ssd_ephemerides(objects, rows, sources):
    moons = {row['jpl_id']: row for row in objects if row['kind'] == 'moon'}
    checked = set()
    conflicts = {}
    for parent, label, code, _, _ in rows:
        if parent == 'Pluto':
            continue
        target = int(code)
        row = moons.get(target)
        if not row or parent.lower() != row['parent_id']:
            raise ValueError(f'unknown SSD satellite code {parent} {label} {target}')
        labels = {canonical_label(row['name']), row['provisional_designation'], *row['provisional_aliases']}
        if canonical_label(label) not in labels:
            conflicts[target] = label
        checked.add(target)
    if conflicts != EPHEMERIDES_LABEL_CONFLICTS:
        raise ValueError(f'unexpected SSD ephemerides table conflicts: {conflicts}')
    for target, name in URA117_NAMES.items():
        if moons[target]['name'] != name or not re.search(rf'^\s+{name}\s+{target}\s+', sources['ura117.cmt'], re.M):
            raise ValueError(f'conflicting URA117 kernel identity for {target}')
    elements = TableRows('sat_elem', sources['satellite-elements.html']).rows
    expected = {(str(target), name) for target, name in URA117_NAMES.items()}
    actual = {(row[3], row[2]) for row in elements if row[3] in {code for code, _ in expected}}
    if actual != expected:
        raise ValueError(f'conflicting URA117 mean-elements identity: {actual}')
    return len(checked)


def verify_mpc(source, discovery):
    response = json.loads(source)
    request = response['request']
    result = response['results']
    dates = {key: parsedate_to_datetime(request[key]).date().isoformat()
             for key in ('issued_before', 'issued_after')}
    if {**dates, 'terms': request['terms']} != MPC_REQUEST or set(result) != set(MPC_REQUEST['terms']):
        raise ValueError('unexpected MPC query window or terms')
    announcements = {item['fullname']: item for key, records in result.items() if key != '2026-U95'
                     for item in records}
    recognized = {designation for _, _, _, designations, _ in discovery for designation in designations}
    if not announcements or any(canonical_label(item['title']) not in recognized for item in announcements.values()):
        raise ValueError(f'review MPC satellite announcements: {announcements}')
    temporary = result['2026-U95']
    if len(temporary) != 1 or temporary[0]['title'] != '2026 QQ8: Temporarily Captured Object':
        raise ValueError('review classification of 2026 QQ8')
    return [*announcements.values(), temporary[0]]


def audit(sources):
    discovery = discoveries(sources['discovery.html'])
    named = verify_gazetteer(discovery, sources['planetary-names.html'])
    centers = {target: horizons_label(name) for target, name in horizons_objects(sources, 'planets').items()}
    if centers != {target: name for name, target in CENTER_IDS.items()}:
        raise ValueError(f'planet center mismatch: {centers}')
    ephem = TableRows('sat_ephem', sources['satellite-ephem.html']).rows
    uranus_record = [row[:4] for row in ephem if canonical_label(row[1]) == URANUS_XXVIII]
    if uranus_record != [['Uranus', 'S2025_U1', '75052', 'URA184']]:
        raise ValueError(f'unexpected SSD record for Uranus XXVIII: {uranus_record}')
    if '75052 (1999 UM50)' not in sources['horizons_u28_response.txt']:
        raise ValueError('review direct Horizons numeric query for 75052')
    if json.loads(sources['horizons_s2009_s1_lookup.json']).get('count') != '0':
        raise ValueError('review direct Horizons lookup for S/2009 S 1')

    objects = [body('sun', 'star', None, 'Sun', 'Sun', None, (), 10, 10, 'Horizons: Sun center')]
    objects.extend(body(name.lower(), 'planet', 'sun', name, name, None, (), target, target, 'Horizons: planet center')
                   for name, target in CENTER_IDS.items() if name != 'Sun')
    for row, target in zip(discovery, match_horizons(sources, discovery), strict=True):
        parent, number, name, designations, reference = row
        if parent == 'Earth':
            oid = 'moon'
        elif designations:
            oid = 'moon-' + re.sub(r'[ /]', '-', designations[0].lower())
        else:
            oid = f'moon-{parent.lower()}-{number.lower()}'
        jpl_id = 75052 if designations == (URANUS_XXVIII,) else target
        objects.append(body(oid, 'moon', parent.lower(), name or designations[0], name or None, number or None,
                            designations, jpl_id, target, reference))

    ids = {row['id'] for row in objects}
    targets = [row['jpl_id'] for row in objects if row['jpl_id'] is not None]
    if len(ids) != len(objects) or len(targets) != len(set(targets)):
        raise ValueError('duplicate stable identity or JPL body code')
    if any(row['parent_id'] is not None and row['parent_id'] not in ids for row in objects):
        raise ValueError('missing inventory parent')
    checked_ssd = verify_ssd_ephemerides(objects, ephem, sources)
    latest_mpc = verify_mpc(sources['mpc_late_2026.json'], discovery)
    return {
        'as_of': AS_OF, 'moon_counts': {planet.lower(): count for planet, count in PLANET_COUNTS.items()},
        'objects_total': len(objects), 'moons_total': len(discovery), 'named_moons_gazetteer': named,
        'numbered_moons': sum(bool(number) for _, number, _, _, _ in discovery),
        'jpl_ids_total': len(targets), 'horizons_ids_total': sum(row['horizons_id'] is not None for row in objects),
        'moons_crosschecked_in_ssd_ephemerides_table': checked_ssd, 'late_mpc_circulars': latest_mpc,
        'objects': objects,
        'identity_notes': {
            SATURN_B_RING: 'IAUC 9091 designates the reported B-ring moonlet. No verified JPL satellite target.',
            URANUS_XXVIII: 'CBET 5593 and SSD URA184 target 75052. Horizons major-body list omits the moon, and '
                           'its numeric command falls through to the asteroid (75052) 1999 UM50.',
            'Skathi': 'IAU WGPSN and Horizons use Skathi (627). The SSD ephemerides table prints Skadi for 627.',
            'Herse': 'IAU WGPSN lists Jupiter L. The Horizons description for 550 includes JXLXII and S2003_J17.',
            'URA117': 'Horizons, the URA117 kernel comments and the SSD mean-elements table identify Francisco (722), '
                      'Margaret (723) and Ferdinand (724). The SSD ephemerides table cycles these three names.',
            '2026 QQ8': 'MPEC 2026-U95 classifies this as a temporarily captured object. The recognized planetary '
                        'satellite census retains only the Moon for Earth.',
        },
    }


def download_sources(source_dir):
    source_dir.mkdir(parents=True, exist_ok=True)
    for name, url in SOURCES.items():
        request = Request(url)
        if name == 'mpc_late_2026.json':
            request = Request(url, data=json.dumps(MPC_REQUEST).encode('utf-8'),
                              headers={'Content-Type': 'application/json'}, method='GET')
        with urlopen(request, timeout=30) as response:
            content = response.read()
        (source_dir / name).write_bytes(content)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source_dir', type=Path, help='directory with the captured JPL and IAU sources')
    parser.add_argument('output', type=Path, help='path of the generated JSON inventory')
    parser.add_argument('--download', action='store_true', help='fetch source responses into source_dir')
    args = parser.parse_args()
    if args.download:
        download_sources(args.source_dir)
    raw = {name: (args.source_dir / name).read_bytes() for name in SOURCES}
    result = audit({name: content.decode('utf-8') for name, content in raw.items()})
    result['sources'] = {name: {'url': url, 'sha256': hashlib.sha256(raw[name]).hexdigest()}
                         for name, url in SOURCES.items()}
    result['sources']['mpc_late_2026.json']['get_json_body'] = MPC_REQUEST
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()
