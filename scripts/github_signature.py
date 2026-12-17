"""Was this commit made by GitHub itself? Checks GitHub's own signature on a commit, stdlib only.

Why (2026-12-17): the inbox (scripts/inbox_run.py) acts only on a file that came to main by a pull request merged on
GitHub. The committer line 'GitHub <noreply@github.com>' proves nothing: any git can write it, and the box pushes to
main itself. What a box cannot write is the signature: GitHub signs every commit it makes (a merge button, its web
editor, its API) with its web-flow key, whose private half is only at GitHub. `git verify-commit` needs gpg, which the
box may not have, so the check is done here: RSA, SHA-256, OpenPGP version 4 signatures, and nothing else. Anything it
does not know is a refusal, never a pass.

What a good signature proves: GitHub made exactly this commit (its tree, parents, message, author). What it does not
prove: who asked, or that the message is true. A token with write access can ask for a merge through GitHub's API, with a
message of its own, and gets the same signature; inbox_lib.py therefore also checks the pull request the message names.

KEYS holds GitHub's public signing key (https://api.github.com/users/web-flow/gpg_keys, key B5690EEEBB952194, in use
since 2024-01-16, no expiry; it verified all 13 pull-request merges in this repository on 2026-12-17). When GitHub
changes the key, every new item is refused with 'signed with key <id>, which is not GitHub's key on file': add the new
one here by a pull request.
"""

from __future__ import annotations

import base64
import binascii
import hashlib

KEYS = {
    "B5690EEEBB952194": (int(
        "b237ee2f88540ce904282abd00d96d2b19d3286d3270399b28d903e97b06f206cb8bdeb356e4e987ad6c170213ca36a508c8ecddabc3284b"
        "1a134eea8b92ca1a862c442ff5f69f284e07147d1a4633fe823d4779d870b45a150a1226855f3adeb5a2990b5336d601e8696e04fc10a967"
        "f09b0436ad3ed270e55908b487643da069aa960573b24c26559f0b7b2bf8320ee137ab30c99ee6a197e49290f9f94ed9d9756eac2ce44927"
        "e0e336f694c44b268b3678201cef8f440ac5f4b7b3817ed17e62a8232178b15ec9b646b52abd4e3b3a43ad65e021bc061e9db0b7a6bf4585"
        "ae4dc6805411afb5d4c2bd5ba39c461c2fc55094acc511e854d26720bffd5a574d3b6b4653aaa54e7018c6cfdf3a67f607aa3970a5f2b17b"
        "fb58003c6fe8f901504c1b1512bbb08b8256a20890b90c8ec0022515effb76f6b15991a9bffc96dbe2f782e2fbc5a1ca1551ac6b28658ad4"
        "10e576be3f589280a4970f245e09b5a8b5fa807a6a4fc92236e4b1e1dd271723a3607474ab481685a23c007e0c5b3d3110e9a748b0a1c242"
        "87eb9cbacd6b750e7860c688e38ad1a615de38840c6028b9ab6435fdaaf39128b23d5ff65682a801f760b243edd7129ded620a12b9a914c1"
        "c8cbc8c9e483d0d6cd9d5305386a57c92c96b4a6f695da6ef00581409b09b3d166601716006040da9a7e2316829faac120722c51515137c3"
        "9564ab04b01916cb", 16), 65537),
}
SHA256_PREFIX = bytes.fromhex("3031300d060960864801650304020105000420")  # PKCS#1 v1.5 DigestInfo for SHA-256


def split_commit(raw: bytes) -> tuple:
    """(what was signed, the armored signature or b''): git signs the commit object without its gpgsig header."""
    head, sep, body = raw.partition(b"\n\n")
    kept, sig, inside = [], [], False
    for ln in head.split(b"\n"):
        if ln.startswith(b"gpgsig "):
            inside = True
            sig.append(ln[len(b"gpgsig "):])
        elif inside and ln.startswith(b" "):
            sig.append(ln[1:])
        else:
            inside = False
            kept.append(ln)
    return b"\n".join(kept) + sep + body, b"\n".join(sig)


def dearmor(text: bytes) -> bytes:
    lines = [ln.strip() for ln in text.splitlines()]
    if not lines or lines[0] != b"-----BEGIN PGP SIGNATURE-----":
        raise ValueError("not a PGP signature (an ssh or x509 one, or none)")
    # armor headers ('Version: ...') end at the first blank line; '=XXXX' is the checksum, which the RSA check covers
    start = lines.index(b"") if b"" in lines else 0
    data = [ln for ln in lines[start + 1:] if ln and not ln.startswith((b"-----", b"="))]
    return base64.b64decode(b"".join(data), validate=True)


def packet(blob: bytes) -> bytes:
    """The body of the one signature packet (tag 2) the armor must hold."""
    tag = blob[0]
    if not tag & 0x80:
        raise ValueError("not an OpenPGP packet")
    if tag & 0x40:
        kind, size, at = tag & 0x3F, blob[1], 2
        if 192 <= size < 224:
            size, at = ((size - 192) << 8) + blob[2] + 192, 3
        elif size >= 224:
            raise ValueError("packet length not supported")
    else:
        width = {0: 1, 1: 2, 2: 4}.get(tag & 3)
        if not width:
            raise ValueError("packet length not supported")
        kind, size, at = (tag >> 2) & 15, int.from_bytes(blob[1:1 + width], "big"), 1 + width
    if kind != 2 or len(blob) != at + size:
        raise ValueError("not exactly one signature packet")
    return blob[at:]


def issuer(subpackets: bytes) -> str:
    """The key id a subpacket area names (16: the id; 33: the fingerprint, whose last 8 bytes are the id), or ''."""
    at = 0
    while at < len(subpackets):
        size, at = subpackets[at], at + 1
        if size >= 192:
            return ""  # longer than any issuer subpacket; none of GitHub's is
        body, at = subpackets[at:at + size], at + size
        if body and body[0] & 0x7F == 16 and len(body) == 9:
            return body[1:].hex().upper()
        if body and body[0] & 0x7F == 33 and len(body) >= 9:
            return body[-8:].hex().upper()
    return ""


def verify(raw: bytes, keys: dict | None = None) -> tuple:
    """(True, 'signed by GitHub, key <id>') when GitHub's key signed this commit object, else (False, why)."""
    keys = KEYS if keys is None else keys
    signed, armored = split_commit(raw)
    if not armored:
        return False, "not signed, so GitHub did not make it"
    try:
        p = packet(dearmor(armored))
        version, kind, algorithm, digest = p[:4]
        if (version, kind, algorithm, digest) != (4, 0, 1, 8):
            return False, "its signature is not the kind GitHub makes (version 4, RSA, SHA-256)"
        hashed_len = int.from_bytes(p[4:6], "big")
        hashed, rest = p[:6 + hashed_len], p[6 + hashed_len:]
        loose_len = int.from_bytes(rest[:2], "big")
        key_id = issuer(hashed[6:]) or issuer(rest[2:2 + loose_len])
        number = rest[2 + loose_len + 2:]  # after the two check bytes: the bit count, then the RSA value
        value = int.from_bytes(number[2:], "big")
        if len(number) < 3 or (int.from_bytes(number[:2], "big") + 7) // 8 != len(number) - 2:
            return False, "its signature is cut short"
    except (ValueError, IndexError, binascii.Error) as exc:
        return False, f"its signature cannot be read ({exc})"
    if key_id not in keys:
        return False, f"signed with key {key_id or 'unknown'}, which is not GitHub's key on file"
    n, e = keys[key_id]
    size = (n.bit_length() + 7) // 8
    want = SHA256_PREFIX + hashlib.sha256(signed + hashed + b"\x04\xff" + len(hashed).to_bytes(4, "big")).digest()
    block = b"\x00\x01" + b"\xff" * (size - 3 - len(want)) + b"\x00" + want
    if value >= n or pow(value, e, n).to_bytes(size, "big") != block:
        return False, f"its signature does not match its content (key {key_id})"
    return True, f"signed by GitHub, key {key_id}"
