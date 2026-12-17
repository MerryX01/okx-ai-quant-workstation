//! Python 量化 core Sidecar 生命周期：动态端口、随机会话令牌、健康探测与日志转发。
//!
//! 设计约束（与 brief §3.2.1 / §4.1 对齐）：
//! - 只启动打包在应用内的 `quant-server` sidecar 可执行文件，不接受前端传入的任意命令；
//! - 只绑定 127.0.0.1，端口每次启动动态选择；
//! - 每次启动生成 48 位随机令牌，经环境变量 `QUANT_API_TOKEN` 传给 Python 服务；
//! - 令牌只保存在 Rust 内存与本地 HTTP 注入页面中，不写入日志、不打包进前端 bundle；
//! - 任何重启/恢复流程都不会创建实盘订单（后端本身 `LIVE_TRADING_ENABLED=false` 硬关闭）。
use std::io::{Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use rand::distributions::Alphanumeric;
use rand::Rng;
use serde::Serialize;
use tauri::{AppHandle, Manager};
use tauri_plugin_shell::process::{CommandChild, CommandEvent};
use tauri_plugin_shell::ShellExt;

pub struct Inner {
    pub port: u16,
    pub token: String,
    pub child: Option<CommandChild>,
    pub healthy: bool,
    pub restarts: u32,
    pub last_error: Option<String>,
    pub exiting: bool,
    pub data_dir: PathBuf,
}

#[derive(Clone)]
pub struct SidecarHandle {
    pub inner: Arc<Mutex<Inner>>,
}

#[derive(Debug, Clone, Serialize)]
pub struct SessionInfo {
    pub base_url: String,
    pub token: String,
    pub port: u16,
    pub running: bool,
    pub healthy: bool,
    pub restarts: u32,
    pub last_error: Option<String>,
    pub data_dir: String,
    /// 首期硬编码 false；桌面外壳永远不会开启实盘交易。
    pub live_trading_enabled: bool,
}

impl SessionInfo {
    pub fn from_handle(inner: &Arc<Mutex<Inner>>) -> SessionInfo {
        let g = inner.lock().unwrap_or_else(|e| e.into_inner());
        SessionInfo {
            base_url: format!("http://127.0.0.1:{}/", g.port),
            token: g.token.clone(),
            port: g.port,
            running: g.child.is_some(),
            healthy: g.healthy,
            restarts: g.restarts,
            last_error: g.last_error.clone(),
            data_dir: g.data_dir.to_string_lossy().to_string(),
            live_trading_enabled: false,
        }
    }
}

/// 由操作系统分配一个当前空闲的 loopback 端口。
pub fn pick_port() -> u16 {
    TcpListener::bind("127.0.0.1:0")
        .and_then(|l| l.local_addr())
        .map(|a| a.port())
        .unwrap_or(18765)
}

/// 48 位字母数字随机令牌（约 285 bit 熵）。
pub fn new_token() -> String {
    rand::thread_rng()
        .sample_iter(&Alphanumeric)
        .take(48)
        .map(char::from)
        .collect()
}

pub fn app_data_dir(app: &AppHandle) -> PathBuf {
    let dir = app
        .path()
        .app_data_dir()
        .map(|d| d.join("data"))
        .unwrap_or_else(|_| std::env::temp_dir().join("okx-ai-quant-workstation-data"));
    let _ = std::fs::create_dir_all(&dir);
    dir
}

/// 启动 sidecar。只允许启动 Tauri 配置 `bundle.externalBin` 声明的 `quant-server`。
pub fn spawn_sidecar(
    app: &AppHandle,
    port: u16,
    token: &str,
    data_dir: &PathBuf,
) -> Result<CommandChild, String> {
    let cmd = app
        .shell()
        .sidecar("quant-server")
        .map_err(|e| format!("找不到量化服务 sidecar（quant-server）: {e}"))?
        .args([
            "--port",
            &port.to_string(),
            "--data-dir",
            &data_dir.to_string_lossy().to_string(),
        ])
        .env("QUANT_API_TOKEN", token)
        .env("QUANT_LOG_LEVEL", "info")
        .env("QUANT_ENABLE_BACKGROUND", "1")
        .env("QUANT_DESKTOP_SIDECAR", "1");
    // 注意：不在这里设置 QUANT_OKX_PROXY。若用户系统需要代理访问 OKX，
    // 在启动桌面应用前设置环境变量 QUANT_OKX_PROXY，子进程会自然继承。

    let (mut rx, child) = cmd.spawn().map_err(|e| format!("启动量化服务失败: {e}"))?;
    tauri::async_runtime::spawn(async move {
        while let Some(event) = rx.recv().await {
            match event {
                CommandEvent::Stdout(line) => {
                    eprintln!("[quant-server:out] {}", String::from_utf8_lossy(&line));
                }
                CommandEvent::Stderr(line) => {
                    eprintln!("[quant-server:err] {}", String::from_utf8_lossy(&line));
                }
                CommandEvent::Terminated(payload) => {
                    eprintln!("[quant-server] terminated: {:?}", payload.code);
                }
                _ => {}
            }
        }
    });
    Ok(child)
}

/// 用最小 HTTP GET 探测 `GET /api/v1/system/version`（带令牌），不引入额外 HTTP 依赖。
pub fn probe_healthy(port: u16, token: &str, timeout: Duration) -> bool {
    let addr = format!("127.0.0.1:{port}");
    let Ok(sock_addr) = addr.parse() else { return false };
    let Ok(mut stream) = TcpStream::connect_timeout(&sock_addr, timeout) else {
        return false;
    };
    let _ = stream.set_read_timeout(Some(timeout));
    let _ = stream.set_write_timeout(Some(timeout));
    let req = format!(
        "GET /api/v1/system/version HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nX-API-Token: {token}\r\nAccept: application/json\r\nConnection: close\r\n\r\n"
    );
    if stream.write_all(req.as_bytes()).is_err() {
        return false;
    }
    let mut buf = [0u8; 256];
    match stream.read(&mut buf) {
        Ok(n) if n > 0 => {
            let head = String::from_utf8_lossy(&buf[..n]);
            head.starts_with("HTTP/1.1 200") || head.starts_with("HTTP/1.0 200")
        }
        _ => false,
    }
}

/// 轮询等待服务就绪（FastAPI lifespan 完成并能返回 200）。
pub fn wait_healthy(port: u16, token: &str, timeout: Duration) -> bool {
    let start = Instant::now();
    while start.elapsed() < timeout {
        if probe_healthy(port, token, Duration::from_millis(900)) {
            return true;
        }
        std::thread::sleep(Duration::from_millis(300));
    }
    false
}