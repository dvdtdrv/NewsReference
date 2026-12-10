// Cloudflare Worker "nr-bot-key" (10 Dec 2026; see bot_sign.py).
// Serves our bot's PUBLIC key at https://newsreference.bg/.well-known/http-message-signatures-directory,
// with the fresh signature Cloudflare's "Web Bot Auth" asks for (GitHub Pages can't add such headers itself).
// Setup (once, in David's Cloudflare account; free plan is enough):
//   Workers & Pages -> Create -> Worker, name nr-bot-key -> paste this file -> Deploy
//   Settings -> Variables and Secrets -> Add: type Secret, name BOT_SIGNING_KEY, value = the line in bot_key_PRIVATE.txt
//   Settings -> Domains & Routes -> Add route: newsreference.bg/.well-known/http-message-signatures-directory
// Every other address on the site is untouched (the route covers only this one).

const LIFETIME = 300; // seconds the directory's signature stays valid

function b64url(bytes) {
  let s = "";
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function b64(bytes) {
  let s = "";
  for (const b of new Uint8Array(bytes)) s += String.fromCharCode(b);
  return btoa(s);
}

// the key's name: its JWK thumbprint (RFC 7638), the same as bot_sign.thumbprint in Python
async function thumbprint(x) {
  const canonical = `{"crv":"Ed25519","kty":"OKP","x":"${x}"}`;
  return b64url(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(canonical)));
}

export async function directoryResponse(request, secret, now = Date.now()) {
  const jwk = JSON.parse(secret);
  const key = await crypto.subtle.importKey(
    "jwk", { kty: "OKP", crv: "Ed25519", d: jwk.d, x: jwk.x }, { name: "Ed25519" }, false, ["sign"]);
  const keyid = await thumbprint(jwk.x);
  const created = Math.floor(now / 1000);
  const authority = new URL(request.url).host.toLowerCase();
  const params = `("@authority";req);created=${created};expires=${created + LIFETIME};` +
                 `keyid="${keyid}";tag="http-message-signatures-directory"`;
  const base = `"@authority";req: ${authority}\n"@signature-params": ${params}`;
  const sig = await crypto.subtle.sign({ name: "Ed25519" }, key, new TextEncoder().encode(base));
  const body = JSON.stringify({ keys: [{ kty: "OKP", crv: "Ed25519", x: jwk.x }] });
  return new Response(body, {
    headers: {
      "Content-Type": "application/http-message-signatures-directory+json",
      "Signature-Input": `sig1=${params}`,
      "Signature": `sig1=:${b64(sig)}:`,
      "Cache-Control": "max-age=60",
    },
  });
}

export default {
  async fetch(request, env) {
    if (new URL(request.url).pathname !== "/.well-known/http-message-signatures-directory") {
      return new Response("Not found", { status: 404 }); // the route covers only the key's address
    }
    if (!env.BOT_SIGNING_KEY) return new Response("key not set up yet", { status: 503 });
    return directoryResponse(request, env.BOT_SIGNING_KEY);
  },
};
