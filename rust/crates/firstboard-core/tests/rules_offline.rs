use firstboard_core::ingest::infer_text_with_builtin_rules;

#[test]
fn builtin_rules_cover_required_hardware_archetypes() {
    let cases = [
        ("桌面透明小方块棱镜，太空人转圈显示天气", "HoloCubic"),
        ("复古玻璃管暖橙色数字辉光钟", "辉光"),
        ("翻转后光点掉落的LED电子沙漏", "电子沙漏"),
        ("隔空旋转并发光的磁悬浮月球摆件", "磁悬浮"),
        ("随音乐节奏跳动的RGB拾音灯", "拾音"),
        ("ESP8266点阵天气时钟", "天气时钟"),
        ("带旋钮和RGB机械轴的宏键盘", "宏键盘"),
        ("开灯后透光发亮的PCB灯光画", "PCB"),
    ];
    for (input, expected) in cases {
        let seed = infer_text_with_builtin_rules(input).expect("offline rule inference");
        assert!(
            seed.inferred_project_name.contains(expected),
            "输入 {input:?} 识别为 {:?}，未包含 {expected:?}",
            seed.inferred_project_name
        );
        assert!(!seed.search_queries.is_empty());
        assert!(!seed.visual_tags.is_empty());
        assert_eq!(seed.llm_backend, "builtin_hardware_lexicon");
    }
}

#[test]
fn compound_novel_description_preserves_full_query_and_visual_dimensions() {
    let seed = infer_text_with_builtin_rules("赛博朋克磁悬浮沙漏辉光摆件")
        .expect("offline compound inference");
    assert!(seed.is_compound_novel);
    assert_eq!(seed.search_queries[0], "赛博朋克磁悬浮沙漏辉光摆件");
    assert!(seed.visual_tags.iter().any(|tag| tag.contains("磁悬浮")));
    assert!(seed.visual_tags.iter().any(|tag| tag.contains("沙漏")));
    assert!(seed.visual_tags.iter().any(|tag| tag.contains("辉光")));
}

#[test]
fn empty_input_is_rejected_without_network_access() {
    assert!(infer_text_with_builtin_rules("  ").is_err());
}
