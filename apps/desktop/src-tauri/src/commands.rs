use serde_json::{json, Value};
use tauri::{AppHandle, State};

use crate::sidecar::Sidecar;

/// Start the Python sidecar (idempotent). `python_path` is the absolute path
/// to the Python interpreter (venv recommended).
#[tauri::command]
pub async fn sidecar_start(
    app: AppHandle,
    sidecar: State<'_, Sidecar>,
    python_path: String,
) -> Result<(), String> {
    sidecar
        .spawn(app, python_path)
        .await
        .map_err(|e| e.to_string())
}

#[tauri::command]
pub async fn sidecar_stop(sidecar: State<'_, Sidecar>) -> Result<(), String> {
    sidecar.shutdown().await;
    Ok(())
}

#[tauri::command]
pub async fn rpc_ping(sidecar: State<'_, Sidecar>) -> Result<Value, String> {
    sidecar.request("ping", json!({})).await
}

#[tauri::command]
pub async fn rpc_list_providers(sidecar: State<'_, Sidecar>) -> Result<Value, String> {
    sidecar.request("list_providers", json!({})).await
}

#[tauri::command]
pub async fn rpc_translate(
    sidecar: State<'_, Sidecar>,
    params: Value,
) -> Result<Value, String> {
    sidecar.request("translate", params).await
}

#[tauri::command]
pub async fn rpc_cancel(
    sidecar: State<'_, Sidecar>,
    job_id: String,
) -> Result<Value, String> {
    sidecar.request("cancel", json!({ "job_id": job_id })).await
}

#[tauri::command]
pub async fn rpc_call(
    sidecar: State<'_, Sidecar>,
    method: String,
    params: Value,
) -> Result<Value, String> {
    sidecar.request(&method, params).await
}
