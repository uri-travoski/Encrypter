"""Test one-object faults and disjoint destination rules with synthetic snapshots."""
from pathlib import Path
import tempfile, subprocess, os, sys
exe=Path(sys.argv[1]).resolve()
def invoke(*args):
    p=subprocess.run([exe,*args],input=b'synthetic test password\n',capture_output=True,timeout=45)
    assert b'panicked' not in p.stderr
    return p.returncode
with tempfile.TemporaryDirectory() as tmp:
    d=Path(tmp)
    s,v,k=d/'src',d/'vault',d/'kit'
    s.mkdir()
    (s/'a').write_bytes(b'a'*8000)
    (s/'b').write_bytes(b'b'*8000)
    assert invoke('create',s,s/'forbidden',k)!=0 and not k.exists()
    assert invoke('create',s,v,s/'forbidden')!=0
    assert not v.exists()
    assert invoke('create',s,v,k)==0
    if os.name=='posix':
        assert k.stat().st_mode&0o077==0
    objects=[p for p in v.rglob('*') if p.is_file()]
    headers=[p for p in objects if p.read_bytes().startswith(b'VLT\x01')]
    data=[p for p in objects if p.stat().st_size==8016]
    assert len(headers)==len(data)==2
    assert invoke('recover',v,v/'output',k)!=0
    for i,p in enumerate(objects):
        buf=p.read_bytes()
        out=d/f'try-{i}'
        p.write_bytes(b'broken')
        assert invoke("verify",v)!=0
        rc=invoke('recover',v,out,k)
        assert sum((out/n).exists() for n in ['a','b'])==(1 if p in data else 2),p
        if p in data: assert rc!=0
        p.write_bytes(buf)
    x,y=data
    x.write_bytes(y.read_bytes())
    assert invoke('recover',v,d/'swap',k)!=0
    assert len(list((d/'swap').iterdir()))==1
    y.write_bytes(y.read_bytes()+b'junk')
    assert invoke('recover',v,d/'extra',k)!=0
    assert not list((d/'extra').iterdir())
    print('PASS: disjoint paths, kit permissions,',len(objects),'single-object faults, file swap, trailing data')
    other=d/'other'
    assert invoke('create',s,other,d/'other-kit')==0
    (other/'header.0').write_bytes((v/'header.0').read_bytes())
    assert invoke('verify',other)!=0
    assert invoke('restore',other,d/'header-recovery')==0
    assert (d/'header-recovery'/'a').read_bytes()==(s/'a').read_bytes()
    (other/'header.0').write_bytes((other/'header.1').read_bytes())
    for index in [0,1]:
        (other/f'inventory.{index}').write_bytes(b'bad')
    assert invoke('restore',other,d/'no-inventory')!=0
    assert (d/'no-inventory'/'b').read_bytes()==(s/'b').read_bytes()
    print('PASS: foreign header fallback and salvage without either inventory')
