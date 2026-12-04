import { createHash, webcrypto } from 'node:crypto';
import { afterEach, expect, it, vi } from 'vitest';
import { createSurfaceTextures, SURFACE_LIMITS } from '../src/physical/surfaceTextures.js';

afterEach(() => vi.unstubAllGlobals());

const image = () => ({ width: 4, height: 2, close: vi.fn() });
const asset = key => ({ url: `/maps/${key}.jpg`, sha256: key, width: 4, height: 2 });
// SOI and SOF0 header. Bitmap decode is stubbed for these byte-contract tests.
const jpeg = new Uint8Array([0xff, 0xd8, 0xff, 0xc0, 0, 8, 8, 0, 2, 0, 4, 1]);

it('shares loaded textures and releases their decoded bitmap after the last owner leaves', async () => {
  const bitmap = image();
  const decoder = vi.fn().mockResolvedValue(bitmap);
  const cache = createSurfaceTextures(decoder);
  const first = cache.acquire(asset('pin'));
  const second = cache.acquire(asset('pin'));
  expect(second).toBe(first);
  await vi.waitFor(() => expect(first.state).toBe('loaded'));
  expect(decoder).toHaveBeenCalledOnce();
  const dispose = vi.spyOn(first.texture, 'dispose');
  cache.release(first);
  expect(dispose).not.toHaveBeenCalled();
  cache.release(second);
  expect(dispose).toHaveBeenCalledOnce();
  expect(bitmap.close).toHaveBeenCalledOnce();
  cache.dispose();
});

it('bounds concurrent requests and removes obsolete queued work', async () => {
  const pending = [];
  const cache = createSurfaceTextures((asset, signal) => new Promise(resolve => { pending.push({ asset, signal, resolve }); }));
  const owners = Array.from({ length: 8 }, (_, i) => cache.acquire(asset(String(i))));
  expect(cache.inspect()).toMatchObject({ active: 4, queued: 4, textures: 0 });
  cache.release(owners[4]);
  pending[0].resolve(image());
  await vi.waitFor(() => expect(pending).toHaveLength(5));
  expect(pending[4].asset).toEqual(asset('5'));
  cache.dispose();
  expect(pending.every(job => job.signal.aborted)).toBe(true);
  pending.slice(1).forEach(job => job.resolve(image()));
  await vi.waitFor(() => expect(cache.inspect()).toMatchObject({ active: 0, queued: 0, textures: 0, reservedBytes: 0 }));
});

it('checks downloaded bytes against the pinned digest and rejects excessive streaming bytes before decoding', async () => {
  const sha256 = createHash('sha256').update(jpeg).digest('hex');
  const decode = vi.fn().mockResolvedValue(image());
  const fetcher = vi.fn()
    .mockResolvedValueOnce(new Response(jpeg))
    .mockResolvedValueOnce(new Response(jpeg))
    .mockResolvedValueOnce(new Response(new Uint8Array(SURFACE_LIMITS.compressedBytes + 1)))
    .mockResolvedValueOnce(new Response(jpeg));
  vi.stubGlobal('crypto', webcrypto);
  vi.stubGlobal('createImageBitmap', decode);
  vi.stubGlobal('fetch', fetcher);
  const cache = createSurfaceTextures();
  const verified = cache.acquire({ ...asset('valid'), sha256 });
  const corrupt = cache.acquire({ ...asset('corrupt'), sha256: '0'.repeat(64) });
  const oversized = cache.acquire({ ...asset('large'), sha256 });
  const invalidDimensions = cache.acquire({ ...asset('dimensions'), width: 8, sha256 });
  await vi.waitFor(() => expect([verified.state, corrupt.state, oversized.state, invalidDimensions.state])
    .toEqual(['loaded', 'failed', 'failed', 'failed']));
  expect(decode).toHaveBeenCalledOnce();
  expect(corrupt.error).toMatch(/SHA-256/);
  expect(oversized.error).toMatch(/byte limit/);
  expect(invalidDimensions.error).toMatch(/JPEG dimensions/);
  cache.dispose();
});

it('validates the same hash on HTTP LAN origins without SubtleCrypto', async () => {
  vi.stubGlobal('crypto', {});
  vi.stubGlobal('createImageBitmap', vi.fn().mockResolvedValue(image()));
  vi.stubGlobal('fetch', vi.fn().mockResolvedValue(new Response(jpeg)));
  const cache = createSurfaceTextures();
  const sha256 = createHash('sha256').update(jpeg).digest('hex');
  const texture = cache.acquire({ ...asset('lan'), sha256 });
  await vi.waitFor(() => expect(texture.state).toBe('loaded'));
  cache.dispose();
});

it('reserves capped mip space through outstanding decodes including an aborted one', async () => {
  const pending = [];
  const cache = createSurfaceTextures((asset, signal) => new Promise(resolve => { pending.push({ signal, resolve }); }));
  const owners = Array.from({ length: 5 }, (_, i) => cache.acquire({ ...asset(String(i)), width: 2048, height: 1024 }));
  expect(cache.inspect()).toMatchObject({ active: 4, waiting: 1, reservedBytes: 4 * 11184812 });
  expect(owners[4].state).toBe('waiting');
  cache.release(owners[0]);
  expect(cache.inspect().reservedBytes).toBe(4 * 11184812);
  expect(pending[0].signal.aborted).toBe(true);
  pending[0].resolve({ ...image(), width: 2048, height: 1024 });
  await vi.waitFor(() => expect(pending).toHaveLength(5));
  expect(cache.inspect().reservedBytes).toBeLessThanOrEqual(SURFACE_LIMITS.decodedBytes);
  cache.dispose();
  pending.slice(1).forEach(job => job.resolve({ ...image(), width: 2048, height: 1024 }));
  await vi.waitFor(() => expect(cache.inspect().reservedBytes).toBe(0));
});
