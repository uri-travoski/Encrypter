mod crypto;
mod snapshot;

use std::{
    ffi::OsStr,
    io::{self, BufRead, IsTerminal, Read},
    path::Path,
    process::ExitCode,
};
use zeroize::Zeroizing;

type Result<T> = std::result::Result<T, Box<dyn std::error::Error>>;

fn failure(message: &'static str) -> Box<dyn std::error::Error> {
    io::Error::other(message).into()
}

fn read_password() -> Result<Zeroizing<Vec<u8>>> {
    const MAX: usize = 4096;
    let stdin = io::stdin();
    let password = if stdin.is_terminal() {
        Zeroizing::new(rpassword::prompt_password("Vault password: ")?.into_bytes())
    } else {
        let mut value = Zeroizing::new(Vec::new());
        stdin
            .lock()
            .take((MAX + 2) as u64)
            .read_until(b'\n', &mut value)?;
        if value.last() == Some(&b'\n') {
            value.pop();
            if value.last() == Some(&b'\r') {
                value.pop();
            }
        }
        value
    };
    if password.is_empty() || password.len() > MAX {
        return Err(failure("password must be between 1 and 4096 bytes"));
    }
    Ok(password)
}

fn run() -> Result<()> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    match args.as_slice() {
        [flag] if flag == OsStr::new("--version") => {
            println!("encrypter {}", env!("CARGO_PKG_VERSION"));
            Ok(())
        }
        [command, source, vault, kit] if command == OsStr::new("create") =>
            snapshot::create(Path::new(source), Path::new(vault), Path::new(kit), &read_password()?),
        [command, vault] if command == OsStr::new("verify") =>
            snapshot::verify(Path::new(vault), &read_password()?),
        [command, vault, output] if command == OsStr::new("restore") => {
            let password = read_password()?;
            snapshot::restore(Path::new(vault), Path::new(output), crypto::Unlock::Password(&password), None)
        }
        [command, vault, output, kit] if command == OsStr::new("recover") => {
            let kit = snapshot::existing_file(Path::new(kit))?;
            let secret = Zeroizing::new(snapshot::read_bounded(&kit, crypto::KIT_BYTES)?);
            snapshot::restore(Path::new(vault), Path::new(output), crypto::Unlock::Kit(&secret), Some(&kit))
        }
        _ => Err(failure("usage: vault create SOURCE VAULT KIT | verify VAULT | restore VAULT OUTPUT | recover VAULT OUTPUT KIT")),
    }
}

fn main() -> ExitCode {
    match run() {
        Ok(()) => ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("vault: {error}");
            ExitCode::FAILURE
        }
    }
}
