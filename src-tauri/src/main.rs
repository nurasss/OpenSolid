#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::{Path, PathBuf};
use std::process::{Child, Command, Stdio};
use std::sync::Mutex;
use std::time::{Duration, Instant};

use opensolid_local_store::{
    atomic_write_verified, commit_local_transaction, recover_incomplete_transactions, OutboxEntry,
};
use serde_json::{json, Value};
use tauri::{Manager, RunEvent};

struct SidecarState {
    child: Mutex<Option<Child>>,
    api_url: String,
    started_by_shell: Mutex<bool>,
}

fn validate_doc_id(doc_id: &str) -> Result<(), String> {
    if doc_id.is_empty() || doc_id.len() > 128 {
        return Err("Invalid doc_id length".to_string());
    }
    if !doc_id
        .chars()
        .all(|c| c.is_ascii_alphanumeric() || c == '_' || c == '-')
    {
        return Err("doc_id must contain only ASCII letters, digits, '_' or '-'".to_string());
    }
    Ok(())
}

fn probe_backend_health(host_port: &str, timeout_ms: u64) -> Result<Value, String> {
    let addr: SocketAddr = host_port
        .parse()
        .map_err(|e| format!("Invalid host:port '{host_port}': {e}"))?;
    let mut stream = TcpStream::connect_timeout(&addr, Duration::from_millis(timeout_ms))
        .map_err(|e| format!("Backend unreachable at {host_port}: {e}"))?;
    let _ = stream.set_read_timeout(Some(Duration::from_millis(timeout_ms)));
    let _ = stream.set_write_timeout(Some(Duration::from_millis(timeout_ms)));
    let req = format!("GET /healthz HTTP/1.1\r\nHost: {host_port}\r\nConnection: close\r\n\r\n");
    stream
        .write_all(req.as_bytes())
        .map_err(|e| format!("Failed writing health request: {e}"))?;
    let mut buf = String::new();
    stream
        .read_to_string(&mut buf)
        .map_err(|e| format!("Failed reading health response: {e}"))?;
    let (head, body) = buf
        .split_once("\r\n\r\n")
        .ok_or_else(|| "Malformed HTTP response from backend".to_string())?;
    let status_ok = head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200");
    if !status_ok {
        return Err(format!(
            "Backend health check failed: {}",
            head.lines().next().unwrap_or("")
        ));
    }
    serde_json::from_str(body.trim())
        .map_err(|e| format!("Invalid JSON from /healthz: {e}"))
}

fn find_repo_backend() -> Option<(PathBuf, PathBuf)> {
    let mut candidates: Vec<PathBuf> = Vec::new();
    if let Ok(explicit) = std::env::var("OPENSOLID_BACKEND_DIR") {
        candidates.push(PathBuf::from(explicit));
    }
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            candidates.push(dir.join("backend"));
            candidates.push(dir.join("../Resources/backend"));
            // Typical cargo build path: <repo>/src-tauri/target/release/opensolid-desktop
            if let Some(repo) = dir.parent().and_then(|p| p.parent()).and_then(|p| p.parent()) {
                candidates.push(repo.join("backend"));
            }
        }
    }
    if let Ok(cwd) = std::env::current_dir() {
        candidates.push(cwd.join("backend"));
        candidates.push(cwd.join("../backend"));
    }
    candidates.push(PathBuf::from("/usr/share/opensolid/backend"));

    for backend_dir in candidates {
        if !backend_dir.join("app").join("main.py").is_file() {
            continue;
        }
        let repo_root = backend_dir.parent().unwrap_or(&backend_dir);
        let venv_py_unix = repo_root.join(".venv").join("bin").join("python");
        let venv_py_win = repo_root.join(".venv").join("Scripts").join("python.exe");
        let python = if venv_py_unix.is_file() {
            venv_py_unix
        } else if venv_py_win.is_file() {
            venv_py_win
        } else {
            PathBuf::from("python3")
        };
        return Some((backend_dir, python));
    }
    None
}

fn maybe_spawn_sidecar(state: &SidecarState) {
    if std::env::var("OPENSOLID_NO_SIDECAR").as_deref() == Ok("1") {
        return;
    }
    if probe_backend_health("127.0.0.1:8000", 300).is_ok() {
        return;
    }
    let Some((backend_dir, python_bin)) = find_repo_backend() else {
        eprintln!("[opensolid-desktop] Local backend directory not found; skipping sidecar spawn.");
        return;
    };
    let mut cmd = Command::new(&python_bin);
    cmd.current_dir(&backend_dir)
        .args([
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8000",
        ])
        .env("OPENSOLID_LOCAL_MODE", "true")
        .env("OPENSOLID_AUTO_SEED", "true")
        .stdin(Stdio::null())
        .stdout(Stdio::inherit())
        .stderr(Stdio::inherit());
    match cmd.spawn() {
        Ok(child) => {
            if let Ok(mut slot) = state.child.lock() {
                *slot = Some(child);
            }
            if let Ok(mut flag) = state.started_by_shell.lock() {
                *flag = true;
            }
            let deadline = Instant::now() + Duration::from_secs(12);
            while Instant::now() < deadline {
                if probe_backend_health("127.0.0.1:8000", 250).is_ok() {
                    break;
                }
                std::thread::sleep(Duration::from_millis(200));
            }
        }
        Err(e) => {
            eprintln!("[opensolid-desktop] Failed to start FastAPI sidecar: {e}");
        }
    }
}

fn stop_sidecar(state: &SidecarState) {
    if let Ok(mut slot) = state.child.lock() {
        if let Some(mut child) = slot.take() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}

#[tauri::command]
fn atomic_save(target_path: String, contents: String) -> Result<String, String> {
    let path = Path::new(&target_path);
    if !path.is_absolute() {
        return Err("target_path must be an absolute path".to_string());
    }
    atomic_write_verified(path, contents.as_bytes()).map_err(|e| e.to_string())?;
    Ok(target_path)
}

#[tauri::command]
fn commit_local_tx(
    workspace_dir: String,
    doc_id: String,
    snapshot_json: String,
    operation_key: String,
    base_rev: u32,
    semantic_fingerprint: String,
    payload_json: String,
) -> Result<String, String> {
    validate_doc_id(&doc_id)?;
    let entry = OutboxEntry {
        operation_key,
        base_rev,
        semantic_fingerprint,
        payload_json,
    };
    commit_local_transaction(Path::new(&workspace_dir), &doc_id, &snapshot_json, &entry)
        .map_err(|e| e.to_string())?;
    Ok(format!("committed:{doc_id}"))
}

#[tauri::command]
fn recover_local_tx(workspace_dir: String) -> Result<bool, String> {
    recover_incomplete_transactions(Path::new(&workspace_dir)).map_err(|e| e.to_string())
}

#[tauri::command]
fn backend_health(host_port: Option<String>) -> Result<Value, String> {
    let target = host_port.unwrap_or_else(|| "127.0.0.1:8000".to_string());
    probe_backend_health(&target, 1500)
}

#[tauri::command]
fn app_info(state: tauri::State<'_, SidecarState>) -> Value {
    let started_by_shell = state.started_by_shell.lock().map(|g| *g).unwrap_or(false);
    json!({
        "name": "OpenSolid",
        "version": env!("CARGO_PKG_VERSION"),
        "shell": "tauri-v2",
        "os": std::env::consts::OS,
        "arch": std::env::consts::ARCH,
        "apiUrl": state.api_url,
        "sidecarStartedByShell": started_by_shell,
    })
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    if args.iter().any(|a| a == "--version" || a == "--self-check") {
        let info = json!({
            "name": "OpenSolid",
            "version": env!("CARGO_PKG_VERSION"),
            "shell": "tauri-v2",
            "os": std::env::consts::OS,
            "arch": std::env::consts::ARCH,
            "localStoreReady": true,
            "journalRecoveryReady": true,
            "backendDetected": find_repo_backend().is_some(),
        });
        println!("{}", serde_json::to_string_pretty(&info).unwrap());
        return;
    }

    let sidecar = SidecarState {
        child: Mutex::new(None),
        api_url: "http://127.0.0.1:8000".to_string(),
        started_by_shell: Mutex::new(false),
    };

    let app = tauri::Builder::default()
        .manage(sidecar)
        .setup(|app| {
            let state = app.state::<SidecarState>();
            maybe_spawn_sidecar(&state);
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            atomic_save,
            commit_local_tx,
            recover_local_tx,
            backend_health,
            app_info
        ])
        .build(tauri::generate_context!())
        .expect("error while building OpenSolid Tauri v2 application");

    app.run(|app_handle, event| {
        if matches!(event, RunEvent::Exit | RunEvent::ExitRequested { .. }) {
            let state = app_handle.state::<SidecarState>();
            stop_sidecar(&state);
        }
    });
}
