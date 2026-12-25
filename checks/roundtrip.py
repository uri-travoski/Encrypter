"""Independent smoke tests for the local vault CLI. Only synthetic data."""
from pathlib import Path
import subprocess, tempfile, os, sys
binary = Path(sys.argv[1]).resolve()
password = 'a-long-example-test-password'
def run(*args, secret=password, success=True):
    result = subprocess.run([binary,*args], input=(secret+'\n').encode(),capture_output=True,timeout=90)
    assert (result.returncode==0)==success,(args,result.returncode,result.stderr)
    assert secret.encode() not in result.stdout+result.stderr
    return result
with tempfile.TemporaryDirectory() as root:
    root=Path(root)
    source=root/'source'
    vault=root/'vault'
    out=root/'output'
    kit=root/'kit'
    folder=source/'confidential-folder'
    folder.mkdir(parents=True)
    (folder/'empty-dir').mkdir()
    (folder/'private-document-🌐').write_bytes(b'private-content-test'*12)
    (folder/'no-data').touch()
    (source/'large.bin').write_bytes(os.urandom(4194304+77))
    def snapshot(base):
        return {f.relative_to(base): f.read_bytes() if f.is_file() else None for f in base.rglob('*')}
    original=snapshot(source)
    run('create',source,vault,kit)
    assert snapshot(source)==original
    encrypted=snapshot(vault)
    run("verify",vault)
    run("verify",vault,secret="incorrect",success=False)
    assert snapshot(vault)==encrypted
    for name,data in encrypted.items():
        for marker in [b'confidential-folder',b'private-document',b'private-content-test',password.encode()]:
            assert marker not in os.fsencode(name)+(data or b'')
    run('restore',vault,out,secret='wrong-password',success=False)
    assert not out.exists()
    run('restore',vault,out)
    assert snapshot(out)==original
    run('restore',vault,out,success=False)
    assert snapshot(out)==original
    backup=root/'backup'
    run('recover',vault,backup,kit,secret='unused')
    assert snapshot(backup)==original
    largest=max((f for f in vault.rglob('*') if f.is_file()),key=lambda f:f.stat().st_size)
    with largest.open('r+b') as handle:
        handle.seek(1024)
        b=handle.read(1)
        handle.seek(1024)
        handle.write(bytes([b[0]^1]))
    salvage=root/'salvage'
    run('restore',vault,salvage,success=False)
    assert not (salvage/'large.bin').exists()
    assert (salvage/folder.name/'private-document-🌐').read_bytes()==b'private-content-test'*12
    assert snapshot(source)==original
    print('PASS: round trip, privacy markers, wrong password, existing output, kit, isolated corruption')
