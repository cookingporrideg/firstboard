use anyhow::Result;
use axum::Router;
use firstboard_cli::agent::AgentEngine;
use firstboard_cli::web::{router, AppState};
use firstboard_core::Discovery;
use serde_json::Value;
use std::collections::HashSet;
use std::path::PathBuf;
use std::sync::Arc;
use tower::ServiceExt;

struct NoopEngine;
impl AgentEngine for NoopEngine {
    fn discover(&self, _input: &str, _limit: usize) -> Result<Discovery> {
        unreachable!("not used by HTTP contract tests")
    }
    fn execute(
        &self,
        _discovery: &Discovery,
        _config: &firstboard_cli::AgentConfig,
        _output_dir: &std::path::Path,
    ) -> Result<Value> {
        unreachable!("not used by HTTP contract tests")
    }
}

fn app() -> Router {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let state = AppState::new(
        Arc::new(NoopEngine),
        std::env::temp_dir().join("firstboard-web-test"),
        root.join("web"),
        Some(HashSet::from(["127.0.0.1".into(), "localhost".into()])),
    );
    router(state)
}

async fn body_json(response: axum::response::Response) -> Value {
    let bytes = http_body_util::BodyExt::collect(response.into_body())
        .await
        .unwrap()
        .to_bytes();
    serde_json::from_slice(&bytes).unwrap()
}

#[tokio::test]
async fn health_session_messages_and_security_headers() {
    let app = app();
    let response = app
        .clone()
        .oneshot(
            axum::http::Request::builder()
                .uri("/api/health")
                .header("Host", "127.0.0.1")
                .body(axum::body::Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), 200);
    let health = body_json(response).await;
    assert_eq!(health["service"], "firstboard-web-agent");
    assert_eq!(health["engine"], "rust");

    let create = || {
        axum::http::Request::builder()
            .method("POST")
            .uri("/api/sessions")
            .header("Host", "127.0.0.1")
            .header("Content-Type", "application/json")
            .body(axum::body::Body::from("{}"))
            .unwrap()
    };
    let response = app.clone().oneshot(create()).await.unwrap();
    assert_eq!(response.status(), 403, "custom client header is required");
    assert_eq!(
        body_json(response).await["error"]["code"],
        "CLIENT_HEADER_REQUIRED"
    );
    let request = axum::http::Request::builder()
        .method("POST")
        .uri("/api/sessions")
        .header("Host", "127.0.0.1")
        .header("Content-Type", "application/json")
        .header("Origin", "https://evil.example")
        .header("X-FirstBoard-Client", "web")
        .body(axum::body::Body::from("{}"))
        .unwrap();
    let response = app.clone().oneshot(request).await.unwrap();
    assert_eq!(response.status(), 403);
    assert_eq!(body_json(response).await["error"]["code"], "ORIGIN_BLOCKED");

    let request = axum::http::Request::builder()
        .method("POST")
        .uri("/api/sessions")
        .header("Host", "127.0.0.1")
        .header("Content-Type", "application/json")
        .header("X-FirstBoard-Client", "web")
        .body(axum::body::Body::from("{}"))
        .unwrap();
    let response = app.clone().oneshot(request).await.unwrap();
    assert_eq!(response.status(), 201);
    let created = body_json(response).await;
    let id = created["session_id"].as_str().unwrap();
    assert!(created["created_at"].is_string());

    let request = axum::http::Request::builder()
        .method("POST")
        .uri(format!("/api/sessions/{id}/messages"))
        .header("Host", "127.0.0.1")
        .header("Content-Type", "application/json")
        .header("X-FirstBoard-Client", "web")
        .body(axum::body::Body::from("{\"message\":\"状态\"}"))
        .unwrap();
    let response = app.clone().oneshot(request).await.unwrap();
    assert_eq!(response.status(), 202);
    let snapshot = body_json(response).await;
    assert_eq!(
        snapshot["messages"].as_array().unwrap().last().unwrap()["role"],
        "assistant"
    );

    let invalid = axum::http::Request::builder()
        .method("POST")
        .uri(format!("/api/sessions/{id}/messages"))
        .header("Host", "127.0.0.1")
        .header("Content-Type", "application/json")
        .header("X-FirstBoard-Client", "web")
        .body(axum::body::Body::from("{\"message\":123}"))
        .unwrap();
    let response = app.clone().oneshot(invalid).await.unwrap();
    assert_eq!(response.status(), 422);
    assert_eq!(
        body_json(response).await["error"]["code"],
        "INVALID_MESSAGE"
    );

    let response = app
        .clone()
        .oneshot(
            axum::http::Request::builder()
                .uri("/")
                .header("Host", "127.0.0.1")
                .body(axum::body::Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), 200);
    assert!(response.headers().contains_key("content-security-policy"));

    let bad = axum::http::Request::builder()
        .method("POST")
        .uri("/api/sessions")
        .header("Host", "127.0.0.1")
        .header("Content-Type", "application/json")
        .header("X-FirstBoard-Client", "web")
        .body(axum::body::Body::from("{bad"))
        .unwrap();
    let response = app.clone().oneshot(bad).await.unwrap();
    assert_eq!(response.status(), 400);
    assert_eq!(body_json(response).await["error"]["code"], "INVALID_JSON");

    let large = axum::http::Request::builder()
        .method("POST")
        .uri("/api/sessions")
        .header("Host", "127.0.0.1")
        .header("Content-Type", "application/json")
        .header("X-FirstBoard-Client", "web")
        .body(axum::body::Body::from(vec![b'x'; 33 * 1024]))
        .unwrap();
    let response = app.clone().oneshot(large).await.unwrap();
    assert_eq!(response.status(), 413);
    assert_eq!(body_json(response).await["error"]["code"], "BODY_TOO_LARGE");
}

#[tokio::test]
async fn remote_mode_requires_random_token_but_static_page_stays_loadable() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let state = AppState::new(
        Arc::new(NoopEngine),
        std::env::temp_dir().join("firstboard-web-token-test"),
        root.join("web"),
        Some(HashSet::from(["127.0.0.1".into()])),
    )
    .with_api_token(Some("test-random-token".into()));
    let app = router(state);
    let response = app
        .clone()
        .oneshot(
            axum::http::Request::builder()
                .uri("/api/health")
                .header("Host", "127.0.0.1")
                .body(axum::body::Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), 403);
    assert_eq!(body_json(response).await["error"]["code"], "TOKEN_REQUIRED");
    let response = app
        .clone()
        .oneshot(
            axum::http::Request::builder()
                .uri("/api/health")
                .header("Host", "127.0.0.1")
                .header("X-FirstBoard-Token", "test-random-token")
                .body(axum::body::Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), 200);
    let response = app
        .clone()
        .oneshot(
            axum::http::Request::builder()
                .uri("/")
                .header("Host", "127.0.0.1")
                .body(axum::body::Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), 200);
}
