// Manages the Python JSON-RPC sidecar: spawns `python -m pdfepub_backend rpc`,
// frames messages with LSP-style Content-Length, forwards progress
// notifications to the frontend via Tauri events.
use std::collections::HashMap;
use std::process::Stdio;
use std::sync::atomic::{AtomicI64, Ordering};
use std::sync::Arc;

use anyhow::{anyhow, Result};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tauri::{AppHandle, Emitter};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::process::{Child, ChildStdin, ChildStdout, Command};
use tokio::sync::{oneshot, Mutex};

#[derive(Debug, Serialize, Deserialize)]
struct RpcRequest<'a> {
    jsonrpc: &'a str,
    id: i64,
    method: &'a str,
    params: Value,
}

#[derive(Debug, Deserialize)]
struct RpcResponse {
    id: Option<i64>,
    result: Option<Value>,
    error: Option<RpcError>,
}

#[derive(Debug, Deserialize)]
struct RpcError {
    code: i64,
    message: String,
}

#[derive(Debug, Deserialize)]
struct RpcNotification {
    method: String,
    params: Value,
}

type Pending = Arc<Mutex<HashMap<i64, oneshot::Sender<Result<Value, String>>>>>;

pub struct Sidecar {
    child: Mutex<Option<Child>>,
    stdin: Mutex<Option<ChildStdin>>,
    pending: Pending,
    next_id: AtomicI64,
}

impl Sidecar {
    pub fn new() -> Self {
        Self {
            child: Mutex::new(None),
            stdin: Mutex::new(None),
            pending: Arc::new(Mutex::new(HashMap::new())),
            next_id: AtomicI64::new(1),
        }
    }

    pub async fn spawn(&self, app: AppHandle, python_path: String) -> Result<()> {
        {
            let mut guard = self.child.lock().await;
            if guard.is_some() {
                return Ok(());
            }
            let mut cmd = Command::new(&python_path);
            cmd.arg("-m")
                .arg("pdfepub_backend")
                .arg("rpc")
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .stderr(Stdio::piped());
            #[cfg(windows)]
            {
                #[allow(unused_imports)]
                use std::os::windows::process::CommandExt;
                const CREATE_NO_WINDOW: u32 = 0x08000000;
                cmd.creation_flags(CREATE_NO_WINDOW);
            }
            let mut child = cmd.spawn().map_err(|e| anyhow!("spawn sidecar failed: {e}"))?;
            let stdin = child.stdin.take().ok_or_else(|| anyhow!("no stdin"))?;
            let stdout = child.stdout.take().ok_or_else(|| anyhow!("no stdout"))?;
            let stderr = child.stderr.take().ok_or_else(|| anyhow!("no stderr"))?;
            *guard = Some(child);
            drop(guard);
            *self.stdin.lock().await = Some(stdin);

            // stdout reader: demultiplexes responses (by id) and notifications
            let pending = self.pending.clone();
            let app_for_stdout = app.clone();
            tokio::spawn(async move {
                if let Err(e) = read_frames(stdout, pending, app_for_stdout).await {
                    log::error!("sidecar stdout reader exited: {e}");
                }
            });

            // stderr: forward to log + UI
            let app_for_stderr = app.clone();
            tokio::spawn(async move {
                let mut reader = BufReader::new(stderr).lines();
                while let Ok(Some(line)) = reader.next_line().await {
                    log::info!("[sidecar] {line}");
                    let _ = app_for_stderr.emit("sidecar-log", line);
                }
            });
        }
        Ok(())
    }

    pub async fn request(&self, method: &str, params: Value) -> Result<Value, String> {
        let id = self.next_id.fetch_add(1, Ordering::SeqCst);
        let req = RpcRequest { jsonrpc: "2.0", id, method, params };
        let payload = serde_json::to_vec(&req).map_err(|e| e.to_string())?;
        let header = format!("Content-Length: {}\r\n\r\n", payload.len());

        let (tx, rx) = oneshot::channel();
        self.pending.lock().await.insert(id, tx);

        {
            let mut guard = self.stdin.lock().await;
            let stdin = guard.as_mut().ok_or("sidecar not running".to_string())?;
            stdin.write_all(header.as_bytes()).await.map_err(|e| e.to_string())?;
            stdin.write_all(&payload).await.map_err(|e| e.to_string())?;
            stdin.flush().await.map_err(|e| e.to_string())?;
        }

        rx.await.map_err(|_| "sidecar response channel dropped".to_string())?
    }

    pub async fn shutdown(&self) {
        let mut guard = self.child.lock().await;
        if let Some(mut child) = guard.take() {
            // Dropping stdin sends EOF which makes our Python server exit cleanly.
            *self.stdin.lock().await = None;
            let _ = child.kill().await;
            let _ = child.wait().await;
        }
    }
}

async fn read_frames(
    stdout: ChildStdout,
    pending: Pending,
    app: AppHandle,
) -> Result<()> {
    let mut reader = BufReader::new(stdout);
    loop {
        // Read headers until blank line; grab Content-Length.
        let mut content_length: Option<usize> = None;
        loop {
            let mut header = String::new();
            let n = reader.read_line(&mut header).await?;
            if n == 0 {
                return Ok(()); // EOF
            }
            let trimmed = header.trim_end_matches(|c| c == '\r' || c == '\n');
            if trimmed.is_empty() {
                break;
            }
            if let Some((name, value)) = trimmed.split_once(':') {
                if name.trim().eq_ignore_ascii_case("content-length") {
                    content_length = value.trim().parse().ok();
                }
            }
        }
        let len = content_length.ok_or_else(|| anyhow!("missing Content-Length"))?;
        let mut buf = vec![0u8; len];
        reader.read_exact(&mut buf).await?;
        let value: Value = serde_json::from_slice(&buf)?;
        // Response (has id) vs notification (no id)
        if value.get("id").is_some() && value.get("method").is_none() {
            let resp: RpcResponse = serde_json::from_value(value)?;
            if let Some(id) = resp.id {
                if let Some(tx) = pending.lock().await.remove(&id) {
                    let outcome = if let Some(err) = resp.error {
                        Err(format!("[{}] {}", err.code, err.message))
                    } else {
                        Ok(resp.result.unwrap_or(Value::Null))
                    };
                    let _ = tx.send(outcome);
                }
            }
        } else if value.get("method").is_some() {
            let notif: RpcNotification = serde_json::from_value(value)?;
            // Forward named notifications as Tauri events the frontend can listen to.
            let _ = app.emit(&format!("sidecar://{}", notif.method), notif.params);
        }
    }
}
