#![cfg(feature = "service")]
use recovery_id::{enrollment::Pairing, RecoveryId};
use std::{
    io::Write,
    process::{Command, Stdio},
};
#[test]
#[ignore = "needs rsvg-convert, Python Pillow and zxing-cpp"]
fn scan_rendered_pairing() {
    let draft = Pairing::new([7; 32], 1, RecoveryId::new("not@an-email").unwrap()).unwrap();
    let mut proc=Command::new("python3").arg("-c").arg(r#"
import io,sys,subprocess,zxingcpp,base64
from PIL import Image
from urllib.parse import urlparse,parse_qs
png=subprocess.run(['rsvg-convert','-w','650','-h','650'], input=sys.stdin.buffer.read(),capture_output=True,check=True).stdout
uri=zxingcpp.read_barcode(Image.open(io.BytesIO(png)).convert('RGB')).text
u=urlparse(uri)
q=parse_qs(u.query)
assert u.scheme=='otpauth' and u.netloc=='totp' and 'not@an-email' not in uri
assert len(base64.b32decode(q['secret'][0]))==20 and q['period']==['30'] and q['digits']==['6']
sys.stdout.write(uri)
"#).stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
    proc.stdin
        .take()
        .unwrap()
        .write_all(draft.qr_svg().unwrap().as_bytes())
        .unwrap();
    let out = proc.wait_with_output().unwrap();
    assert!(out.status.success());
    assert!(out.stdout == draft.otpauth_uri().unwrap().as_bytes());
}
