use firstboard_core::oshwhub::parse_project_detail;
use serde_json::json;

#[test]
fn parses_standard_detail_boms_documents_links_attachments_and_hints() {
    let boms = json!([
        ["Name", "Quantity", "Footprint", "Designator"],
        ["1.3寸 ST7789 IPS屏", 1, "FPC-24P", "LCD1", {"BOM_Supplier Part": "C123"}],
        ["TP4056", 1, "SOT-23-5", "U1", {"BOM_Supplier Part": "C456"}]
    ]);
    let detail = json!({
        "result": {
            "uuid": "0123456789abcdef0123456789abcdef",
            "origin": "std",
            "name": "HoloCubic 透明小电视",
            "path": "maker/holocubic",
            "thumb": "/images/cover.png",
            "owner": {"nickname": "开源作者", "username": "maker"},
            "license": "MIT",
            "count": {"views": 4000, "like": 30, "star": 40},
            "introduction": "使用分光棱镜与3.7V聚合物锂电池，配3D打印外壳。",
            "content": "<p>QQ交流群：123456789 https://qm.qq.com/q/HoloCubic</p><p>源码见 <a href=\"https://github.com/maker/holocubic\">GitHub</a></p>",
            "version_documents": [
                {"uuid": "pcb-main", "docType": 3, "title": "Main PCB"},
                {"uuid": "sch-main", "docType": 1, "title": "Schematic"}
            ],
            "boms": boms.to_string(),
            "attachments": [
                {"name": "固件源码", "ext": "zip", "src": "/files/firmware.zip", "size": 2048},
                {"name": "透明外壳", "ext": "stl", "src": "/files/shell.stl", "size": 4096}
            ],
            "reproduction_cost": {"total_cost": "88.5"},
            "high_quality": true
        }
    });
    let project = parse_project_detail(&detail, None).expect("parsed standard project");
    assert_eq!(project.project_uuid, "0123456789abcdef0123456789abcdef");
    assert!(!project.is_pro);
    assert_eq!(project.pcb_uuids, vec!["pcb-main"]);
    assert_eq!(project.schematic_uuids, vec!["sch-main"]);
    assert_eq!(project.bom_count, 2);
    assert_eq!(project.all_attachments[0].category, "firmware");
    assert_eq!(project.all_attachments[1].category, "shell_3d");
    assert_eq!(
        project.all_attachments[0].download_url,
        "https://image.lceda.cn/files/firmware.zip"
    );
    assert_eq!(
        project.external_code_links,
        vec!["https://github.com/maker/holocubic"]
    );
    assert_eq!(project.qq_groups[0].number, "123456789");
    assert_eq!(project.qq_groups[0].url, "https://qm.qq.com/q/HoloCubic");
    assert!(project
        .extra_parts
        .iter()
        .any(|hint| hint.name.contains("棱镜")));
    assert!(project
        .extra_parts
        .iter()
        .any(|hint| hint.name.contains("电池")));
    assert_eq!(project.reproduction_cost_cny, Some(88.5));
    assert!(project.completeness_score >= 80.0);
}

#[test]
fn parses_professional_boards_and_pro_bom_payload() {
    let detail = json!({
        "result": {
            "uuid": "fedcba9876543210fedcba9876543210",
            "origin": "pro",
            "name": "磁悬浮灯",
            "path": "maker/maglev",
            "owner": {"username": "maker"},
            "content": "正文包含强磁铁。",
            "attachments": []
        }
    });
    let pro_images = json!({
        "result": {
            "boards": [{
                "name": "Control",
                "pcb": "pcb-control",
                "schematic": {
                    "documents": [{"uuid": "sch-control"}],
                    "boms": {"boms": "[{\"Name\":\"DRV8837\",\"Designator\":\"U1\",\"Footprint\":\"WSON-8\",\"Quantity\":1,\"Supplier Part\":\"C789\"}]"}
                },
                "pcb_info": {}
            }],
            "out_pcbs": [{"uuid": "pcb-coil"}],
            "out_schematics": []
        }
    });
    let project = parse_project_detail(&detail, Some(&pro_images)).expect("parsed pro project");
    assert!(project.is_pro);
    assert_eq!(
        project.editor_url,
        "https://pro.lceda.cn/editor#id=fedcba9876543210fedcba9876543210"
    );
    assert_eq!(project.pcb_uuids, vec!["pcb-control", "pcb-coil"]);
    assert_eq!(project.schematic_uuids, vec!["sch-control"]);
    assert_eq!(project.bom_count, 1);
    assert_eq!(project.bom_preview[0]["lcsc_part"], "C789");
    assert!(project
        .extra_parts
        .iter()
        .any(|hint| hint.name.contains("磁铁")));
}
