const headers = { 'Cache-Control': 'private, no-store', 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff' };
const encode = new TextEncoder();
const hex = bytes => Array.from(new Uint8Array(bytes), byte => byte.toString(16).padStart(2, '0')).join('');

async function issueSession(request, env) {
  // Sites dispatch enforces the owner-only access policy before this handler.
  if (request.method !== 'POST' || request.headers.get('X-Cball-Session') !== '1' ||
      (request.headers.has('Origin') && request.headers.get('Origin') !== '__CBALL_SITE_ORIGIN__')) {
    return new Response(null, { status: 403, headers });
  }
  if (!/^[0-9a-f]{64}$/.test(env.CBALL_STUDIO_SIGNING || '')) {
    return new Response(null, { status: 503, headers });
  }
  const raw = Uint8Array.from(env.CBALL_STUDIO_SIGNING.match(/../g), pair => parseInt(pair, 16));
  const key = await crypto.subtle.importKey('raw', raw, {name:'HMAC',hash:'SHA-256'}, false, ['sign']);
  const expires = Math.floor(Date.now() / 1000) + 300;
  const payload = ['v1', expires, crypto.randomUUID().replaceAll('-', '')].join('.');
  const signature = await crypto.subtle.sign('HMAC', key, encode.encode('cball-studio-91627b0:' + payload));
  return Response.json({ticket: payload + '.' + hex(signature)}, {headers});
}
export default {
  async fetch(request, env) {
    const path = new URL(request.url).pathname;
    if (path === '/session') return issueSession(request, env);
    if (request.method === 'GET' && ['/', '/selfhost', '/selfhost/'].includes(path)) {
      return new Response(PAGE, {headers: {...headers, 'Content-Type':'text/html; charset=utf-8'}});
    }
    return new Response(null, {status:404,headers});
  }
};
