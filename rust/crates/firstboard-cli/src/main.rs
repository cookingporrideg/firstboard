use clap::{Parser, Subcommand};
use firstboard_cli::agent::AgentConfig;
use firstboard_cli::pipeline::RustPipeline;
use firstboard_cli::web::serve_web;
use std::path::PathBuf;
use std::sync::Arc;

#[derive(Parser)]
#[command(
    name = "firstboard",
    version,
    about = "一板成真 FirstBoard — Rust 原生硬件复刻 Agent"
)]
struct Cli {
    #[command(subcommand)]
    command: Option<Command>,
}

#[derive(Subcommand)]
enum Command {
    /// 检查 Rust、模型配置和运行目录
    Doctor,
    /// 单次执行发现或本地工程流水线
    Run {
        #[arg(short, long)]
        input: Option<String>,
        #[arg(short = 'p', long)]
        project_file: Option<PathBuf>,
        #[arg(short, long, default_value = "FirstBoard @小林")]
        signature: String,
        #[arg(long, default_value = "top")]
        side: String,
        #[arg(long)]
        hide_decorative: bool,
        #[arg(long, default_value_t = 0)]
        pick: usize,
        #[arg(short, long)]
        output_dir: Option<PathBuf>,
        #[arg(long)]
        open: bool,
    },
    /// 启动本地 Web 多轮对话 Agent
    Web {
        #[arg(long, default_value = "127.0.0.1")]
        host: String,
        #[arg(long, default_value_t = 8765)]
        port: u16,
        #[arg(long)]
        open: bool,
        #[arg(long)]
        allow_remote: bool,
    },
}

#[tokio::main]
async fn main() -> anyhow::Result<()> {
    tracing_subscriber::fmt()
        .with_env_filter(tracing_subscriber::EnvFilter::from_default_env())
        .init();
    let cli = Cli::parse();
    let project_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()?;
    let pipeline = RustPipeline::new(project_root.clone());
    match cli.command.unwrap_or(Command::Doctor) {
        Command::Doctor => {
            println!("FirstBoard Rust v{}", env!("CARGO_PKG_VERSION"));
            println!("Rustc: {}", rustc_version());
            println!("项目目录: {}", project_root.display());
            println!(
                "模型后端: {}",
                std::env::var("FIRSTBOARD_LLM_MODEL").unwrap_or_else(|_| {
                    "builtin_hardware_lexicon（可按环境变量接入 OpenAI 兼容模型）".into()
                })
            );
            println!("EDA Bridge: 未执行在线连接；离线解析、3D 与 BOM 可用");
        }
        Command::Run {
            input,
            project_file,
            signature,
            side,
            hide_decorative,
            pick,
            output_dir,
            open,
        } => {
            let config = AgentConfig {
                signature_text: signature,
                preferred_side: side,
                keep_decorative: !hide_decorative,
                pick_index: pick,
            };
            let output = output_dir.unwrap_or_else(|| project_root.join("output/rust/cli"));
            let report =
                pipeline.run(input.as_deref(), project_file.as_deref(), &config, &output)?;
            println!(
                "识别后端: {}",
                report
                    .get("llm_backend")
                    .and_then(|v| v.as_str())
                    .unwrap_or("unknown")
            );
            let deliverables = report.get("stage4_deliverables").expect("deliverables");
            for key in [
                "workbench_3d_html",
                "lcsc_bom_csv",
                "signed_project_path",
                "report_json",
            ] {
                if let Some(path) = deliverables.get(key).and_then(|v| v.as_str()) {
                    println!("{key}: {path}");
                }
            }
            if open {
                if let Some(url) = deliverables
                    .get("workbench_3d_html")
                    .and_then(|v| v.as_str())
                {
                    #[cfg(target_os = "windows")]
                    std::process::Command::new("cmd")
                        .args(["/c", "start", "", url])
                        .spawn()?;
                    #[cfg(not(target_os = "windows"))]
                    std::process::Command::new("xdg-open").arg(url).spawn()?;
                }
            }
        }
        Command::Web {
            host,
            port,
            open,
            allow_remote,
        } => {
            serve_web(
                host,
                port,
                open,
                allow_remote,
                Arc::new(pipeline),
                project_root,
            )
            .await?;
        }
    }
    Ok(())
}

fn rustc_version() -> String {
    std::process::Command::new("rustc")
        .arg("--version")
        .output()
        .ok()
        .map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string())
        .filter(|s| !s.is_empty())
        .unwrap_or_else(|| "stable（当前二进制已编译）".into())
}
