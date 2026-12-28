#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]
//! The window of OpenSolid and the life of its server.
//!
//! The server is part of the package (runtime/python + runtime/backend). The shell starts its own copy, learns the
//! port from the copy itself and therefore never mistakes another program for it.

use std::io::{BufRead, BufReader, Read, Write};
use std::net::TcpStream;
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{mpsc, Arc, Mutex};
use std::time::{Duration, Instant};

use serde_json::{json, Value};
use tauri::webview::{DownloadEvent, PageLoadEvent, WebviewWindowBuilder};
use tauri::{Manager, RunEvent, WebviewUrl};

const VERSION: &str = env!("CARGO_PKG_VERSION");
/// The first start after installation reads hundreds of megabytes, under an antivirus it takes long
const START_TIMEOUT: Duration = Duration::from_secs(180);

#[derive(Default)]
struct Server {
    child: Mutex<Option<Child>>,
    closing: AtomicBool,
}

/// Why the server did not start, and where its own account of it is, if it got that far
#[derive(Debug)]
struct Failure {
    reason: String,
    log: Option<String>,
}

impl From<String> for Failure {
    fn from(reason: String) -> Self {
        Failure { reason, log: None }
    }
}

impl From<&str> for Failure {
    fn from(reason: &str) -> Self {
        Failure::from(reason.to_string())
    }
}

impl std::fmt::Display for Failure {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str(&self.reason)
    }
}

/// What the startup page shows when there is no server to show
fn failure_script(failure: &Failure) -> String {
    format!(
        "document.getElementById('starting').hidden = true; document.getElementById('failed').hidden = false;\
         document.getElementById('reason').textContent = {}; document.getElementById('log').textContent = {};",
        json!(format!("{}\n\nOpenSolid {VERSION}", failure.reason)),
        json!(failure.log.as_deref().unwrap_or("-")),
    )
}

/// The page of the application takes over the startup page and remembers the port for reloads
fn ready_script(port: u16) -> String {
    format!("sessionStorage.setItem('opensolid.api', 'http://127.0.0.1:{port}'); location.replace('/');")
}

/// The bundled runtime: beside the program on Windows, in ../lib/opensolid-desktop on Linux
fn runtime_dir() -> Option<PathBuf> {
    if let Some(explicit) = std::env::var_os("OPENSOLID_RUNTIME_DIR") {
        return Some(PathBuf::from(explicit));
    }
    let exe = std::env::current_exe().ok()?;
    let dir = exe.parent()?;
    [dir.join("runtime"), dir.join("../lib/opensolid-desktop/runtime")]
        .into_iter()
        .find(|c| c.join("backend/run_desktop.py").is_file())
}

fn python_of(runtime: &Path) -> PathBuf {
    if cfg!(windows) {
        runtime.join("python/python.exe")
    } else {
        runtime.join("python/bin/python3")
    }
}

fn new_token() -> String {
    use std::hash::{BuildHasher, Hasher};
    let mut hasher = std::collections::hash_map::RandomState::new().build_hasher();
    hasher.write_u32(std::process::id());
    format!("{:016x}", hasher.finish())
}

fn health(port: u16) -> Result<Value, String> {
    let fail = |e: std::io::Error| format!("The server does not answer: {e}");
    let mut stream = TcpStream::connect_timeout(&([127, 0, 0, 1], port).into(), Duration::from_secs(5)).map_err(fail)?;
    stream.set_read_timeout(Some(Duration::from_secs(10))).map_err(fail)?;
    write!(stream, "GET /healthz HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nConnection: close\r\n\r\n").map_err(fail)?;
    let mut answer = String::new();
    stream.read_to_string(&mut answer).map_err(fail)?;
    let body = answer.split_once("\r\n\r\n").ok_or("Malformed answer of the server")?.1;
    serde_json::from_str(body.trim()).map_err(|e| format!("Malformed answer of the server: {e}"))
}

/// Start a server and wait until it says which port it has
fn start(port: u16, token: &str) -> Result<(Child, u16), Failure> {
    let runtime = runtime_dir().ok_or("The server is missing from this installation. Install OpenSolid again.")?;
    let mut command = Command::new(python_of(&runtime));
    command
        .args(["-I", "-B"])
        .arg(runtime.join("backend/run_desktop.py"))
        .args(["--watch-stdin", "--port", &port.to_string()]);
    // Data of an installation before 1.2, which wrote beside the program
    if let Ok(exe) = std::env::current_exe() {
        if let Some(prefix) = exe.parent().and_then(Path::parent) {
            command.arg("--legacy-data").arg(prefix.join("share/opensolid/data"));
        }
    }
    command
        .env("OPENSOLID_INSTANCE", token)
        .env_remove("DATABASE_URL")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(0x0800_0000); // CREATE_NO_WINDOW
    }
    let mut child = command.spawn().map_err(|e| format!("The server cannot be started: {e}"))?;
    let stdout = child.stdout.take().ok_or("No output of the server")?;
    let (send, receive) = mpsc::channel();
    std::thread::spawn(move || {
        // Read to the end, so that the pipe never fills
        for line in BufReader::new(stdout).lines().map_while(Result::ok) {
            let _ = send.send(line);
        }
    });
    let deadline = Instant::now() + START_TIMEOUT;
    let mut log = None;
    let outcome = loop {
        let Ok(line) = receive.recv_timeout(deadline.saturating_duration_since(Instant::now())) else {
            break Err("The server did not start. See the log.".to_string());
        };
        let Some((word, payload)) = line.split_once(' ') else { continue };
        let payload: Value = serde_json::from_str(payload).unwrap_or(Value::Null);
        match word {
            "OPENSOLID_LOG" => log = payload["path"].as_str().map(str::to_string),
            "OPENSOLID_READY" => break Ok(payload["port"].as_u64().unwrap_or(0) as u16),
            "OPENSOLID_FAILED" => break Err(payload["error"].as_str().unwrap_or("The server failed").to_string()),
            _ => {}
        }
    };
    let verified = outcome.and_then(|port| {
        let answer = health(port)?;
        if answer["instance"] != token || answer["version"] != VERSION {
            return Err(format!("Another server or version answers on port {port}."));
        }
        Ok(port)
    });
    match verified {
        Ok(port) => Ok((child, port)),
        Err(e) => {
            let _ = child.kill();
            let _ = child.wait();
            Err(Failure { reason: e, log })
        }
    }
}

/// A server that dies is started again on the same port, a few times at most
fn supervise(server: Arc<Server>, port: u16, token: String) {
    std::thread::spawn(move || {
        let mut restarts: Vec<Instant> = Vec::new();
        loop {
            std::thread::sleep(Duration::from_secs(1));
            if server.closing.load(Ordering::SeqCst) {
                return;
            }
            let mut slot = server.child.lock().expect("server lock");
            let alive = slot.as_mut().is_some_and(|c| matches!(c.try_wait(), Ok(None)));
            if alive {
                continue;
            }
            restarts.retain(|t| t.elapsed() < Duration::from_secs(600));
            if restarts.len() >= 3 {
                return;
            }
            restarts.push(Instant::now());
            // The window keeps the port it was given; a server that cannot have it back is not used
            match start(port, &token) {
                Ok((child, got)) if got == port => *slot = Some(child),
                Ok((mut child, _)) => {
                    let _ = child.kill();
                    let _ = child.wait();
                }
                Err(e) => eprintln!("[opensolid] {e}"),
            }
        }
    });
}

fn stop(server: &Server) {
    server.closing.store(true, Ordering::SeqCst);
    let child = server.child.lock().ok().and_then(|mut slot| slot.take());
    if let Some(mut child) = child {
        drop(child.stdin.take()); // the server ends by itself and closes its database
        let deadline = Instant::now() + Duration::from_secs(5);
        while Instant::now() < deadline && matches!(child.try_wait(), Ok(None)) {
            std::thread::sleep(Duration::from_millis(50));
        }
        let _ = child.kill();
        let _ = child.wait();
    }
}

/// A free name in the download folder
fn download_target(folder: &Path, name: &str) -> PathBuf {
    let plain = Path::new(name).file_name().and_then(|n| n.to_str()).unwrap_or("download");
    let (stem, extension) = plain.rsplit_once('.').map_or((plain, String::new()), |(s, e)| (s, format!(".{e}")));
    let mut target = folder.join(plain);
    let mut n = 1;
    while target.exists() {
        target = folder.join(format!("{stem} ({n}){extension}"));
        n += 1;
    }
    target
}

fn main() {
    if std::env::args().any(|a| a == "--version" || a == "--self-check") {
        let runtime = runtime_dir();
        let info = json!({
            "name": "OpenSolid",
            "version": VERSION,
            "os": std::env::consts::OS,
            "arch": std::env::consts::ARCH,
            "runtimeFound": runtime.is_some_and(|r| python_of(&r).is_file()),
        });
        println!("{info}");
        return;
    }

    let server = Arc::new(Server::default());
    let at_exit = server.clone();
    let app = tauri::Builder::default()
        .setup(move |app| {
            let mut config = app.config().app.windows.first().expect("a window in tauri.conf.json").clone();
            // The window is there from the first moment; the server starts behind the startup page
            config.url = WebviewUrl::App("startup.html".into());
            let (loaded, page_loaded) = mpsc::channel();
            // Linux without XDG user folders has no "download folder": an export must still arrive somewhere
            let folder = std::env::var_os("OPENSOLID_DOWNLOAD_DIR")
                .map(PathBuf::from)
                .or_else(|| app.path().download_dir().ok())
                .or_else(|| app.path().home_dir().ok().map(|home| home.join("Downloads")));
            let window = WebviewWindowBuilder::from_config(app, &config)?
                .initialization_script("window.__OPENSOLID_API__ = sessionStorage.getItem('opensolid.api') ?? undefined;")
                .on_page_load(move |_, payload| {
                    if matches!(payload.event(), PageLoadEvent::Finished) {
                        let _ = loaded.send(());
                    }
                })
                .on_download(move |_, event| {
                    if let (DownloadEvent::Requested { destination, .. }, Some(folder)) = (event, folder.as_ref()) {
                        let name = destination.file_name().and_then(|n| n.to_str()).unwrap_or("download").to_string();
                        let _ = std::fs::create_dir_all(folder);
                        *destination = download_target(folder, &name);
                    }
                    true
                })
                .build()?;
            let server = server.clone();
            std::thread::spawn(move || {
                let _ = page_loaded.recv_timeout(Duration::from_secs(30));
                let token = new_token();
                let script = match start(0, &token) {
                    Ok((child, port)) => {
                        *server.child.lock().expect("server lock") = Some(child);
                        supervise(server.clone(), port, token);
                        ready_script(port)
                    }
                    Err(failure) => failure_script(&failure),
                };
                if let Err(e) = window.eval(&script) {
                    eprintln!("[opensolid] {e}");
                }
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building the OpenSolid application");

    app.run(move |_, event| {
        if matches!(event, RunEvent::Exit) {
            stop(&at_exit);
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_failed_start_shows_the_reason_and_the_log_as_text() {
        let script = failure_script(&Failure { reason: "no 'room' </script>".into(), log: Some("C:\\data\\logs\\server.log".into()) });
        assert!(script.contains("no 'room' </script>"));
        assert!(script.contains("\"C:\\\\data\\\\logs\\\\server.log\""));
        assert!(failure_script(&Failure::from("x".to_string())).contains("textContent = \"-\""));
    }

    #[test]
    fn a_ready_server_is_remembered_for_reloads() {
        assert!(ready_script(8123).contains("'http://127.0.0.1:8123'"));
    }
}
