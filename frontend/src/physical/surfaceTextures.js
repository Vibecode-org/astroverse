import { RepeatWrapping, SRGBColorSpace, Texture } from 'three';
import { yieldPhysicalWork } from './coordinates.js';

export const SURFACE_LIMITS = Object.freeze({
  concurrentLoads: 4,
  compressedBytes: 4 * 1024 * 1024,
  decodedBytes: 48 * 1024 * 1024,
  width: 2048,
  height: 1024,
});

function mipBytes(width, height) {
  let bytes = 0;
  while (true) {
    bytes += width * height * 4;
    if (width === 1 && height === 1) return bytes;
    width = Math.max(1, Math.floor(width / 2));
    height = Math.max(1, Math.floor(height / 2));
  }
}

function jpegDimensions(bytes) {
  if (bytes[0] !== 0xff || bytes[1] !== 0xd8) return null;
  for (let offset = 2; offset + 4 <= bytes.length && bytes[offset] === 0xff;) {
    while (bytes[offset] === 0xff) offset++;
    const marker = bytes[offset++];
    if (marker === 0xd9 || marker === 0xda) return null;
    if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) continue;
    const length = bytes[offset] * 256 + bytes[offset + 1];
    if (!(length >= 2 && offset + length <= bytes.length)) return null;
    const hasDimensions = marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker);
    if (hasDimensions && length >= 8) return {
      height: bytes[offset + 3] * 256 + bytes[offset + 4],
      width: bytes[offset + 5] * 256 + bytes[offset + 6],
    };
    offset += length;
  }
  return null;
}

async function boundedBody(response, signal) {
  if (Number(response.headers.get('content-length')) > SURFACE_LIMITS.compressedBytes) {
    await response.body?.cancel();
    throw new Error('Surface map exceeds the byte limit');
  }
  const reader = response.body.getReader();
  const chunks = [];
  let size = 0;
  try {
    while (true) {
      signal.throwIfAborted();
      const { done, value } = await reader.read();
      if (done) break;
      size += value.byteLength;
      if (size > SURFACE_LIMITS.compressedBytes) throw new Error('Surface map exceeds the byte limit');
      chunks.push(value);
    }
  } catch (error) {
    await reader.cancel().catch(() => {});
    throw error;
  } finally {
    reader.releaseLock();
  }
  const bytes = new Uint8Array(size);
  let offset = 0;
  for (const chunk of chunks) {
    bytes.set(chunk, offset);
    offset += chunk.byteLength;
  }
  return bytes;
}

async function decodeSurface(asset, signal) {
  const response = await fetch(asset.url, { signal, credentials: 'same-origin' });
  if (!response.ok) throw new Error(`Surface map HTTP ${response.status}`);
  const bytes = await boundedBody(response, signal);
  const digest = await surfaceDigest(bytes, signal);
  const actual = Array.from(digest, byte => byte.toString(16).padStart(2, '0')).join('');
  if (actual !== asset.sha256) throw new Error('Surface map SHA-256 mismatch');
  const dimensions = jpegDimensions(bytes);
  if (dimensions?.width !== asset.width || dimensions?.height !== asset.height) {
    throw new Error('Surface map has unexpected JPEG dimensions');
  }
  signal.throwIfAborted();
  return createImageBitmap(new Blob([bytes], { type: 'image/jpeg' }), {
    imageOrientation: 'flipY',
    premultiplyAlpha: 'none',
    colorSpaceConversion: 'none',
  });
}

async function surfaceDigest(bytes, signal) {
  if (globalThis.crypto?.subtle) return new Uint8Array(await globalThis.crypto.subtle.digest('SHA-256', bytes));
  // SubtleCrypto is unavailable on HTTP LAN origins. Keep the fallback lazy and sliced.
  const { sha256 } = await import('@noble/hashes/sha2.js');
  const hash = sha256.create();
  const chunkSize = 128 * 1024;
  for (let offset = 0; offset < bytes.length; offset += chunkSize) {
    signal.throwIfAborted();
    hash.update(bytes.subarray(offset, offset + chunkSize));
    if (offset + chunkSize < bytes.length) await yieldPhysicalWork();
  }
  return hash.digest();
}

/** Cache only maps used by currently admitted surfaces. Decodes may outlive cancellation. */
export function createSurfaceTextures(decode = decodeSurface) {
  const entries = new Map();
  const waiting = new Set();
  const queue = new Set();
  let active = 0;
  let reservedBytes = 0;

  function drain() {
    for (const entry of waiting) {
      if (reservedBytes + entry.bytes > SURFACE_LIMITS.decodedBytes) continue;
      waiting.delete(entry);
      reservedBytes += entry.bytes;
      entry.reserved = true;
      entry.state = 'loading';
      queue.add(entry);
    }
    while (active < SURFACE_LIMITS.concurrentLoads && queue.size) {
      const entry = queue.values().next().value;
      queue.delete(entry);
      active++;
      entry.active = true;
      load(entry).finally(() => {
        active--;
        entry.active = false;
        if (!entry.texture) releaseReserve(entry);
        drain();
      });
    }
  }

  async function load(entry) {
    const { asset, controller } = entry;
    let image;
    try {
      image = await decode(asset, controller.signal);
      if (controller.signal.aborted) return;
      if (image.width !== asset.width || image.height !== asset.height) {
        throw new Error('Surface map has unexpected dimensions');
      }
      entry.texture = new Texture(image);
      entry.texture.colorSpace = SRGBColorSpace;
      entry.texture.flipY = false;
      entry.texture.wrapS = RepeatWrapping;
      entry.texture.needsUpdate = true;
      entry.image = image;
      entry.state = 'loaded';
    } catch (error) {
      if (!controller.signal.aborted) {
        entry.state = 'failed';
        entry.error = error.message;
      }
    } finally {
      if (entry.image !== image) image?.close();
    }
  }

  function releaseReserve(entry) {
    if (!entry.reserved) return;
    reservedBytes -= entry.bytes;
    entry.reserved = false;
  }

  function remove(entry) {
    entries.delete(entry.key);
    waiting.delete(entry);
    queue.delete(entry);
    entry.controller.abort();
    entry.texture?.dispose();
    entry.image?.close();
    entry.texture = null;
    entry.image = null;
    if (!entry.active) releaseReserve(entry);
  }

  return {
    acquire(asset) {
      const key = `${asset.url}:${asset.sha256}`;
      let entry = entries.get(key);
      if (!entry) {
        const { width, height } = asset;
        const validDimensions = Number.isSafeInteger(width) && Number.isSafeInteger(height)
          && width > 0 && height > 0 && width <= SURFACE_LIMITS.width && height <= SURFACE_LIMITS.height;
        entry = {
          key, asset, controller: new AbortController(), refs: 0,
          bytes: validDimensions ? mipBytes(width, height) : 0,
          state: validDimensions ? 'waiting' : 'failed',
          error: validDimensions ? null : 'Surface map dimensions exceed the admission limit',
        };
        entries.set(key, entry);
        if (validDimensions) waiting.add(entry);
        drain();
      }
      entry.refs++;
      return entry;
    },
    release(entry) {
      if (entry && entries.get(entry.key) === entry && --entry.refs === 0) {
        remove(entry);
        drain();
      }
    },
    inspect: () => ({
      active, queued: queue.size, waiting: waiting.size, reservedBytes, budgetBytes: SURFACE_LIMITS.decodedBytes,
      textures: [...entries.values()].filter(entry => entry.texture).length,
    }),
    dispose() { for (const entry of entries.values()) remove(entry); },
  };
}
