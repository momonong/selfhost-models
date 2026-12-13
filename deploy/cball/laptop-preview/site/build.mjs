import { mkdir, readFile, writeFile } from 'node:fs/promises';

function httpsOrigin(name) {
  const value = process.env[name];
  if (!value) throw new Error('Set ' + name + ' to an HTTPS origin.');
  const url = new URL(value);
  if (url.protocol !== 'https:' || url.href !== url.origin + '/') {
    throw new Error(name + ' must contain only an HTTPS origin.');
  }
  return url.origin;
}

const siteOrigin = httpsOrigin('CBALL_SITE_ORIGIN');
const apiBase = httpsOrigin('CBALL_GATEWAY_ORIGIN') + '/selfhost/v1';
const here = new URL('./', import.meta.url);
const page = (await readFile(new URL('studio.html', here), 'utf8')).replace('__CBALL_API_BASE__', apiBase);
const worker = (await readFile(new URL('worker.mjs', here), 'utf8')).replace('__CBALL_SITE_ORIGIN__', siteOrigin);
await mkdir('dist/server', { recursive: true });
await writeFile('dist/server/index.js', 'const PAGE = ' + JSON.stringify(page) + ';\n' + worker);
