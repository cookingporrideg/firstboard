use anyhow::Result;
use axum::body::Body;
use axum::http::{Request, StatusCode};
use firstboard_cli::agent::{AgentConfig, AgentEngine};
use firstboard_cli::web::{router, AppState};
use firstboard_core::{Discovery, HardwareSeed, OshwProject, OshwSearchResult};
use http_body_util::BodyExt;
use serde_json::{json, Value};
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Arc;
use tower::ServiceExt;

struct ApiMockEngine;
impl AgentEngine for ApiMockEngine {
    fn discover(&self, _input: &str, _limit: usize) -> Result<Discovery> {
        std::thread::sleep(std::time::Duration::from_millis(40));
        let projects = (0..2)
            .map(|idx| OshwProject {
                project_uuid: format!("project-{idx}"),
                name: format!("API 测试板 {idx}"),
                url: format!("https://oshwhub.com/example/{idx}"),
                ..Default::default()
            })
            .collect();
        Ok(Discovery {
            seed: HardwareSeed {
                raw_input: "透明小电视".into(),
                inferred_project_name: "HoloCubic".into(),
                llm_backend: "api-mock".into(),
                ..Default::default()
            },
            search: OshwSearchResult {
                projects,
                matched_query: "HoloCubic".into(),
                ..Default::default()
            },
        })
    }

    fn execute(
        &self,
        discovery: &Discovery,
        config: &AgentConfig,
        output_dir: &Path,
    ) -> Result<Value> {
        fs::create_dir_all(output_dir)?;
        let html = output_dir.join("工作台.html");
        let bom = output_dir.join("BOM_测试板.csv");
        let report_path = output_dir.join("报告.json");
        fs::write(&html, "<html>API workbench</html>")?;
        fs::write(&bom, "Comment,Designator\n")?;
        let report = json!({
            "stage2_oshwhub": {"selected_project": discovery.search.projects[config.pick_index]},
            "stage3_eda_audit": {"signature": {"text": config.signature_text, "side": config.preferred_side, "drc_passed": true}},
            "stage4_deliverables": {"workbench_3d_html": html, "lcsc_bom_csv": bom, "report_json": report_path}
        });
        fs::write(&report_path, serde_json::to_vec(&report)?)?;
        Ok(report)
    }
}

fn app() -> (axum::Router, tempfile::TempDir) {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let temp = tempfile::tempdir().unwrap();
    let state = AppState::new(
        Arc::new(ApiMockEngine),
        temp.path().to_path_buf(),
        root.join("web"),
        Some(HashSet::from(["127.0.0.1".into()])),
    );
    (router(state), temp)
}

async fn request(app: &axum::Router, method: &str, uri: &str, body: Value) -> (StatusCode, Value) {
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .method(method)
                .uri(uri)
                .header("Host", "127.0.0.1")
                .header("Content-Type", "application/json")
                .body(Body::from(serde_json::to_vec(&body).unwrap()))
                .unwrap(),
        )
        .await
        .unwrap();
    let status = response.status();
    let bytes = response.into_body().collect().await.unwrap().to_bytes();
    (status, serde_json::from_slice(&bytes).unwrap())
}

async fn wait_done(app: &axum::Router, id: &str) -> Value {
    for _ in 0..100 {
        let (_, snapshot) = request(app, "GET", &format!("/api/v1/agents/{id}"), json!({})).await;
        if !snapshot["busy"].as_bool().unwrap_or(true) {
            return snapshot;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    panic!("API agent did not finish");
}

#[tokio::test]
async fn structured_v1_api_controls_full_agent_lifecycle() {
    let (app, _temp) = app();
    let (status, health) = request(&app, "GET", "/api/v1/health", json!({})).await;
    assert_eq!(status, 200);
    assert_eq!(health["service"], "firstboard-agent-api");
    let (status, unknown) = request(&app, "POST", "/api/v1/agents", json!({"unexpected":1})).await;
    assert_eq!(status, 422);
    assert_eq!(unknown["error"]["code"], "UNKNOWN_FIELD");
    let (status, created) = request(&app, "POST", "/api/v1/agents", json!({})).await;
    assert_eq!(status, StatusCode::CREATED);
    let id = created["agent_id"].as_str().unwrap();
    assert!(created["control"]["execute_url"]
        .as_str()
        .unwrap()
        .contains(id));

    let (status, error) = request(
        &app,
        "POST",
        &format!("/api/v1/agents/{id}/executions"),
        json!({}),
    )
    .await;
    assert_eq!(status, 422);
    assert_eq!(error["error"]["code"], "INVALID_STATE");
    let (status, _) = request(
        &app,
        "POST",
        &format!("/api/v1/agents/{id}/discoveries"),
        json!({"input":"ESP32 透明小电视"}),
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED);
    let (status, busy) = request(
        &app,
        "POST",
        &format!("/api/v1/agents/{id}/discoveries"),
        json!({"input":"另一个任务"}),
    )
    .await;
    assert_eq!(status, StatusCode::CONFLICT);
    assert_eq!(busy["error"]["code"], "AGENT_BUSY");
    let message_path = format!("/api/v1/agents/{id}/messages");
    let (message_a, message_b) = tokio::join!(
        request(&app, "POST", &message_path, json!({"message":"状态"})),
        request(&app, "POST", &message_path, json!({"message":"帮助"}))
    );
    assert_eq!(message_a.0, StatusCode::CONFLICT);
    assert_eq!(message_b.0, StatusCode::CONFLICT);
    assert_eq!(message_a.1["error"]["code"], "AGENT_BUSY");
    assert_eq!(message_b.1["error"]["code"], "AGENT_BUSY");
    let found = wait_done(&app, id).await;
    assert_eq!(found["state"], "awaiting_choice");
    assert!(found["allowed_actions"]
        .as_array()
        .unwrap()
        .contains(&json!("select")));

    let (status, error) = request(
        &app,
        "POST",
        &format!("/api/v1/agents/{id}/executions"),
        json!({}),
    )
    .await;
    assert_eq!(status, 422);
    assert_eq!(error["error"]["code"], "SELECTION_REQUIRED");
    let (status, _) = request(
        &app,
        "PATCH",
        &format!("/api/v1/agents/{id}/configuration"),
        json!({"signature_text":"不应部分写入","preferred_side":"invalid"}),
    )
    .await;
    assert_eq!(status, 422);
    let (_, unchanged) = request(&app, "GET", &format!("/api/v1/agents/{id}"), json!({})).await;
    assert_eq!(unchanged["config"]["signature_text"], "FirstBoard @小林");
    let (status, selected) = request(
        &app,
        "POST",
        &format!("/api/v1/agents/{id}/selection"),
        json!({"project_uuid":"project-1"}),
    )
    .await;
    assert_eq!(status, 200);
    assert_eq!(selected["config"]["pick_index"], 1);
    let (status, configured) = request(&app, "PATCH", &format!("/api/v1/agents/{id}/configuration"), json!({"signature_text":"API @FirstBoard","preferred_side":"bottom","keep_decorative":false})).await;
    assert_eq!(status, 200);
    assert_eq!(configured["config"]["signature_text"], "API @FirstBoard");
    let (status, _) = request(
        &app,
        "POST",
        &format!("/api/v1/agents/{id}/executions"),
        json!({}),
    )
    .await;
    assert_eq!(status, StatusCode::ACCEPTED);
    let completed = wait_done(&app, id).await;
    assert_eq!(completed["state"], "completed");
    assert!(completed["allowed_actions"]
        .as_array()
        .unwrap()
        .contains(&json!("artifacts")));
    assert_eq!(
        completed["artifacts"]["report_url"],
        format!("/api/v1/agents/{id}/artifacts/report")
    );

    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri(format!("/api/v1/agents/{id}/artifacts/report"))
                .header("Host", "127.0.0.1")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), 200);
    let disposition = response
        .headers()
        .get("content-disposition")
        .unwrap()
        .to_str()
        .unwrap();
    assert!(disposition.is_ascii());
    assert!(disposition.contains("attachment"));
    let (status, reset) = request(
        &app,
        "POST",
        &format!("/api/v1/agents/{id}/reset"),
        json!({}),
    )
    .await;
    assert_eq!(status, 200);
    assert_eq!(reset["state"], "idle");
    assert_eq!(reset["selection_confirmed"], false);
}

#[tokio::test]
async fn v1_token_authentication_supports_header_and_bearer() {
    let root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let temp = tempfile::tempdir().unwrap();
    let state = AppState::new(
        Arc::new(ApiMockEngine),
        temp.path().to_path_buf(),
        root.join("web"),
        Some(HashSet::from(["127.0.0.1".into()])),
    )
    .with_api_token(Some("secret-test-token".into()));
    let app = router(state);
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/api/v1/health")
                .header("Host", "127.0.0.1")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::UNAUTHORIZED);
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/api/v1/health")
                .header("Host", "127.0.0.1")
                .header("X-FirstBoard-Token", "wrong")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::FORBIDDEN);
    let response = app
        .clone()
        .oneshot(
            Request::builder()
                .uri("/api/v1/health")
                .header("Host", "127.0.0.1")
                .header("Authorization", "Bearer secret-test-token")
                .body(Body::empty())
                .unwrap(),
        )
        .await
        .unwrap();
    assert_eq!(response.status(), StatusCode::OK);
}

#[tokio::test]
async fn v1_rejects_unknown_fields_for_every_mutation() {
    let (app, _temp) = app();
    let (_, created) = request(&app, "POST", "/api/v1/agents", json!({})).await;
    let id = created["agent_id"].as_str().unwrap();
    let cases = [
        ("discoveries", json!({"input":"x","unexpected":1})),
        ("selection", json!({"candidate_index":0,"unexpected":1})),
        (
            "configuration",
            json!({"signature_text":"x","unexpected":1}),
        ),
        ("executions", json!({"unexpected":1})),
        ("messages", json!({"message":"状态","unexpected":1})),
        ("reset", json!({"unexpected":1})),
    ];
    for (action, body) in cases {
        let method = if action == "configuration" {
            "PATCH"
        } else {
            "POST"
        };
        let (status, error) =
            request(&app, method, &format!("/api/v1/agents/{id}/{action}"), body).await;
        assert_eq!(status, 422, "action {action}");
        assert_eq!(error["error"]["code"], "UNKNOWN_FIELD", "action {action}");
    }
}
