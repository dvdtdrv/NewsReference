"""
Makes the bot's signing key, once (10 Dec 2026; see bot_sign.py). Run it with make_bot_key.bat.

It writes bot_key_PRIVATE.txt in this folder: one line of text (a "JWK") that is the private key. That same text is
pasted into two places, and nowhere else:
  1. GitHub: the repository's Settings -> Secrets and variables -> Actions -> New repository secret, name BOT_SIGNING_KEY
  2. Cloudflare: the Worker "nr-bot-key" -> Settings -> Variables and Secrets -> Add, type Secret, name BOT_SIGNING_KEY
The file is listed in .gitignore, so it never goes to GitHub. Keep it (e.g. on a USB stick) or delete it after
pasting; a lost key is not a disaster: make a new one and paste it again in both places.
"""

import base64
import json
import os
import sys

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import bot_sign

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bot_key_PRIVATE.txt")


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def main():
    if os.path.exists(OUT) and "--new" not in sys.argv:
        print(f"A key already exists: {OUT}\nNothing changed. (To replace it: make_bot_key.bat --new)")
        return
    key = Ed25519PrivateKey.generate()
    d = key.private_bytes(serialization.Encoding.Raw, serialization.PrivateFormat.Raw, serialization.NoEncryption())
    x = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    jwk = {"kty": "OKP", "crv": "Ed25519", "d": b64url(d), "x": b64url(x)}
    with open(OUT, "w", encoding="ascii") as f:
        f.write(json.dumps(jwk, separators=(",", ":")) + "\n")
    print("Made the bot's key.")
    print(f"  Private key (secret!): {OUT}")
    print(f"  Its public name:       {bot_sign.thumbprint(jwk['x'])}")
    print("Open the file with Notepad, copy its one line, and paste it as the secret BOT_SIGNING_KEY")
    print("in GitHub and in the Cloudflare Worker (the steps are at the top of make_bot_key.py).")


if __name__ == "__main__":
    main()
