"""Cross-check both envelopes using independent Python implementations on a fresh fixture."""
import sys, tempfile, subprocess
from pathlib import Path
from argon2.low_level import hash_secret_raw, Type
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
with tempfile.TemporaryDirectory() as root:
    root=Path(root)
    source=root/'source'
    source.mkdir()
    (source/'item').write_text('synthetic data')
    vault=root/'encrypted'
    kit=root/'kit'
    pw=b'fixture-2026-utf8-test'
    subprocess.run([sys.argv[1],'create',source,vault,kit],input=pw+b'\n',check=True)
    k=kit.read_bytes()
    headers=[f.read_bytes() for f in vault.rglob('*') if f.is_file() and f.read_bytes().startswith(b'VLT\x01')]
    assert len(headers)==2 and headers[0]==headers[1]
    h=headers[0]
    assert k[:4]==b'KIT\x01' and h[4:20]==k[4:20]
    c=b'local-vault-v1\0'
    a=c+b'password-envelope\0'+h[4:20]
    b=c+b'kit-envelope\0'+h[4:20]
    password_key=hash_secret_raw(pw,h[20:36],3,65536,4,32,Type.ID,version=19)
    kit_key=HKDF(algorithm=hashes.SHA384(),length=32,salt=None,info=b).derive(k[20:])
    root1=AESGCM(password_key).decrypt(h[36:48],h[48:96],a)
    root2=AESGCM(kit_key).decrypt(h[96:108],h[108:],b)
    assert root1==root2 and len(root1)==32
    print('PASS: independent Argon2id, HKDF-SHA384 and AES-GCM envelope interoperability')
