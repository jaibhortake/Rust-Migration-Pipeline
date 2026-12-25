//! Golden tests recorded from the ORIGINAL program during migration.
//!
//! tests/cases/NNN/stdin and stdout are the input and the original's output. Optional: args/NN (one file per
//! command-line argument), files/ (present before the run) and expected_files/ (what must be there afterwards).
//! exit holds the status the original stopped with, and stderr its message; "fails" stands for an unhandled error, for
//! which any failure is accepted. In stderr, <program> stands for the name of the program.
use std::collections::BTreeMap;
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Duration, Instant};

const TIMEOUT: Duration = Duration::from_secs(60);

/// Bytes that are not UTF-8 are written as \xNN, the way the outputs were recorded.
fn text(bytes: &[u8]) -> String {
    let mut out = String::new();
    for chunk in bytes.utf8_chunks() {
        out.push_str(chunk.valid());
        for b in chunk.invalid() {
            out.push_str(&format!("\\x{b:02x}"));
        }
    }
    out
}

/// Trailing whitespace does not count; leading whitespace does.
fn norm(s: &str) -> String {
    s.replace("\r\n", "\n").trim_end().lines().map(str::trim_end).collect::<Vec<_>>().join("\n")
}

/// Splits text into its float literals and everything else.
fn floats(s: &str) -> (String, Vec<f64>) {
    let c: Vec<char> = s.chars().collect();
    let (mut rest, mut found, mut i) = (String::new(), Vec::new(), 0);
    while i < c.len() {
        let mut j = i + usize::from(c[i] == '-');
        let digits = |mut k: usize| {
            while k < c.len() && c[k].is_ascii_digit() {
                k += 1;
            }
            k
        };
        let int_end = digits(j);
        if int_end > j {
            let mut is_float = false;
            j = int_end;
            if j < c.len() && c[j] == '.' && digits(j + 1) > j + 1 {
                j = digits(j + 1);
                is_float = true;
            }
            if j < c.len() && (c[j] == 'e' || c[j] == 'E') {
                let k = j + 1 + usize::from(j + 1 < c.len() && (c[j + 1] == '-' || c[j + 1] == '+'));
                if digits(k) > k {
                    j = digits(k);
                    is_float = true;
                }
            }
            let token: String = c[i..j].iter().collect();
            match token.parse() {
                Ok(v) if is_float => {
                    found.push(v);
                    rest.push('#');
                }
                _ => rest.push_str(&token),
            }
            i = j;
        } else {
            rest.push(c[i]);
            i += 1;
        }
    }
    (rest, found)
}

/// Same text, except that floats may differ by one part in a billion.
fn same(expected: &str, actual: &str) -> bool {
    let (e, a) = (norm(expected), norm(actual));
    if e == a {
        return true;
    }
    let ((er, ef), (ar, af)) = (floats(&e), floats(&a));
    er == ar && ef.len() == af.len() && ef.iter().zip(&af).all(|(x, y)| x == y || (x - y).abs() <= 1e-9 * x.abs().max(y.abs()))
}

fn tree(root: &Path) -> BTreeMap<PathBuf, String> {
    let (mut out, mut todo) = (BTreeMap::new(), vec![root.to_path_buf()]);
    while let Some(dir) = todo.pop() {
        for entry in std::fs::read_dir(&dir).into_iter().flatten().flatten() {
            let p = entry.path();
            if p.is_dir() {
                todo.push(p);
            } else {
                out.insert(p.strip_prefix(root).unwrap().to_path_buf(), text(&std::fs::read(&p).unwrap()));
            }
        }
    }
    out
}

fn run(case: &Path) -> Result<(), String> {
    let name = case.file_name().unwrap().to_string_lossy().to_string();
    let work = std::env::temp_dir().join(format!("migrated-{}-{name}", std::process::id()));
    let _ = std::fs::remove_dir_all(&work);
    std::fs::create_dir_all(&work).unwrap();
    for (rel, body) in tree(&case.join("files")) {
        let target = work.join(rel);
        std::fs::create_dir_all(target.parent().unwrap()).unwrap();
        std::fs::write(target, body).unwrap();
    }
    let mut child = Command::new(env!("CARGO_BIN_EXE_migrated"))
        .args(tree(&case.join("args")).into_values())
        .current_dir(&work)
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let input = std::fs::read(case.join("stdin")).unwrap();
    let mut stdin = child.stdin.take().unwrap();
    // Written from a thread: a program that prints while it reads would otherwise block on a full pipe. An error only
    // means that the program stopped reading early.
    let writer = std::thread::spawn(move || drop(stdin.write_all(&input)));
    let mut stdout = child.stdout.take().unwrap();
    let reader = std::thread::spawn(move || {
        let mut out = Vec::new();
        stdout.read_to_end(&mut out).map(|_| out)
    });
    let mut stderr = child.stderr.take().unwrap();
    let errors = std::thread::spawn(move || {
        let mut out = Vec::new();
        stderr.read_to_end(&mut out).map(|_| out)
    });
    let start = Instant::now();
    let status = loop {
        if let Some(status) = child.try_wait().unwrap() {
            break status;
        }
        if start.elapsed() > TIMEOUT {
            child.kill().unwrap();
            return Err("timed out".into());
        }
        std::thread::sleep(Duration::from_millis(5));
    };
    writer.join().unwrap();
    let out = text(&reader.join().unwrap().unwrap());
    let after = tree(&work);
    let _ = std::fs::remove_dir_all(&work);
    let message = text(&errors.join().unwrap().unwrap()).replace(env!("CARGO_BIN_EXE_migrated"), "<program>");
    match std::fs::read_to_string(case.join("exit")) {
        Err(_) if !status.success() => return Err(format!("{status}: {message}")),
        Err(_) => {}
        Ok(_) if status.success() => return Err("must stop with an error, but succeeded".into()),
        Ok(want) if want != "fails" => {
            let expected = std::fs::read_to_string(case.join("stderr")).unwrap();
            if status.code().map(|c| c.to_string()) != Some(want.clone()) || !same(&expected, &message) {
                return Err(format!("expected status {want} and {expected:?}, got {status} and {message:?}"));
            }
        }
        Ok(_) => {}
    }
    if case.join("ignore_output").exists() {
        return Ok(());
    }
    let expected = String::from_utf8(std::fs::read(case.join("stdout")).unwrap()).unwrap();
    if !same(&expected, &out) {
        return Err(format!("expected {expected:?}, got {out:?}"));
    }
    if case.join("checks_files").exists() {
        let want = tree(&case.join("expected_files"));
        if want.len() != after.len() || !want.iter().all(|(n, t)| after.get(n).is_some_and(|a| same(t, a))) {
            return Err(format!("files differ: expected {want:?}, got {after:?}"));
        }
    }
    Ok(())
}

#[test]
fn matches_original_outputs() {
    let dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/cases");
    let mut cases: Vec<_> = std::fs::read_dir(&dir).unwrap().map(|e| e.unwrap().path()).collect();
    cases.sort();
    assert!(!cases.is_empty());
    let failed: Vec<_> = cases.iter().filter_map(|c| run(c).err().map(|e| format!("{}: {e}", c.display()))).collect();
    assert!(failed.is_empty(), "outputs differ:\n{}", failed.join("\n"));
}
