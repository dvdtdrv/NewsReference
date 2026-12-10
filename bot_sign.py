"""
Our program's signature on its web requests ("Web Bot Auth", prepared 10 Dec 2026).

Cloudflare, which protects several outlets (Blitz, Trud, Marica, BTA, Banker), lets "verified bots" through when a
bot can prove who it is. Our requests come from GitHub's shared servers, so we can't prove it by address; instead each
request carries a signature made with our private key (like a wax seal), and anyone can check it with our public key,
published at https://newsreference.bg/.well-known/http-message-signatures-directory (served by the Cloudflare Worker
in cloudflare/key_directory_worker.js). This is the official way in, not a way around anyone's protection: each
outlet still decides in its own settings whether verified bots may read it.

How it works (RFC 9421 HTTP Message Signatures, as Cloudflare describes it):
  Signature-Agent: "https://newsreference.bg/.well-known/http-message-signatures-directory"
  Signature-Input: sig1=("@authority" "signature-agent");created=...;expires=...;keyid="...";tag="web-bot-auth"
  Signature:       sig1=:<Ed25519 signature, base64>:

The private key is the GitHub secret BOT_SIGNING_KEY (a JSON "JWK" with d and x, made by make_bot_key.py). Without
it (on David's PC, or before the secret exists) nothing is signed and every request is exactly as before.
Requests that introduce themselves as a browser (BTA, bTV: as_browser) are never signed.
"""

import base64
import hashlib
import json
import os
import time
from urllib.parse import urlparse

import requests

DIRECTORY = "https://newsreference.bg/.well-known/http-message-signatures-directory"
LIFETIME = 60            # seconds a signature stays valid ("a minute is often sufficient", Cloudflare)
BOT_NAME = "NewsReferenceBot"


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def b64url_decode(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def thumbprint(x):
    """The key's name (keyid): its JWK thumbprint, RFC 7638."""
    canonical = json.dumps({"crv": "Ed25519", "kty": "OKP", "x": x}, separators=(",", ":"), sort_keys=True)
    return b64url(hashlib.sha256(canonical.encode()).digest())


def load_key(text):
    """(private key object, keyid) from the JWK text, or (None, None)."""
    if not text:
        return None, None
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    jwk = json.loads(text)
    return Ed25519PrivateKey.from_private_bytes(b64url_decode(jwk["d"])), thumbprint(jwk["x"])


def signature_headers(url, key, keyid, now=None):
    """The three headers that sign a request to `url`."""
    created = int(now if now is not None else time.time())
    authority = urlparse(url).netloc.lower()
    agent = f'"{DIRECTORY}"'
    params = (f'("@authority" "signature-agent");created={created};expires={created + LIFETIME};'
              f'keyid="{keyid}";tag="web-bot-auth"')
    base = f'"@authority": {authority}\n"signature-agent": {agent}\n"@signature-params": {params}'
    sig = base64.b64encode(key.sign(base.encode("ascii"))).decode()
    return {"Signature-Agent": agent, "Signature-Input": f"sig1={params}", "Signature": f"sig1=:{sig}:"}


class _Sign(requests.auth.AuthBase):
    """Given to requests.get(..., auth=AUTH): adds the signature just before each request goes out."""

    def __init__(self):
        self.key, self.keyid = load_key(os.environ.get("BOT_SIGNING_KEY", "").strip())

    def __call__(self, r):
        if self.key and r.headers.get("User-Agent", "").startswith(BOT_NAME):
            r.headers.update(signature_headers(r.url, self.key, self.keyid))
        return r


AUTH = _Sign()
