"""Scientific resources stay pinned after they enter the solver cache."""
from contextlib import closing
import math
from pathlib import Path
import shutil
import struct
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from data.ephemeris import Ephemeris, KERNEL_PATH
from data.physical_publication import BOOTSTRAP_ROOT, open_publication
from data.physical_registry import DiskSourceRegistry
from data.source_registry import BASE_REGISTRY, REGISTRY
from data.spk_provider import J2000, SECONDS_PER_DAY, SPKKernel


JD = 2460676.512345


def replace_with(path, payload):
    replacement = path.with_suffix('.replacement')
    replacement.write_bytes(payload)
    replacement.replace(path)


def change_coefficient(path, segment, word):
    codec = struct.Struct(segment.daf.endian + 'd')
    with path.open('r+b') as stream:
        stream.seek((word - 1) * 8)
        original, = codec.unpack(stream.read(8))
        stream.seek((word - 1) * 8)
        stream.write(codec.pack(original + 1_000_000.))


def change_header(path):
    with path.open('r+b') as stream:
        stream.write(b'X')


class EphemerisIntegrityTests(unittest.TestCase):
    def setUp(self):
        self.directory = Path(self.enterContext(TemporaryDirectory()))

    def test_skyfield_file_is_checked_on_use_and_recovers_after_restore(self):
        path = self.directory / 'core.bsp'
        shutil.copyfile(KERNEL_PATH, path)
        with closing(Ephemeris(path=path, registry=BASE_REGISTRY)) as engine:
            expected = engine.evaluate(jd_tdb=JD, ids=['sun'])
            segment = engine.kernel.spk[0, 10]
            init, step, width, _ = segment.daf.read_array(segment.end_i - 3, segment.end_i)
            step_index = math.floor(((JD - J2000) * SECONDS_PER_DAY - init) / step)
            change_coefficient(path, segment, segment.start_i + step_index * int(width) + 2)
            with self.assertRaisesRegex(OSError, 'Pinned DE440s unavailable'):
                engine.evaluate(jd_tdb=JD, ids=['sun'])
            replace_with(path, KERNEL_PATH.read_bytes())
            self.assertEqual(engine.evaluate(jd_tdb=JD, ids=['sun']), expected)
            replace_with(path, b'garbled')
            with self.assertRaisesRegex(OSError, 'Pinned DE440s unavailable'):
                engine.evaluate(jd_tdb=JD, ids=['sun'])

    def test_core_position_cannot_finish_across_an_asset_edit(self):
        path = self.directory / 'core.bsp'
        shutil.copyfile(KERNEL_PATH, path)
        with closing(Ephemeris(path=path, registry=BASE_REGISTRY)) as engine:
            target = engine.kernel[10]
            evaluate = target.at

            def mutate_after_solve(time):
                point = evaluate(time)
                change_header(path)
                return point

            with patch.object(target, 'at', side_effect=mutate_after_solve):
                with self.assertRaisesRegex(OSError, 'changed during computation'):
                    engine.evaluate(jd_tdb=JD, ids=['sun'])

    def test_skyfield_cannot_open_a_different_inode_after_verification(self):
        from skyfield.api import load_file

        path = self.directory / 'core.bsp'
        shutil.copyfile(KERNEL_PATH, path)

        def replace_between_reads(filename):
            replace_with(path, KERNEL_PATH.read_bytes())
            return load_file(filename)

        with patch('skyfield.api.load_file', side_effect=replace_between_reads):
            with self.assertRaisesRegex(ValueError, 'changed after verification'):
                Ephemeris(path=path, registry=BASE_REGISTRY)

        def break_between_reads(filename):
            replace_with(path, b'damaged BSP')
            return load_file(filename)

        with patch('skyfield.api.load_file', side_effect=break_between_reads):
            with self.assertRaisesRegex(ValueError, 'unavailable after verification'):
                Ephemeris(path=path, registry=BASE_REGISTRY)

    def test_warmed_type21_rejects_in_place_and_replaced_assets(self):
        publication = open_publication(BOOTSTRAP_ROOT)
        body = publication.object('ceres')
        model = publication.model(body['model_id'])
        path = self.directory / 'isolated-ceres.bsp'
        source = publication.asset_path(model)
        shutil.copyfile(source, path)
        real_asset_path = DiskSourceRegistry.asset_path

        def local_asset(registry, definition):
            return path if definition['sha256'] == model['sha256'] else real_asset_path(registry, definition)

        with patch.object(DiskSourceRegistry, 'asset_path', local_asset), closing(Ephemeris(registry=publication)) as engine:
            expected = engine.evaluate(jd_tdb=JD, ids=['ceres'])
            with patch('hashlib.file_digest', side_effect=AssertionError('hashed an unchanged warm file')):
                self.assertEqual(engine.evaluate(jd_tdb=JD, ids=['ceres']), expected)
            opened = engine.disk_kernels[path, model['sha256']]
            et = (JD - J2000) * SECONDS_PER_DAY
            minor_link = tuple(body['chain'][-1])
            descriptor = next(segment for segment in reversed(opened.links[minor_link])
                              if segment.start_second <= et <= segment.end_second)
            type21 = opened.adapters[descriptor]
            line = int(type21.epochs.searchsorted(et))
            change_coefficient(path, descriptor, descriptor.start_i + line * type21.width + type21.dimension + 1)

            with self.assertRaisesRegex(OSError, 'Pinned SPK unavailable'):
                engine.evaluate(jd_tdb=JD + 500, ids=['ceres'])
            replace_with(path, source.read_bytes())
            self.assertEqual(engine.evaluate(jd_tdb=JD, ids=['ceres']), expected)
            replace_with(path, b'broken replacement')
            with self.assertRaisesRegex(OSError, 'Pinned SPK unavailable'):
                engine.evaluate(jd_tdb=JD, ids=['ceres'])
            replace_with(path, source.read_bytes())
            self.assertEqual(engine.evaluate(jd_tdb=JD, ids=['ceres']), expected)

    def test_changed_spk_link_cannot_enter_the_request_cache(self):
        from skyfield.api import load

        path = self.directory / 'core.bsp'
        shutil.copyfile(KERNEL_PATH, path)
        with closing(SPKKernel(path)) as kernel:
            pair = (0, 10)
            chain = kernel.chain([pair], JD - 1, JD + 1)
            segment, = kernel.links[pair]
            evaluate = segment.compute

            def mutate_after_solve(whole, fraction):
                point = evaluate(whole, fraction)
                change_header(path)
                return point

            time = load.timescale(builtin=True).tdb_jd(JD)
            links = {}
            with patch.object(segment, 'compute', side_effect=mutate_after_solve):
                with self.assertRaisesRegex(OSError, 'Pinned SPK file changed'):
                    kernel.position_km(chain, time, links)
            self.assertEqual(links, {})

    def test_legacy_spk_cache_reopens_a_clean_replacement(self):
        body = REGISTRY.object('mars')
        model = REGISTRY.model(body['model_id'])
        source = KERNEL_PATH.parents[2] / model['asset']
        path = self.directory / model['asset']
        path.parent.mkdir(parents=True)
        shutil.copyfile(source, path)
        with patch('data.ephemeris.ASSET_ROOT', self.directory), closing(Ephemeris()) as engine:
            initial = engine.evaluate(jd_tdb=JD, ids=['mars'])
            change_header(path)
            with self.assertRaisesRegex(OSError, 'pinned SPK unavailable'):
                engine.evaluate(jd_tdb=JD, ids=['mars'])
            replace_with(path, source.read_bytes())
            self.assertEqual(engine.evaluate(jd_tdb=JD, ids=['mars']), initial)
