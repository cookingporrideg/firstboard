use anyhow::{anyhow, Result};
use chrono::{SecondsFormat, Utc};
use firstboard_core::{Discovery, HardwareSeed, OshwProject, OshwSearchResult};
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::path::{Path, PathBuf};
use std::sync::Arc;
use tokio::sync::{Mutex, Semaphore};
use uuid::Uuid;

pub trait AgentEngine: Send + Sync + 'static {
    fn discover(&self, input: &str, limit: usize) -> Result<Discovery>;
    fn execute(
        &self,
        discovery: &Discovery,
        config: &AgentConfig,
        output_dir: &Path,
    ) -> Result<Value>;
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct AgentConfig {
    pub signature_text: String,
    pub preferred_side: String,
    pub keep_decorative: bool,
    pub pick_index: usize,
}

impl Default for AgentConfig {
    fn default() -> Self {
        Self {
            signature_text: "FirstBoard @小林".into(),
            preferred_side: "top".into(),
            keep_decorative: true,
            pick_index: 0,
        }
    }
}

#[derive(Clone)]
struct Message {
    id: String,
    role: String,
    content: String,
    kind: String,
    created_at: String,
}

impl Message {
    fn new(role: &str, content: impl Into<String>, kind: &str) -> Self {
        Self {
            id: Uuid::new_v4().simple().to_string()[..12].into(),
            role: role.into(),
            content: content.into(),
            kind: kind.into(),
            created_at: now(),
        }
    }

    fn to_json(&self) -> Value {
        json!({"id": self.id, "role": self.role, "content": self.content, "kind": self.kind, "created_at": self.created_at})
    }
}

struct Inner {
    state: String,
    busy: bool,
    selection_confirmed: bool,
    messages: Vec<Message>,
    candidates: Vec<OshwProject>,
    config: AgentConfig,
    discovery: Option<Discovery>,
    report: Option<Value>,
    error: Option<String>,
    run_counter: u32,
    updated_at: String,
}

impl Default for Inner {
    fn default() -> Self {
        Self {
            state: "idle".into(),
            busy: false,
            selection_confirmed: false,
            messages: vec![Message::new("assistant", "你好，我是 FirstBoard。把种草视频链接或你记得的外观、灯效、玩法发给我，我会先找出可复刻的开源方案；你选定后，我再生成签名、7 层 3D 剖视和 BOM。\n\n也可以直接输入「帮助」查看多轮指令。", "text")],
            candidates: Vec::new(),
            config: AgentConfig::default(),
            discovery: None,
            report: None,
            error: None,
            run_counter: 0,
            updated_at: now(),
        }
    }
}

pub struct AgentSession {
    pub id: String,
    pub output_root: PathBuf,
    pub created_at: String,
    engine: Arc<dyn AgentEngine>,
    worker: Arc<Semaphore>,
    inner: Mutex<Inner>,
}

enum Action {
    None,
    Discover(String),
    Execute,
}

#[derive(Debug, Clone)]
pub struct ControlError {
    pub code: &'static str,
    pub message: String,
}

impl ControlError {
    fn new(code: &'static str, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
        }
    }
    fn busy() -> Self {
        Self::new(
            "AGENT_BUSY",
            "Agent 正在执行其他任务，请轮询到 busy=false 后再操作。",
        )
    }
}

#[derive(Debug, Clone, Default)]
pub struct ConfigurationPatch {
    pub signature_text: Option<String>,
    pub preferred_side: Option<String>,
    pub keep_decorative: Option<bool>,
}

impl AgentSession {
    pub fn new(
        id: Option<String>,
        output_root: PathBuf,
        engine: Arc<dyn AgentEngine>,
        worker: Arc<Semaphore>,
    ) -> Arc<Self> {
        let id = id.unwrap_or_else(|| Uuid::new_v4().simple().to_string());
        let output_root = if output_root.as_os_str().is_empty() {
            PathBuf::from("output/rust/web_sessions").join(&id)
        } else {
            output_root
        };
        Arc::new(Self {
            id,
            output_root,
            engine,
            worker,
            created_at: now(),
            inner: Mutex::new(Inner::default()),
        })
    }

    pub async fn snapshot(&self) -> Value {
        snapshot_inner(&self.id, &self.created_at, &*self.inner.lock().await)
    }

    pub async fn is_busy(&self) -> bool {
        self.inner.lock().await.busy
    }

    pub async fn control_discover(self: &Arc<Self>, input: String) -> Result<Value, ControlError> {
        let input = input.trim().to_string();
        if input.is_empty() || input.chars().count() > 8000 {
            return Err(ControlError::new(
                "INVALID_INPUT",
                "input 必须为 1 到 8000 个字符。",
            ));
        }
        {
            let mut inner = self.inner.lock().await;
            if inner.busy {
                return Err(ControlError::busy());
            }
            inner.state = "discovering".into();
            inner.busy = true;
            inner.error = None;
            inner.report = None;
            inner.candidates.clear();
            inner.discovery = None;
            inner.selection_confirmed = false;
            inner.config.pick_index = 0;
            inner.updated_at = now();
            inner
                .messages
                .push(Message::new("user", &input, "api_discover"));
            inner.messages.push(Message::new(
                "assistant",
                "API 已提交硬件识别与开源候选发现任务。",
                "text",
            ));
        }
        let session = self.clone();
        tokio::spawn(async move { session.run_discovery(input).await });
        Ok(self.snapshot().await)
    }

    pub async fn control_select(
        &self,
        project_uuid: Option<&str>,
        candidate_index: Option<usize>,
    ) -> Result<Value, ControlError> {
        let mut inner = self.inner.lock().await;
        if inner.busy {
            return Err(ControlError::busy());
        }
        if inner.candidates.is_empty() {
            return Err(ControlError::new(
                "NO_CANDIDATES",
                "请先调用 discoveries 并等待候选返回。",
            ));
        }
        let index = if let Some(uuid) = project_uuid {
            inner
                .candidates
                .iter()
                .position(|p| p.project_uuid == uuid)
                .ok_or_else(|| {
                    ControlError::new("INVALID_CANDIDATE", "project_uuid 不属于当前候选快照。")
                })?
        } else if let Some(index) = candidate_index {
            if index >= inner.candidates.len() {
                return Err(ControlError::new(
                    "INVALID_CANDIDATE",
                    format!(
                        "candidate_index 超出范围，当前共 {} 个候选。",
                        inner.candidates.len()
                    ),
                ));
            }
            index
        } else {
            return Err(ControlError::new(
                "INVALID_CANDIDATE",
                "必须提供 project_uuid 或 candidate_index。",
            ));
        };
        inner.config.pick_index = index;
        inner.selection_confirmed = true;
        inner.state = "ready".into();
        inner.error = None;
        inner.updated_at = now();
        let name = inner.candidates[index].name.clone();
        inner.messages.push(Message::new(
            "assistant",
            format!("API 已选择《{name}》（候选 {}）。", index + 1),
            "api_select",
        ));
        Ok(snapshot_inner(&self.id, &self.created_at, &inner))
    }

    pub async fn control_configure(
        &self,
        patch: ConfigurationPatch,
    ) -> Result<Value, ControlError> {
        let mut inner = self.inner.lock().await;
        if inner.busy {
            return Err(ControlError::busy());
        }
        let mut next = inner.config.clone();
        if let Some(signature) = patch.signature_text {
            let signature: String = signature.chars().filter(|c| !c.is_control()).collect();
            if signature.trim().is_empty() || signature.chars().count() > 48 {
                return Err(ControlError::new(
                    "INVALID_CONFIGURATION",
                    "signature_text 必须为 1 到 48 个字符。",
                ));
            }
            next.signature_text = signature;
        }
        if let Some(side) = patch.preferred_side {
            if side != "top" && side != "bottom" {
                return Err(ControlError::new(
                    "INVALID_CONFIGURATION",
                    "preferred_side 仅允许 top 或 bottom。",
                ));
            }
            next.preferred_side = side;
        }
        if let Some(keep) = patch.keep_decorative {
            next.keep_decorative = keep;
        }
        inner.config = next;
        inner.updated_at = now();
        inner.messages.push(Message::new(
            "assistant",
            "API 已更新签名与丝印偏好；需调用 executions 才会生成新报告。",
            "api_configure",
        ));
        Ok(snapshot_inner(&self.id, &self.created_at, &inner))
    }

    pub async fn control_execute(self: &Arc<Self>) -> Result<Value, ControlError> {
        {
            let mut inner = self.inner.lock().await;
            if inner.busy {
                return Err(ControlError::busy());
            }
            if inner.discovery.is_none() || inner.candidates.is_empty() {
                return Err(ControlError::new("INVALID_STATE", "请先完成候选发现。"));
            }
            if !inner.selection_confirmed {
                return Err(ControlError::new(
                    "SELECTION_REQUIRED",
                    "执行前必须通过 selection 明确选择候选。",
                ));
            }
            inner.state = "running".into();
            inner.busy = true;
            inner.error = None;
            inner.report = None;
            inner.updated_at = now();
            let name = inner.candidates[inner.config.pick_index].name.clone();
            inner.messages.push(Message::new(
                "assistant",
                format!("API 已启动《{name}》的真实工程、3D 与 BOM 生成任务。"),
                "api_execute",
            ));
        }
        let session = self.clone();
        tokio::spawn(async move { session.run_execute().await });
        Ok(self.snapshot().await)
    }

    pub async fn control_reset(&self) -> Result<Value, ControlError> {
        let mut inner = self.inner.lock().await;
        if inner.busy {
            return Err(ControlError::busy());
        }
        let messages = std::mem::take(&mut inner.messages);
        let run_counter = inner.run_counter;
        *inner = Inner {
            messages,
            run_counter,
            ..Inner::default()
        };
        inner.messages.push(Message::new(
            "assistant",
            "API 已重置会话，可提交新的发现任务。",
            "api_reset",
        ));
        Ok(snapshot_inner(&self.id, &self.created_at, &inner))
    }

    pub async fn post_message(self: &Arc<Self>, text: String) -> Result<Value> {
        self.post_message_internal(text, false)
            .await
            .map_err(|error| anyhow!(error.message))
    }

    pub async fn control_message(self: &Arc<Self>, text: String) -> Result<Value, ControlError> {
        self.post_message_internal(text, true).await
    }

    async fn post_message_internal(
        self: &Arc<Self>,
        text: String,
        reject_busy: bool,
    ) -> Result<Value, ControlError> {
        let text = text.trim().to_string();
        if text.is_empty() {
            return Err(ControlError::new("INVALID_MESSAGE", "消息不能为空。"));
        }
        if text.chars().count() > 8000 {
            return Err(ControlError::new(
                "INVALID_MESSAGE",
                "单条消息不能超过 8000 个字符。",
            ));
        }
        let mut action = Action::None;
        {
            let mut inner = self.inner.lock().await;
            if inner.busy {
                if reject_busy {
                    return Err(ControlError::busy());
                }
                inner.messages.push(Message::new("user", &text, "text"));
                inner.messages.push(Message::new(
                    "assistant",
                    "当前步骤仍在执行，请等任务结束后再发送新的调整，避免并发修改同一工程。",
                    "text",
                ));
                inner.updated_at = now();
                return Ok(snapshot_inner(&self.id, &self.created_at, &inner));
            }
            inner.messages.push(Message::new("user", &text, "text"));
            let lower = text.to_lowercase();
            match lower.as_str() {
                "重新开始" | "重置" | "reset" | "/reset" | "新会话" => {
                    let messages = std::mem::take(&mut inner.messages);
                    let run_counter = inner.run_counter;
                    *inner = Inner {
                        messages,
                        run_counter,
                        ..Inner::default()
                    };
                    inner.messages.push(Message::new(
                        "assistant",
                        "会话上下文已重置。请发来新的视频链接或硬件外观描述。",
                        "text",
                    ));
                }
                "状态" | "进度" | "status" | "/status" => {
                    let content = format!(
                        "当前状态：{}｜候选 {} 个｜签名「{}」｜{}｜{}装饰丝印。",
                        inner.state,
                        inner.candidates.len(),
                        inner.config.signature_text,
                        inner.config.preferred_side,
                        if inner.config.keep_decorative {
                            "保留"
                        } else {
                            "隐藏"
                        }
                    );
                    inner
                        .messages
                        .push(Message::new("assistant", content, "text"));
                }
                "帮助" | "help" | "/help" | "怎么用" => {
                    inner
                        .messages
                        .push(Message::new("assistant", help_text(), "text"))
                }
                "开始" | "开始生成" | "执行" | "生成" | "确认生成" | "重新生成" | "重新执行"
                | "run" | "/run" => {
                    if inner.discovery.is_none() || inner.candidates.is_empty() {
                        inner.messages.push(Message::new(
                            "assistant",
                            "请先完成候选发现并选择一个方案，再开始生成。",
                            "text",
                        ));
                    } else if !inner.selection_confirmed {
                        let candidate_count = inner.candidates.len();
                        inner.messages.push(Message::new("assistant", format!("候选已准备好，但尚未确认选择。请先回复「选第 1 个」到「选第 {candidate_count} 个」。"), "text"));
                    } else {
                        inner.state = "running".into();
                        inner.busy = true;
                        inner.error = None;
                        inner.report = None;
                        let name = inner.candidates[inner.config.pick_index].name.clone();
                        inner.messages.push(Message::new("assistant", format!("开始执行《{name}》：获取 PCB 图元、分析签名位置并生成 3D 工作台和 BOM。几何预检只作参考，不阻断导出。"), "text"));
                        action = Action::Execute;
                    }
                }
                _ => {
                    if let Some(index) = parse_selection(&text) {
                        if inner.candidates.is_empty() {
                            inner.messages.push(Message::new(
                                "assistant",
                                "还没有候选方案。请先发来视频链接或外观描述。",
                                "text",
                            ));
                        } else if index >= inner.candidates.len() {
                            let candidate_count = inner.candidates.len();
                            inner.messages.push(Message::new(
                                "assistant",
                                format!("候选编号超出范围，请输入 1 到 {candidate_count}。"),
                                "text",
                            ));
                        } else {
                            inner.config.pick_index = index;
                            inner.selection_confirmed = true;
                            inner.state = "ready".into();
                            inner.error = None;
                            let chosen_name = inner.candidates[index].name.clone();
                            inner.messages.push(Message::new("assistant", format!("已选择第 {} 个方案《{chosen_name}》。可展开个性化设置修改签名，或直接回复「开始生成」。", index + 1), "text"));
                        }
                    } else if let Some(signature) = parse_signature(&text) {
                        let signature: String =
                            signature.chars().filter(|c| !c.is_control()).collect();
                        if signature.chars().count() > 48 || signature.trim().is_empty() {
                            inner.messages.push(Message::new(
                                "assistant",
                                "签名需为 1 到 48 个字符，请重新输入。",
                                "text",
                            ));
                        } else {
                            inner.config.signature_text = signature.into();
                            inner.messages.push(Message::new("assistant", "签名已更新；几何预检只作参考，不阻断导出。选定候选后回复「开始生成」。", "text"));
                        }
                    } else if is_side_command(&text) {
                        inner.config.preferred_side = if text.contains("背面")
                            || text.contains("反面")
                            || lower.contains("bottom")
                            || lower.contains("back")
                        {
                            "bottom".into()
                        } else {
                            "top".into()
                        };
                        let side_label = if inner.config.preferred_side == "bottom" {
                            "背面"
                        } else {
                            "正面"
                        };
                        inner.messages.push(Message::new(
                            "assistant",
                            format!("已设为优先{side_label}落签，实际位置以几何求解和报告为准。"),
                            "text",
                        ));
                    } else if text.contains("隐藏装饰")
                        || text.contains("关闭装饰")
                        || lower.contains("hide decorative")
                    {
                        inner.config.keep_decorative = false;
                        inner.messages.push(Message::new(
                            "assistant",
                            "已设为隐藏纯装饰丝印；功能标识与作者署名仍保留。",
                            "text",
                        ));
                    } else if text.contains("保留装饰")
                        || text.contains("恢复装饰")
                        || lower.contains("keep decorative")
                    {
                        inner.config.keep_decorative = true;
                        inner.messages.push(Message::new(
                            "assistant",
                            "已设为保留原装饰丝印。",
                            "text",
                        ));
                    } else {
                        inner.state = "discovering".into();
                        inner.busy = true;
                        inner.error = None;
                        inner.report = None;
                        inner.candidates.clear();
                        inner.discovery = None;
                        inner.selection_confirmed = false;
                        inner.config.pick_index = 0;
                        inner.messages.push(Message::new("assistant", "我先识别硬件特征并检索立创开源广场。完成后会给你候选方案，不会自动下单。", "text"));
                        action = Action::Discover(text.clone());
                    }
                }
            }
            inner.updated_at = now();
        }
        match action {
            Action::None => Ok(self.snapshot().await),
            Action::Discover(input) => {
                let session = self.clone();
                tokio::spawn(async move { session.run_discovery(input).await });
                Ok(self.snapshot().await)
            }
            Action::Execute => {
                let session = self.clone();
                tokio::spawn(async move { session.run_execute().await });
                Ok(self.snapshot().await)
            }
        }
    }

    async fn run_discovery(self: Arc<Self>, input: String) {
        let _permit = self.worker.clone().acquire_owned().await;
        let engine = self.engine.clone();
        let result = tokio::task::spawn_blocking(move || engine.discover(&input, 3)).await;
        let mut inner = self.inner.lock().await;
        match result {
            Ok(Ok(discovery)) if !discovery.search.projects.is_empty() => {
                let count = discovery.search.projects.len();
                let seed_name = discovery.seed.inferred_project_name.clone();
                let backend = discovery.seed.llm_backend.clone();
                inner.candidates = discovery.search.projects.clone();
                inner.discovery = Some(discovery);
                inner.state = "awaiting_choice".into();
                inner.messages.push(Message::new("assistant", format!("识别为「{seed_name}」，找到 {count} 个候选，推理后端：{backend}。请选择第 1 到第 {count} 个；也可以先调整签名。"), "candidates"));
            }
            Ok(Ok(_)) => set_error(
                &mut inner,
                "没有找到可复刻的开源候选，请补充外观、灯效或玩法细节。",
            ),
            Ok(Err(error)) => set_error(&mut inner, &format!("发现阶段没有完成：{error}")),
            Err(error) => set_error(&mut inner, &format!("发现任务执行失败：{error}")),
        }
        inner.busy = false;
        inner.updated_at = now();
    }

    async fn run_execute(self: Arc<Self>) {
        let _permit = self.worker.clone().acquire_owned().await;
        let (discovery, config, run_dir) = {
            let mut inner = self.inner.lock().await;
            inner.run_counter += 1;
            (
                inner.discovery.clone(),
                inner.config.clone(),
                self.output_root.join(format!(
                    "run_{:03}_{}",
                    inner.run_counter,
                    &Uuid::new_v4().simple().to_string()[..8]
                )),
            )
        };
        let Some(discovery) = discovery else {
            let mut inner = self.inner.lock().await;
            set_error(&mut inner, "会话中的候选上下文已丢失，请重新发现。");
            inner.busy = false;
            inner.updated_at = now();
            return;
        };
        let engine = self.engine.clone();
        let result =
            tokio::task::spawn_blocking(move || engine.execute(&discovery, &config, &run_dir))
                .await;
        let mut inner = self.inner.lock().await;
        match result {
            Ok(Ok(report)) => {
                let signature = report
                    .get("stage3_eda_audit")
                    .and_then(|v| v.get("signature"))
                    .cloned()
                    .unwrap_or(Value::Null);
                let actual_side = if signature.get("side").and_then(Value::as_str) == Some("bottom")
                {
                    "背面 / Bottom"
                } else {
                    "正面 / Top"
                };
                let selected = report
                    .get("stage2_oshwhub")
                    .and_then(|v| v.get("selected_project"))
                    .cloned()
                    .unwrap_or(Value::Null);
                let project_name = selected
                    .get("name")
                    .and_then(Value::as_str)
                    .unwrap_or("本地 EDA 工程");
                let mut qq = Vec::new();
                for group in selected
                    .get("qq_groups")
                    .and_then(Value::as_array)
                    .into_iter()
                    .flatten()
                {
                    if let Some(url) = group
                        .get("url")
                        .and_then(Value::as_str)
                        .filter(|v| !v.is_empty())
                    {
                        qq.push(url.to_string());
                    } else if let Some(number) = group
                        .get("number")
                        .and_then(Value::as_str)
                        .filter(|v| !v.is_empty())
                    {
                        qq.push(format!("群号 {number}"));
                    }
                }
                let qq_text = if qq.is_empty() {
                    String::new()
                } else {
                    format!("\n项目 QQ 交流群：{}", qq.join("；"))
                };
                inner.report = Some(report);
                inner.state = "completed".into();
                inner.messages.push(Message::new("assistant", format!("本轮已生成，几何预检仅供参考，不阻断导出。\n项目：{project_name}\n实际落面：{actual_side}{qq_text}\n\n右侧可打开 7 层 3D 工作台，并下载 BOM 与 JSON 报告。"), "result"));
            }
            Ok(Err(error)) => set_error(&mut inner, &format!("执行未完成：{error}")),
            Err(error) => set_error(&mut inner, &format!("执行任务失败：{error}")),
        }
        inner.busy = false;
        inner.updated_at = now();
    }

    pub async fn artifact_path(&self, kind: &str) -> Option<PathBuf> {
        let inner = self.inner.lock().await;
        let report = inner.report.as_ref()?;
        let key = match kind {
            "workbench" => "workbench_3d_html",
            "bom" => "lcsc_bom_csv",
            "report" => "report_json",
            _ => return None,
        };
        let raw = report.get("stage4_deliverables")?.get(key)?.as_str()?;
        let path = PathBuf::from(raw);
        let root = self.output_root.canonicalize().ok()?;
        let canonical = path.canonicalize().ok()?;
        if canonical.starts_with(root) && canonical.is_file() {
            Some(canonical)
        } else {
            None
        }
    }
}

fn now() -> String {
    Utc::now().to_rfc3339_opts(SecondsFormat::Millis, true)
}

fn set_error(inner: &mut Inner, message: &str) {
    inner.state = "error".into();
    inner.error = Some(message.into());
    inner
        .messages
        .push(Message::new("assistant", message, "error"));
}

fn snapshot_inner(id: &str, created_at: &str, inner: &Inner) -> Value {
    let seed: Option<&HardwareSeed> = inner.discovery.as_ref().map(|d| &d.seed);
    let search: Option<&OshwSearchResult> = inner.discovery.as_ref().map(|d| &d.search);
    let candidates: Vec<Value> = inner
        .candidates
        .iter()
        .enumerate()
        .map(project_card)
        .collect();
    let public_report = inner.report.as_ref().map(public_report);
    let artifacts = inner.report.as_ref().map(|_| {
        json!({
            "workbench_url": format!("/api/sessions/{id}/workbench"),
            "bom_url": format!("/api/sessions/{id}/bom"),
            "report_url": format!("/api/sessions/{id}/report")
        })
    });
    json!({
        "session_id": id,
        "state": inner.state,
        "busy": inner.busy,
        "selection_confirmed": inner.selection_confirmed,
        "messages": inner.messages.iter().map(Message::to_json).collect::<Vec<_>>(),
        "candidates": candidates,
        "config": {
            "signature_text": inner.config.signature_text,
            "preferred_side": inner.config.preferred_side,
            "keep_decorative": inner.config.keep_decorative,
            "pick_index": inner.config.pick_index,
            "selected_number": inner.config.pick_index + 1,
        },
        "seed": seed,
        "search": search.map(|s| json!({"fallback_mode": s.fallback_mode, "fallback_notice": s.fallback_notice, "matched_query": s.matched_query})),
        "report": public_report,
        "artifacts": artifacts,
        "error": inner.error,
        "created_at": created_at,
        "updated_at": inner.updated_at,
    })
}

fn project_card((index, project): (usize, &OshwProject)) -> Value {
    json!({
        "index": index,
        "project_uuid": project.project_uuid,
        "name": project.name,
        "author": project.author,
        "license": project.license,
        "url": project.url,
        "editor_url": project.editor_url,
        "cover_url": project.cover_url,
        "completeness_score": project.completeness_score,
        "bom_count": project.bom_count,
        "is_pro": project.is_pro,
        "eda_origin": project.eda_origin,
        "similarity_reason": project.similarity_reason,
        "extra_parts": project.extra_parts,
        "firmware_count": project.all_attachments.iter().filter(|a| a.category == "firmware").count(),
        "qq_groups": project.qq_groups,
        "qq_group_links": project.qq_groups.iter().filter(|g| !g.url.is_empty()).map(|g| &g.url).collect::<Vec<_>>(),
        "qq_group_numbers": project.qq_groups.iter().filter(|g| !g.number.is_empty()).map(|g| &g.number).collect::<Vec<_>>(),
    })
}

fn public_report(report: &Value) -> Value {
    let mut report = report.clone();
    if let Some(deliverables) = report
        .get_mut("stage4_deliverables")
        .and_then(Value::as_object_mut)
    {
        for key in [
            "run_dir",
            "workbench_3d_html",
            "lcsc_bom_csv",
            "signed_project_path",
            "report_json",
        ] {
            deliverables.remove(key);
        }
    }
    if let Some(audit) = report
        .get_mut("stage3_eda_audit")
        .and_then(Value::as_object_mut)
    {
        audit.remove("source_path");
    }
    report
}

fn parse_selection(text: &str) -> Option<usize> {
    let normalized = text
        .chars()
        .filter(|c| !c.is_whitespace())
        .collect::<String>();
    for prefix in [
        "选第",
        "选择第",
        "就用第",
        "我要第",
        "用第",
        "选",
        "选择",
        "就用",
        "我要",
        "用",
        "第",
        "",
    ] {
        let Some(with_suffix) = normalized.strip_prefix(prefix) else {
            continue;
        };
        for suffix in ["个方案", "项方案", "个", "项", "号", "方案", ""] {
            let Some(value) = with_suffix.strip_suffix(suffix) else {
                continue;
            };
            if value.is_empty() {
                continue;
            }
            let number = match value {
                "一" => 1,
                "二" => 2,
                "三" => 3,
                _ => match value.parse::<usize>() {
                    Ok(number) => number,
                    Err(_) => continue,
                },
            };
            return number.checked_sub(1);
        }
    }
    None
}

fn parse_signature(text: &str) -> Option<&str> {
    for prefix in [
        "签名文字改成",
        "签名改成",
        "签名改为",
        "签名设为",
        "签名设置为",
        "签名是",
        "签名：",
        "签名:",
        "落签改成",
        "落签设为",
        "signature",
    ] {
        if let Some(value) = text.strip_prefix(prefix) {
            return Some(value.trim_start_matches([' ', ':', '：']).trim());
        }
    }
    None
}

fn is_side_command(text: &str) -> bool {
    text.chars().count() <= 30
        && !text.contains("签名改成")
        && (text.contains("背面")
            || text.contains("反面")
            || text.contains("正面")
            || text.to_lowercase().contains("bottom")
            || text.to_lowercase().contains("top"))
}

fn help_text() -> &'static str {
    "你可以这样说：\n• 直接发链接或外观描述 → 发现候选\n•「选第 2 个」→ 确认方案\n•「签名改成 My First PCB」→ 修改签名\n•「印背面」/「印正面」\n•「隐藏装饰丝印」/「保留装饰丝印」\n•「开始生成」/「重新生成」\n•「状态」/「重新开始」\n\n几何预检只作参考，不阻断导出；QQ 群信息只在项目页真实提供时展示。"
}
