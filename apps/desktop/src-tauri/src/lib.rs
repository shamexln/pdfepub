mod commands;
mod sidecar;

use sidecar::Sidecar;
use tauri::{Manager, RunEvent};

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let mut builder = tauri::Builder::default();

    // Single-instance lock: any duplicate pdfepub-desktop.exe launch exits
    // immediately after signalling the running instance. Not compiled on
    // mobile targets (plugin is desktop-only).
    #[cfg(desktop)]
    {
        builder = builder.plugin(tauri_plugin_single_instance::init(
            |app, _args, _cwd| {
                log::info!("duplicate launch detected, focusing existing window");
                if let Some(window) = app.get_webview_window("main") {
                    let _ = window.unminimize();
                    let _ = window.show();
                    let _ = window.set_focus();
                }
            },
        ));
    }

    let app = builder
        .plugin(tauri_plugin_dialog::init())
        .manage(Sidecar::new())
        .setup(|app| {
            if cfg!(debug_assertions) {
                app.handle().plugin(
                    tauri_plugin_log::Builder::default()
                        .level(log::LevelFilter::Info)
                        .build(),
                )?;
            }
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::sidecar_start,
            commands::sidecar_stop,
            commands::rpc_ping,
            commands::rpc_list_providers,
            commands::rpc_translate,
            commands::rpc_cancel,
            commands::rpc_call,
        ])
        .build(tauri::generate_context!())
        .expect("error while building tauri application");

    // When the user closes the main window (or the app is killed), make sure
    // the Python sidecar goes with it — otherwise the named-mutex single-
    // instance lock plus an orphan 2+ GB sidecar makes subsequent launches
    // confusing.
    app.run(|app_handle, event| match event {
        RunEvent::ExitRequested { .. } | RunEvent::Exit => {
            let sidecar = app_handle.state::<Sidecar>();
            // Block briefly so the child gets reaped before the process exits.
            tauri::async_runtime::block_on(async {
                sidecar.shutdown().await;
            });
        }
        _ => {}
    });
}
