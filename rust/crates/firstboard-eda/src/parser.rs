use crate::geometry::{find_safe_signature_spot, polygon_signed_area, stitch_polylines_into_loops};
use crate::model::*;
use crate::pro;
use anyhow::{bail, Context, Result};
use regex::Regex;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::OnceLock;

pub fn analyze_and_sign<P: AsRef<Path>>(
    path: P,
    preferences: SignaturePreferences,
) -> Result<Board> {
    let mut board = load_project(path)?;
    board.keep_decorative = preferences.keep_decorative;
    find_safe_signature_spot(&mut board, &preferences);
    Ok(board)
}

pub fn load_project<P: AsRef<Path>>(path: P) -> Result<Board> {
    let source = absolute_path(path.as_ref())?;
    if !source.exists() {
        bail!("工程文件或目录不存在: {}", source.display());
    }

    let mut board = if source.is_dir() || extension_is(&source, "eprj3") {
        load_eprj3(&source)?
    } else if extension_is(&source, "epro2") || extension_is(&source, "zip") {
        pro::load_epro2(&source)?
    } else if extension_is(&source, "epcb2") || extension_is(&source, "epcb") {
        let text =
            fs::read_to_string(&source).with_context(|| format!("读取 {}", source.display()))?;
        let name = source
            .file_stem()
            .and_then(|v| v.to_str())
            .unwrap_or("EasyEDA PCB")
            .to_string();
        pro::parse_pro_board(&source, "epcb2", &name, &text)?
    } else {
        let text =
            fs::read_to_string(&source).with_context(|| format!("读取 {}", source.display()))?;
        if text.contains("||") && text.contains("\"DOCHEAD\"") {
            let name = source
                .file_stem()
                .and_then(|v| v.to_str())
                .unwrap_or("EasyEDA PCB")
                .to_string();
            pro::parse_pro_board(&source, "epcb2", &name, &text)?
        } else {
            let data: Value = serde_json::from_str(&text)
                .with_context(|| format!("解析 JSON: {}", source.display()))?;
            parse_oshwhub_or_std(data, &source)?
        }
    };

    for silk in &mut board.silkscreens {
        classify_silkscreen(silk, &board.author);
    }
    board.qq_groups = extract_qq_groups(&board.raw_source, &board.introduction);
    generate_off_board_reminders(&mut board);
    Ok(board)
}

fn absolute_path(path: &Path) -> Result<PathBuf> {
    if path.is_absolute() {
        Ok(path.to_path_buf())
    } else {
        Ok(std::env::current_dir()?.join(path))
    }
}

fn extension_is(path: &Path, expected: &str) -> bool {
    path.extension()
        .and_then(|v| v.to_str())
        .is_some_and(|v| v.eq_ignore_ascii_case(expected))
}

fn load_eprj3(source: &Path) -> Result<Board> {
    let (project_dir, index_file) = if source.is_dir() {
        let mut indexes: Vec<PathBuf> = fs::read_dir(source)?
            .filter_map(|entry| entry.ok().map(|e| e.path()))
            .filter(|p| extension_is(p, "eprj3"))
            .collect();
        indexes.sort();
        (source.to_path_buf(), indexes.first().cloned())
    } else {
        (
            source.parent().unwrap_or(source).to_path_buf(),
            Some(source.to_path_buf()),
        )
    };
    let mut project_name = project_dir
        .file_name()
        .and_then(|v| v.to_str())
        .unwrap_or("EasyEDA Project")
        .to_string();
    if let Some(index) = index_file {
        if let Ok(text) = fs::read_to_string(index) {
            if let Ok(meta) = serde_json::from_str::<Value>(&text) {
                if let Some(name) = meta
                    .get("name")
                    .and_then(Value::as_str)
                    .filter(|v| !v.is_empty())
                {
                    project_name = name.to_string();
                }
            }
        }
    }
    let epcb = find_first_epcb(&project_dir)
        .with_context(|| format!("在 {} 中未找到 pcb/*.epcb2", project_dir.display()))?;
    let text = fs::read_to_string(&epcb).with_context(|| format!("读取 {}", epcb.display()))?;
    // source_path is the original folder/index so signed export can copy the whole project.
    pro::parse_pro_board(source, "eprj3", &project_name, &text)
}

pub(crate) fn find_first_epcb(root: &Path) -> Option<PathBuf> {
    let preferred = root.join("pcb");
    let mut roots = vec![preferred, root.to_path_buf()];
    let mut seen = BTreeSet::new();
    while let Some(dir) = roots.pop() {
        if !seen.insert(dir.clone()) || !dir.is_dir() {
            continue;
        }
        let mut entries: Vec<PathBuf> = match fs::read_dir(&dir) {
            Ok(entries) => entries.filter_map(|e| e.ok().map(|v| v.path())).collect(),
            Err(_) => continue,
        };
        entries.sort();
        for path in &entries {
            if path.is_file() && (extension_is(path, "epcb2") || extension_is(path, "epcb")) {
                return Some(path.clone());
            }
        }
        for path in entries.into_iter().filter(|p| p.is_dir()) {
            roots.push(path);
        }
    }
    None
}

pub(crate) fn decode_data_str(value: &Value) -> Result<Value> {
    match value {
        Value::String(text) => {
            Ok(serde_json::from_str(text).context("dataStr 字符串不是有效 JSON")?)
        }
        Value::Object(_) => Ok(value.clone()),
        _ => bail!("dataStr 必须是 JSON 字符串或对象"),
    }
}

#[derive(Clone, Copy)]
struct StdTransform {
    min_x: f64,
    min_y: f64,
}

impl StdTransform {
    fn point(self, x: f64, y: f64) -> Point {
        Point::new(
            round_to((x - self.min_x) * STD_UNIT_TO_MM, 4),
            round_to((y - self.min_y) * STD_UNIT_TO_MM, 4),
        )
    }

    fn svg(self, path: &str) -> String {
        transform_svg_path(path, self)
    }
}

#[derive(Default)]
struct RawOutlines {
    polylines: Vec<Vec<Point>>,
    circles: Vec<(f64, f64, f64)>,
}

fn parse_oshwhub_or_std(data: Value, source: &Path) -> Result<Board> {
    let fallback_name = source
        .file_stem()
        .and_then(|v| v.to_str())
        .unwrap_or("EasyEDA Board")
        .to_string();
    let (
        source_format,
        project_name,
        author,
        license,
        project_url,
        introduction,
        attachments,
        ds_value,
    ) = if let Some(pcb) = data.get("pcb_document").filter(|v| v.is_object()) {
        (
            "oshwhub_json",
            string_at(&data, "name")
                .or_else(|| pcb.get("title").and_then(Value::as_str).map(str::to_string))
                .unwrap_or(fallback_name),
            string_at(&data, "author")
                .or_else(|| string_at(&data, "author_username"))
                .unwrap_or_default(),
            string_at(&data, "license").unwrap_or_else(|| "CC-BY-SA 4.0".into()),
            string_at(&data, "project_url").unwrap_or_default(),
            string_at(&data, "introduction").unwrap_or_default(),
            data.get("attachments")
                .and_then(Value::as_array)
                .cloned()
                .unwrap_or_default(),
            pcb.get("dataStr").cloned().unwrap_or(Value::Null),
        )
    } else if let Some(result) = data
        .get("result")
        .filter(|v| v.is_object())
        .filter(|v| v.get("dataStr").is_some())
    {
        let owner = result.get("owner").unwrap_or(&Value::Null);
        (
            "easyeda_std_json",
            string_at(result, "title").unwrap_or(fallback_name),
            owner
                .get("nickname")
                .and_then(Value::as_str)
                .unwrap_or("")
                .to_string(),
            "Open Hardware".into(),
            String::new(),
            string_at(result, "description").unwrap_or_default(),
            Vec::new(),
            result.get("dataStr").cloned().unwrap_or(Value::Null),
        )
    } else {
        (
            "easyeda_std_json",
            string_at(&data, "title")
                .or_else(|| string_at(&data, "name"))
                .unwrap_or(fallback_name),
            String::new(),
            "Open Hardware".into(),
            String::new(),
            String::new(),
            Vec::new(),
            data.get("dataStr").cloned().unwrap_or_else(|| data.clone()),
        )
    };
    let ds = decode_data_str(&ds_value)?;
    let shapes = ds
        .get("shape")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    if ds.get("shape").is_none() {
        bail!(
            "无法识别的嘉立创EDA JSON 结构（缺少 dataStr.shape）: {}",
            source.display()
        );
    }

    let mut copper_layers = BTreeSet::new();
    if let Some(layers) = ds.get("layers").and_then(Value::as_array) {
        for layer in layers.iter().filter_map(Value::as_str) {
            let p: Vec<&str> = layer.split('~').collect();
            if let Ok(id) = p.first().unwrap_or(&"").parse::<u32>() {
                let active = p.get(3).is_some_and(|v| v.eq_ignore_ascii_case("true"))
                    || p.get(5).is_some_and(|v| v.eq_ignore_ascii_case("true"));
                if matches!(id, 1 | 2) || ((21..=52).contains(&id) && active) {
                    copper_layers.insert(id);
                }
            }
        }
    }

    let mut top = RawOutlines::default();
    let mut lib = RawOutlines::default();
    for shape in shapes.iter().filter_map(Value::as_str) {
        if let Some(rest) = shape.strip_prefix("LIB~") {
            let _ = rest;
            for sub in shape.split("#@$").skip(1) {
                collect_outline(sub, &mut lib);
            }
        } else {
            collect_outline(shape, &mut top);
        }
    }
    if top.polylines.is_empty() && top.circles.is_empty() {
        top = lib;
        lib = RawOutlines::default();
    }

    let mut loops = stitch_polylines_into_loops(&top.polylines, 1.5);
    for (cx, cy, r) in &top.circles {
        loops.push(circle_points(*cx, *cy, *r, 32));
    }
    loops.sort_by(|a, b| {
        polygon_signed_area(b)
            .abs()
            .total_cmp(&polygon_signed_area(a).abs())
    });

    // Rounded beginner boards often contain untrimmed arcs. Recover a useful
    // outer envelope instead of silently shrinking the board to one segment.
    let all_points: Vec<Point> = top.polylines.iter().flatten().copied().collect();
    if all_points.len() >= 3 {
        let env = points_bbox(&all_points);
        let stitched = loops.first().map(|v| points_bbox(v)).unwrap_or_default();
        if env.width() * env.height() > 1.0
            && (stitched.width() < env.width() * 0.75 || stitched.height() < env.height() * 0.75)
        {
            let hull = convex_hull(all_points);
            if hull.len() >= 3 {
                loops.insert(0, hull);
            }
        }
    }

    let mut lib_cutouts = stitch_polylines_into_loops(&lib.polylines, 1.2);
    for (cx, cy, r) in &lib.circles {
        lib_cutouts.push(circle_points(*cx, *cy, *r, 24));
    }
    if let Some(outer) = loops.first() {
        let outer_area = polygon_signed_area(outer).abs();
        for cut in lib_cutouts {
            if polygon_signed_area(&cut).abs() < outer_area * 0.5 {
                loops.push(cut);
            }
        }
    }

    let bbox = ds.get("BBox").unwrap_or(&Value::Null);
    let (min_x, min_y, max_x, max_y) = if let Some(outer) = loops.first() {
        let b = points_bbox(outer);
        (b.min_x, b.min_y, b.max_x, b.max_y)
    } else {
        let x = number_at(bbox, "x", 0.0);
        let y = number_at(bbox, "y", 0.0);
        (
            x,
            y,
            x + number_at(bbox, "width", 200.0),
            y + number_at(bbox, "height", 200.0),
        )
    };
    let transform = StdTransform { min_x, min_y };
    let width_mm = round_to((max_x - min_x) * STD_UNIT_TO_MM, 3);
    let height_mm = round_to((max_y - min_y) * STD_UNIT_TO_MM, 3);
    let mut board = Board {
        source_format: source_format.into(),
        source_path: source.to_string_lossy().into_owned(),
        project_name,
        author: if author.is_empty() {
            "立创开源广场创作者".into()
        } else {
            author
        },
        license,
        project_url,
        introduction,
        width_mm,
        height_mm,
        copper_layers: (copper_layers.len().max(1)) as u32,
        pads: Vec::new(),
        tracks: Vec::new(),
        vias: Vec::new(),
        copper_zones: Vec::new(),
        components: Vec::new(),
        silkscreens: Vec::new(),
        bom: Vec::new(),
        attachments,
        origin_min_x_raw: min_x,
        origin_min_y_raw: min_y,
        origin_max_x_raw: max_x,
        origin_max_y_raw: max_y,
        raw_unit_to_mm: STD_UNIT_TO_MM,
        raw_y_up: false,
        raw_source: data,
        ..Board::default()
    };
    if let Some(outer) = loops.first() {
        board.outline = outer.iter().map(|p| transform.point(p.x, p.y)).collect();
        board.cutouts = loops
            .iter()
            .skip(1)
            .map(|ring| ring.iter().map(|p| transform.point(p.x, p.y)).collect())
            .collect();
    } else {
        board.outline = rectangle_points(width_mm, height_mm);
    }

    let mut component_by_designator = BTreeMap::<String, Component>::new();
    for shape_value in &shapes {
        let Some(shape) = shape_value.as_str() else {
            continue;
        };
        if shape.starts_with("LIB~") {
            let subs: Vec<&str> = shape.split("#@$").collect();
            let head: Vec<&str> = subs[0].split('~').collect();
            let cx = parse_f64(head.get(1), 0.0);
            let cy = parse_f64(head.get(2), 0.0);
            let center = transform.point(cx, cy);
            let rotation = parse_f64(head.get(4), 0.0);
            let id = head
                .get(6)
                .filter(|v| !v.is_empty())
                .copied()
                .unwrap_or("")
                .to_string();
            let side = if head.get(10) == Some(&"2") {
                "bottom"
            } else {
                "top"
            }
            .to_string();
            let attrs = parse_lib_attributes(head.get(3).copied().unwrap_or(""));
            let mut designator = String::new();
            let mut value = String::new();
            let mut pad_boxes = Vec::new();
            for sub in subs.iter().skip(1) {
                if sub.starts_with("TEXT~P~") {
                    designator = sub.split('~').nth(10).unwrap_or("").trim().to_string();
                } else if sub.starts_with("TEXT~N~") {
                    value = sub.split('~').nth(10).unwrap_or("").trim().to_string();
                }
                parse_std_shape(sub, &mut board, transform, Some(&mut pad_boxes));
            }
            let package = attrs
                .get("package")
                .cloned()
                .filter(|v| !v.is_empty())
                .unwrap_or_else(|| "SMD".into());
            let lcsc_part = attrs
                .get("BOM_Supplier Part")
                .or_else(|| attrs.get("Supplier Part"))
                .cloned()
                .unwrap_or_default();
            let manufacturer = attrs
                .get("BOM_Manufacturer")
                .or_else(|| attrs.get("Manufacturer"))
                .cloned()
                .unwrap_or_default();
            let manufacturer_part = attrs
                .get("BOM_Manufacturer Part")
                .or_else(|| attrs.get("Manufacturer Part"))
                .cloned()
                .unwrap_or_default();
            let part_class = attrs
                .get("BOM_JLCPCB Part Class")
                .cloned()
                .unwrap_or_default();
            let (difficulty, reason) = classify_package_difficulty(&package);
            let designator = if designator.is_empty() {
                format!("U{}", board.components.len() + 1)
            } else {
                designator
            };
            let bbox_mm = combine_boxes(&pad_boxes).or_else(|| {
                Some(BBox::new(
                    center.x - 0.8,
                    center.y - 0.8,
                    center.x + 0.8,
                    center.y + 0.8,
                ))
            });
            let component = Component {
                id: if id.is_empty() {
                    format!("comp_{}", board.components.len())
                } else {
                    id
                },
                designator: designator.clone(),
                name: if value.is_empty() {
                    if manufacturer_part.is_empty() {
                        package.clone()
                    } else {
                        manufacturer_part.clone()
                    }
                } else {
                    value
                },
                package,
                side,
                x_mm: center.x,
                y_mm: center.y,
                rotation_deg: rotation,
                lcsc_part,
                manufacturer,
                manufacturer_part,
                part_class,
                bbox_mm,
                difficulty,
                difficulty_reason: reason,
            };
            component_by_designator.insert(designator, component.clone());
            board.components.push(component);
        } else {
            parse_std_shape(shape, &mut board, transform, None);
        }
    }

    build_std_bom(&mut board, &component_by_designator);
    Ok(board)
}

fn collect_outline(shape: &str, target: &mut RawOutlines) {
    let p: Vec<&str> = shape.split('~').collect();
    match p.first().copied().unwrap_or("") {
        "TRACK" if p.get(2) == Some(&"10") && p.len() > 4 => {
            let points = number_list(p[4])
                .chunks(2)
                .filter_map(|v| Some(Point::new(*v.first()?, *v.get(1)?)))
                .collect::<Vec<_>>();
            if points.len() >= 2 {
                target.polylines.push(points);
            }
        }
        "ARC" if p.get(2) == Some(&"10") && p.len() > 4 => {
            let points = sample_std_svg_arc(p[4]);
            if points.len() >= 2 {
                target.polylines.push(points);
            }
        }
        "CIRCLE" if p.get(5) == Some(&"10") && p.len() > 5 => {
            target.circles.push((
                parse_f64(p.get(1), 0.0),
                parse_f64(p.get(2), 0.0),
                parse_f64(p.get(3), 0.0),
            ));
        }
        "RECT" if p.get(5) == Some(&"10") && p.len() > 5 => {
            let (x, y, w, h) = (
                parse_f64(p.get(1), 0.0),
                parse_f64(p.get(2), 0.0),
                parse_f64(p.get(3), 0.0),
                parse_f64(p.get(4), 0.0),
            );
            target.polylines.push(vec![
                Point::new(x, y),
                Point::new(x + w, y),
                Point::new(x + w, y + h),
                Point::new(x, y + h),
                Point::new(x, y),
            ]);
        }
        _ => {}
    }
}

fn parse_std_shape(
    shape: &str,
    board: &mut Board,
    tx: StdTransform,
    mut parent_pads: Option<&mut Vec<BBox>>,
) {
    let p: Vec<&str> = shape.split('~').collect();
    match p.first().copied().unwrap_or("") {
        "PAD" if p.len() >= 12 => {
            let center = tx.point(parse_f64(p.get(2), 0.0), parse_f64(p.get(3), 0.0));
            let layer = p.get(6).copied().unwrap_or("1");
            let polygon_pts_mm = number_list(p.get(10).copied().unwrap_or(""))
                .chunks(2)
                .filter_map(|v| Some(tx.point(*v.first()?, *v.get(1)?)))
                .collect();
            let pad = Pad {
                id: p
                    .get(12)
                    .filter(|v| !v.is_empty())
                    .copied()
                    .unwrap_or("")
                    .to_string(),
                shape: p.get(1).copied().unwrap_or("RECT").to_uppercase(),
                x_mm: center.x,
                y_mm: center.y,
                width_mm: round_to(parse_f64(p.get(4), 0.0) * STD_UNIT_TO_MM, 4),
                height_mm: round_to(parse_f64(p.get(5), 0.0) * STD_UNIT_TO_MM, 4),
                side: if layer == "11" {
                    "multi"
                } else if layer == "2" {
                    "bottom"
                } else {
                    "top"
                }
                .into(),
                rotation_deg: parse_f64(p.get(11), 0.0),
                hole_diameter_mm: round_to(parse_f64(p.get(9), 0.0) * 2.0 * STD_UNIT_TO_MM, 4),
                net: p.get(7).copied().unwrap_or("").into(),
                number: p.get(8).copied().unwrap_or("").into(),
                polygon_pts_mm,
            };
            if let Some(boxes) = parent_pads.as_deref_mut() {
                boxes.push(pad.bbox());
            }
            board.pads.push(pad);
        }
        "TRACK" if p.len() >= 6 => {
            let Some(layer) = std_layer(p.get(2).copied().unwrap_or("")) else {
                return;
            };
            if layer == "outline" {
                return;
            }
            let points_mm: Vec<Point> = number_list(p.get(4).copied().unwrap_or(""))
                .chunks(2)
                .filter_map(|v| Some(tx.point(*v.first()?, *v.get(1)?)))
                .collect();
            if points_mm.len() >= 2 {
                board.tracks.push(Track {
                    id: p.get(5).copied().unwrap_or("").into(),
                    points_mm,
                    layer: layer.into(),
                    width_mm: (parse_f64(p.get(1), 1.0) * STD_UNIT_TO_MM).max(0.08),
                    net: p.get(3).copied().unwrap_or("").into(),
                    svg_path_mm: String::new(),
                });
            }
        }
        "ARC" if p.len() >= 7 => {
            let Some(layer) = std_layer(p.get(2).copied().unwrap_or("")) else {
                return;
            };
            if layer == "outline" {
                return;
            }
            let raw = p.get(4).copied().unwrap_or("");
            board.tracks.push(Track {
                id: p.get(6).copied().unwrap_or("").into(),
                points_mm: sample_std_svg_arc(raw)
                    .into_iter()
                    .map(|v| tx.point(v.x, v.y))
                    .collect(),
                layer: layer.into(),
                width_mm: (parse_f64(p.get(1), 1.0) * STD_UNIT_TO_MM).max(0.08),
                net: p.get(3).copied().unwrap_or("").into(),
                svg_path_mm: tx.svg(raw),
            });
        }
        "CIRCLE" if p.len() >= 7 => {
            let Some(layer) = std_layer(p.get(5).copied().unwrap_or("")) else {
                return;
            };
            if layer == "outline" {
                return;
            }
            let center = tx.point(parse_f64(p.get(1), 0.0), parse_f64(p.get(2), 0.0));
            let radius = parse_f64(p.get(3), 0.0) * STD_UNIT_TO_MM;
            board.tracks.push(Track {
                id: p.get(6).copied().unwrap_or("").into(),
                points_mm: circle_points(center.x, center.y, radius, 24),
                layer: layer.into(),
                width_mm: (parse_f64(p.get(4), 1.0) * STD_UNIT_TO_MM).max(0.08),
                ..Track::default()
            });
        }
        "RECT" if p.len() >= 7 => {
            let Some(layer) = std_layer(p.get(5).copied().unwrap_or("")) else {
                return;
            };
            if layer == "outline" {
                return;
            }
            let x = parse_f64(p.get(1), 0.0);
            let y = parse_f64(p.get(2), 0.0);
            let w = parse_f64(p.get(3), 0.0);
            let h = parse_f64(p.get(4), 0.0);
            let points_mm = [
                Point::new(x, y),
                Point::new(x + w, y),
                Point::new(x + w, y + h),
                Point::new(x, y + h),
                Point::new(x, y),
            ]
            .into_iter()
            .map(|v| tx.point(v.x, v.y))
            .collect();
            board.tracks.push(Track {
                id: p.get(6).copied().unwrap_or("").into(),
                points_mm,
                layer: layer.into(),
                width_mm: 0.12,
                ..Track::default()
            });
        }
        "VIA" if p.len() >= 7 => {
            let center = tx.point(parse_f64(p.get(1), 0.0), parse_f64(p.get(2), 0.0));
            board.vias.push(Via {
                id: p.get(6).copied().unwrap_or("").into(),
                x_mm: center.x,
                y_mm: center.y,
                diameter_mm: parse_f64(p.get(3), 0.0) * STD_UNIT_TO_MM,
                hole_diameter_mm: parse_f64(p.get(5), 0.0) * 2.0 * STD_UNIT_TO_MM,
                net: p.get(4).copied().unwrap_or("").into(),
                is_mechanical_hole: false,
            });
        }
        "HOLE" if p.len() >= 5 => {
            let center = tx.point(parse_f64(p.get(1), 0.0), parse_f64(p.get(2), 0.0));
            let diameter = parse_f64(p.get(3), 0.0) * 2.0 * STD_UNIT_TO_MM;
            board.vias.push(Via {
                id: p.get(4).copied().unwrap_or("").into(),
                x_mm: center.x,
                y_mm: center.y,
                diameter_mm: diameter,
                hole_diameter_mm: diameter,
                is_mechanical_hole: true,
                ..Via::default()
            });
        }
        "SOLIDREGION" if p.len() >= 6 => {
            let layer = p.get(1).copied().unwrap_or("");
            let kind = p.get(4).copied().unwrap_or("").to_lowercase();
            let svg = tx.svg(p.get(3).copied().unwrap_or(""));
            if matches!(kind.as_str(), "npth" | "cutout") || layer == "11" {
                let points = crate::geometry::svg_path_points(&svg);
                if points.len() >= 3 {
                    board.cutouts.push(points);
                }
            } else if matches!(layer, "1" | "2") && kind == "solid" {
                board.copper_zones.push(CopperZone {
                    id: p.get(5).copied().unwrap_or("").into(),
                    layer: if layer == "1" {
                        "top_copper"
                    } else {
                        "bottom_copper"
                    }
                    .into(),
                    net: p.get(2).copied().unwrap_or("").into(),
                    svg_path_mm: svg,
                    ..CopperZone::default()
                });
            }
        }
        "COPPERAREA" if p.len() >= 8 => {
            let layer = p.get(2).copied().unwrap_or("");
            if !matches!(layer, "1" | "2") {
                return;
            }
            let svg = tx.svg(p.get(4).copied().unwrap_or(""));
            let points = crate::geometry::svg_path_points(&svg);
            board.copper_zones.push(CopperZone {
                id: p.get(7).copied().unwrap_or("").into(),
                layer: if layer == "1" {
                    "top_copper"
                } else {
                    "bottom_copper"
                }
                .into(),
                net: p.get(3).copied().unwrap_or("").into(),
                polygons_mm: if points.len() >= 3 {
                    vec![points]
                } else {
                    Vec::new()
                },
                svg_path_mm: svg,
                is_outline_pour: true,
            });
        }
        "TEXT" if p.len() >= 12 => {
            let layer = p.get(7).copied().unwrap_or("");
            if !matches!(layer, "3" | "4") {
                return;
            }
            let center = tx.point(parse_f64(p.get(2), 0.0), parse_f64(p.get(3), 0.0));
            let visible = p.get(12).map(|v| v.trim().to_lowercase()) != Some("none".into());
            let svg = p.get(11).copied().unwrap_or("");
            board.silkscreens.push(Silkscreen {
                id: p
                    .get(13)
                    .filter(|v| !v.is_empty())
                    .copied()
                    .map(str::to_string)
                    .unwrap_or_else(|| format!("txt_{}", board.silkscreens.len())),
                text: p.get(10).copied().unwrap_or("").into(),
                x_mm: center.x,
                y_mm: center.y,
                side: if layer == "4" { "bottom" } else { "top" }.into(),
                category: SILK_LOCKED_FUNCTIONAL.into(),
                font_size_mm: (parse_f64(p.get(9), 4.0) * STD_UNIT_TO_MM).max(0.65),
                stroke_width_mm: (parse_f64(p.get(4), 0.6) * STD_UNIT_TO_MM).max(0.1),
                rotation_deg: parse_f64(p.get(5), 0.0),
                mirror: matches!(p.get(6), Some(&"1") | Some(&"true") | Some(&"True")),
                visible,
                text_kind: p.get(1).copied().unwrap_or("L").into(),
                svg_path_mm: if visible { tx.svg(svg) } else { String::new() },
                locked: true,
                keep_by_default: true,
            });
        }
        "SVGNODE" => {
            let Some(raw) = shape.strip_prefix("SVGNODE~") else {
                return;
            };
            let Ok(node) = serde_json::from_str::<Value>(raw) else {
                return;
            };
            let layer = node.get("layerid").and_then(Value::as_str).unwrap_or("");
            if !matches!(layer, "3" | "4") {
                return;
            }
            let path = node
                .pointer("/attrs/d")
                .and_then(Value::as_str)
                .unwrap_or("");
            if path.is_empty() {
                return;
            }
            board.silkscreens.push(Silkscreen {
                id: node
                    .get("gId")
                    .and_then(Value::as_str)
                    .map(str::to_string)
                    .unwrap_or_else(|| format!("svg_{}", board.silkscreens.len())),
                text: "[装饰图案 Logo]".into(),
                x_mm: board.width_mm * 0.5,
                y_mm: board.height_mm * 0.5,
                side: if layer == "4" { "bottom" } else { "top" }.into(),
                category: SILK_DECORATIVE.into(),
                font_size_mm: 2.0,
                stroke_width_mm: 0.15,
                visible: true,
                text_kind: "GRAPHIC".into(),
                svg_path_mm: tx.svg(path),
                locked: false,
                keep_by_default: true,
                ..Silkscreen::default()
            });
        }
        _ => {}
    }
}

fn std_layer(id: &str) -> Option<&'static str> {
    match id {
        "1" => Some("top_copper"),
        "2" => Some("bottom_copper"),
        "3" => Some("top_silk"),
        "4" => Some("bottom_silk"),
        "10" => Some("outline"),
        _ => None,
    }
}

fn build_std_bom(board: &mut Board, components: &BTreeMap<String, Component>) {
    let raw_boms = board
        .raw_source
        .get("boms")
        .and_then(Value::as_array)
        .cloned()
        .unwrap_or_default();
    if raw_boms.len() >= 2 {
        for row in raw_boms.iter().skip(1).filter_map(Value::as_array) {
            if row.len() < 4 {
                continue;
            }
            let quantity = row[1]
                .as_u64()
                .or_else(|| row[1].as_str().and_then(|v| v.parse().ok()))
                .unwrap_or(1) as u32;
            let designators: Vec<String> = row[3]
                .as_str()
                .unwrap_or("")
                .split(',')
                .map(str::trim)
                .filter(|v| !v.is_empty())
                .map(str::to_string)
                .collect();
            let custom = row
                .get(4)
                .filter(|v| v.is_object())
                .cloned()
                .unwrap_or_else(|| json!({}));
            let mut footprint = row[2].as_str().unwrap_or("").trim().to_string();
            let mut lcsc = string_at(&custom, "BOM_Supplier Part").unwrap_or_default();
            let mut manufacturer_part =
                string_at(&custom, "BOM_Manufacturer Part").unwrap_or_default();
            for designator in &designators {
                if let Some(component) = components.get(designator) {
                    if lcsc.is_empty() {
                        lcsc = component.lcsc_part.clone();
                    }
                    if footprint.is_empty() {
                        footprint = component.package.clone();
                    }
                    if manufacturer_part.is_empty() {
                        manufacturer_part = component.manufacturer_part.clone();
                    }
                }
            }
            let comment = row[0].as_str().unwrap_or("").trim().to_string();
            let (difficulty, reason) = classify_package_difficulty(&footprint);
            board.bom.push(BomItem {
                comment: if comment.is_empty() {
                    if manufacturer_part.is_empty() {
                        footprint.clone()
                    } else {
                        manufacturer_part.clone()
                    }
                } else {
                    comment
                },
                designator: designators.join(","),
                footprint,
                lcsc_part: lcsc,
                quantity,
                manufacturer: string_at(&custom, "BOM_Manufacturer").unwrap_or_default(),
                manufacturer_part,
                part_class: string_at(&custom, "BOM_JLCPCB Part Class").unwrap_or_default(),
                difficulty,
                solder_tip: reason,
            });
        }
    } else {
        let mut groups = BTreeMap::<(String, String, String), BomItem>::new();
        for component in &board.components {
            let key = (
                component.name.clone(),
                component.package.clone(),
                component.lcsc_part.clone(),
            );
            let item = groups.entry(key).or_insert_with(|| BomItem {
                comment: component.name.clone(),
                footprint: component.package.clone(),
                lcsc_part: component.lcsc_part.clone(),
                manufacturer: component.manufacturer.clone(),
                manufacturer_part: component.manufacturer_part.clone(),
                part_class: component.part_class.clone(),
                difficulty: component.difficulty.clone(),
                solder_tip: component.difficulty_reason.clone(),
                ..BomItem::default()
            });
            if !item.designator.is_empty() {
                item.designator.push(',');
            }
            item.designator.push_str(&component.designator);
            item.quantity += 1;
        }
        board.bom = groups.into_values().collect();
    }
}

pub(crate) fn classify_package_difficulty(package: &str) -> (String, String) {
    let upper = package.to_uppercase();
    let hard = [
        ("0201", "0201 超微型阻容，肉眼难辨，手焊极易飞件"),
        ("01005", "01005 超微型阻容，建议使用 SMT"),
        ("0402", "0402 微型贴片，对烙铁与镊子稳度要求高"),
        ("BGA", "BGA/CSP 底部阵列封装，普通电烙铁无法焊接"),
        ("WLCSP", "WLCSP 底部阵列封装，建议使用 SMT"),
        ("QFN", "QFN/DFN 无外露引脚，建议 SMT 或热风枪"),
        ("DFN", "QFN/DFN 无外露引脚，建议 SMT 或热风枪"),
        ("LGA", "LGA 底部焊盘封装，建议 SMT"),
        ("EPAD", "底部散热焊盘需要热风枪或加热台"),
        ("ESOP", "底部散热焊盘需要热风枪或加热台"),
    ];
    for (needle, reason) in hard {
        if upper.contains(needle) {
            return ("hard".into(), reason.into());
        }
    }
    if (upper.contains("FPC") && upper.contains("0.5"))
        || ((upper.contains("TYPE-C") || upper.contains("TYPEC"))
            && (upper.contains("16P") || upper.contains("24P")))
    {
        return ("hard".into(), "0.5mm 密脚连接器，手焊容易连锡".into());
    }
    if [
        "0603", "SOT-23", "SOT23", "TSSOP", "SSOP", "MSOP", "LQFP", "TQFP", "SOIC", "SOP-",
    ]
    .iter()
    .any(|v| upper.contains(v))
    {
        return (
            "moderate".into(),
            "常规中密度贴片封装，可配合助焊膏手焊".into(),
        );
    }
    (
        "easy".into(),
        if package.trim().is_empty() {
            "常规通用封装".into()
        } else {
            "大间距贴片或直插封装，新手可手焊".into()
        },
    )
}

fn classify_silkscreen(item: &mut Silkscreen, author: &str) {
    static DESIGNATOR: OnceLock<Regex> = OnceLock::new();
    static PIN: OnceLock<Regex> = OnceLock::new();
    static AUTHOR: OnceLock<Regex> = OnceLock::new();
    static VERSION: OnceLock<Regex> = OnceLock::new();
    let designator = DESIGNATOR.get_or_init(|| Regex::new(r"(?i)^(R|C|L|U|IC|D|ZD|TVS|LED|Q|VT|MOS|SW|KEY|K|S|J|P|CN|CON|USB|TYPEC|F|FB|Y|X|XTAL|OSC|BT|BAT|B|BZ|LS|SPK|M|MK|MIC|RN|RP|VR|RV|TP|H|MH|ANT|A)\d+[A-Z]?$").unwrap());
    let pin = PIN.get_or_init(|| {
        Regex::new(r"(?i)^(GPIO\d+|IO\d+|P[A-Z]\d+|ADC\d*|PWM\d*|CH\d+|PIN\s*\d+|\d{1,2})$")
            .unwrap()
    });
    let author_re = AUTHOR.get_or_init(|| Regex::new(r"(?i)(CC-BY|GPL|LGPL|MIT\b|APACHE|CERN-OHL|OSHW|OSHWHUB|立创开源|开源广场|DESIGNED\s*BY|CREATED\s*BY|AUTHOR|COPYRIGHT|\(C\)|©|BY\s+\w{2,}|@[\w\u4e00-\u9fa5]{2,})").unwrap());
    let version = VERSION.get_or_init(|| Regex::new(r"(?i)^([Vv]\d+(\.\d+)+|REV\s*[A-Z0-9.]+|VER\s*\d+(\.\d+)*|202\d[-/.]?(0[1-9]|1[0-2])([-/.]?[0-3]\d)?)$").unwrap());
    let text = item.text.trim();
    let upper = text.to_uppercase();
    let functional = [
        "+", "-", "+-", "-+", "~", "AC", "DC", "GND", "AGND", "DGND", "PGND", "SGND", "COM", "VCC",
        "VDD", "VDDA", "VSS", "VBAT", "VBUS", "VIN", "VOUT", "VREF", "5V", "+5V", "3V3", "+3V3",
        "3.3V", "1V8", "1.8V", "12V", "24V", "TX", "RX", "TXD", "RXD", "D+", "D-", "DP", "DM",
        "SDA", "SCL", "SCK", "CLK", "MISO", "MOSI", "CS", "NSS", "RST", "RESET", "NRST", "EN",
        "BOOT", "PWR", "ON", "OFF", "IN", "OUT", "BAT+", "BAT-", "B+", "B-", "SWDIO", "SWCLK",
        "NC", "NO", "PWM", "ADC", "DAC",
    ];
    if item.text_kind == "GRAPHIC" {
        item.category = SILK_DECORATIVE.into();
        item.locked = false;
    } else if item.text_kind == "P"
        || item.text_kind == "N"
        || designator.is_match(text)
        || functional.contains(&upper.as_str())
        || pin.is_match(text)
    {
        item.category = SILK_LOCKED_FUNCTIONAL.into();
        item.locked = true;
    } else {
        let tokens: Vec<&str> = upper
            .split(|c: char| c.is_whitespace() || "/|,:.".contains(c))
            .filter(|v| !v.is_empty())
            .collect();
        if tokens.len() >= 2
            && tokens
                .iter()
                .all(|t| functional.contains(t) || pin.is_match(t))
        {
            item.category = SILK_LOCKED_FUNCTIONAL.into();
            item.locked = true;
        } else if author_re.is_match(text)
            || version.is_match(text)
            || (author.len() >= 2 && text.to_lowercase().contains(&author.to_lowercase()))
        {
            item.category = SILK_AUTHOR_ATTRIBUTION.into();
            item.locked = false;
        } else {
            item.category = SILK_DECORATIVE.into();
            item.locked = false;
        }
    }
    item.keep_by_default = true;
}

fn generate_off_board_reminders(board: &mut Board) {
    let text = board
        .components
        .iter()
        .map(|c| format!("{} {}", c.package, c.name))
        .collect::<Vec<_>>()
        .join(" ")
        .to_uppercase();
    if ["TYPE-C", "TYPEC", "USB"].iter().any(|v| text.contains(v)) {
        board.off_board_reminders.push(Reminder {
            icon: "🔌".into(),
            title: "带数据传输功能的 USB Type-C 数据线".into(),
            detail: "充电线可能没有 D+/D- 数据线；烧录或串口调试请使用数据线。".into(),
        });
    }
    if ["HDR-TH", "2.54", "2.00"].iter().any(|v| text.contains(v)) {
        board.off_board_reminders.push(Reminder {
            icon: "🧷".into(),
            title: "杜邦线 / 排母跳线与外部供电电源".into(),
            detail: "首次通电前先用万用表检查 VCC 与 GND 是否短路。".into(),
        });
    }
    if text.contains("FPC") {
        board.off_board_reminders.push(Reminder {
            icon: "🖥️".into(),
            title: "配套外接屏幕 / FPC 排线".into(),
            detail: "BOM 通常只含板载插座，屏幕模组与排线需按作者说明另购。".into(),
        });
    }
    if ["ESP32", "STM32", "CH340", "STC"]
        .iter()
        .any(|v| text.contains(v))
    {
        board.off_board_reminders.push(Reminder {
            icon: "💾".into(),
            title: "串口驱动与固件烧录软件".into(),
            detail: "焊接完成后还需安装对应驱动并刷入固件。".into(),
        });
    }
    board.off_board_reminders.push(Reminder {
        icon: "🛠️".into(),
        title: "新手手焊必备四件套耗材".into(),
        detail: "恒温电烙铁、0.6~0.8mm 松香芯焊锡丝、防静电镊子、免洗助焊膏。".into(),
    });
}

fn extract_qq_groups(raw: &Value, introduction: &str) -> Vec<firstboard_core::QQGroupContact> {
    static URL_RE: OnceLock<Regex> = OnceLock::new();
    static NUM_RE: OnceLock<Regex> = OnceLock::new();
    let url_re = URL_RE.get_or_init(|| {
        Regex::new(r#"https?://(?:qm\.qq\.com|jq\.qq\.com)/[^\s<>"'，。；）)]+"#).unwrap()
    });
    let num_re = NUM_RE.get_or_init(|| {
        Regex::new(r"(?i)(?:QQ(?:群|交流群)?|群号|交流群)\D{0,12}([1-9]\d{4,11})").unwrap()
    });
    let numbers: Vec<String> = num_re
        .captures_iter(introduction)
        .filter_map(|c| c.get(1).map(|v| v.as_str().to_string()))
        .collect();
    let mut groups = Vec::new();
    for (index, m) in url_re.find_iter(introduction).enumerate() {
        groups.push(firstboard_core::QQGroupContact {
            label: "项目 QQ 交流群".into(),
            url: m.as_str().to_string(),
            number: numbers.get(index).cloned().unwrap_or_default(),
            source: "立创开源广场项目页".into(),
        });
    }
    if groups.is_empty() {
        for number in numbers {
            groups.push(firstboard_core::QQGroupContact {
                label: "项目 QQ 交流群".into(),
                url: String::new(),
                number,
                source: "立创开源广场项目页".into(),
            });
        }
    }
    if let Some(items) = raw
        .get("qq_groups")
        .or_else(|| raw.get("qqGroups"))
        .and_then(Value::as_array)
    {
        for item in items {
            let group = firstboard_core::QQGroupContact {
                label: string_at(item, "label").unwrap_or_else(|| "项目 QQ 交流群".into()),
                url: string_at(item, "url").unwrap_or_default(),
                number: string_at(item, "number").unwrap_or_default(),
                source: string_at(item, "source").unwrap_or_else(|| "立创开源广场项目页".into()),
            };
            if !group.url.is_empty() || !group.number.is_empty() {
                groups.push(group);
            }
        }
    }
    let mut seen = BTreeSet::new();
    groups.retain(|g| seen.insert((g.url.clone(), g.number.clone())));
    groups
}

fn parse_lib_attributes(raw: &str) -> BTreeMap<String, String> {
    let parts: Vec<&str> = raw.split('`').collect();
    let mut result = BTreeMap::new();
    for pair in parts.chunks(2) {
        if pair.len() == 2 {
            result.insert(pair[0].to_string(), pair[1].to_string());
        }
    }
    result
}

pub(crate) fn string_at(value: &Value, key: &str) -> Option<String> {
    value.get(key).and_then(|v| match v {
        Value::String(s) => Some(s.clone()),
        Value::Number(_) | Value::Bool(_) => Some(v.to_string()),
        _ => None,
    })
}

pub(crate) fn number_at(value: &Value, key: &str, default: f64) -> f64 {
    value
        .get(key)
        .and_then(|v| {
            v.as_f64()
                .or_else(|| v.as_str().and_then(|s| s.parse().ok()))
        })
        .unwrap_or(default)
}

pub(crate) fn parse_f64(value: Option<&&str>, default: f64) -> f64 {
    value
        .and_then(|v| {
            if v.trim().is_empty() {
                None
            } else {
                v.parse::<f64>().ok()
            }
        })
        .unwrap_or(default)
}

pub(crate) fn number_list(raw: &str) -> Vec<f64> {
    static NUMBER_RE: OnceLock<Regex> = OnceLock::new();
    NUMBER_RE
        .get_or_init(|| Regex::new(r"[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[eE][-+]?\d+)?").unwrap())
        .find_iter(raw)
        .filter_map(|m| m.as_str().parse().ok())
        .collect()
}

fn combine_boxes(boxes: &[BBox]) -> Option<BBox> {
    let first = *boxes.first()?;
    Some(boxes.iter().skip(1).fold(first, |a, b| {
        BBox::new(
            a.min_x.min(b.min_x),
            a.min_y.min(b.min_y),
            a.max_x.max(b.max_x),
            a.max_y.max(b.max_y),
        )
    }))
}

pub(crate) fn rectangle_points(width: f64, height: f64) -> Vec<Point> {
    vec![
        Point::new(0.0, 0.0),
        Point::new(width, 0.0),
        Point::new(width, height),
        Point::new(0.0, height),
    ]
}

pub(crate) fn circle_points(cx: f64, cy: f64, radius: f64, count: usize) -> Vec<Point> {
    (0..count)
        .map(|i| {
            let angle = std::f64::consts::TAU * i as f64 / count as f64;
            Point::new(cx + radius * angle.cos(), cy + radius * angle.sin())
        })
        .collect()
}

fn convex_hull(points: Vec<Point>) -> Vec<Point> {
    let mut points = points;
    points.sort_by(|a, b| a.x.total_cmp(&b.x).then(a.y.total_cmp(&b.y)));
    points.dedup_by(|a, b| (a.x - b.x).abs() < 1e-6 && (a.y - b.y).abs() < 1e-6);
    if points.len() < 3 {
        return points;
    }
    fn cross(o: Point, a: Point, b: Point) -> f64 {
        (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x)
    }
    let mut lower = Vec::new();
    for p in &points {
        while lower.len() >= 2 && cross(lower[lower.len() - 2], lower[lower.len() - 1], *p) <= 0.0 {
            lower.pop();
        }
        lower.push(*p);
    }
    let mut upper = Vec::new();
    for p in points.iter().rev() {
        while upper.len() >= 2 && cross(upper[upper.len() - 2], upper[upper.len() - 1], *p) <= 0.0 {
            upper.pop();
        }
        upper.push(*p);
    }
    lower.pop();
    upper.pop();
    lower.extend(upper);
    lower
}

pub(crate) fn sample_std_svg_arc(path: &str) -> Vec<Point> {
    static ARC_RE: OnceLock<Regex> = OnceLock::new();
    let re = ARC_RE.get_or_init(|| Regex::new(r"(?i)M\s*([-+\d.eE]+)[\s,]+([-+\d.eE]+)\s*A\s*([-+\d.eE]+)[\s,]+([-+\d.eE]+)[\s,]+[-+\d.eE]+[\s,]+([01])[\s,]+([01])[\s,]+([-+\d.eE]+)[\s,]+([-+\d.eE]+)").unwrap());
    if let Some(c) = re.captures(path) {
        let parse = |i| {
            c.get(i)
                .and_then(|v| v.as_str().parse::<f64>().ok())
                .unwrap_or(0.0)
        };
        let (sx, sy, rx, ry, ex, ey) = (
            parse(1),
            parse(2),
            parse(3).abs(),
            parse(4).abs(),
            parse(7),
            parse(8),
        );
        let sweep = parse(6) as i32;
        let chord = (ex - sx).hypot(ey - sy);
        let radius = ((rx + ry) * 0.5).max(chord * 0.5);
        if chord > 1e-6 && radius > 1e-6 {
            let mut angle = (2.0 * (chord / (2.0 * radius)).min(1.0).asin()).to_degrees();
            if sweep == 0 {
                angle = -angle;
            }
            let mut points = vec![Point::new(sx, sy)];
            points.extend(interpolate_arc(
                Point::new(sx, sy),
                Point::new(ex, ey),
                angle,
                10,
            ));
            return points;
        }
    }
    let nums = number_list(path);
    if nums.len() >= 4 {
        vec![
            Point::new(nums[0], nums[1]),
            Point::new(nums[nums.len() - 2], nums[nums.len() - 1]),
        ]
    } else {
        Vec::new()
    }
}

pub(crate) fn interpolate_arc(
    start: Point,
    end: Point,
    angle_deg: f64,
    steps: usize,
) -> Vec<Point> {
    let dx = end.x - start.x;
    let dy = end.y - start.y;
    let chord = dx.hypot(dy);
    let theta = angle_deg.to_radians();
    if chord < 1e-6 || (theta * 0.5).sin().abs() < 1e-6 {
        return vec![end];
    }
    let radius = chord / (2.0 * (theta * 0.5).sin().abs());
    let mid = Point::new((start.x + end.x) * 0.5, (start.y + end.y) * 0.5);
    let h = (radius * radius - (chord * 0.5).powi(2)).max(0.0).sqrt();
    let (nx, ny) = (-dy / chord, dx / chord);
    let sign = if (angle_deg > 0.0 && angle_deg <= 180.0) || angle_deg < -180.0 {
        1.0
    } else {
        -1.0
    };
    let center = Point::new(mid.x + sign * h * nx, mid.y + sign * h * ny);
    let start_angle = (start.y - center.y).atan2(start.x - center.x);
    (1..=steps)
        .map(|i| {
            let angle = start_angle + theta * i as f64 / steps as f64;
            Point::new(
                center.x + radius * angle.cos(),
                center.y + radius * angle.sin(),
            )
        })
        .collect()
}

fn transform_svg_path(path: &str, tx: StdTransform) -> String {
    if path.trim().is_empty() {
        return String::new();
    }
    static TOKEN_RE: OnceLock<Regex> = OnceLock::new();
    let re = TOKEN_RE.get_or_init(|| {
        Regex::new(r"[A-Za-z]|[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[eE][-+]?\d+)?").unwrap()
    });
    let tokens: Vec<&str> = re.find_iter(path).map(|m| m.as_str()).collect();
    let mut output = Vec::new();
    let mut command = 'M';
    let mut relative = false;
    let mut current = Point::default();
    let mut subpath_start = current;
    let mut moveto_seen = false;
    let mut i = 0;
    while i < tokens.len() {
        if let Some(letter) = tokens[i].chars().next().filter(|c| c.is_alphabetic()) {
            command = letter.to_ascii_uppercase();
            relative = letter.is_lowercase();
            if !matches!(
                command,
                'M' | 'L' | 'H' | 'V' | 'C' | 'S' | 'Q' | 'T' | 'A' | 'Z'
            ) {
                command = '?';
            }
            if command == 'M' {
                moveto_seen = false;
            }
            if command == 'Z' {
                output.push("Z".into());
                current = subpath_start;
            }
            i += 1;
            continue;
        }
        let arity = match command {
            'M' | 'L' | 'T' => 2,
            'H' | 'V' => 1,
            'S' | 'Q' => 4,
            'C' => 6,
            'A' => 7,
            // Unknown/malformed commands are omitted rather than emitted empty.
            _ => 0,
        };
        if arity == 0 {
            i += 1;
            continue;
        }
        let values: Option<Vec<f64>> = (0..arity)
            .map(|offset| tokens.get(i + offset).and_then(|v| v.parse::<f64>().ok()))
            .collect();
        let Some(values) = values else { break };
        if values.iter().any(|v| !v.is_finite()) {
            i += arity;
            continue;
        }
        let absolute = |x: f64, y: f64| {
            if relative {
                Point::new(current.x + x, current.y + y)
            } else {
                Point::new(x, y)
            }
        };
        match command {
            'M' | 'L' | 'T' => {
                let raw = absolute(values[0], values[1]);
                let transformed = tx.point(raw.x, raw.y);
                let emitted = if command == 'M' && moveto_seen {
                    'L'
                } else {
                    command
                };
                output.push(format!("{emitted} {} {}", transformed.x, transformed.y));
                current = raw;
                if command == 'M' && !moveto_seen {
                    subpath_start = raw;
                    moveto_seen = true;
                }
            }
            'H' => {
                let raw = Point::new(
                    if relative {
                        current.x + values[0]
                    } else {
                        values[0]
                    },
                    current.y,
                );
                let transformed = tx.point(raw.x, raw.y);
                output.push(format!("H {}", transformed.x));
                current = raw;
            }
            'V' => {
                let raw = Point::new(
                    current.x,
                    if relative {
                        current.y + values[0]
                    } else {
                        values[0]
                    },
                );
                let transformed = tx.point(raw.x, raw.y);
                output.push(format!("V {}", transformed.y));
                current = raw;
            }
            'C' | 'S' | 'Q' => {
                let mut coordinates = Vec::new();
                let mut end = current;
                for pair in values.chunks(2) {
                    let raw = absolute(pair[0], pair[1]);
                    let transformed = tx.point(raw.x, raw.y);
                    coordinates.push(format!("{} {}", transformed.x, transformed.y));
                    end = raw;
                }
                output.push(format!("{command} {}", coordinates.join(" ")));
                current = end;
            }
            'A' => {
                let raw = absolute(values[5], values[6]);
                let transformed = tx.point(raw.x, raw.y);
                output.push(format!(
                    "A {} {} {} {} {} {} {}",
                    round_to(values[0].abs() * STD_UNIT_TO_MM, 3),
                    round_to(values[1].abs() * STD_UNIT_TO_MM, 3),
                    values[2],
                    values[3],
                    values[4],
                    transformed.x,
                    transformed.y,
                ));
                current = raw;
            }
            _ => {}
        }
        i += arity;
    }
    output.join(" ")
}
