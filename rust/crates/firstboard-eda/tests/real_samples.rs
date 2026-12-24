use firstboard_eda::{
    analyze_and_sign, export_bom_csv, export_signed_project, load_project, render_workbench, Board,
    SignaturePreferences,
};
use serde_json::Value;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

static CURRENT_DIR_LOCK: Mutex<()> = Mutex::new(());

fn samples() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../samples")
}

fn preferences(text: &str) -> SignaturePreferences {
    SignaturePreferences {
        text: text.into(),
        preferred_side: "top".into(),
        keep_decorative: true,
    }
}

fn temp_dir(label: &str) -> PathBuf {
    let nonce = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let path = std::env::temp_dir().join(format!(
        "firstboard-eda-{label}-{}-{nonce}",
        std::process::id()
    ));
    fs::create_dir_all(&path).unwrap();
    path
}

fn last_std_shape(raw: &Value) -> String {
    let ds_value = raw.pointer("/pcb_document/dataStr").unwrap();
    let ds = match ds_value {
        Value::String(text) => serde_json::from_str::<Value>(text).unwrap(),
        Value::Object(_) => ds_value.clone(),
        other => panic!("unexpected dataStr: {other:?}"),
    };
    ds["shape"]
        .as_array()
        .unwrap()
        .last()
        .unwrap()
        .as_str()
        .unwrap()
        .to_string()
}

fn assert_valid_svg_paths(html: &str, require_quadratic: bool) {
    let path_re = regex::Regex::new(r#"<path\b[^>]*\bd="([^"]*)""#).unwrap();
    let command_re = regex::Regex::new(r"(?i)([MLHVCSTQAZ])([^MLHVCSTQAZ]*)").unwrap();
    let number_re = regex::Regex::new(r"[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[eE][-+]?\d+)?").unwrap();
    let malformed_q_re = regex::Regex::new(r"(?i)Q\s+L").unwrap();
    let mut path_count = 0;
    let mut quadratic_count = 0;
    for capture in path_re.captures_iter(html) {
        path_count += 1;
        let d = capture.get(1).unwrap().as_str();
        assert!(!malformed_q_re.is_match(d), "malformed quadratic path: {d}");
        assert!(
            !d.to_lowercase().contains("nan") && !d.to_lowercase().contains("inf"),
            "non-finite path: {d}"
        );
        let compact: String = d.chars().filter(|c| !c.is_whitespace()).collect();
        let mut covered = String::new();
        for segment in command_re.captures_iter(d) {
            let whole = segment.get(0).unwrap().as_str();
            covered.extend(whole.chars().filter(|c| !c.is_whitespace()));
            let command = segment[1].chars().next().unwrap().to_ascii_uppercase();
            let body = segment.get(2).unwrap().as_str();
            let numbers: Vec<f64> = number_re
                .find_iter(body)
                .filter_map(|m| m.as_str().parse().ok())
                .collect();
            assert!(
                numbers.iter().all(|v| v.is_finite()),
                "non-finite command: {whole}"
            );
            if command == 'Q' {
                quadratic_count += 1;
            }
            let arity = match command {
                'M' | 'L' | 'T' => 2,
                'H' | 'V' => 1,
                'S' | 'Q' => 4,
                'C' => 6,
                'A' => 7,
                'Z' => 0,
                other => panic!("unsupported command {other}: {whole}"),
            };
            if arity == 0 {
                assert!(numbers.is_empty(), "Z must not have parameters: {whole}");
            } else {
                assert!(
                    !numbers.is_empty() && numbers.len() % arity == 0,
                    "empty/partial command {command}: {whole}"
                );
            }
        }
        assert_eq!(covered, compact, "unparsed/empty SVG token stream: {d}");
    }
    assert!(path_count > 0, "workbench must contain real SVG paths");
    if require_quadratic {
        assert!(
            quadratic_count > 0,
            "real HoloCubic sample must exercise Q commands"
        );
    }
}

#[test]
fn real_oshwhub_samples_parse_geometry_bom_and_sign() {
    for name in [
        "oshwhub_ne555_chaser_kit.json",
        "oshwhub_ch340_downloader.json",
        "oshwhub_esp32_desktop_tv.json",
    ] {
        let board =
            analyze_and_sign(samples().join(name), preferences("My 1st PCB @小林")).unwrap();
        assert_eq!(board.source_format, "oshwhub_json");
        assert!(board.width_mm > 1.0 && board.height_mm > 1.0, "{name}");
        assert!(board.outline.len() >= 3, "{name}");
        assert!(!board.pads.is_empty() && !board.tracks.is_empty(), "{name}");
        assert!(
            !board.components.is_empty() && !board.bom.is_empty(),
            "{name}"
        );
        let signature = board.signature.as_ref().unwrap();
        assert_eq!(signature.text, "My 1st PCB @小林");
        assert!(signature.drc_passed, "{name}: {signature:?}");
        assert_eq!(signature.pad_collisions, 0, "{name}");
        assert_eq!(signature.via_collisions, 0, "{name}");
        assert_eq!(signature.silk_collisions, 0, "{name}");
        assert!(signature.inside_board_outline, "{name}");
        let summary = board.summary_json();
        assert_eq!(
            summary["counts"]["bom_lines"].as_u64().unwrap(),
            board.bom.len() as u64
        );
        assert_eq!(summary["free_sample"]["eligible"].as_bool(), Some(true));
    }

    let ch340 = analyze_and_sign(
        samples().join("oshwhub_ch340_downloader.json"),
        preferences("CH340 @小林"),
    )
    .unwrap();
    for token in ["VCC", "GND", "TXD", "RXD"] {
        let silk = ch340
            .silkscreens
            .iter()
            .find(|s| s.visible && s.text == token)
            .unwrap();
        assert_eq!(silk.category, "locked_functional");
        assert!(silk.locked);
    }
    let title = ch340
        .silkscreens
        .iter()
        .find(|s| s.text == "CH340N下载器")
        .unwrap();
    assert_eq!(title.category, "decorative");

    let tv = analyze_and_sign(
        samples().join("oshwhub_esp32_desktop_tv.json"),
        preferences("TV @小林"),
    )
    .unwrap();
    assert!(tv.cutouts.len() >= 1);
    assert_eq!(
        tv.silkscreens
            .iter()
            .find(|s| s.text == "Designed By xutoubee")
            .unwrap()
            .category,
        "author_attribution"
    );
    assert_eq!(
        tv.silkscreens
            .iter()
            .find(|s| s.text == "v1.2")
            .unwrap()
            .category,
        "author_attribution"
    );
    assert_eq!(
        tv.silkscreens
            .iter()
            .find(|s| s.text == "ESP32桌面小电视")
            .unwrap()
            .category,
        "decorative"
    );
    assert_eq!(
        tv.silkscreens
            .iter()
            .find(|s| s.text == "1")
            .unwrap()
            .category,
        "locked_functional"
    );
}

#[test]
fn json_signed_export_preserves_data_str_type_and_never_blocks_drc() {
    assert!(Board::default().keep_decorative);
    let temp = temp_dir("json-roundtrip");
    let source = samples().join("oshwhub_ch340_downloader.json");
    let board = analyze_and_sign(&source, preferences("CH340 @小林")).unwrap();
    let object_output = temp.join("signed-object.json");
    export_signed_project(&board, &object_output).unwrap();
    let object_raw: Value =
        serde_json::from_str(&fs::read_to_string(&object_output).unwrap()).unwrap();
    assert!(object_raw
        .pointer("/pcb_document/dataStr")
        .unwrap()
        .is_object());
    assert!(last_std_shape(&object_raw).starts_with("TEXT~L~"));
    assert!(last_std_shape(&object_raw).contains("CH340 @小林"));
    let reparsed = load_project(&object_output).unwrap();
    assert!(reparsed.silkscreens.iter().any(|s| s.text == "CH340 @小林"));

    let mut string_input: Value =
        serde_json::from_str(&fs::read_to_string(&source).unwrap()).unwrap();
    let ds = string_input
        .pointer("/pcb_document/dataStr")
        .unwrap()
        .clone();
    *string_input.pointer_mut("/pcb_document/dataStr").unwrap() =
        Value::String(serde_json::to_string(&ds).unwrap());
    let string_source = temp.join("string-data.json");
    fs::write(
        &string_source,
        serde_json::to_string(&string_input).unwrap(),
    )
    .unwrap();
    let mut string_preferences = preferences("StringData @小林");
    string_preferences.keep_decorative = false;
    let string_board = analyze_and_sign(&string_source, string_preferences).unwrap();
    assert!(!string_board.keep_decorative);
    let decorative_id = string_board
        .silkscreens
        .iter()
        .find(|s| s.text == "CH340N下载器")
        .unwrap()
        .id
        .clone();
    let functional_id = string_board
        .silkscreens
        .iter()
        .find(|s| s.text == "VCC")
        .unwrap()
        .id
        .clone();
    let string_output = temp.join("signed-string.json");
    export_signed_project(&string_board, &string_output).unwrap();
    let string_raw: Value =
        serde_json::from_str(&fs::read_to_string(&string_output).unwrap()).unwrap();
    assert!(string_raw
        .pointer("/pcb_document/dataStr")
        .unwrap()
        .is_string());
    assert!(last_std_shape(&string_raw).contains("StringData @小林"));
    let string_ds: Value = serde_json::from_str(
        string_raw
            .pointer("/pcb_document/dataStr")
            .unwrap()
            .as_str()
            .unwrap(),
    )
    .unwrap();
    let hidden = string_ds["shape"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .find(|record| {
            let parts: Vec<&str> = record.split('~').collect();
            parts.len() > 13 && parts[13] == decorative_id
        })
        .unwrap();
    assert_eq!(hidden.split('~').nth(12), Some("none"));
    let functional = string_ds["shape"]
        .as_array()
        .unwrap()
        .iter()
        .filter_map(Value::as_str)
        .find(|record| {
            let parts: Vec<&str> = record.split('~').collect();
            parts.len() > 13 && parts[13] == functional_id
        })
        .unwrap();
    assert_ne!(functional.split('~').nth(12), Some("none"));

    // A negative geometric precheck is factual metadata, not an export error.
    let mut nonblocking: Board = board.clone();
    let signature = nonblocking.signature.as_mut().unwrap();
    signature.drc_passed = false;
    signature.pad_collisions = 7;
    let nonblocking_output = temp.join("nonblocking");
    let written = export_signed_project(&nonblocking, &nonblocking_output).unwrap();
    assert_eq!(written.extension().and_then(|v| v.to_str()), Some("json"));
    assert!(written.exists());

    let csv = temp.join("bom.csv");
    export_bom_csv(&board, &csv).unwrap();
    let bytes = fs::read(&csv).unwrap();
    assert_eq!(&bytes[..3], &[0xEF, 0xBB, 0xBF]);
    let text = String::from_utf8(bytes).unwrap();
    assert!(text[3..].starts_with("Comment,Designator,Footprint,LCSC Part #,Quantity,Manufacturer,Manufacturer Part,FirstBoard Soldering Advice\r\n"));
    assert!(text.contains("C2762282"));
    fs::remove_dir_all(temp).unwrap();
}

#[test]
fn pro_eprj3_and_epro2_ticket_exports_roundtrip_losslessly() {
    let folder = samples().join("eprj3_official_demo");
    let archive = samples().join("eprj3_official_demo.epro2");
    let folder_board = analyze_and_sign(&folder, preferences("My 1st PCB @小林")).unwrap();
    let zip_board = analyze_and_sign(&archive, preferences("My 1st PCB @小林")).unwrap();
    assert_eq!(folder_board.source_format, "eprj3");
    assert_eq!(zip_board.source_format, "epro2");
    assert!(
        (folder_board.width_mm - 37.465).abs() < 0.05,
        "{}",
        folder_board.width_mm
    );
    assert!(
        (folder_board.height_mm - 23.876).abs() < 0.05,
        "{}",
        folder_board.height_mm
    );
    assert_eq!(folder_board.copper_layers, 2);
    assert!(!folder_board.pads.is_empty());
    assert!(folder_board
        .components
        .iter()
        .any(|c| c.difficulty == "hard"));
    assert!(zip_board.signature.as_ref().unwrap().drc_passed);

    let temp = temp_dir("pro-roundtrip");
    let signed_zip = temp.join("signed");
    let signed_zip = export_signed_project(&zip_board, &signed_zip).unwrap();
    assert_eq!(
        signed_zip.extension().and_then(|v| v.to_str()),
        Some("epro2")
    );
    let reparsed = load_project(&signed_zip).unwrap();
    assert!(reparsed
        .silkscreens
        .iter()
        .any(|s| s.text == "My 1st PCB @小林"));

    let source_zip = fs::File::open(&archive).unwrap();
    let output_zip = fs::File::open(&signed_zip).unwrap();
    let source_entries = zip::ZipArchive::new(source_zip).unwrap().len();
    let output_entries = zip::ZipArchive::new(output_zip).unwrap().len();
    assert_eq!(source_entries, output_entries);

    let signed_folder = temp.join("signed-project");
    export_signed_project(&folder_board, &signed_folder).unwrap();
    let signed_pcb = signed_folder.join("pcb/PCB1.epcb2");
    let log = fs::read_to_string(signed_pcb).unwrap();
    assert!(log.contains("\"type\":\"STRING\""));
    assert!(log.contains("My 1st PCB @小林"));
    assert_eq!(
        fs::read(folder.join("eprj3-example.eprj3")).unwrap(),
        fs::read(signed_folder.join("eprj3-example.eprj3")).unwrap()
    );
    fs::remove_dir_all(temp).unwrap();
}

#[test]
fn real_workbench_contains_seven_geometry_layers_config_and_qq() {
    let mut board = analyze_and_sign(
        samples().join("oshwhub_esp32_desktop_tv.json"),
        preferences("Workbench @小林"),
    )
    .unwrap();
    board.qq_groups = vec![
        firstboard_core::QQGroupContact {
            label: "项目 QQ 交流群".into(),
            url: "https://qm.qq.com/q/FirstBoardDemo".into(),
            number: "123456789".into(),
            source: "真实样例测试".into(),
        },
        firstboard_core::QQGroupContact {
            label: "备用 QQ 群".into(),
            url: String::new(),
            number: "927298543".into(),
            source: "真实样例测试".into(),
        },
    ];
    let temp = temp_dir("workbench");
    let html = temp.join("workbench.html");
    let bom = temp.join("bom.csv");
    let template = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../assets/workbench.html");
    render_workbench(&board, &html, &bom, &template).unwrap();
    let content = fs::read_to_string(&html).unwrap();
    assert!(!content.contains("/*__FIRSTBOARD_CONFIG__*/"));
    assert!(!content.contains("<!--__FIRSTBOARD_LAYERS__-->"));
    assert!(!content.contains("__PROJECT_NAME__"));
    assert_eq!(content.matches("class=\"pcb-layer-svg\"").count(), 7);
    for key in [
        "top_silk",
        "top_mask",
        "top_copper",
        "fr4_core",
        "bottom_copper",
        "bottom_mask",
        "bottom_silk",
    ] {
        assert!(
            content.contains(&format!(
                "<svg class=\"pcb-layer-svg\" data-layer=\"{key}\""
            )),
            "{key}"
        );
    }
    for field in [
        "\"drcPassed\"",
        "\"padCollisions\"",
        "\"viaCollisions\"",
        "\"silkCollisions\"",
        "\"insideBoardOutline\"",
        "\"qqGroups\"",
        "\"bomCsv\"",
    ] {
        assert!(content.contains(field), "{field}");
    }
    assert!(content.contains("https://qm.qq.com/q/FirstBoardDemo"));
    assert!(content.contains("927298543"));
    assert!(content.contains("Workbench @小林"));
    assert!(content.contains("<polyline") || content.contains("<path"));
    assert_valid_svg_paths(&content, false);
    assert!(bom.exists());
    fs::remove_dir_all(temp).unwrap();
}

#[test]
fn relative_eprj3_output_inside_source_is_rejected_before_copy() {
    let _lock = CURRENT_DIR_LOCK.lock().unwrap();
    struct RestoreCurrentDir(PathBuf);
    impl Drop for RestoreCurrentDir {
        fn drop(&mut self) {
            std::env::set_current_dir(&self.0).unwrap();
        }
    }

    let project_root = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../..")
        .canonicalize()
        .unwrap();
    let previous = std::env::current_dir().unwrap();
    std::env::set_current_dir(project_root).unwrap();
    let _restore = RestoreCurrentDir(previous);

    let source = PathBuf::from("samples/eprj3_official_demo");
    let board = analyze_and_sign(&source, preferences("Relative path @小林")).unwrap();
    let relative_output = source.join("_signed_relative_must_fail");
    let error = export_signed_project(&board, &relative_output).unwrap_err();
    assert!(
        error.to_string().contains("源工程目录或其子目录"),
        "{error}"
    );
    assert!(
        !relative_output.exists(),
        "rejected output must not be copied"
    );
}

#[test]
fn synthetic_quadratic_arc_has_complete_svg_parameters() {
    let fixture = serde_json::json!({
        "title": "Quadratic ARC fixture",
        "BBox": {"x": 0, "y": 0, "width": 100, "height": 100},
        "layers": [],
        "shape": [
            "TRACK~1~10~~0 0 100 0 100 100 0 100 0 0~outline~0",
            "ARC~1~3~~M 10 10 Q 20 0 30 10 L 40 20~gge_arc_q~gge_arc_q"
        ]
    });
    let temp = temp_dir("quadratic-arc");
    let source = temp.join("quadratic-arc.json");
    fs::write(&source, serde_json::to_string_pretty(&fixture).unwrap()).unwrap();
    let board = analyze_and_sign(&source, preferences("Q fixture")).unwrap();
    let html = temp.join("workbench.html");
    let bom = temp.join("bom.csv");
    let template = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../assets/workbench.html");
    render_workbench(&board, &html, &bom, &template).unwrap();
    let content = fs::read_to_string(&html).unwrap();
    assert_valid_svg_paths(&content, true);
    fs::remove_dir_all(temp).unwrap();
}
