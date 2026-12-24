use firstboard_core::ingest::discover_firstboard_candidates_with_limit;
use firstboard_core::ingest_hardware_seed;

#[test]
#[ignore = "真实 B站公开 API 联网验收；默认离线测试不运行"]
fn bilibili_public_api_ingestion() {
    let seed = ingest_hardware_seed("https://www.bilibili.com/video/BV1VP4y1x7A3")
        .expect("Bilibili public API ingestion");
    assert_eq!(seed.source_type, "bilibili");
    assert!(!seed.extracted_title.is_empty());
}

#[test]
#[ignore = "真实 OSHWHub 搜索与详情联网验收；默认离线测试不运行"]
fn oshwhub_discovery_and_visual_fallback_contract() {
    let discovery =
        discover_firstboard_candidates_with_limit("桌面透明小方块棱镜，里面有太空人显示天气", 1)
            .expect("OSHWHub discovery");
    assert!(!discovery.search.projects.is_empty());
    if discovery.search.fallback_mode {
        assert!(!discovery.search.fallback_notice.is_empty());
        assert!(discovery.search.projects.len() <= 3);
        assert!(discovery
            .search
            .projects
            .iter()
            .all(|project| { project.fallback_mode && !project.similarity_reason.is_empty() }));
    }
}
