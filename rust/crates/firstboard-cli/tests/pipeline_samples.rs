use firstboard_cli::{AgentConfig, RustPipeline};
use std::fs;
use std::path::PathBuf;

#[test]
fn rust_pipeline_generates_real_offline_deliverables() {
    let project_root = PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let sample = project_root.join("samples/eprj3_official_demo");
    let output = tempfile::tempdir().unwrap();
    let pipeline = RustPipeline::new(project_root);
    let report = pipeline
        .run(
            None,
            Some(&sample),
            &AgentConfig {
                signature_text: "Rust @FirstBoard".into(),
                ..Default::default()
            },
            output.path(),
        )
        .unwrap();

    assert_eq!(report["agent"], "FirstBoard (一板成真) Rust v1.4");
    assert_eq!(report["execution_policy"]["require_safe_signature"], false);
    assert!(report["stage1_seed"].is_null());
    assert!(report["stage2_oshwhub"].is_null());
    let deliverables = report["stage4_deliverables"].as_object().unwrap();
    for key in [
        "workbench_3d_html",
        "lcsc_bom_csv",
        "signed_project_path",
        "report_json",
    ] {
        let path = deliverables[key].as_str().unwrap();
        assert!(std::path::Path::new(path).exists(), "missing {key}: {path}");
    }
    let html = fs::read_to_string(deliverables["workbench_3d_html"].as_str().unwrap()).unwrap();
    assert!(html.contains("Rust @FirstBoard"));
    for layer in [
        "top_silk",
        "top_mask",
        "top_copper",
        "fr4_core",
        "bottom_copper",
        "bottom_mask",
        "bottom_silk",
    ] {
        assert!(
            html.contains(&format!("data-layer=\"{layer}\"")),
            "missing layer {layer}"
        );
    }
    assert!(html.contains("看整体") && html.contains("拆开看看") && html.contains("找到我的签名"));
    assert!(html.contains("renderOffBoardReminders"));
    let report_path = deliverables["report_json"].as_str().unwrap();
    let disk: serde_json::Value =
        serde_json::from_str(&fs::read_to_string(report_path).unwrap()).unwrap();
    assert_eq!(disk["stage4_deliverables"]["report_json"], report_path);
    let bom = fs::read(deliverables["lcsc_bom_csv"].as_str().unwrap()).unwrap();
    assert!(bom.starts_with(&[0xEF, 0xBB, 0xBF]));
}
