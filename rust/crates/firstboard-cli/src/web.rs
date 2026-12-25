use crate::agent::{AgentEngine, AgentSession, ConfigurationPatch, ControlError};
use anyhow::{anyhow, Result};
use axum::body::{Body, Bytes};
use axum::extract::{DefaultBodyLimit, Path, State};
use axum::http::{header, HeaderMap, HeaderValue, StatusCode};
use axum::middleware::{from_fn, Next};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, patch, post};
use axum::{Json, Router};
use serde_json::{json, Value};
use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::Arc;
use tokio::sync::{RwLock, Semaphore};
use uuid::Uuid;

#[derive(Clone)]
pub struct AppState {
    sessions: Arc<RwLock<HashMap<String, Arc<AgentSession>>>>,
    engine: Arc<dyn AgentEngine>,
    output_root: PathBuf,
    web_root: PathBuf,
    worker: Arc<Semaphore>,
    allowed_hosts: Option<Arc<HashSet<String>>>,
    api_token: Option<Arc<String>>,
}

impl AppState {
    pub fn new(
        engine: Arc<dyn AgentEngine>,
        output_root: PathBuf,
        web_root: PathBuf,
        allowed_hosts: Option<HashSet<String>>,
    ) -> Self {
        Self {
            sessions: Arc::new(RwLock::new(HashMap::new())),
            engine,
            output_root,
            web_root,
            worker: Arc::new(Semaphore::new(1)),
            allowed_hosts: allowed_hosts.map(Arc::new),
            api_token: None,
        }
    }

    pub fn with_api_token(mut self, token: Option<String>) -> Self {
        self.api_token = token.map(Arc::new);
        self
    }

    async fn create_session(&self) -> Result<Arc<AgentSession>, ApiError> {
        let id = Uuid::new_v4().simple().to_string();
        let session = AgentSession::new(
            Some(id.clone()),
            self.output_root.join(id),
            self.engine.clone(),
            self.worker.clone(),
        );
        let mut sessions = self.sessions.write().await;
        if sessions.len() >= 64 {
            let ids: Vec<String> = sessions.keys().cloned().collect();
            let mut removed = false;
            for id in ids {
                if !sessions.get(&id).expect("session listed").is_busy().await {
                    sessions.remove(&id);
                    removed = true;
                    break;
                }
            }
            if !removed {
                return Err(ApiError::coded(
                    StatusCode::SERVICE_UNAVAILABLE,
                    "SESSION_LIMIT_REACHED",
                    "当前会话均正在执行，已达到 64 个会话上限，请稍后重试。",
                ));
            }
        }
        sessions.insert(session.id.clone(), session.clone());
        Ok(session)
    }

    async fn get_session(&self, id: &str) -> Option<Arc<AgentSession>> {
        self.sessions.read().await.get(id).cloned()
    }
}

struct ApiError(StatusCode, &'static str, String);

impl ApiError {
    fn new(status: StatusCode, message: impl Into<String>) -> Self {
        Self(status, "REQUEST_ERROR", message.into())
    }
    fn coded(status: StatusCode, code: &'static str, message: impl Into<String>) -> Self {
        Self(status, code, message.into())
    }
}

impl IntoResponse for ApiError {
    fn into_response(self) -> Response {
        (
            self.0,
            Json(json!({"error": {"code": self.1, "message": self.2}})),
        )
            .into_response()
    }
}

pub fn router(state: AppState) -> Router {
    Router::new()
        .route("/api/v1/health", get(v1_health))
        .route("/api/v1/openapi.json", get(v1_openapi))
        .route("/api/v1/agents", post(v1_create_agent))
        .route("/api/v1/agents/{id}", get(v1_get_agent))
        .route("/api/v1/agents/{id}/discoveries", post(v1_discover))
        .route("/api/v1/agents/{id}/selection", post(v1_select))
        .route("/api/v1/agents/{id}/configuration", patch(v1_configure))
        .route("/api/v1/agents/{id}/executions", post(v1_execute))
        .route("/api/v1/agents/{id}/messages", post(v1_message))
        .route("/api/v1/agents/{id}/reset", post(v1_reset))
        .route("/api/v1/agents/{id}/artifacts/{kind}", get(v1_artifact))
        .route("/api/health", get(health))
        .route("/api/sessions", post(create_session))
        .route("/api/sessions/{id}", get(get_session))
        .route("/api/sessions/{id}/messages", post(post_message))
        .route("/api/sessions/{id}/workbench", get(workbench))
        .route("/api/sessions/{id}/bom", get(bom))
        .route("/api/sessions/{id}/report", get(report))
        .route("/", get(static_index))
        .route("/index.html", get(static_index))
        .route("/app.js", get(static_app_js))
        .route("/styles.css", get(static_css))
        .route("/favicon.ico", get(|| async { StatusCode::NO_CONTENT }))
        .fallback(|| async {
            ApiError::coded(
                StatusCode::NOT_FOUND,
                "API_NOT_FOUND",
                "页面或 API 不存在。",
            )
        })
        .layer(DefaultBodyLimit::max(32 * 1024))
        .layer(from_fn(map_body_limit_errors))
        .with_state(state)
}

fn v1_auth(state: &AppState, headers: &HeaderMap) -> Result<(), ApiError> {
    check_host(state, headers)?;
    if let Some(expected) = &state.api_token {
        let header_token = headers
            .get("x-firstboard-token")
            .and_then(|v| v.to_str().ok());
        let bearer_token = headers
            .get(header::AUTHORIZATION)
            .and_then(|v| v.to_str().ok())
            .and_then(|v| v.strip_prefix("Bearer "));
        let provided = header_token.or(bearer_token);
        if provided.is_none() {
            return Err(ApiError::coded(
                StatusCode::UNAUTHORIZED,
                "TOKEN_REQUIRED",
                "请提供 X-FirstBoard-Token 或 Authorization: Bearer。",
            ));
        }
        if provided != Some(expected.as_str()) {
            return Err(ApiError::coded(
                StatusCode::FORBIDDEN,
                "INVALID_TOKEN",
                "Agent API token 无效。",
            ));
        }
    }
    Ok(())
}

fn v1_mutation_auth(state: &AppState, headers: &HeaderMap) -> Result<(), ApiError> {
    v1_auth(state, headers)?;
    if let Some(origin) = headers.get(header::ORIGIN).and_then(|v| v.to_str().ok()) {
        let host = headers
            .get(header::HOST)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("");
        if origin != format!("http://{host}") {
            return Err(ApiError::coded(
                StatusCode::FORBIDDEN,
                "ORIGIN_BLOCKED",
                "v1 变更请求必须同源；服务端调用可不带 Origin。",
            ));
        }
    }
    Ok(())
}

async fn v1_session(state: &AppState, id: &str) -> Result<Arc<AgentSession>, ApiError> {
    state.get_session(id).await.ok_or_else(|| {
        ApiError::coded(
            StatusCode::NOT_FOUND,
            "AGENT_NOT_FOUND",
            "Agent 会话不存在或已被清理。",
        )
    })
}

fn v1_control_error(error: ControlError) -> ApiError {
    let status = if error.code == "AGENT_BUSY" {
        StatusCode::CONFLICT
    } else {
        StatusCode::UNPROCESSABLE_ENTITY
    };
    ApiError::coded(status, error.code, error.message)
}

fn v1_snapshot(session: &AgentSession, mut snapshot: Value) -> Value {
    let id = &session.id;
    let state = snapshot
        .get("state")
        .and_then(Value::as_str)
        .unwrap_or("idle");
    let busy = snapshot
        .get("busy")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let has_candidates = snapshot
        .get("candidates")
        .and_then(Value::as_array)
        .is_some_and(|v| !v.is_empty());
    let selected = snapshot
        .get("selection_confirmed")
        .and_then(Value::as_bool)
        .unwrap_or(false);
    let mut allowed = Vec::new();
    if !busy {
        allowed.push("discover");
        allowed.push("reset");
        if has_candidates {
            allowed.push("select");
        }
        allowed.push("configure");
        if selected {
            allowed.push("execute");
        }
    }
    if state == "completed" {
        allowed.push("artifacts");
    }
    if let Some(object) = snapshot.as_object_mut() {
        object.insert("agent_id".into(), json!(id));
        object.insert("api_version".into(), json!("v1"));
        object.insert("allowed_actions".into(), json!(allowed));
        object.insert(
            "control".into(),
            json!({
                "discover_url": format!("/api/v1/agents/{id}/discoveries"),
                "select_url": format!("/api/v1/agents/{id}/selection"),
                "configure_url": format!("/api/v1/agents/{id}/configuration"),
                "execute_url": format!("/api/v1/agents/{id}/executions"),
                "messages_url": format!("/api/v1/agents/{id}/messages"),
                "status_url": format!("/api/v1/agents/{id}"),
            }),
        );
        if object.get("report").is_some_and(|v| !v.is_null()) {
            object.insert(
                "artifacts".into(),
                json!({
                    "workbench_url": format!("/api/v1/agents/{id}/artifacts/workbench"),
                    "bom_url": format!("/api/v1/agents/{id}/artifacts/bom"),
                    "report_url": format!("/api/v1/agents/{id}/artifacts/report"),
                }),
            );
        }
    }
    snapshot
}

async fn v1_health(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    v1_auth(&state, &headers)?;
    Ok(Json(json!({
        "service": "firstboard-agent-api", "api_version": "v1", "status": "ok", "engine": "rust",
        "authentication": {"required": state.api_token.is_some(), "scheme": "X-FirstBoard-Token"},
        "capabilities": ["discover", "select", "configure", "execute", "messages", "artifacts"]
    })))
}

async fn v1_openapi(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    v1_auth(&state, &headers)?;
    let path = state
        .web_root
        .parent()
        .unwrap_or(&state.web_root)
        .join("api/openapi.json");
    let body = tokio::fs::read(path).await.map_err(|_| {
        ApiError::coded(
            StatusCode::NOT_FOUND,
            "OPENAPI_NOT_FOUND",
            "OpenAPI 文档尚未生成。",
        )
    })?;
    let mut response = Response::new(Body::from(body));
    response.headers_mut().insert(
        header::CONTENT_TYPE,
        HeaderValue::from_static("application/json; charset=utf-8"),
    );
    response
        .headers_mut()
        .insert("cache-control", HeaderValue::from_static("no-store"));
    Ok(response)
}

async fn v1_create_agent(
    State(state): State<AppState>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<impl IntoResponse, ApiError> {
    v1_mutation_auth(&state, &headers)?;
    let body = parse_json_object(&headers, &body)?;
    reject_unknown_fields(&body, &[])?;
    let session = state.create_session().await?;
    let snapshot = v1_snapshot(&session, session.snapshot().await);
    Ok((StatusCode::CREATED, Json(snapshot)))
}

async fn v1_get_agent(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    v1_auth(&state, &headers)?;
    let session = v1_session(&state, &id).await?;
    Ok(Json(v1_snapshot(&session, session.snapshot().await)))
}

async fn v1_discover(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<impl IntoResponse, ApiError> {
    v1_mutation_auth(&state, &headers)?;
    let body = parse_json_object(&headers, &body)?;
    reject_unknown_fields(&body, &["input"])?;
    let input = body.get("input").and_then(Value::as_str).ok_or_else(|| {
        ApiError::coded(
            StatusCode::UNPROCESSABLE_ENTITY,
            "INVALID_INPUT",
            "input 必须是非空字符串。",
        )
    })?;
    let session = v1_session(&state, &id).await?;
    let snapshot = session
        .control_discover(input.into())
        .await
        .map_err(v1_control_error)?;
    Ok((StatusCode::ACCEPTED, Json(v1_snapshot(&session, snapshot))))
}

async fn v1_select(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    v1_mutation_auth(&state, &headers)?;
    let body = parse_json_object(&headers, &body)?;
    reject_unknown_fields(&body, &["project_uuid", "candidate_index"])?;
    if body.get("project_uuid").is_some() && body.get("candidate_index").is_some() {
        return Err(ApiError::coded(
            StatusCode::UNPROCESSABLE_ENTITY,
            "INVALID_CANDIDATE",
            "project_uuid 与 candidate_index 只能提供一个。",
        ));
    }
    let uuid = body.get("project_uuid").and_then(Value::as_str);
    let index = body
        .get("candidate_index")
        .and_then(Value::as_u64)
        .map(|v| v as usize);
    let session = v1_session(&state, &id).await?;
    let snapshot = session
        .control_select(uuid, index)
        .await
        .map_err(v1_control_error)?;
    Ok(Json(v1_snapshot(&session, snapshot)))
}

async fn v1_configure(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    v1_mutation_auth(&state, &headers)?;
    let body = parse_json_object(&headers, &body)?;
    reject_unknown_fields(
        &body,
        &["signature_text", "preferred_side", "keep_decorative"],
    )?;
    let signature = body
        .get("signature_text")
        .map(|v| {
            v.as_str().map(str::to_string).ok_or_else(|| {
                ApiError::coded(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "INVALID_CONFIGURATION",
                    "signature_text 必须是字符串。",
                )
            })
        })
        .transpose()?;
    let side = body
        .get("preferred_side")
        .map(|v| {
            v.as_str().map(str::to_string).ok_or_else(|| {
                ApiError::coded(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "INVALID_CONFIGURATION",
                    "preferred_side 必须是字符串。",
                )
            })
        })
        .transpose()?;
    let keep = body
        .get("keep_decorative")
        .map(|v| {
            v.as_bool().ok_or_else(|| {
                ApiError::coded(
                    StatusCode::UNPROCESSABLE_ENTITY,
                    "INVALID_CONFIGURATION",
                    "keep_decorative 必须是布尔值。",
                )
            })
        })
        .transpose()?;
    if signature.is_none() && side.is_none() && keep.is_none() {
        return Err(ApiError::coded(
            StatusCode::UNPROCESSABLE_ENTITY,
            "INVALID_CONFIGURATION",
            "至少提供一个可配置字段。",
        ));
    }
    let session = v1_session(&state, &id).await?;
    let snapshot = session
        .control_configure(ConfigurationPatch {
            signature_text: signature,
            preferred_side: side,
            keep_decorative: keep,
        })
        .await
        .map_err(v1_control_error)?;
    Ok(Json(v1_snapshot(&session, snapshot)))
}

async fn v1_execute(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<impl IntoResponse, ApiError> {
    v1_mutation_auth(&state, &headers)?;
    let body = parse_json_object(&headers, &body)?;
    reject_unknown_fields(&body, &[])?;
    let session = v1_session(&state, &id).await?;
    let snapshot = session.control_execute().await.map_err(v1_control_error)?;
    Ok((StatusCode::ACCEPTED, Json(v1_snapshot(&session, snapshot))))
}

async fn v1_message(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<impl IntoResponse, ApiError> {
    v1_mutation_auth(&state, &headers)?;
    let body = parse_json_object(&headers, &body)?;
    reject_unknown_fields(&body, &["message"])?;
    let message = body.get("message").and_then(Value::as_str).ok_or_else(|| {
        ApiError::coded(
            StatusCode::UNPROCESSABLE_ENTITY,
            "INVALID_MESSAGE",
            "message 必须是字符串。",
        )
    })?;
    let session = v1_session(&state, &id).await?;
    let snapshot = session
        .control_message(message.into())
        .await
        .map_err(v1_control_error)?;
    Ok((StatusCode::ACCEPTED, Json(v1_snapshot(&session, snapshot))))
}

async fn v1_reset(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<Json<Value>, ApiError> {
    v1_mutation_auth(&state, &headers)?;
    let body = parse_json_object(&headers, &body)?;
    reject_unknown_fields(&body, &[])?;
    let session = v1_session(&state, &id).await?;
    let snapshot = session.control_reset().await.map_err(v1_control_error)?;
    Ok(Json(v1_snapshot(&session, snapshot)))
}

async fn v1_artifact(
    State(state): State<AppState>,
    Path((id, kind)): Path<(String, String)>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    v1_auth(&state, &headers)?;
    if !matches!(kind.as_str(), "workbench" | "bom" | "report") {
        return Err(ApiError::coded(
            StatusCode::NOT_FOUND,
            "ARTIFACT_NOT_FOUND",
            "kind 仅允许 workbench、bom 或 report。",
        ));
    }
    let session = v1_session(&state, &id).await?;
    artifact_response(session, &kind).await
}

async fn health(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    check_request(&state, &headers, false)?;
    Ok(Json(
        json!({"service": "firstboard-web-agent", "status": "ok", "version": env!("CARGO_PKG_VERSION"), "sessions": state.sessions.read().await.len(), "worker_count": 1, "engine": "rust"}),
    ))
}

async fn create_session(
    State(state): State<AppState>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<impl IntoResponse, ApiError> {
    check_request(&state, &headers, true)?;
    let body = parse_json_object(&headers, &body)?;
    reject_unknown_fields(&body, &[])?;
    let session = state.create_session().await?;
    Ok((StatusCode::CREATED, Json(session.snapshot().await)))
}

async fn get_session(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Json<Value>, ApiError> {
    check_request(&state, &headers, false)?;
    let session = state.get_session(&id).await.ok_or_else(|| {
        ApiError::coded(
            StatusCode::NOT_FOUND,
            "SESSION_NOT_FOUND",
            "会话不存在或已被清理。",
        )
    })?;
    Ok(Json(session.snapshot().await))
}

async fn post_message(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
    body: Bytes,
) -> Result<impl IntoResponse, ApiError> {
    check_request(&state, &headers, true)?;
    let body = parse_json_object(&headers, &body)?;
    let session = state.get_session(&id).await.ok_or_else(|| {
        ApiError::coded(
            StatusCode::NOT_FOUND,
            "SESSION_NOT_FOUND",
            "会话不存在或已被清理。",
        )
    })?;
    let message = body.get("message").and_then(Value::as_str).ok_or_else(|| {
        ApiError::coded(
            StatusCode::UNPROCESSABLE_ENTITY,
            "INVALID_MESSAGE",
            "message 必须是字符串。",
        )
    })?;
    let snapshot = session.post_message(message.into()).await.map_err(|e| {
        ApiError::coded(
            StatusCode::UNPROCESSABLE_ENTITY,
            "INVALID_MESSAGE",
            e.to_string(),
        )
    })?;
    Ok((StatusCode::ACCEPTED, Json(snapshot)))
}

async fn workbench(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    artifact(state, id, "workbench", headers).await
}

async fn bom(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    artifact(state, id, "bom", headers).await
}

async fn report(
    State(state): State<AppState>,
    Path(id): Path<String>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    artifact(state, id, "report", headers).await
}

async fn artifact(
    state: AppState,
    id: String,
    kind: &str,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    check_request(&state, &headers, false)?;
    let session = state.get_session(&id).await.ok_or_else(|| {
        ApiError::coded(StatusCode::NOT_FOUND, "SESSION_NOT_FOUND", "会话不存在。")
    })?;
    artifact_response(session, kind).await
}

fn safe_disposition(path: &std::path::Path, inline: bool) -> String {
    let original = path.file_name().unwrap_or_default().to_string_lossy();
    let sanitized: String = original
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || matches!(c, '.' | '_' | '-') {
                c
            } else {
                '_'
            }
        })
        .collect();
    let action = if inline { "inline" } else { "attachment" };
    format!("{action}; filename=\"firstboard_{sanitized}\"")
}

async fn artifact_response(session: Arc<AgentSession>, kind: &str) -> Result<Response, ApiError> {
    let path = session.artifact_path(kind).await.ok_or_else(|| {
        ApiError::coded(
            StatusCode::NOT_FOUND,
            "ARTIFACT_NOT_READY",
            "产物尚未生成或不在当前会话白名单内。",
        )
    })?;
    let bytes = tokio::fs::read(&path)
        .await
        .map_err(|e| ApiError::new(StatusCode::INTERNAL_SERVER_ERROR, e.to_string()))?;
    let (content_type, disposition) = match kind {
        "workbench" => ("text/html; charset=utf-8", safe_disposition(&path, true)),
        "bom" => ("text/csv; charset=utf-8", safe_disposition(&path, false)),
        _ => (
            "application/json; charset=utf-8",
            safe_disposition(&path, false),
        ),
    };
    let mut response = Response::new(Body::from(bytes));
    response
        .headers_mut()
        .insert(header::CONTENT_TYPE, HeaderValue::from_static(content_type));
    response.headers_mut().insert(
        header::CONTENT_DISPOSITION,
        HeaderValue::from_str(&disposition)
            .unwrap_or_else(|_| HeaderValue::from_static("attachment")),
    );
    response.headers_mut().insert(
        "x-content-type-options",
        HeaderValue::from_static("nosniff"),
    );
    response
        .headers_mut()
        .insert("cache-control", HeaderValue::from_static("no-store"));
    if kind == "workbench" {
        response.headers_mut().insert("content-security-policy", HeaderValue::from_static("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: https:; connect-src 'none'; font-src data:; object-src 'none'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"));
    }
    Ok(response)
}

async fn static_index(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    static_file(state, "index.html", "text/html; charset=utf-8", headers).await
}

async fn static_app_js(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    static_file(state, "app.js", "text/javascript; charset=utf-8", headers).await
}

async fn static_css(
    State(state): State<AppState>,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    static_file(state, "styles.css", "text/css; charset=utf-8", headers).await
}

async fn static_file(
    state: AppState,
    name: &str,
    content_type: &'static str,
    headers: HeaderMap,
) -> Result<Response, ApiError> {
    check_host(&state, &headers)?;
    let bytes = tokio::fs::read(state.web_root.join(name))
        .await
        .map_err(|_| ApiError::new(StatusCode::NOT_FOUND, "静态资源不存在。"))?;
    let mut response = Response::new(Body::from(bytes));
    response
        .headers_mut()
        .insert(header::CONTENT_TYPE, HeaderValue::from_static(content_type));
    response.headers_mut().insert("content-security-policy", HeaderValue::from_static("default-src 'self'; img-src 'self' https: data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'self'"));
    response.headers_mut().insert(
        "x-content-type-options",
        HeaderValue::from_static("nosniff"),
    );
    response
        .headers_mut()
        .insert("cache-control", HeaderValue::from_static("no-store"));
    Ok(response)
}

async fn map_body_limit_errors(request: axum::http::Request<Body>, next: Next) -> Response {
    let response = next.run(request).await;
    if response.status() == StatusCode::PAYLOAD_TOO_LARGE {
        let is_json = response
            .headers()
            .get(header::CONTENT_TYPE)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("")
            .starts_with("application/json");
        if !is_json {
            return ApiError::coded(
                StatusCode::PAYLOAD_TOO_LARGE,
                "BODY_TOO_LARGE",
                "JSON 请求体不能超过 32 KiB。",
            )
            .into_response();
        }
    }
    response
}

fn reject_unknown_fields(body: &Value, allowed: &[&str]) -> Result<(), ApiError> {
    if let Some(key) = body
        .as_object()
        .and_then(|object| object.keys().find(|key| !allowed.contains(&key.as_str())))
    {
        return Err(ApiError::coded(
            StatusCode::UNPROCESSABLE_ENTITY,
            "UNKNOWN_FIELD",
            format!("请求包含未知字段：{key}"),
        ));
    }
    Ok(())
}

fn parse_json_object(headers: &HeaderMap, body: &Bytes) -> Result<Value, ApiError> {
    let content_type = headers
        .get(header::CONTENT_TYPE)
        .and_then(|v| v.to_str().ok())
        .unwrap_or("");
    if content_type.split(';').next().map(str::trim) != Some("application/json") {
        return Err(ApiError::coded(
            StatusCode::BAD_REQUEST,
            "INVALID_JSON",
            "Content-Type 必须为 application/json。",
        ));
    }
    if body.is_empty() {
        return Err(ApiError::coded(
            StatusCode::BAD_REQUEST,
            "INVALID_JSON",
            "请求体不能为空。",
        ));
    }
    if body.len() > 32 * 1024 {
        return Err(ApiError::coded(
            StatusCode::PAYLOAD_TOO_LARGE,
            "BODY_TOO_LARGE",
            "JSON 请求体不能超过 32 KiB。",
        ));
    }
    let value: Value = serde_json::from_slice(body).map_err(|error| {
        ApiError::coded(
            StatusCode::BAD_REQUEST,
            "INVALID_JSON",
            format!("JSON 格式错误：{error}"),
        )
    })?;
    if !value.is_object() {
        return Err(ApiError::coded(
            StatusCode::BAD_REQUEST,
            "INVALID_JSON",
            "JSON 顶层必须是对象。",
        ));
    }
    Ok(value)
}

fn check_request(
    state: &AppState,
    headers: &HeaderMap,
    client_required: bool,
) -> Result<(), ApiError> {
    check_host(state, headers)?;
    if let Some(expected) = &state.api_token {
        let provided = headers
            .get("x-firstboard-token")
            .and_then(|v| v.to_str().ok())
            .or_else(|| {
                headers
                    .get(header::AUTHORIZATION)
                    .and_then(|v| v.to_str().ok())
                    .and_then(|v| v.strip_prefix("Bearer "))
            });
        if provided != Some(expected.as_str()) {
            return Err(ApiError::coded(
                StatusCode::FORBIDDEN,
                "TOKEN_REQUIRED",
                "远程访问需要有效的 X-FirstBoard-Token。",
            ));
        }
    }
    if client_required {
        if headers
            .get("x-firstboard-client")
            .and_then(|v| v.to_str().ok())
            != Some("web")
        {
            return Err(ApiError::coded(
                StatusCode::FORBIDDEN,
                "CLIENT_HEADER_REQUIRED",
                "缺少 FirstBoard 客户端校验头。",
            ));
        }
        if let Some(origin) = headers.get(header::ORIGIN).and_then(|v| v.to_str().ok()) {
            let host = headers
                .get(header::HOST)
                .and_then(|v| v.to_str().ok())
                .unwrap_or("");
            let expected = format!("http://{host}");
            if origin != expected {
                return Err(ApiError::coded(
                    StatusCode::FORBIDDEN,
                    "ORIGIN_BLOCKED",
                    "仅接受来自 FirstBoard 本地页面的请求。",
                ));
            }
        }
    }
    Ok(())
}

fn check_host(state: &AppState, headers: &HeaderMap) -> Result<(), ApiError> {
    if let Some(allowed) = &state.allowed_hosts {
        let host = headers
            .get(header::HOST)
            .and_then(|v| v.to_str().ok())
            .unwrap_or("");
        let hostname = if host.starts_with('[') {
            host.split(']')
                .next()
                .unwrap_or("")
                .trim_start_matches('[')
                .to_lowercase()
        } else {
            host.split(':').next().unwrap_or("").to_lowercase()
        };
        if !allowed.contains(&hostname) {
            return Err(ApiError::coded(
                StatusCode::FORBIDDEN,
                "HOST_BLOCKED",
                "Host 校验失败，请使用启动命令输出的本地地址。",
            ));
        }
    }
    Ok(())
}

pub async fn serve_web(
    host: String,
    port: u16,
    open_browser: bool,
    allow_remote: bool,
    engine: Arc<dyn AgentEngine>,
    project_root: PathBuf,
) -> Result<()> {
    let loopback = matches!(host.as_str(), "127.0.0.1" | "localhost" | "::1");
    if !loopback && !allow_remote {
        return Err(anyhow!("非回环监听必须显式设置 --allow-remote。"));
    }
    let allowed_hosts = if loopback {
        Some(HashSet::from([
            "127.0.0.1".into(),
            "localhost".into(),
            "::1".into(),
        ]))
    } else if host == "0.0.0.0" {
        None
    } else {
        Some(HashSet::from([host.to_lowercase()]))
    };
    let state = AppState::new(
        engine,
        project_root.join("output/rust/web_sessions"),
        project_root.join("web"),
        allowed_hosts,
    )
    .with_api_token(match std::env::var("FIRSTBOARD_API_TOKEN") {
        Ok(token) if !token.trim().is_empty() => Some(token),
        _ if !loopback => Some(Uuid::new_v4().simple().to_string()),
        _ => None,
    });
    let listener = tokio::net::TcpListener::bind((host.as_str(), port)).await?;
    let actual = listener.local_addr()?;
    let display_host = if actual.ip().is_unspecified() {
        "127.0.0.1".into()
    } else if actual.ip().is_ipv6() {
        format!("[{}]", actual.ip())
    } else {
        actual.ip().to_string()
    };
    let mut url = format!("http://{display_host}:{}", actual.port());
    if let Some(token) = &state.api_token {
        url = format!("{url}/?token={token}");
    }
    println!("FirstBoard Rust Web Agent 已启动：{url}");
    println!("默认仅本机访问；不会自动下单。按 Ctrl+C 停止。");
    if open_browser {
        let url = url.clone();
        tokio::spawn(async move {
            tokio::time::sleep(std::time::Duration::from_millis(350)).await;
            #[cfg(target_os = "windows")]
            let _ = std::process::Command::new("cmd")
                .args(["/c", "start", "", &url])
                .spawn();
            #[cfg(not(target_os = "windows"))]
            let _ = std::process::Command::new("xdg-open").arg(&url).spawn();
        });
    }
    axum::serve(listener, router(state)).await?;
    Ok(())
}
