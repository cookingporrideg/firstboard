use crate::models::{
    Attachment, Discovery, ExtraPartHint, HardwareSeed, MaterializedProject, OshwProject,
    OshwSearchResult,
};
use crate::qq::extract_qq_group_contacts;
use anyhow::{anyhow, Context, Result};
use regex::Regex;
use reqwest::blocking::Client;
use reqwest::header::{HeaderMap, HeaderValue, ACCEPT, ACCEPT_LANGUAGE, REFERER, USER_AGENT};
use scraper::{Html, Selector};
use serde_json::{json, Value};
use std::collections::HashSet;
use std::fs;
use std::path::Path;
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant};

pub const OSHWHUB_BASE: &str = "https://oshwhub.com";
pub const LCEDA_IMAGE_CDN: &str = "https://image.lceda.cn";
pub const DEFAULT_COVER: &str = "https://static.oshwhub.com/web-assets/oshwhub/images/default.png";

const BROWSER_UA: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";

/// Blocking OSHWHub client. The workspace enables reqwest's `rustls-tls`
/// feature and disables its default TLS backend.
pub struct OshwHubClient {
    client: Client,
    min_interval: Duration,
    last_request: Mutex<Option<Instant>>,
}

impl Default for OshwHubClient {
    fn default() -> Self {
        Self::new()
    }
}

impl OshwHubClient {
    pub fn new() -> Self {
        Self::with_config(Duration::from_millis(250), Duration::from_secs(12))
            .expect("static OSHWHub HTTP headers are valid")
    }

    pub fn with_config(min_interval: Duration, timeout: Duration) -> Result<Self> {
        let mut headers = HeaderMap::new();
        headers.insert(USER_AGENT, HeaderValue::from_static(BROWSER_UA));
        headers.insert(
            ACCEPT,
            HeaderValue::from_static("application/json, text/plain, */*"),
        );
        headers.insert(
            ACCEPT_LANGUAGE,
            HeaderValue::from_static("zh-CN,zh;q=0.9,en;q=0.8"),
        );
        headers.insert(
            REFERER,
            HeaderValue::from_static("https://oshwhub.com/search"),
        );
        let client = Client::builder()
            .default_headers(headers)
            .timeout(timeout)
            .build()
            .context("构建 OSHWHub reqwest rustls 客户端")?;
        Ok(Self {
            client,
            min_interval,
            last_request: Mutex::new(None),
        })
    }

    fn throttle(&self) -> Result<()> {
        let mut last = self
            .last_request
            .lock()
            .map_err(|_| anyhow!("OSHWHub 限速锁已中毒"))?;
        if let Some(previous) = *last {
            let elapsed = previous.elapsed();
            if elapsed < self.min_interval {
                thread::sleep(self.min_interval - elapsed);
            }
        }
        *last = Some(Instant::now());
        Ok(())
    }

    fn get_json(&self, url: &str, query: Option<&[(&str, String)]>) -> Result<Value> {
        let mut last_error = None;
        for attempt in 0..2 {
            self.throttle()?;
            let request = self.client.get(url);
            let request = if let Some(query) = query {
                request.query(query)
            } else {
                request
            };
            match request.send() {
                Ok(response) if response.status().is_success() => {
                    return response
                        .json::<Value>()
                        .with_context(|| format!("解析 OSHWHub JSON：{url}"));
                }
                Ok(response) => {
                    last_error = Some(anyhow!(
                        "OSHWHub HTTP {}：{url}",
                        response.status().as_u16()
                    ));
                }
                Err(error) => last_error = Some(anyhow!(error).context(format!("请求 {url}"))),
            }
            if attempt == 0 {
                thread::sleep(Duration::from_millis(500));
            }
        }
        Err(last_error.unwrap_or_else(|| anyhow!("OSHWHub 请求失败：{url}")))
    }

    fn get_text(&self, url: &str) -> Result<String> {
        self.throttle()?;
        self.client
            .get(url)
            .header(ACCEPT, "text/html,application/xhtml+xml,*/*")
            .send()
            .with_context(|| format!("请求网页 {url}"))?
            .error_for_status()
            .with_context(|| format!("网页返回错误 {url}"))?
            .text()
            .context("读取网页正文")
    }

    pub fn search_raw(
        &self,
        keywords: &str,
        page: u32,
        page_size: u32,
        sort_type: &str,
        origin: &str,
    ) -> Result<(u64, Vec<Value>)> {
        let query = [
            ("page", page.to_string()),
            ("pageSize", page_size.to_string()),
            ("type", sort_type.to_owned()),
            ("origin", origin.to_owned()),
            ("projectTag", String::new()),
            ("keywords", keywords.to_owned()),
        ];
        let data = self.get_json(&format!("{OSHWHUB_BASE}/api/project"), Some(&query))?;
        let result = data.get("result").cloned().unwrap_or_else(|| json!({}));
        let total = value_u64(result.get("total"));
        let lists = result
            .get("lists")
            .and_then(Value::as_array)
            .cloned()
            .unwrap_or_default();
        Ok((total, lists))
    }

    pub fn resolve_uuid_from_url(&self, project_url: &str) -> Result<Option<String>> {
        let path_re = Regex::new(r"oshwhub\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
            .expect("constant OSHWHub path regex");
        let Some(captures) = path_re.captures(project_url) else {
            return Ok(None);
        };
        let slug_path = captures[1].trim_matches('/').to_owned();
        if let Ok(body) = self.get_text(&format!("{OSHWHUB_BASE}/{slug_path}")) {
            let id_re = Regex::new(
                r#"(?i)(?:projectid|&quot;projectid&quot;)\s*[:=]\s*(?:&quot;|\")([0-9a-f]{32})"#,
            )
            .expect("constant project id regex");
            if let Some(id) = id_re.captures(&body).and_then(|c| c.get(1)) {
                return Ok(Some(id.as_str().to_owned()));
            }
        }

        let slug_tail = slug_path.rsplit('/').next().unwrap_or(&slug_path);
        let (_, items) = self.search_raw(slug_tail, 1, 5, "", "all")?;
        for item in items {
            if value_string(item.get("path")).eq_ignore_ascii_case(&slug_path) {
                let uuid = value_string(item.get("uuid"));
                if !uuid.is_empty() {
                    return Ok(Some(uuid));
                }
            }
        }
        Ok(None)
    }

    pub fn fetch_project_detail(&self, project_uuid: &str) -> Result<Option<OshwProject>> {
        let data = self.get_json(&format!("{OSHWHUB_BASE}/api/project/{project_uuid}"), None)?;
        let origin = data
            .get("result")
            .and_then(|result| result.get("origin"))
            .map(|value| value_string(Some(value)))
            .unwrap_or_else(|| "std".to_owned())
            .to_ascii_lowercase();
        let pro_images = if origin == "pro" {
            Some(self.get_json(
                &format!("{OSHWHUB_BASE}/api/project/{project_uuid}/proImages"),
                None,
            )?)
        } else {
            None
        };
        Ok(parse_project_detail(&data, pro_images.as_ref()))
    }

    pub fn fetch_std_document_primitives(&self, doc_uuid: &str) -> Result<Option<Value>> {
        let body = self.get_json(&format!("https://lceda.cn/api/documents/{doc_uuid}"), None)?;
        if body
            .get("success")
            .and_then(Value::as_bool)
            .unwrap_or(false)
        {
            return Ok(body
                .get("result")
                .filter(|value| value.is_object())
                .cloned());
        }
        Ok(None)
    }

    pub fn search(&self, seed: &HardwareSeed, limit: usize) -> Result<OshwSearchResult> {
        search_oshwhub(seed, limit, self)
    }
}

/// Parse the public detail response without performing network I/O. `pro_images`
/// is the optional response from `/proImages` for professional edition projects.
pub fn parse_project_detail(data: &Value, pro_images: Option<&Value>) -> Option<OshwProject> {
    let result = data.get("result")?.as_object()?;
    let uid = value_string(result.get("uuid"));
    if uid.is_empty() {
        return None;
    }
    let origin = value_string(result.get("origin")).to_ascii_lowercase();
    let origin = if origin.is_empty() { "std" } else { &origin };
    let is_pro = origin == "pro";
    let path = value_string(result.get("path"));
    let path = path.trim_matches('/');
    let url = if path.is_empty() {
        format!("{OSHWHUB_BASE}/project/{uid}")
    } else {
        format!("{OSHWHUB_BASE}/{path}")
    };
    let cover_url = normalize_cdn_url(&value_string(result.get("thumb")));
    let cover_url = if cover_url.is_empty() {
        DEFAULT_COVER.to_owned()
    } else {
        cover_url
    };
    let owner = result
        .get("owner")
        .or_else(|| result.get("creator"))
        .cloned()
        .unwrap_or_else(|| json!({}));
    let mut author = value_string(owner.get("nickname"));
    if author.is_empty() {
        author = value_string(owner.get("username"));
    }
    if author.is_empty() {
        author = "开源创客".to_owned();
    }
    let count = result.get("count").cloned().unwrap_or_else(|| json!({}));

    let mut pcb_uuids = Vec::new();
    let mut schematic_uuids = Vec::new();
    let mut bom_rows = Vec::new();
    if is_pro {
        if let Some(boards) = pro_images
            .and_then(|value| value.get("result"))
            .and_then(|value| value.get("boards"))
            .and_then(Value::as_array)
        {
            for board in boards {
                let schematic = board.get("schematic").cloned().unwrap_or_else(|| json!({}));
                if let Some(documents) = schematic.get("documents").and_then(Value::as_array) {
                    for document in documents {
                        push_unique_nonempty(
                            &mut schematic_uuids,
                            value_string(document.get("uuid")),
                        );
                    }
                }
                let pcb_info = board.get("pcb_info").cloned().unwrap_or_else(|| json!({}));
                let mut pcb_uuid = value_string(pcb_info.get("uuid"));
                if pcb_uuid.is_empty() {
                    pcb_uuid = value_string(board.get("pcb"));
                }
                push_unique_nonempty(&mut pcb_uuids, pcb_uuid);
                if bom_rows.is_empty() {
                    let holder = schematic
                        .get("boms")
                        .or_else(|| pcb_info.get("boms"))
                        .cloned()
                        .unwrap_or(Value::Null);
                    bom_rows = parse_pro_boms(&holder);
                }
            }
        }
        if let Some(out_pcbs) = pro_images
            .and_then(|value| value.get("result"))
            .and_then(|value| value.get("out_pcbs"))
            .and_then(Value::as_array)
        {
            for pcb in out_pcbs {
                push_unique_nonempty(&mut pcb_uuids, value_string(pcb.get("uuid")));
            }
        }
        if let Some(out_schematics) = pro_images
            .and_then(|value| value.get("result"))
            .and_then(|value| value.get("out_schematics"))
            .and_then(Value::as_array)
        {
            for schematic in out_schematics {
                if let Some(documents) = schematic.get("documents").and_then(Value::as_array) {
                    for document in documents {
                        push_unique_nonempty(
                            &mut schematic_uuids,
                            value_string(document.get("uuid")),
                        );
                    }
                }
            }
        }
    } else {
        if let Some(documents) = result.get("version_documents").and_then(Value::as_array) {
            for document in documents {
                let uuid = value_string(document.get("uuid"));
                if uuid.is_empty() {
                    continue;
                }
                if value_u64(document.get("docType")) == 3 {
                    pcb_uuids.push(uuid);
                } else {
                    schematic_uuids.push(uuid);
                }
            }
        }
        bom_rows = parse_std_boms(result.get("boms").unwrap_or(&Value::Null));
    }

    let mut all_attachments = Vec::new();
    if let Some(attachments) = result.get("attachments").and_then(Value::as_array) {
        for attachment in attachments {
            let name = value_string(attachment.get("name")).trim().to_owned();
            let ext = value_string(attachment.get("ext"))
                .trim()
                .trim_start_matches('.')
                .to_owned();
            let src = value_string(attachment.get("src"));
            if name.is_empty() || src.trim().is_empty() {
                continue;
            }
            all_attachments.push(Attachment {
                category: classify_attachment(&name, &ext),
                name,
                ext,
                download_url: normalize_cdn_url(src.trim()),
                size_bytes: value_u64(attachment.get("size")),
            });
        }
    }

    let introduction = value_string(result.get("introduction"));
    let raw_content = value_string(result.get("content"));
    let plain_body = html_to_plain_text(&raw_content);
    let full_plain = format!(
        "{}\n{}\n{}",
        value_string(result.get("name")),
        introduction.trim(),
        plain_body
    );
    let external_code_links = extract_external_code_links(&full_plain);
    let qq_groups = extract_qq_group_contacts(&full_plain);
    let extra_parts = extract_extra_parts(&full_plain, &all_attachments, &bom_rows);
    let has_firmware = !external_code_links.is_empty()
        || all_attachments
            .iter()
            .any(|attachment| matches!(attachment.category.as_str(), "firmware" | "doc"));
    let has_eda_archive = all_attachments.iter().any(|attachment| {
        matches!(
            attachment.ext.to_ascii_lowercase().as_str(),
            "epro" | "epro2"
        )
    });
    let views = value_u64(count.get("views"));
    let likes = value_u64(count.get("like"));
    let stars = value_u64(count.get("star"));
    let completeness_score = compute_completeness_score(
        !pcb_uuids.is_empty() || has_eda_archive,
        !schematic_uuids.is_empty() || has_eda_archive,
        bom_rows.len(),
        has_firmware,
        plain_body.chars().count(),
        views,
        likes,
        stars,
        result
            .get("high_quality")
            .and_then(Value::as_bool)
            .unwrap_or(false),
    );
    let reproduction_cost_cny = result
        .get("reproduction_cost")
        .and_then(|cost| cost.get("total_cost"))
        .and_then(value_f64)
        .filter(|cost| *cost != 0.0);
    let intro = if introduction.trim().is_empty() {
        truncate_chars(plain_body.trim(), 200)
    } else {
        truncate_chars(introduction.trim(), 300)
    };

    Some(OshwProject {
        project_uuid: uid.clone(),
        name: value_string(result.get("name")).trim().to_owned(),
        url,
        cover_url,
        author,
        author_username: value_string(owner.get("username")),
        license: {
            let license = value_string(result.get("license"));
            if license.is_empty() {
                "未声明协议".into()
            } else {
                license
            }
        },
        views,
        likes,
        stars,
        is_pro,
        eda_origin: origin.to_owned(),
        introduction: intro,
        editor_url: if is_pro {
            format!("https://pro.lceda.cn/editor#id={uid}")
        } else {
            format!("https://lceda.cn/editor#project_id={uid}")
        },
        pcb_uuids,
        schematic_uuids,
        bom_count: bom_rows.len(),
        bom_preview: bom_rows.into_iter().take(15).collect(),
        extra_parts,
        all_attachments,
        external_code_links,
        reproduction_cost_cny,
        completeness_score,
        fallback_mode: false,
        similarity_reason: String::new(),
        qq_groups,
    })
}

pub fn search_oshwhub(
    seed: &HardwareSeed,
    limit: usize,
    client: &OshwHubClient,
) -> Result<OshwSearchResult> {
    let limit = limit.max(1);
    let mut tried_queries = Vec::new();
    let mut exact_candidates = Vec::new();
    let mut seen_uuids = HashSet::new();
    let mut matched_query = String::new();
    let mut direct_count = 0usize;
    let mut successful_query = false;
    let mut last_error = None;

    for direct_url in seed.direct_oshwhub_urls.iter().take(2) {
        tried_queries.push(format!("direct_url:{direct_url}"));
        match client.resolve_uuid_from_url(direct_url) {
            Ok(Some(uuid)) if seen_uuids.contains(&uuid) => {}
            Ok(Some(uuid)) => match client.fetch_project_detail(&uuid) {
                Ok(Some(project)) => {
                    seen_uuids.insert(uuid);
                    exact_candidates.push(project);
                    direct_count += 1;
                    if matched_query.is_empty() {
                        matched_query = direct_url.clone();
                    }
                }
                Ok(None) => {}
                Err(error) => last_error = Some(error),
            },
            Ok(_) => {}
            Err(error) => last_error = Some(error),
        }
    }

    if exact_candidates.len() < limit {
        for query in &seed.search_queries {
            let query = query.trim();
            if query.is_empty() {
                continue;
            }
            tried_queries.push(query.to_owned());
            let page_size = (limit.saturating_mul(2)).clamp(5, 8) as u32;
            let raw_items = match client.search_raw(query, 1, page_size, "", "all") {
                Ok((total, items)) if total > 0 && !items.is_empty() => {
                    successful_query = true;
                    items
                }
                Ok(_) => {
                    successful_query = true;
                    continue;
                }
                Err(error) => {
                    last_error = Some(error);
                    continue;
                }
            };
            let strong = raw_items
                .iter()
                .filter(|item| {
                    is_strong_exact_match(
                        query,
                        &value_string(item.get("name")),
                        &value_string(item.get("introduction")),
                    )
                })
                .cloned()
                .collect::<Vec<_>>();
            if seed.is_compound_novel && strong.is_empty() {
                continue;
            }
            let usable = if strong.is_empty() { raw_items } else { strong };
            for item in usable.into_iter().take(3.max(limit)) {
                let uuid = value_string(item.get("uuid"));
                if uuid.is_empty() || seen_uuids.contains(&uuid) {
                    continue;
                }
                match client.fetch_project_detail(&uuid) {
                    Ok(Some(project)) => {
                        seen_uuids.insert(uuid);
                        exact_candidates.push(project);
                        if matched_query.is_empty() {
                            matched_query = query.to_owned();
                        }
                    }
                    Ok(None) => {}
                    Err(error) => last_error = Some(error),
                }
                if exact_candidates.len() >= limit {
                    break;
                }
            }
            if exact_candidates.len() >= 3.min(limit) {
                break;
            }
        }
    }

    if !exact_candidates.is_empty() {
        let tail = exact_candidates.split_off(direct_count.min(exact_candidates.len()));
        exact_candidates.extend(sort_projects(tail));
        exact_candidates.truncate(limit);
        return Ok(OshwSearchResult {
            projects: exact_candidates,
            fallback_mode: false,
            matched_query,
            tried_queries,
            fallback_notice: String::new(),
        });
    }

    let fallback_top_k = 3.min(limit).max(1);
    let visual_tags = if seed.visual_tags.is_empty() {
        vec![
            "桌面摆件 灯光".to_owned(),
            "透明小电视".to_owned(),
            "RGB 律动".to_owned(),
        ]
    } else {
        dedup_strings(seed.visual_tags.clone())
    };
    let mut tag_buckets: Vec<(String, Vec<OshwProject>)> = Vec::new();
    for visual_tag in visual_tags.iter().take(5) {
        tried_queries.push(format!("visual_tag:{visual_tag}"));
        let raw_items = match client.search_raw(visual_tag, 1, 5, "views", "all") {
            Ok((_, items)) if !items.is_empty() => {
                successful_query = true;
                items
            }
            Ok(_) => {
                successful_query = true;
                match client.search_raw(visual_tag, 1, 5, "", "all") {
                    Ok((_, items)) => items,
                    Err(error) => {
                        last_error = Some(error);
                        continue;
                    }
                }
            }
            Err(error) => {
                last_error = Some(error);
                continue;
            }
        };
        let filtered = raw_items
            .iter()
            .filter(|item| {
                let name = value_string(item.get("name"));
                !["测试板", "转接板", "最小系统", "封装库"]
                    .iter()
                    .any(|blocked| name.contains(blocked))
            })
            .cloned()
            .collect::<Vec<_>>();
        let filtered = if filtered.is_empty() {
            raw_items
        } else {
            filtered
        };
        let mut bucket = Vec::new();
        for item in filtered.into_iter().take(2) {
            let uuid = value_string(item.get("uuid"));
            if uuid.is_empty() || seen_uuids.contains(&uuid) {
                continue;
            }
            match client.fetch_project_detail(&uuid) {
                Ok(Some(mut project)) => {
                    seen_uuids.insert(uuid);
                    project.fallback_mode = true;
                    project.similarity_reason =
                        build_visual_similarity_reason(&project, visual_tag, seed);
                    bucket.push(project);
                }
                Ok(None) => {}
                Err(error) => last_error = Some(error),
            }
        }
        if !bucket.is_empty() {
            bucket = sort_projects(bucket);
            tag_buckets.push((visual_tag.clone(), bucket));
        }
    }

    let mut selected = Vec::new();
    let mut round = 0usize;
    while selected.len() < fallback_top_k {
        let mut added = false;
        for (_, bucket) in &tag_buckets {
            if let Some(project) = bucket.get(round) {
                selected.push(project.clone());
                added = true;
                if selected.len() >= fallback_top_k {
                    break;
                }
            }
        }
        if !added {
            break;
        }
        round += 1;
    }
    selected = sort_projects(selected);
    selected.truncate(fallback_top_k);
    let matched_tags = tag_buckets
        .iter()
        .take(3)
        .map(|(tag, _)| tag.as_str())
        .collect::<Vec<_>>()
        .join(" / ");
    if selected.is_empty() && !successful_query {
        if let Some(error) = last_error {
            return Err(error).context("OSHWHub 精确检索与视觉近似检索均未取得有效响应");
        }
    }
    let notice = format!(
        "立创开源广场暂未找到与『{}』100% 完全同款的现成工程；已按小白可感知的视觉外观与互动玩法（{}）为你精选 Top {} 款高完整度近似开源作品！",
        seed.inferred_project_name,
        matched_tags,
        selected.len()
    );
    Ok(OshwSearchResult {
        projects: selected,
        fallback_mode: true,
        matched_query: matched_tags,
        tried_queries,
        fallback_notice: notice,
    })
}

pub fn discover_with_client(
    seed: HardwareSeed,
    limit: usize,
    client: &OshwHubClient,
) -> Result<Discovery> {
    let search = client.search(&seed, limit)?;
    Ok(Discovery { seed, search })
}

pub fn materialize_candidate(
    project: &OshwProject,
    work_dir: impl AsRef<Path>,
) -> Result<MaterializedProject> {
    materialize_candidate_with_client(project, work_dir, &OshwHubClient::new())
}

pub fn materialize_candidate_with_client(
    project: &OshwProject,
    work_dir: impl AsRef<Path>,
    client: &OshwHubClient,
) -> Result<MaterializedProject> {
    let work_dir = work_dir.as_ref();
    fs::create_dir_all(work_dir).with_context(|| format!("创建目录 {}", work_dir.display()))?;
    let slug = slugify(&project.name);
    let mut archive_error = None;

    for attachment in &project.all_attachments {
        if !attachment.ext.eq_ignore_ascii_case("epro2") || attachment.download_url.is_empty() {
            continue;
        }
        let destination = work_dir.join(format!("{slug}.epro2"));
        match download_attachment(client, attachment, &destination) {
            Ok(()) => {
                return Ok(MaterializedProject {
                    project: project.clone(),
                    source_path: destination,
                });
            }
            Err(error) => archive_error = Some(error),
        }
    }

    if !project.is_pro && !project.pcb_uuids.is_empty() {
        let mut best_document = None;
        let mut best_score = -1.0f64;
        for uuid in project.pcb_uuids.iter().take(5) {
            let Some(document) = client.fetch_std_document_primitives(uuid)? else {
                continue;
            };
            let Some(data_str) = document.get("dataStr") else {
                continue;
            };
            let parsed = parse_data_str(data_str);
            let Some(parsed) = parsed.as_ref().and_then(Value::as_object) else {
                continue;
            };
            let bbox = parsed.get("BBox").cloned().unwrap_or_else(|| json!({}));
            let area = bbox.get("width").and_then(value_f64).unwrap_or(0.0)
                * bbox.get("height").and_then(value_f64).unwrap_or(0.0);
            let shape_count = parsed
                .get("shape")
                .and_then(Value::as_array)
                .map_or(0, Vec::len);
            let score = area + shape_count as f64 * 10.0;
            if score > best_score {
                best_score = score;
                best_document = Some(document);
            }
        }
        if let Some(pcb_document) = best_document {
            let raw_boms = fetch_raw_project_boms(project, client).unwrap_or_else(|_| json!([]));
            let bundle = json!({
                "project_uuid": project.project_uuid,
                "name": project.name,
                "author": project.author,
                "author_username": project.author_username,
                "license": project.license,
                "project_url": project.url,
                "introduction": project.introduction,
                "attachments": project.all_attachments,
                "boms": raw_boms,
                "pcb_document": pcb_document,
            });
            let destination = work_dir.join(format!("{slug}_oshwhub_bundle.json"));
            let file = fs::File::create(&destination)
                .with_context(|| format!("创建 {}", destination.display()))?;
            serde_json::to_writer_pretty(file, &bundle).context("写入 OSHWHub bundle JSON")?;
            return Ok(MaterializedProject {
                project: project.clone(),
                source_path: destination,
            });
        }
    }

    if let Some(error) = archive_error {
        return Err(error).context("epro2 下载失败，且没有可落地的标准版 PCB 图元");
    }
    Err(anyhow!(
        "项目 {} 没有可用 epro2 附件或标准版 PCB dataStr",
        project.project_uuid
    ))
}

fn download_attachment(
    client: &OshwHubClient,
    attachment: &Attachment,
    destination: &Path,
) -> Result<()> {
    client.throttle()?;
    let response = client
        .client
        .get(&attachment.download_url)
        .send()
        .with_context(|| format!("下载附件 {}", attachment.name))?
        .error_for_status()
        .with_context(|| format!("附件返回错误 {}", attachment.name))?;
    let bytes = response.bytes().context("读取附件内容")?;
    if bytes.len() <= 512 {
        return Err(anyhow!(
            "附件 {} 内容过短，未作为 epro2 写入",
            attachment.name
        ));
    }
    fs::write(destination, &bytes).with_context(|| format!("写入 {}", destination.display()))?;
    Ok(())
}

fn fetch_raw_project_boms(project: &OshwProject, client: &OshwHubClient) -> Result<Value> {
    let body = client.get_json(
        &format!("{OSHWHUB_BASE}/api/project/{}", project.project_uuid),
        None,
    )?;
    let raw = body
        .get("result")
        .and_then(|result| result.get("boms"))
        .cloned()
        .unwrap_or_else(|| json!([]));
    if let Some(text) = raw.as_str() {
        if text.trim().is_empty() {
            return Ok(json!([]));
        }
        return serde_json::from_str(text).context("解析工程完整 boms 数组");
    }
    Ok(raw)
}

fn parse_data_str(value: &Value) -> Option<Value> {
    match value {
        Value::String(text) => serde_json::from_str(text).ok(),
        Value::Object(_) => Some(value.clone()),
        _ => None,
    }
}

fn normalize_cdn_url(url: &str) -> String {
    let url = url.trim();
    if url.is_empty() {
        return String::new();
    }
    if let Some(rest) = url.strip_prefix("//") {
        return format!("https://{rest}");
    }
    if url.starts_with('/') {
        return format!("{LCEDA_IMAGE_CDN}{url}");
    }
    if let Some(rest) = url.strip_prefix("http://") {
        return format!("https://{rest}");
    }
    url.to_owned()
}

fn html_to_plain_text(content: &str) -> String {
    if content.is_empty() || !(content.contains('<') && content.contains('>')) {
        return content.to_owned();
    }
    let document = Html::parse_fragment(content);
    let anchor_selector = Selector::parse("a[href]").expect("constant anchor selector");
    let links = document
        .select(&anchor_selector)
        .filter_map(|anchor| anchor.value().attr("href"))
        .filter(|href| href.starts_with("http"))
        .collect::<Vec<_>>();
    let mut text = document
        .root_element()
        .text()
        .map(str::trim)
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join("\n");
    if !links.is_empty() {
        text.push('\n');
        text.push_str(&links.join("\n"));
    }
    text
}

fn classify_attachment(name: &str, ext: &str) -> String {
    let low = format!("{name}.{ext}").to_ascii_lowercase();
    if [
        ".stl",
        ".step",
        ".stp",
        ".3mf",
        ".obj",
        ".sldprt",
        ".sldasm",
        ".iges",
        ".igs",
        ".dxf",
        ".dwg",
        ".epan",
        "外壳",
        "结构",
        "3d",
        "打印",
        "面板",
        "亚克力",
    ]
    .iter()
    .any(|keyword| low.contains(keyword))
    {
        return "shell_3d".into();
    }
    if [
        ".bin",
        ".hex",
        ".uf2",
        ".elf",
        ".ino",
        ".epro",
        ".epro2",
        "固件",
        "源码",
        "代码",
        "程序",
        "上位机",
        "firmware",
        "flash",
        "烧录",
        "资料包",
    ]
    .iter()
    .any(|keyword| low.contains(keyword))
    {
        return "firmware".into();
    }
    if ["gerber", "bom", "坐标"]
        .iter()
        .any(|keyword| low.contains(keyword))
    {
        return "bom_gerber".into();
    }
    if [
        ".pdf",
        ".doc",
        ".md",
        "说明",
        "教程",
        "流程图",
        "指南",
        "壁纸",
    ]
    .iter()
    .any(|keyword| low.contains(keyword))
    {
        return "doc".into();
    }
    if matches!(ext.to_ascii_lowercase().as_str(), "zip" | "7z" | "rar") {
        return "firmware".into();
    }
    "other".into()
}

fn extract_external_code_links(plain_text: &str) -> Vec<String> {
    let patterns = [
        r"https?://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",
        r"https?://gitee\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",
        r"https?://pan\.baidu\.com/s/[A-Za-z0-9_-]+",
        r"https?://pan\.quark\.cn/s/[A-Za-z0-9_-]+",
        r"https?://www\.123pan\.com/s/[A-Za-z0-9_-]+",
    ];
    let mut found = Vec::new();
    for pattern in patterns {
        let regex = Regex::new(pattern).expect("constant external link regex");
        for matched in regex.find_iter(plain_text) {
            let url = matched
                .as_str()
                .trim_end_matches(|character| {
                    matches!(character, ')' | '.' | ',' | ';' | '，' | '。' | '；' | ']')
                })
                .to_owned();
            if !found.contains(&url) {
                found.push(url);
            }
        }
    }
    found.truncate(8);
    found
}

fn extract_extra_parts(
    plain_text: &str,
    attachments: &[Attachment],
    bom_rows: &[Value],
) -> Vec<ExtraPartHint> {
    let rules = off_board_part_rules();
    let mut hints = Vec::new();
    let mut seen_names = HashSet::new();
    for (name, category, regex, tip) in rules {
        if let Some(matched) = regex.find(plain_text) {
            if seen_names.insert(name.to_owned()) {
                hints.push(ExtraPartHint {
                    name: name.to_owned(),
                    category: category.to_owned(),
                    spec_clue: format!(
                        "正文提及：{}",
                        matched
                            .as_str()
                            .split_whitespace()
                            .collect::<Vec<_>>()
                            .join(" ")
                    ),
                    buying_tip: tip.to_owned(),
                });
            }
        }
    }

    let shell_names = attachments
        .iter()
        .filter(|attachment| attachment.category == "shell_3d")
        .map(|attachment| attachment.name.clone())
        .collect::<Vec<_>>();
    if !shell_names.is_empty() && seen_names.insert("3D打印外壳 / 亚克力面板 / CNC外壳".into())
    {
        hints.push(ExtraPartHint {
            name: "3D打印外壳 / 定制面板结构件".into(),
            category: "光学/外壳结构".into(),
            spec_clue: format!("项目附件含结构文件：{}", shell_names.iter().take(3).cloned().collect::<Vec<_>>().join(", ")),
            buying_tip: "可直接下载附件中的外壳/面板文件，通过『嘉立创三维猴3D打印』或『嘉立创面板定制』一站式打样。".into(),
        });
    }

    let bom_blob = bom_rows
        .iter()
        .map(|row| {
            format!(
                "{} {}",
                value_string(row.get("name")),
                value_string(row.get("footprint"))
            )
        })
        .collect::<Vec<_>>()
        .join(" ")
        .to_ascii_lowercase();
    if bom_blob.contains("fpc")
        && !seen_names
            .iter()
            .any(|name: &String| name.contains("屏幕") || name.contains("墨水屏"))
    {
        hints.push(ExtraPartHint {
            name: "FPC排线接口对应的显示屏裸屏".into(),
            category: "显示模块".into(),
            spec_clue: "BOM 含板载 FPC 排线连接座".into(),
            buying_tip:
                "BOM 仅包含焊在板上的 FPC 插座，对应的液晶屏/墨水屏裸屏需按工程说明单独采购。"
                    .into(),
        });
    }
    if [
        "ph2.0",
        "sh1.0",
        "gh1.25",
        "bat",
        "电池座",
        "tp4056",
        "lth7",
    ]
    .iter()
    .any(|keyword| bom_blob.contains(keyword))
        && !seen_names.iter().any(|name: &String| name.contains("电池"))
    {
        hints.push(ExtraPartHint {
            name: "3.7V 锂电池（带匹配插头）".into(),
            category: "电池与供电".into(),
            spec_clue: "BOM 含锂电充电芯片/电池接口座".into(),
            buying_tip: "电路板自带锂电充放电电路，如需脱离 USB 线桌面无线摆放，请另购匹配插头尺寸的 3.7V 锂电池。".into(),
        });
    }
    if hints.is_empty() {
        hints.push(ExtraPartHint {
            name: "支持数据传输的 USB 数据线 / 烧录器".into(),
            category: "电池与供电".into(),
            spec_clue: "首次刷写开源固件必备".into(),
            buying_tip: "请准备带 D+/D- 数据线的 Type-C 线（部分充电宝附赠短线仅能充电无法被电脑识别串口烧录）。".into(),
        });
    }
    hints
}

fn off_board_part_rules() -> Vec<(&'static str, &'static str, Regex, &'static str)> {
    let definitions = [
        ("IPS/TFT 彩色液晶屏幕模块", "显示模块", r"(?i)(\d\.\d{1,2}\s*[寸英寸]+\s*(?:IPS|TFT|LCD|液晶|彩屏|圆形屏)?|(?:ST7789|ST7735|GC9A01|ILI9341)[^\n，。；,;]{0,18}|240\s*[*xX×]\s*240\s*(?:IPS|屏幕|液晶)?)", "屏幕裸屏/模块通常不在嘉立创SMT贴片BOM中，请核对尺寸、分辨率、驱动芯片型号及排线针数（如焊接式 vs 插接FPC）单独网购。"),
        ("OLED 显示屏模块", "显示模块", r"(?i)(\d\.\d{1,2}\s*[寸英寸]+\s*OLED|SSD1306|SH1106|OLED\s*(?:屏幕|显示屏|模块|裸屏))", "0.91/0.96/1.3寸 OLED 屏多为 4Pin(I2C) 或 7Pin(SPI) 成品小板/裸屏，注意核对引脚线序（GND与VCC顺序！）单独购买。"),
        ("电子墨水屏 (E-Ink) 裸屏", "显示模块", r"(?i)(\d\.\d{1,2}\s*[寸英寸]*\s*(?:三色|黑白)?墨水屏|电子纸裸屏|E-?ink\s*屏)", "墨水屏裸屏不在贴片BOM内，采购时务必核对寸数、FPC 24P排线型号与黑白/三色刷新驱动版本。"),
        ("光学分光棱镜（半透半反立方体棱镜）", "光学/外壳结构", r"(?i)(分光棱镜|半透半反(?:棱镜)?|合色棱镜|光学棱镜|\d{2}(?:\.\d)?\s*mm\s*棱镜|HoloCubic|透明小电视)", "透明小电视/伪全息摆件核心光学件（常见 25.4x25.4x25.4mm 1:1 半透半反分光棱镜，注意买『分光棱镜』而非普通合色棱镜）。"),
        ("复古辉光管（苏联/国产高压数字管）", "特色核心件", r"(?i)(IN-?\d{1,2}(?:-\d)?\s*辉光管?|QS30(?:-\d)?|QS18|辉光管)", "辉光管属于停产古董电真空器件，不在立创商城常规BOM中，需在闲鱼/淘宝按具体管型（如 IN-8-2 / IN-14 / QS30）单独配齐。"),
        ("3.7V 聚合物锂电池 / 18650 电池", "电池与供电", r"(?i)(\d{5,6}\s*(?:锂电池|软包电池|电池)|3\.7V\s*(?:锂电池|聚合物电池)|18650\s*电池|锂电池\s*\d+\s*mAh)", "电池属于禁运/非贴片物料，不会包含在立创商城元件BOM里；请按外壳仓位尺寸（如 602030 / 402030 软包锂电）及插头正负极线序另购。"),
        ("扬声器 / 腔体喇叭", "电声/执行器", r"(?i)(腔体喇叭|\d{4}\s*喇叭|[48]\s*[欧Ω]\s*\d+(?:\.\d+)?\s*W\s*(?:喇叭|扬声器)|小喇叭|扬声器)", "AI语音/音乐项目所需的腔体喇叭（如 2014 / 1510 / 8Ω 1W~2W 腔体扬声器）需按外壳预留槽位单独购买。"),
        ("3D打印外壳 / 亚克力面板 / CNC外壳", "光学/外壳结构", r"(?i)(3D\s*打印(?:外壳|结构|件)?|亚克力(?:外壳|面板|板|罩)|胡桃木(?:外壳|底座)?|CNC\s*(?:外壳|加工))", "外壳结构件不在电路板BOM中！可下载项目附件中的 .stl/.step 模型提交『嘉立创三维猴 3D打印』或『嘉立创FA面板定制』。"),
        ("钕铁硼强磁铁", "紧固与接插件", r"(?i)(强磁铁?|钕铁硼|磁铁\s*[DdΦφ]?\d+\s*[*xX×]\s*\d+|磁吸底座)", "磁吸外壳或磁悬浮项目常用的圆形钕铁硼磁铁需按直径×厚度规格单独网购，安装时注意N/S磁极方向。"),
        ("M2/M3 螺丝、铜柱与螺母紧固件", "紧固与接插件", r"(?i)(M[1234](?:\.\d)?\s*[*xX×]?\s*\d*\s*(?:螺丝|铜柱|螺母|热熔螺母)|滚花螺母|六角铜柱)", "双层板叠放或外壳固定所需的 M2/M3 螺丝、铜柱、热熔滚花螺母包建议备一盒通用规格套装。"),
        ("排针 / 排母 / 弹簧顶针 (Pogo Pin)", "紧固与接插件", r"(?i)(排针|排母|Pogo\s*Pin|弹簧顶针|FPC\s*延长线)", "上下板对插用的 2.54mm/1.27mm 排针排母或磁吸弹簧针，焊接前请核对高度防止顶住外壳。"),
        ("机械键盘轴体与键帽 / 旋钮帽", "紧固与接插件", r"(?i)(机械轴|矮轴|青轴|红轴|键帽|EC11\s*旋钮帽|铝合金旋钮帽)", "PCB BOM 里通常只有『热插拔轴座』和『EC11编码器本体』，上面的机械轴体、个性键帽和金属旋钮帽需另外购买！"),
    ];
    definitions
        .into_iter()
        .map(|(name, category, pattern, tip)| {
            (
                name,
                category,
                Regex::new(pattern).expect("constant off-board part regex"),
                tip,
            )
        })
        .collect()
}

#[allow(clippy::too_many_arguments)]
fn compute_completeness_score(
    has_pcb: bool,
    has_sch: bool,
    bom_count: usize,
    has_firmware: bool,
    doc_len: usize,
    views: u64,
    likes: u64,
    stars: u64,
    high_quality: bool,
) -> f32 {
    let mut score = 0.0f32;
    if has_pcb {
        score += 24.0;
    }
    if has_sch {
        score += 14.0;
    }
    if bom_count > 0 {
        score += 16.0;
    }
    if has_firmware {
        score += 18.0;
    }
    if doc_len >= 500 {
        score += 12.0;
    } else if doc_len >= 150 {
        score += 6.0;
    }
    if high_quality {
        score += 5.0;
    }
    let popularity = (views as f32 / 4000.0 + stars as f32 / 40.0 + likes as f32 / 30.0).min(11.0);
    ((score + popularity).min(100.0) * 10.0).round() / 10.0
}

fn is_strong_exact_match(query: &str, item_name: &str, item_intro: &str) -> bool {
    let clean_re = Regex::new(r#"[\s_\-【】()（）\"'“”]+"#).expect("constant cleanup regex");
    let query_clean = clean_re.replace(query, "").to_lowercase();
    let target = clean_re
        .replace(&format!("{item_name} {item_intro}"), "")
        .to_lowercase();
    if query_clean.is_empty() {
        return false;
    }
    if target.contains(&query_clean) {
        return true;
    }
    let en_re = Regex::new(r"[a-z0-9]{3,}").expect("constant English token regex");
    let mut tokens = en_re
        .find_iter(&query.to_lowercase())
        .map(|matched| matched.as_str().to_owned())
        .collect::<Vec<_>>();
    let han_re = Regex::new(r"[一-龥]+").expect("constant Han token regex");
    let han = han_re
        .find_iter(query)
        .map(|matched| matched.as_str())
        .collect::<Vec<_>>()
        .join("");
    let chars = han.chars().collect::<Vec<_>>();
    for pair in chars.windows(2) {
        tokens.push(pair.iter().collect::<String>());
    }
    if tokens.is_empty() {
        return true;
    }
    let hits = tokens
        .iter()
        .filter(|token| target.contains(token.as_str()))
        .count();
    hits as f64 / tokens.len() as f64 >= 0.65
}

fn build_visual_similarity_reason(
    project: &OshwProject,
    matched_tag: &str,
    seed: &HardwareSeed,
) -> String {
    let mappings = [
        ("磁悬浮", "反重力空中悬浮旋转与隔空点亮奇观"),
        ("沙漏", "重力翻转触发流光粒子逐粒滑落动效"),
        ("辉光", "赛博复古暖橙色玻璃管层叠发光数字氛围"),
        ("透明", "晶莹透明立方体棱镜悬浮成像效果"),
        ("小电视", "迷你高清彩屏动态桌面主题画面"),
        ("律动", "随音乐节拍实时跳动的赛博炫彩光影"),
        ("小智", "灵动彩屏表情与桌面语音陪伴互动"),
        ("墨水屏", "极简纸感护眼常显书桌美学"),
        ("灯光", "高颜值桌面光影氛围点缀"),
    ];
    let mut trait_hint = mappings
        .iter()
        .find(|(keyword, _)| matched_tag.contains(keyword))
        .map(|(_, description)| (*description).to_owned());
    if trait_hint.is_none() {
        trait_hint = seed
            .visual_traits
            .first()
            .cloned()
            .or_else(|| Some("酷炫桌面光影与互动体验".into()));
    }
    let mut badges = Vec::new();
    if !project.pcb_uuids.is_empty() {
        badges.push("含可直接打样PCB".to_owned());
    }
    if project.bom_count > 0 {
        badges.push(format!("含{}项BOM清单", project.bom_count));
    }
    if !project.external_code_links.is_empty()
        || project
            .all_attachments
            .iter()
            .any(|attachment| attachment.category == "firmware")
    {
        badges.push("附带固件/源码资料".into());
    }
    let badge_text = if badges.is_empty() {
        "开源图文说明齐全".into()
    } else {
        badges.join("、")
    };
    format!(
        "外观/玩法近似点：命中视觉体验标签【{}】（还原你想要的『{}』桌面感官体验）；新手友好度 {} 分（{}，累计 {} 次浏览 / {} 收藏）。",
        matched_tag,
        trait_hint.unwrap_or_default(),
        project.completeness_score,
        badge_text,
        project.views,
        project.stars
    )
}

fn sort_projects(mut projects: Vec<OshwProject>) -> Vec<OshwProject> {
    projects.sort_by(|left, right| {
        right
            .completeness_score
            .total_cmp(&left.completeness_score)
            .then_with(|| right.stars.cmp(&left.stars))
            .then_with(|| right.views.cmp(&left.views))
    });
    projects
}

fn parse_std_boms(raw: &Value) -> Vec<Value> {
    let parsed = if let Some(text) = raw.as_str() {
        if text.trim().is_empty() {
            return Vec::new();
        }
        serde_json::from_str::<Value>(text).ok()
    } else {
        Some(raw.clone())
    };
    let Some(rows) = parsed.as_ref().and_then(Value::as_array) else {
        return Vec::new();
    };
    rows.iter()
        .skip(1)
        .filter_map(Value::as_array)
        .filter(|row| row.len() >= 4)
        .map(|row| {
            let custom = row.get(4).cloned().unwrap_or_else(|| json!({}));
            json!({
                "name": value_string(row.first()),
                "quantity": row.get(1).cloned().unwrap_or_else(|| json!(1)),
                "footprint": value_string(row.get(2)),
                "designator": value_string(row.get(3)),
                "lcsc_part": value_string(custom.get("BOM_Supplier Part")),
            })
        })
        .collect()
}

fn parse_pro_boms(holder: &Value) -> Vec<Value> {
    let raw = holder.get("boms").cloned().unwrap_or(Value::Null);
    let parsed = if let Some(text) = raw.as_str() {
        serde_json::from_str::<Value>(text).ok()
    } else {
        Some(raw)
    };
    parsed
        .as_ref()
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter(|row| row.is_object())
        .map(|row| {
            json!({
                "name": first_nonempty(row, &["Name", "Value"]),
                "designator": value_string(row.get("Designator")),
                "footprint": value_string(row.get("Footprint")),
                "quantity": row.get("Quantity").cloned().unwrap_or_else(|| json!(1)),
                "lcsc_part": first_nonempty(row, &["Supplier Part", "Manufacturer Part"]),
            })
        })
        .collect()
}

fn first_nonempty(value: &Value, keys: &[&str]) -> String {
    keys.iter()
        .map(|key| value_string(value.get(*key)))
        .find(|text| !text.is_empty())
        .unwrap_or_default()
}

fn push_unique_nonempty(values: &mut Vec<String>, value: String) {
    if !value.is_empty() && !values.contains(&value) {
        values.push(value);
    }
}

fn dedup_strings(values: Vec<String>) -> Vec<String> {
    let mut output = Vec::new();
    for value in values {
        if !output.contains(&value) {
            output.push(value);
        }
    }
    output
}

fn value_string(value: Option<&Value>) -> String {
    match value.unwrap_or(&Value::Null) {
        Value::String(text) => text.clone(),
        Value::Number(number) => number.to_string(),
        Value::Bool(boolean) => boolean.to_string(),
        _ => String::new(),
    }
}

fn value_u64(value: Option<&Value>) -> u64 {
    match value.unwrap_or(&Value::Null) {
        Value::Number(number) => number.as_u64().unwrap_or(0),
        Value::String(text) => text.parse().unwrap_or(0),
        _ => 0,
    }
}

fn value_f64(value: &Value) -> Option<f64> {
    match value {
        Value::Number(number) => number.as_f64(),
        Value::String(text) => text.parse().ok(),
        _ => None,
    }
}

fn truncate_chars(value: &str, max_chars: usize) -> String {
    value.chars().take(max_chars).collect()
}

fn slugify(text: &str) -> String {
    let mut cleaned = String::new();
    let mut previous_underscore = false;
    for character in text.trim().chars() {
        if character.is_alphanumeric() || character == '-' {
            cleaned.push(character);
            previous_underscore = false;
        } else if !previous_underscore {
            cleaned.push('_');
            previous_underscore = true;
        }
    }
    let cleaned = cleaned
        .trim_matches('_')
        .chars()
        .take(36)
        .collect::<String>();
    let cleaned = cleaned.trim_matches('_');
    if cleaned.is_empty() {
        "firstboard_project".into()
    } else {
        cleaned.to_owned()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn strongest_match_requires_substantial_overlap() {
        assert!(is_strong_exact_match(
            "HoloCubic",
            "HoloCubic透明小电视",
            ""
        ));
        assert!(!is_strong_exact_match("磁悬浮沙漏辉光", "普通拾音灯", ""));
    }

    #[test]
    fn data_str_accepts_string_and_object_forms() {
        assert!(parse_data_str(&json!("{\"shape\":[]}")).is_some());
        assert!(parse_data_str(&json!({"shape": []})).is_some());
        assert!(parse_data_str(&json!(42)).is_none());
    }
}
