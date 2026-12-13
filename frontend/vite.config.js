import { fileURLToPath } from 'node:url';
import { defineConfig, loadEnv } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig(({mode}) => {
  const envDir = fileURLToPath(new URL('..', import.meta.url));
  const env = loadEnv(mode, envDir, 'ASTROVERSE_TEXTURE_');
  const proxy = {'/api': {target:'http://127.0.0.1:8000', changeOrigin:true}};
  if (env.ASTROVERSE_TEXTURE_ORIGIN) {
    const origin = new URL(env.ASTROVERSE_TEXTURE_ORIGIN);
    if (!(origin.protocol === 'https:' || origin.protocol === 'http:' && env.ASTROVERSE_TEXTURE_ALLOW_HTTP === '1')
        || origin.username || origin.password || origin.search || origin.hash)
      throw new Error('Invalid ASTROVERSE_TEXTURE_ORIGIN');
    proxy['^/planet-textures/[a-f0-9]{64}/[a-z0-9-]+\\.jpg(?:\\?.*)?$'] = {
      target:origin.origin, changeOrigin:true,
      rewrite:path => origin.pathname.replace(/\/$/, '') + path.split('?')[0].slice('/planet-textures'.length),
      configure:server => server.on('proxyReq', request => {
        request.removeHeader('cookie');
        request.removeHeader('authorization');
      }),
    };
  }
  const options = {host:true, port:5173, proxy};
  return {envDir, plugins:[react()], server:options, preview:options};
});
