use anyhow::Result;
use firstboard_cli::agent::{AgentConfig, AgentEngine, AgentSession};
use firstboard_core::{Discovery, HardwareSeed, OshwProject, OshwSearchResult, QQGroupContact};
use serde_json::{json, Value};
use std::fs;
use std::path::Path;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use tokio::sync::Semaphore;

struct MockEngine {
    executions: AtomicUsize,
}

impl MockEngine {
    fn discovery() -> Discovery {
        let projects = (1..=3)
            .map(|idx| OshwProject {
                project_uuid: format!("uuid-{idx}"),
                name: format!("测试透明小电视 {idx}"),
                url: format!("https://oshwhub.com/demo/p{idx}"),
                author: "Tester".into(),
                license: "CC-BY-SA".into(),
                bom_count: 12,
                completeness_score: 80.0 + idx as f32,
                qq_groups: if idx == 2 {
                    vec![QQGroupContact {
                        url: "https://qm.qq.com/q/FirstBoardDemo".into(),
                        number: "123456789".into(),
                        ..Default::default()
                    }]
                } else {
                    vec![]
                },
                ..Default::default()
            })
            .collect();
        Discovery {
            seed: HardwareSeed {
                source_type: "text".into(),
                raw_input: "透明小电视".into(),
                inferred_project_name: "HoloCubic".into(),
                llm_backend: "mock".into(),
                ..Default::default()
            },
            search: OshwSearchResult {
                projects,
                matched_query: "透明小电视".into(),
                ..Default::default()
            },
        }
    }
}

impl AgentEngine for MockEngine {
    fn discover(&self, _input: &str, _limit: usize) -> Result<Discovery> {
        Ok(Self::discovery())
    }

    fn execute(
        &self,
        discovery: &Discovery,
        config: &AgentConfig,
        output_dir: &Path,
    ) -> Result<Value> {
        self.executions.fetch_add(1, Ordering::SeqCst);
        fs::create_dir_all(output_dir)?;
        let html = output_dir.join("board.html");
        let bom = output_dir.join("board.csv");
        let report_path = output_dir.join("board.json");
        fs::write(&html, "<html>seven layers</html>")?;
        fs::write(&bom, "Comment,Designator\n")?;
        let selected = &discovery.search.projects[config.pick_index];
        let report = json!({
            "stage2_oshwhub": {"selected_project": selected},
            "stage3_eda_audit": {"signature": {"text": config.signature_text, "side": "bottom", "drc_passed": false}},
            "stage4_deliverables": {
                "run_dir": output_dir,
                "workbench_3d_html": html,
                "lcsc_bom_csv": bom,
                "signed_project_path": output_dir.join("signed.json"),
                "report_json": report_path,
            }
        });
        fs::write(&report_path, serde_json::to_string_pretty(&report)?)?;
        Ok(report)
    }
}

async fn wait_idle(session: &Arc<AgentSession>) -> Value {
    for _ in 0..100 {
        let snapshot = session.snapshot().await;
        if !snapshot["busy"].as_bool().unwrap_or(false) {
            return snapshot;
        }
        tokio::time::sleep(std::time::Duration::from_millis(10)).await;
    }
    panic!("agent did not become idle");
}

#[tokio::test]
async fn full_multiturn_flow_preserves_contract_and_nonblocking_drc() {
    let temp = tempfile::tempdir().unwrap();
    let engine = Arc::new(MockEngine {
        executions: AtomicUsize::new(0),
    });
    let session = AgentSession::new(
        None,
        temp.path().to_path_buf(),
        engine.clone(),
        Arc::new(Semaphore::new(1)),
    );
    session
        .post_message("ESP32 透明小电视".into())
        .await
        .unwrap();
    let snapshot = wait_idle(&session).await;
    assert_eq!(snapshot["state"], "awaiting_choice");
    assert_eq!(snapshot["candidates"].as_array().unwrap().len(), 3);
    assert_eq!(
        snapshot["candidates"][1]["qq_group_numbers"][0],
        "123456789"
    );
    assert!(snapshot["created_at"].is_string());
    assert_eq!(
        snapshot["updated_at"],
        session.snapshot().await["updated_at"],
        "polling must not mutate updated_at"
    );

    session.post_message("开始生成".into()).await.unwrap();
    assert_eq!(
        engine.executions.load(Ordering::SeqCst),
        0,
        "explicit selection is required"
    );
    session.post_message("用第2个".into()).await.unwrap();
    session
        .post_message("签名改成 Rust First PCB".into())
        .await
        .unwrap();
    session.post_message("印背面".into()).await.unwrap();
    session.post_message("开始生成".into()).await.unwrap();
    let snapshot = wait_idle(&session).await;
    assert_eq!(snapshot["state"], "completed");
    assert_eq!(
        snapshot["report"]["stage3_eda_audit"]["signature"]["drc_passed"], false,
        "failed precheck still produces deliverables"
    );
    assert!(snapshot["report"]["stage4_deliverables"]
        .get("workbench_3d_html")
        .is_none());
    assert!(session.artifact_path("workbench").await.unwrap().is_file());
    assert_eq!(engine.executions.load(Ordering::SeqCst), 1);
}
