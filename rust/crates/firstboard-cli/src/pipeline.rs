use crate::agent::{AgentConfig, AgentEngine};
use anyhow::{anyhow, Result};
use firstboard_core::ingest::discover_firstboard_candidates_with_limit;
use firstboard_core::{
    materialize_candidate, Discovery, MaterializedProject, OshwHubClient, OshwProject,
};
use firstboard_eda::{
    analyze_and_sign, export_signed_project, render_workbench, Reminder, SignaturePreferences,
};
use serde_json::{json, Value};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Clone)]
pub struct RustPipeline {
    pub project_root: PathBuf,
}

impl RustPipeline {
    pub fn new(project_root: PathBuf) -> Self {
        Self { project_root }
    }

    pub fn run(
        &self,
        input: Option<&str>,
        project_file: Option<&Path>,
        config: &AgentConfig,
        output_dir: &Path,
    ) -> Result<Value> {
        if input.is_some() == project_file.is_some() {
            return Err(anyhow!("--input 与 --project-file 必须恰好提供一个。"));
        }
        if let Some(input) = input {
            let discovery = discover_firstboard_candidates_with_limit(input, 5)?;
            let mut ordered = discovery.search.projects.clone();
            if config.pick_index >= ordered.len() {
                return Err(anyhow!("候选序号 {} 超出范围。", config.pick_index));
            }
            let selected = ordered.remove(config.pick_index);
            ordered.insert(0, selected);
            let cache = output_dir.join("_fetched_projects");
            let mut last_error = None;
            let fallback_reason = ordered
                .first()
                .map(|p| p.similarity_reason.clone())
                .unwrap_or_default();
            for candidate in ordered {
                match materialize_candidate(&candidate, &cache) {
                    Ok(materialized) => {
                        return self.execute_materialized(
                            &discovery,
                            &materialized,
                            config,
                            output_dir,
                            false,
                        );
                    }
                    Err(error) => last_error = Some(error.to_string()),
                }
            }
            let mut queries = Vec::new();
            if !discovery.search.matched_query.is_empty() {
                queries.push(discovery.search.matched_query.clone());
            }
            queries.extend(discovery.seed.search_queries.iter().take(2).cloned());
            queries.extend(discovery.seed.visual_tags.iter().take(2).cloned());
            let client = OshwHubClient::new();
            for query in queries.into_iter().filter(|q| !q.trim().is_empty()) {
                match client.search_raw(&query, 1, 5, "", "std") {
                    Ok((_, items)) => {
                        for item in items.into_iter().take(3) {
                            let Some(uuid) = item.get("uuid").and_then(Value::as_str) else {
                                continue;
                            };
                            match client.fetch_project_detail(uuid) {
                                Ok(Some(project)) => {
                                    let mut project = project;
                                    if discovery.search.fallback_mode {
                                        project.fallback_mode = true;
                                        if project.similarity_reason.is_empty() {
                                            project.similarity_reason = fallback_reason.clone();
                                        }
                                    }
                                    match materialize_candidate(&project, &cache) {
                                        Ok(materialized) => {
                                            return self.execute_materialized(
                                                &discovery,
                                                &materialized,
                                                config,
                                                output_dir,
                                                false,
                                            );
                                        }
                                        Err(error) => last_error = Some(error.to_string()),
                                    }
                                }
                                Ok(None) => {}
                                Err(error) => last_error = Some(error.to_string()),
                            }
                        }
                    }
                    Err(error) => last_error = Some(error.to_string()),
                }
            }
            return Err(anyhow!(
                last_error.unwrap_or_else(|| "没有可解析的候选工程".into())
            ));
        }
        let source = project_file.expect("checked").to_path_buf();
        let materialized = MaterializedProject {
            project: OshwProject::default(),
            source_path: source,
        };
        self.execute_materialized(
            &Discovery::default(),
            &materialized,
            config,
            output_dir,
            false,
        )
    }

    fn execute_materialized(
        &self,
        discovery: &Discovery,
        materialized: &MaterializedProject,
        config: &AgentConfig,
        output_dir: &Path,
        strict_pick: bool,
    ) -> Result<Value> {
        let mut board = analyze_and_sign(
            &materialized.source_path,
            SignaturePreferences {
                text: config.signature_text.clone(),
                preferred_side: config.preferred_side.clone(),
                keep_decorative: config.keep_decorative,
            },
        )?;
        if !materialized.project.name.is_empty() {
            board.project_name = materialized.project.name.clone();
            board.author = materialized.project.author.clone();
            board.license = materialized.project.license.clone();
            board.project_url = materialized.project.url.clone();
            board.qq_groups = materialized.project.qq_groups.clone();
            for part in &materialized.project.extra_parts {
                board.off_board_reminders.push(Reminder {
                    icon: "🛒".into(),
                    title: format!("板外必配防漏买：{}（{}）", part.name, part.category),
                    detail: format!(
                        "规格线索：{}｜采购建议：{}",
                        part.spec_clue, part.buying_tip
                    ),
                });
            }
            if !board.qq_groups.is_empty() {
                let detail = board
                    .qq_groups
                    .iter()
                    .map(|g| {
                        if !g.url.is_empty() {
                            g.url.clone()
                        } else {
                            format!("群号 {}（原帖未提供邀请链接）", g.number)
                        }
                    })
                    .collect::<Vec<_>>()
                    .join("；");
                board.off_board_reminders.push(Reminder {
                    icon: "💬".into(),
                    title: "项目 QQ 交流群（来自开源项目页）".into(),
                    detail,
                });
            }
        }
        let slug = slugify(&board.project_name);
        let run_dir = output_dir.join(&slug);
        fs::create_dir_all(&run_dir)?;
        let signed_base = if board.source_format == "eprj3" {
            format!("{slug}_signed_eprj3")
        } else {
            format!("{slug}_signed")
        };
        let signed_project_path = export_signed_project(&board, &run_dir.join(signed_base))?;
        let workbench = run_dir.join(format!("{slug}_3d_workbench.html"));
        let bom = run_dir.join(format!("{slug}_bom_lcsc.csv"));
        render_workbench(
            &board,
            &workbench,
            &bom,
            &self.project_root.join("rust/assets/workbench.html"),
        )?;
        let report_path = run_dir.join(format!("{slug}_e2e_report.json"));
        let has_discovery = !discovery.seed.raw_input.is_empty();
        let report = json!({
            "agent": "FirstBoard (一板成真) Rust v1.3",
            "llm_backend": if has_discovery { discovery.seed.llm_backend.clone() } else { std::env::var("FIRSTBOARD_LLM_MODEL").unwrap_or_else(|_| "builtin_hardware_lexicon".into()) },
            "execution_policy": {"strict_pick": strict_pick, "require_safe_signature": false, "engine": "rust"},
            "stage1_seed": if has_discovery { json!(discovery.seed) } else { Value::Null },
            "stage2_oshwhub": if has_discovery { json!({
                "fallback_mode": discovery.search.fallback_mode,
                "fallback_notice": discovery.search.fallback_notice,
                "matched_query": discovery.search.matched_query,
                "candidate_count": discovery.search.projects.len(),
                "selected_project": materialized.project,
            }) } else { Value::Null },
            "stage3_eda_audit": board.summary_json(),
            "stage4_deliverables": {
                "run_dir": run_dir,
                "workbench_3d_html": workbench,
                "lcsc_bom_csv": bom,
                "signed_project_path": signed_project_path,
                "off_board_reminders_count": board.off_board_reminders.len(),
                "lcsc_bom_portal": "https://bom.szlcsc.com",
                "jlc_soldering_tool_menu": "嘉立创EDA专业版 -> 顶部菜单 [工具] -> [焊接辅助工具]",
                "easyeda_bridge": {"bridge_running": false, "eda_connected": false, "message": "Rust 离线生成未连接 EDA；未执行在线 DRC 或下单"},
                "report_json": report_path,
            }
        });
        let tmp = report_path.with_extension("json.tmp");
        fs::write(&tmp, serde_json::to_string_pretty(&report)?)?;
        fs::rename(tmp, &report_path)?;
        Ok(report)
    }
}

impl AgentEngine for RustPipeline {
    fn discover(&self, input: &str, limit: usize) -> Result<Discovery> {
        discover_firstboard_candidates_with_limit(input, limit)
    }

    fn execute(
        &self,
        discovery: &Discovery,
        config: &AgentConfig,
        output_dir: &Path,
    ) -> Result<Value> {
        let candidate = discovery
            .search
            .projects
            .get(config.pick_index)
            .ok_or_else(|| anyhow!("候选序号超出范围，请重新选择。"))?;
        let cache = output_dir.join("_fetched_projects");
        let materialized = materialize_candidate(candidate, &cache).map_err(|error| anyhow!("《{}》未开放可下载的 PCB 图元，已停止执行且未替换为其他工程；请返回选择其他候选。{}", candidate.name, error))?;
        self.execute_materialized(discovery, &materialized, config, output_dir, true)
    }
}

fn slugify(text: &str) -> String {
    let mut slug: String = text
        .chars()
        .map(|c| {
            if c.is_alphanumeric() || c == '-' || c == '_' {
                c
            } else {
                '_'
            }
        })
        .collect();
    while slug.contains("__") {
        slug = slug.replace("__", "_");
    }
    slug = slug.trim_matches('_').chars().take(48).collect();
    if slug.is_empty() {
        "firstboard_project".into()
    } else {
        slug
    }
}
