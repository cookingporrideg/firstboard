use serde::{Deserialize, Serialize};
use std::path::PathBuf;

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct HardwareSeed {
    pub source_type: String,
    pub raw_input: String,
    pub inferred_project_name: String,
    pub search_queries: Vec<String>,
    pub visual_tags: Vec<String>,
    pub visual_traits: Vec<String>,
    pub core_modules: Vec<String>,
    pub extracted_title: String,
    pub author_name: String,
    pub extracted_description: String,
    pub extracted_tags: Vec<String>,
    pub top_comments: Vec<String>,
    pub cover_or_frames: Vec<String>,
    pub direct_oshwhub_urls: Vec<String>,
    pub is_compound_novel: bool,
    pub confidence: f32,
    pub llm_backend: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct ExtraPartHint {
    pub name: String,
    pub category: String,
    pub spec_clue: String,
    pub buying_tip: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Attachment {
    pub name: String,
    pub ext: String,
    pub download_url: String,
    pub size_bytes: u64,
    pub category: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct QQGroupContact {
    pub label: String,
    pub url: String,
    pub number: String,
    pub source: String,
}

impl Default for QQGroupContact {
    fn default() -> Self {
        Self {
            label: "项目 QQ 交流群".into(),
            url: String::new(),
            number: String::new(),
            source: "立创开源广场项目页".into(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct OshwProject {
    pub project_uuid: String,
    pub name: String,
    pub url: String,
    pub cover_url: String,
    pub author: String,
    pub author_username: String,
    pub license: String,
    pub views: u64,
    pub likes: u64,
    pub stars: u64,
    pub is_pro: bool,
    pub eda_origin: String,
    pub introduction: String,
    pub editor_url: String,
    pub pcb_uuids: Vec<String>,
    pub schematic_uuids: Vec<String>,
    pub bom_count: usize,
    pub bom_preview: Vec<serde_json::Value>,
    pub extra_parts: Vec<ExtraPartHint>,
    pub all_attachments: Vec<Attachment>,
    pub external_code_links: Vec<String>,
    pub reproduction_cost_cny: Option<f64>,
    pub completeness_score: f32,
    pub fallback_mode: bool,
    pub similarity_reason: String,
    pub qq_groups: Vec<QQGroupContact>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct OshwSearchResult {
    pub projects: Vec<OshwProject>,
    pub fallback_mode: bool,
    pub matched_query: String,
    pub tried_queries: Vec<String>,
    pub fallback_notice: String,
}

#[derive(Debug, Clone, Default)]
pub struct Discovery {
    pub seed: HardwareSeed,
    pub search: OshwSearchResult,
}

#[derive(Debug, Clone)]
pub struct MaterializedProject {
    pub project: OshwProject,
    pub source_path: PathBuf,
}
