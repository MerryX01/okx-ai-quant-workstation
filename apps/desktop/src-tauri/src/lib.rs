//! OKX 个人 AI 量化交易工作站 —— Tauri 2 桌面外壳（Rust 层）。
//!
//! 职责：
//! 1. 选择空闲 loopback 端口 + 生成本次会话随机令牌，启动 Python 量化 sidecar；
//! 2. 等待 FastAPI 健康检查通过后，创建主窗口直接加载 `http://127.0.0.1:<port>/`
//!    （由 Python 服务托管 SPA 并在运行时注入令牌，令牌不会被打包进 JS 产物）；
//! 3. 系统托盘（显示 / 打开数据目录 / 重启服务 / 退出）、关闭窗口默认最小化到托盘、
//!    单实例（二次启动只唤起已有窗口）、PID/健康监控与异常自动重启；
//! 4. 自定义命令 `get_session_token` 等仅通过 Tauri IPC 暴露给本机前端；
//! 5. 退出或重启时终止 sidecar，不留孤儿进程；任何恢复流程都不会触发实盘订单
//!    （后端 `LIVE_TRADING_ENABLED=false` 硬关闭，前端无权开启）。
use std::sync::Mutex;
use std::time::Duration;

use tauri::menu::{Menu, MenuItem};
use tauri::tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent};
use tauri::{AppHandle, Emitter, Manager, RunEvent, State, WebviewUrl, WebviewWindow, WebviewWindowBuilder, WindowEvent};

mod sidecar;

use sidecar::{SessionInfo, SidecarHandle};

const WINDOW_LABEL: &str = "main";
const MAX_AUTO_RESTARTS: u32 = 8;

// ---------------------------------------------------------------------------
// 窗口
// ---------------------------------------------------------------------------

fn build_window(app: &AppHandle, url: WebviewUrl) -> Result<WebviewWindow, String> {
    let window = WebviewWindowBuilder::new(app, WINDOW_LABEL, url)
        .title("OKX AI 量化工作站 · 本地模拟盘")
        .inner_size(1440.0, 900.0)
        .min_inner_size(1180.0, 720.0)
        .center()
        .build()
        .map_err(|e| format!("创建主窗口失败: {e}"))?;
    // 关闭窗口 = 最小化到托盘，真正退出走托盘「退出」或命令 quit_app。
    let handle = app.state::<SidecarHandle>().inner.clone();
    let w = window.clone();
    window.on_window_event(move |event| {
        if let WindowEvent::CloseRequested { api, .. } = event {
            let exiting = handle.lock().map(|g| g.exiting).unwrap_or(false);
            if !exiting {
                api.prevent_close();
                let _ = w.hide();
            }
        }
    });
    Ok(window)
}

fn navigate_window(app: &AppHandle, port: u16) {
    let base_url = format!("http://127.0.0.1:{port}/");
    if let Some(w) = app.get_webview_window(WINDOW_LABEL) {
        let js = format!("window.location.replace({});", serde_json::to_string(&base_url).unwrap_or_default());
        let _ = w.eval(&js);
        let _ = w.show();
        let _ = w.set_focus();
    } else if let Ok(url) = base_url.parse::<tauri::Url>() {
        if let Err(e) = build_window(app, WebviewUrl::External(url)) {
            eprintln!("[shell] build_window failed: {e}");
        }
    }
}

fn show_main_window(app: &AppHandle) {
    if let Some(w) = app.get_webview_window(WINDOW_LABEL) {
        let _ = w.show();
        let _ = w.unminimize();
        let _ = w.set_focus();
    }
}

fn show_error_window(app: &AppHandle, message: &str) {
    if app.get_webview_window(WINDOW_LABEL).is_some() {
        return;
    }
    if let Err(e) = build_window(app, WebviewUrl::App("index.html".into())) {
        eprintln!("[shell] cannot create error window: {e}");
        return;
    }
    if let Some(w) = app.get_webview_window(WINDOW_LABEL) {
        let msg = format!(
            "量化服务未能启动：{message}\n\n应用会自动重试；也可以检查端口占用、杀毒软件拦截，或在托盘菜单选择「重启量化服务」。"
        );
        let js = format!(
            "document.title='量化服务启动失败';var d=document.createElement('div');d.style='padding:28px;font-family:Microsoft YaHei,sans-serif;color:#e6e8ee;background:#0d1017;min-height:100vh;line-height:1.8';var h=document.createElement('h2');h.textContent='OKX AI 量化工作站 · 量化服务启动失败';h.style.color='#f59e0b';var p=document.createElement('pre');p.style='white-space:pre-wrap';p.textContent={};d.appendChild(h);d.appendChild(p);document.body.innerHTML='';document.body.appendChild(d);",
            serde_json::to_string(&msg).unwrap_or_default()
        );
        let _ = w.eval(&js);
        let _ = w.show();
    }
}

// ---------------------------------------------------------------------------
// 启动 / 重启
// ---------------------------------------------------------------------------

/// 启动（或重启）sidecar 并等待健康检查；成功后将主窗口导航到本地服务。
fn relaunch(app: &AppHandle) -> Result<SessionInfo, String> {
    let inner = app.state::<SidecarHandle>().inner.clone();
    let (port, token, data_dir, old_child) = {
        let mut g = inner.lock().unwrap_or_else(|e| e.into_inner());
        g.healthy = false;
        (g.port, g.token.clone(), g.data_dir.clone(), g.child.take())
    };
    if let Some(child) = old_child {
        let _ = child.kill();
    }
    match sidecar::spawn_sidecar(app, port, &token, &data_dir) {
        Ok(child) => {
            {
                let mut g = inner.lock().unwrap_or_else(|e| e.into_inner());
                g.child = Some(child);
                g.last_error = None;
            }
            if sidecar::wait_healthy(port, &token, Duration::from_secs(50)) {
                {
                    let mut g = inner.lock().unwrap_or_else(|e| e.into_inner());
                    g.healthy = true;
                }
                navigate_window(app, port);
                Ok(SessionInfo::from_handle(&inner))
            } else {
                let msg = "量化服务健康检查超时（50 秒内 /api/v1/system/version 未返回 200）".to_string();
                {
                    let mut g = inner.lock().unwrap_or_else(|e| e.into_inner());
                    g.healthy = false;
                    g.last_error = Some(msg.clone());
                }
                Err(msg)
            }
        }
        Err(e) => {
            {
                let mut g = inner.lock().unwrap_or_else(|e| e.into_inner());
                g.last_error = Some(e.clone());
            }
            Err(e)
        }
    }
}

/// 后台健康监控：连续 2 次探测失败视为异常，自动重启（有上限），并向前端广播状态事件。
fn monitor_loop(app: AppHandle) {
    let inner = app.state::<SidecarHandle>().inner.clone();
    let mut fails: u32 = 0;
    loop {
        std::thread::sleep(Duration::from_secs(3));
        let (exiting, port, token, healthy) = {
            let g = inner.lock().unwrap_or_else(|e| e.into_inner());
            (g.exiting, g.port, g.token.clone(), g.healthy)
        };
        if exiting {
            break;
        }
        if sidecar::probe_healthy(port, &token, Duration::from_millis(1200)) {
            fails = 0;
            if !healthy {
                let mut g = inner.lock().unwrap_or_else(|e| e.into_inner());
                g.healthy = true;
            }
            continue;
        }
        fails += 1;
        if fails < 2 {
            continue;
        }
        {
            let mut g = inner.lock().unwrap_or_else(|e| e.into_inner());
            g.healthy = false;
        }
        let restarts = {
            let g = inner.lock().unwrap_or_else(|e| e.into_inner());
            g.restarts
        };
        let _ = app.emit("quant://sidecar-unhealthy", SessionInfo::from_handle(&inner));
        if restarts >= MAX_AUTO_RESTARTS {
            let _ = app.emit("quant://sidecar-restart-limit", restarts);
            std::thread::sleep(Duration::from_secs(10));
            continue;
        }
        {
            let mut g = inner.lock().unwrap_or_else(|e| e.into_inner());
            g.restarts += 1;
        }
        eprintln!("[shell] quant sidecar unhealthy, auto restart #{restarts}", restarts = restarts + 1);
        match relaunch(&app) {
            Ok(info) => {
                fails = 0;
                let _ = app.emit("quant://sidecar-restarted", info);
            }
            Err(e) => {
                let _ = app.emit("quant://sidecar-restart-failed", e);
                std::thread::sleep(Duration::from_secs(5));
            }
        }
    }
}

// ---------------------------------------------------------------------------
// 命令
// ---------------------------------------------------------------------------

/// 返回本次会话的本地服务地址与令牌（仅 Tauri IPC 可调用，不落盘、不进前端 bundle）。
#[tauri::command]
fn get_session_token(state: State<'_, SidecarHandle>) -> SessionInfo {
    SessionInfo::from_handle(&state.inner)
}

#[tauri::command]
fn get_sidecar_status(state: State<'_, SidecarHandle>) -> SessionInfo {
    SessionInfo::from_handle(&state.inner)
}

#[tauri::command]
fn restart_sidecar(app: AppHandle) -> Result<SessionInfo, String> {
    {
        let h = app.state::<SidecarHandle>();
        let mut g = h.inner.lock().unwrap_or_else(|e| e.into_inner());
        g.restarts = g.restarts.saturating_add(1);
    }
    relaunch(&app)
}

#[tauri::command]
fn open_data_dir(app: AppHandle) -> Result<String, String> {
    open_data_dir_impl(&app)
}

#[tauri::command]
fn show_window(app: AppHandle) {
    show_main_window(&app);
}

#[tauri::command]
fn quit_app(app: AppHandle) {
    quit_impl(&app);
}

fn open_data_dir_impl(app: &AppHandle) -> Result<String, String> {
    let dir = {
        let h = app.state::<SidecarHandle>();
        let g = h.inner.lock().unwrap_or_else(|e| e.into_inner());
        g.data_dir.clone()
    };
    let _ = std::fs::create_dir_all(&dir);
    let path = dir.to_string_lossy().to_string();
    #[cfg(target_os = "windows")]
    {
        std::process::Command::new("explorer")
            .arg(&dir)
            .spawn()
            .map_err(|e| format!("打开资源管理器失败: {e}"))?;
    }
    #[cfg(target_os = "macos")]
    {
        std::process::Command::new("open").arg(&dir).spawn().map_err(|e| e.to_string())?;
    }
    #[cfg(all(unix, not(target_os = "macos")))]
    {
        std::process::Command::new("xdg-open").arg(&dir).spawn().map_err(|e| e.to_string())?;
    }
    Ok(path)
}

fn quit_impl(app: &AppHandle) {
    {
        let h = app.state::<SidecarHandle>();
        let mut g = h.inner.lock().unwrap_or_else(|e| e.into_inner());
        g.exiting = true;
        if let Some(child) = g.child.take() {
            let _ = child.kill();
        }
    }
    app.exit(0);
}

// ---------------------------------------------------------------------------
// 托盘
// ---------------------------------------------------------------------------

fn setup_tray(app: &AppHandle) -> tauri::Result<()> {
    let show_i = MenuItem::with_id(app, "show", "显示主窗口", true, None::<&str>)?;
    let open_i = MenuItem::with_id(app, "open_data", "打开数据目录", true, None::<&str>)?;
    let restart_i = MenuItem::with_id(app, "restart", "重启量化服务", true, None::<&str>)?;
    let quit_i = MenuItem::with_id(app, "quit", "退出（停止量化服务）", true, None::<&str>)?;
    let menu = Menu::with_items(app, &[&show_i, &open_i, &restart_i, &quit_i])?;
    let mut builder = TrayIconBuilder::with_id("main-tray")
        .tooltip("OKX AI 量化工作站 · 本地模拟盘 · 实盘关闭")
        .menu(&menu)
        .on_menu_event(|app, event| {
            let id: &str = event.id.as_ref();
            match id {
                "show" => show_main_window(app),
                "open_data" => {
                    let _ = open_data_dir_impl(app);
                }
                "restart" => {
                    let a = app.clone();
                    std::thread::spawn(move || {
                        if let Err(e) = relaunch(&a) {
                            eprintln!("[shell] tray restart failed: {e}");
                        }
                    });
                }
                "quit" => quit_impl(app),
                _ => {}
            }
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show_main_window(tray.app_handle());
            }
        });
    if let Some(icon) = app.default_window_icon() {
        builder = builder.icon(icon.clone());
    }
    builder.build(app)?;
    Ok(())
}

// ---------------------------------------------------------------------------
// 入口
// ---------------------------------------------------------------------------

pub fn run() {
    let app = tauri::Builder::default()
        // 单实例必须最先注册：第二次启动只唤起已有窗口，不重复拉起 sidecar。
        .plugin(tauri_plugin_single_instance::init(|app, _argv, _cwd| {
            show_main_window(app);
        }))
        .plugin(tauri_plugin_shell::init())
        .invoke_handler(tauri::generate_handler![
            get_session_token,
            get_sidecar_status,
            restart_sidecar,
            open_data_dir,
            show_window,
            quit_app
        ])
        .setup(|app| {
            let handle = app.handle().clone();
            let data_dir = sidecar::app_data_dir(&handle);
            let port = sidecar::pick_port();
            let token = sidecar::new_token();
            app.manage(SidecarHandle {
                inner: std::sync::Arc::new(Mutex::new(sidecar::Inner {
                    port,
                    token,
                    child: None,
                    healthy: false,
                    restarts: 0,
                    last_error: None,
                    exiting: false,
                    data_dir,
                })),
            });
            setup_tray(&handle)?;

            // 后台启动 sidecar → 健康检查 → 创建/导航主窗口 → 进入看门狗循环。
            let bg = handle.clone();
            std::thread::spawn(move || {
                match relaunch(&bg) {
                    Ok(_) => {}
                    Err(e) => {
                        eprintln!("[shell] initial sidecar start failed: {e}");
                        show_error_window(&bg, &e);
                    }
                }
                monitor_loop(bg);
            });
            Ok(())
        })
        .build(tauri::generate_context!())
        .expect("error while building OKX AI Quant Workstation");

    app.run(|app_handle, event| {
        if let RunEvent::Exit = event {
            // 最后一道保险：无论从哪个路径退出，都终止 sidecar，避免孤儿进程。
            let h = app_handle.state::<SidecarHandle>();
            let mut g = h.inner.lock().unwrap_or_else(|e| e.into_inner());
            g.exiting = true;
            if let Some(child) = g.child.take() {
                let _ = child.kill();
            }
        }
    });
}