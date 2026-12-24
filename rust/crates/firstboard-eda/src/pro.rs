use crate::geometry::{polygon_signed_area, stitch_polylines_into_loops};
use crate::model::*;
use crate::parser::{circle_points, interpolate_arc, number_at, rectangle_points, string_at};
use anyhow::{bail, Context, Result};
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::Read;
use std::path::Path;

#[derive(Debug, Clone)]
struct Record {
    head: Value,
    body: Value,
}

#[derive(Debug, Clone)]
struct Document {
    head: Value,
    records: Vec<Record>,
}

#[derive(Default)]
struct LogDocument {
    head: Value,
    records: BTreeMap<(String, String), (i64, usize, Value, Option<Value>)>,
    max_ticket: i64,
    order: usize,
}

fn parse_log_documents(text: &str) -> Vec<Document> {
    let mut raw_docs: Vec<LogDocument> = Vec::new();
    for line in text.lines() {
        let line = line.trim();
        if line.is_empty() || !line.contains("||") {
            continue;
        }
        let Some(separator) = line.find("||") else {
            continue;
        };
        let head_text = &line[..separator];
        let mut body_text = &line[separator + 2..];
        if body_text.ends_with('|') {
            body_text = &body_text[..body_text.len() - 1];
        }
        let Ok(head) = serde_json::from_str::<Value>(head_text) else {
            continue;
        };
        let record_type = head
            .get("type")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        if record_type == "DOCHEAD" {
            let doc_head = if body_text.is_empty() {
                json!({})
            } else {
                serde_json::from_str(body_text).unwrap_or_else(|_| json!({}))
            };
            raw_docs.push(LogDocument {
                max_ticket: head.get("ticket").and_then(Value::as_i64).unwrap_or(1),
                head: doc_head,
                ..LogDocument::default()
            });
            continue;
        }
        if raw_docs.is_empty() {
            raw_docs.push(LogDocument {
                head: json!({"docType": "PCB"}),
                max_ticket: 1,
                ..LogDocument::default()
            });
        }
        let doc = raw_docs.last_mut().unwrap();
        let ticket = head.get("ticket").and_then(Value::as_i64).unwrap_or(0);
        doc.max_ticket = doc.max_ticket.max(ticket);
        let id = value_id(head.get("id").unwrap_or(&Value::Null));
        let order = doc.order;
        doc.order += 1;
        let body = if body_text.is_empty() || body_text == "\"\"" {
            None
        } else {
            serde_json::from_str::<Value>(body_text)
                .ok()
                .filter(Value::is_object)
        };
        let key = (record_type, id);
        if doc.records.get(&key).is_none_or(|old| ticket >= old.0) {
            doc.records.insert(key, (ticket, order, head, body));
        }
    }

    raw_docs
        .into_iter()
        .filter_map(|doc| {
            if doc
                .records
                .contains_key(&("DELETE_DOC".into(), "DELETE_DOC".into()))
            {
                return None;
            }
            let mut alive: Vec<(usize, Value, Value)> = doc
                .records
                .into_values()
                .filter_map(|(_, order, head, body)| body.map(|b| (order, head, b)))
                .collect();
            alive.sort_by_key(|v| v.0);
            Some(Document {
                head: doc.head,
                records: alive
                    .into_iter()
                    .map(|(_, head, body)| Record { head, body })
                    .collect(),
            })
        })
        .collect()
}

fn value_id(value: &Value) -> String {
    match value {
        Value::String(v) => v.clone(),
        Value::Null => String::new(),
        _ => value.to_string(),
    }
}

pub(crate) fn load_epro2(source: &Path) -> Result<Board> {
    let file = fs::File::open(source).with_context(|| format!("打开 {}", source.display()))?;
    let mut archive = zip::ZipArchive::new(file)
        .with_context(|| format!("无效 .epro2 ZIP: {}", source.display()))?;
    let mut project_name = source
        .file_stem()
        .and_then(|v| v.to_str())
        .unwrap_or("EasyEDA Project")
        .to_string();
    let mut pcb_text = None;
    for index in 0..archive.len() {
        let mut entry = archive.by_index(index)?;
        let name = entry.name().to_string();
        let lower = name.to_lowercase();
        if lower.ends_with(".eprj3") || lower.ends_with("project.json") {
            let mut text = String::new();
            entry.read_to_string(&mut text)?;
            if let Ok(meta) = serde_json::from_str::<Value>(&text) {
                if let Some(title) = meta
                    .get("name")
                    .and_then(Value::as_str)
                    .or_else(|| meta.pointer("/config/title").and_then(Value::as_str))
                    .filter(|v| !v.is_empty())
                {
                    project_name = title.to_string();
                }
            }
        }
        if pcb_text.is_none() && (lower.ends_with(".epcb2") || lower.ends_with(".epcb")) {
            let mut bytes = Vec::new();
            entry.read_to_end(&mut bytes)?;
            pcb_text = Some(String::from_utf8(bytes).context("PCB ticket 日志不是 UTF-8")?);
        }
    }
    let text =
        pcb_text.with_context(|| format!("在 {} 中未找到 .epcb2 / .epcb", source.display()))?;
    parse_pro_board(source, "epro2", &project_name, &text)
}

#[derive(Default, Clone)]
struct Footprint {
    title: String,
    pads: Vec<Record>,
    silks: Vec<Record>,
}

struct ProTrack {
    id: String,
    layer: u32,
    points: Vec<Point>,
    width: f64,
    net: String,
}

pub(crate) fn parse_pro_board(
    source: &Path,
    source_format: &str,
    project_name: &str,
    text: &str,
) -> Result<Board> {
    let docs = parse_log_documents(text);
    if docs.is_empty() {
        bail!("未找到有效 EasyEDA Pro ticket 文档: {}", source.display());
    }
    let mut footprints = BTreeMap::<String, Footprint>::new();
    let mut devices = BTreeMap::<String, Value>::new();
    let mut pcb: Option<&Document> = None;
    for doc in &docs {
        let doc_type = doc
            .head
            .get("docType")
            .and_then(Value::as_str)
            .unwrap_or("");
        let uuid = doc
            .head
            .get("uuid")
            .and_then(Value::as_str)
            .unwrap_or("")
            .to_string();
        match doc_type {
            "FOOTPRINT" if !uuid.is_empty() => {
                let mut footprint = Footprint::default();
                for record in &doc.records {
                    match record
                        .head
                        .get("type")
                        .and_then(Value::as_str)
                        .unwrap_or("")
                    {
                        "META" => {
                            footprint.title = string_at(&record.body, "title").unwrap_or_default()
                        }
                        "PAD" => footprint.pads.push(record.clone()),
                        "POLY"
                            if matches!(
                                record.body.get("layerId").and_then(Value::as_u64),
                                Some(3 | 4)
                            ) =>
                        {
                            footprint.silks.push(record.clone())
                        }
                        _ => {}
                    }
                }
                footprints.insert(uuid, footprint);
            }
            "DEVICE" if !uuid.is_empty() => {
                if let Some(meta) = doc
                    .records
                    .iter()
                    .find(|r| r.head.get("type").and_then(Value::as_str) == Some("META"))
                {
                    devices.insert(uuid, meta.body.clone());
                }
            }
            "PCB" => pcb = Some(doc),
            _ => {}
        }
    }
    let pcb = pcb.or_else(|| docs.last()).unwrap();

    let mut active_copper = BTreeSet::new();
    let mut outline_rings = Vec::<Vec<Point>>::new();
    let mut outline_segments = Vec::<Vec<Point>>::new();
    let mut components = BTreeMap::<String, Value>::new();
    let mut component_attrs = BTreeMap::<String, Vec<Record>>::new();
    let mut pad_nets = BTreeMap::<(String, String), String>::new();
    let mut standalone_pads = Vec::<Record>::new();
    let mut tracks = Vec::<ProTrack>::new();
    let mut vias = Vec::<Record>::new();
    let mut strings = Vec::<Record>::new();
    let mut pours = Vec::<Record>::new();

    for record in &pcb.records {
        let kind = record
            .head
            .get("type")
            .and_then(Value::as_str)
            .unwrap_or("");
        let id = value_id(record.head.get("id").unwrap_or(&Value::Null));
        let body = &record.body;
        match kind {
            "LAYER" => {
                let layer = body.get("layerId").and_then(Value::as_u64).unwrap_or(0) as u32;
                let used = body.get("use").and_then(Value::as_bool).unwrap_or(true);
                if used && (matches!(layer, 1 | 2) || (15..=44).contains(&layer)) {
                    active_copper.insert(layer);
                }
            }
            "POLY" => {
                let layer = body.get("layerId").and_then(Value::as_u64).unwrap_or(0) as u32;
                let poly_type = body.get("polyType").and_then(Value::as_str).unwrap_or("");
                for ring in decode_pro_path(body.get("path").unwrap_or(&Value::Null)) {
                    if layer == 11 || poly_type == "BOARD_OUTLINE" {
                        if ring.len() >= 3 {
                            outline_rings.push(ring);
                        } else if ring.len() == 2 {
                            outline_segments.push(ring);
                        }
                    } else if matches!(layer, 1..=4) && ring.len() >= 2 {
                        let mut points = ring.clone();
                        if ring.len() >= 3 {
                            points.push(ring[0]);
                        }
                        tracks.push(ProTrack {
                            id: id.clone(),
                            layer,
                            points,
                            width: number_at(body, "width", 6.0),
                            net: string_at(body, "netName").unwrap_or_default(),
                        });
                    }
                }
            }
            "COMPONENT" => {
                components.insert(id, body.clone());
            }
            "ATTR" => {
                let parent = string_at(body, "parentId").unwrap_or_default();
                component_attrs
                    .entry(parent)
                    .or_default()
                    .push(record.clone());
            }
            "PAD_NET" => {
                let parsed = serde_json::from_str::<Value>(&id)
                    .unwrap_or_else(|_| record.head.get("id").cloned().unwrap_or(Value::Null));
                if let Some(array) = parsed.as_array() {
                    if array.len() >= 4 {
                        pad_nets.insert(
                            (value_id(&array[1]), value_id(&array[2])),
                            string_at(body, "padNet").unwrap_or_default(),
                        );
                    }
                }
            }
            "PAD" => standalone_pads.push(record.clone()),
            "LINE" => {
                let layer = body.get("layerId").and_then(Value::as_u64).unwrap_or(1) as u32;
                let points = vec![
                    Point::new(
                        number_at(body, "startX", 0.0),
                        number_at(body, "startY", 0.0),
                    ),
                    Point::new(number_at(body, "endX", 0.0), number_at(body, "endY", 0.0)),
                ];
                if layer == 11 {
                    outline_segments.push(points);
                } else {
                    tracks.push(ProTrack {
                        id,
                        layer,
                        points,
                        width: number_at(body, "width", 8.0),
                        net: string_at(body, "netName").unwrap_or_default(),
                    });
                }
            }
            "ARC" => {
                let layer = body.get("layerId").and_then(Value::as_u64).unwrap_or(1) as u32;
                let start = Point::new(
                    number_at(body, "startX", 0.0),
                    number_at(body, "startY", 0.0),
                );
                let end = Point::new(number_at(body, "endX", 0.0), number_at(body, "endY", 0.0));
                let mut points = vec![start];
                points.extend(interpolate_arc(
                    start,
                    end,
                    number_at(body, "angle", 0.0),
                    10,
                ));
                if layer == 11 {
                    outline_segments.push(points);
                } else {
                    tracks.push(ProTrack {
                        id,
                        layer,
                        points,
                        width: number_at(body, "width", 8.0),
                        net: string_at(body, "netName").unwrap_or_default(),
                    });
                }
            }
            "VIA" => vias.push(record.clone()),
            "POUR" | "FILL" => pours.push(record.clone()),
            "STRING" => strings.push(record.clone()),
            _ => {}
        }
    }
    if !outline_segments.is_empty() {
        outline_rings.extend(stitch_polylines_into_loops(&outline_segments, 8.0));
    }
    outline_rings.sort_by(|a, b| {
        polygon_signed_area(b)
            .abs()
            .total_cmp(&polygon_signed_area(a).abs())
    });

    let mut bounds_points: Vec<Point> = outline_rings.iter().flatten().copied().collect();
    if bounds_points.is_empty() {
        for component in components.values() {
            bounds_points.push(Point::new(
                number_at(component, "x", 0.0),
                number_at(component, "y", 0.0),
            ));
        }
        bounds_points.extend(tracks.iter().flat_map(|t| t.points.iter().copied()));
        bounds_points.extend(standalone_pads.iter().map(|r| {
            Point::new(
                number_at(&r.body, "centerX", 0.0),
                number_at(&r.body, "centerY", 0.0),
            )
        }));
    }
    if bounds_points.is_empty() {
        bounds_points = vec![Point::new(0.0, 0.0), Point::new(1000.0, 1000.0)];
    }
    let bounds = points_bbox(&bounds_points);
    let transform = ProTransform {
        min_x: bounds.min_x,
        max_y: bounds.max_y,
    };
    let width_mm = round_to(bounds.width() * MIL_TO_MM, 3);
    let height_mm = round_to(bounds.height() * MIL_TO_MM, 3);
    let mut board = Board {
        source_format: source_format.into(),
        source_path: source.to_string_lossy().into_owned(),
        project_name: project_name.into(),
        author: "EasyEDA Official / Open Hardware".into(),
        license: "MIT / Open Hardware".into(),
        width_mm,
        height_mm,
        copper_layers: active_copper.len().max(2) as u32,
        origin_min_x_raw: bounds.min_x,
        origin_min_y_raw: bounds.min_y,
        origin_max_x_raw: bounds.max_x,
        origin_max_y_raw: bounds.max_y,
        raw_unit_to_mm: MIL_TO_MM,
        raw_y_up: true,
        raw_source: Value::Null,
        ..Board::default()
    };
    if let Some(outer) = outline_rings.first() {
        board.outline = outer.iter().map(|p| transform.point(*p)).collect();
        board.cutouts = outline_rings
            .iter()
            .skip(1)
            .map(|ring| ring.iter().map(|p| transform.point(*p)).collect())
            .collect();
    } else {
        board.outline = rectangle_points(width_mm, height_mm);
    }

    let mut bom_groups = BTreeMap::<(String, String, String), BomItem>::new();
    for (component_id, component) in &components {
        let component_layer = component
            .get("layerId")
            .and_then(Value::as_u64)
            .unwrap_or(1);
        let side = if component_layer == 2 {
            "bottom"
        } else {
            "top"
        };
        let mirror_x = component_layer == 2;
        let center = Point::new(
            number_at(component, "x", 0.0),
            number_at(component, "y", 0.0),
        );
        let angle = number_at(component, "angle", 0.0);
        let mut footprint_uuid = String::new();
        let mut device_uuid = String::new();
        let mut designator = String::new();
        let mut component_value = String::new();
        for attr in component_attrs.get(component_id).into_iter().flatten() {
            let key = attr.body.get("key").and_then(Value::as_str).unwrap_or("");
            let value = attr.body.get("value").and_then(Value::as_str).unwrap_or("");
            match key {
                "Footprint" => footprint_uuid = value.into(),
                "Device" => device_uuid = value.into(),
                "Designator" => designator = value.into(),
                "Name" => component_value = value.into(),
                _ => {}
            }
            let attr_layer = attr
                .body
                .get("layerId")
                .and_then(Value::as_u64)
                .unwrap_or(0);
            if attr
                .body
                .get("valueVisible")
                .and_then(Value::as_bool)
                .unwrap_or(false)
                && !value.is_empty()
                && matches!(attr_layer, 3 | 4)
            {
                let pos = transform.point(Point::new(
                    number_at(&attr.body, "x", 0.0),
                    number_at(&attr.body, "y", 0.0),
                ));
                board.silkscreens.push(Silkscreen {
                    id: value_id(attr.head.get("id").unwrap_or(&Value::Null)),
                    text: value.into(),
                    x_mm: pos.x,
                    y_mm: pos.y,
                    side: if attr_layer == 4 { "bottom" } else { "top" }.into(),
                    category: SILK_LOCKED_FUNCTIONAL.into(),
                    font_size_mm: (number_at(&attr.body, "fontSize", 40.0) * MIL_TO_MM).max(0.7),
                    stroke_width_mm: (number_at(&attr.body, "strokeWidth", 6.0) * MIL_TO_MM)
                        .max(0.12),
                    rotation_deg: number_at(&attr.body, "angle", 0.0),
                    mirror: attr
                        .body
                        .get("mirror")
                        .and_then(Value::as_bool)
                        .unwrap_or(false),
                    visible: true,
                    text_kind: if key == "Designator" {
                        "P"
                    } else if key == "Name" {
                        "N"
                    } else {
                        "L"
                    }
                    .into(),
                    locked: true,
                    keep_by_default: true,
                    ..Silkscreen::default()
                });
            }
        }
        let footprint = footprints.get(&footprint_uuid).cloned().unwrap_or_default();
        let device = devices
            .get(&device_uuid)
            .cloned()
            .unwrap_or_else(|| json!({}));
        let device_attrs = device
            .get("attributes")
            .cloned()
            .unwrap_or_else(|| json!({}));
        let package = if !footprint.title.is_empty() {
            footprint.title.clone()
        } else {
            string_at(&device_attrs, "FootprintTitle")
                .or_else(|| string_at(&device_attrs, "Package"))
                .unwrap_or_else(|| "SMD".into())
        };
        let value = if !component_value.is_empty() {
            component_value
        } else {
            string_at(&device_attrs, "Value")
                .or_else(|| string_at(&device, "title"))
                .unwrap_or_else(|| package.clone())
        };
        let lcsc = string_at(&device_attrs, "Supplier Part")
            .or_else(|| string_at(&device_attrs, "LCSC Part Name"))
            .unwrap_or_default();
        let manufacturer = string_at(&device_attrs, "Manufacturer").unwrap_or_default();
        let manufacturer_part = string_at(&device_attrs, "Manufacturer Part")
            .or_else(|| string_at(&device, "title"))
            .unwrap_or_default();
        let part_class = string_at(&device_attrs, "JLCPCB Part Class").unwrap_or_default();
        let mut pad_boxes = Vec::new();
        for pad_record in &footprint.pads {
            let local = Point::new(
                number_at(&pad_record.body, "centerX", 0.0),
                number_at(&pad_record.body, "centerY", 0.0),
            );
            let raw_center = transform_footprint_point(local, center, angle, mirror_x);
            let pos = transform.point(raw_center);
            let default_pad = pad_record
                .body
                .get("defaultPad")
                .cloned()
                .unwrap_or_else(|| json!({}));
            let hole = pad_record
                .body
                .get("hole")
                .cloned()
                .unwrap_or_else(|| json!({}));
            let hole_diameter =
                number_at(&hole, "width", 0.0).max(number_at(&hole, "height", 0.0)) * MIL_TO_MM;
            let pad_layer = pad_record
                .body
                .get("layerId")
                .and_then(Value::as_u64)
                .unwrap_or(1);
            let pad_side = if pad_layer == 12 || hole_diameter > 0.01 {
                "multi"
            } else if (pad_layer == 1 && !mirror_x) || (pad_layer == 2 && mirror_x) {
                "top"
            } else {
                "bottom"
            };
            let number = value_id(pad_record.body.get("num").unwrap_or(&Value::Null));
            let net = pad_nets
                .get(&(component_id.clone(), number.clone()))
                .cloned()
                .or_else(|| string_at(&pad_record.body, "netName"))
                .unwrap_or_default();
            let pad = Pad {
                id: format!(
                    "{}_{}",
                    component_id,
                    value_id(
                        pad_record
                            .head
                            .get("id")
                            .unwrap_or(&Value::String(number.clone()))
                    )
                ),
                shape: string_at(&default_pad, "padType")
                    .unwrap_or_else(|| "RECT".into())
                    .to_uppercase(),
                x_mm: pos.x,
                y_mm: pos.y,
                width_mm: number_at(&default_pad, "width", 30.0) * MIL_TO_MM,
                height_mm: number_at(&default_pad, "height", 30.0) * MIL_TO_MM,
                side: pad_side.into(),
                rotation_deg: (number_at(&pad_record.body, "padAngle", 0.0) + angle)
                    .rem_euclid(360.0),
                hole_diameter_mm: hole_diameter,
                net,
                number,
                polygon_pts_mm: Vec::new(),
            };
            pad_boxes.push(pad.bbox());
            board.pads.push(pad);
        }
        for silk in &footprint.silks {
            let layer = silk
                .body
                .get("layerId")
                .and_then(Value::as_u64)
                .unwrap_or(3);
            let layer_name = if (layer == 3 && mirror_x) || (layer == 4 && !mirror_x) {
                "bottom_silk"
            } else {
                "top_silk"
            };
            for ring in decode_pro_path(silk.body.get("path").unwrap_or(&Value::Null)) {
                let points_mm = ring
                    .into_iter()
                    .map(|p| transform.point(transform_footprint_point(p, center, angle, mirror_x)))
                    .collect();
                board.tracks.push(Track {
                    id: format!(
                        "{}_silk_{}",
                        component_id,
                        value_id(silk.head.get("id").unwrap_or(&Value::Null))
                    ),
                    points_mm,
                    layer: layer_name.into(),
                    width_mm: (number_at(&silk.body, "width", 5.0) * MIL_TO_MM).max(0.12),
                    ..Track::default()
                });
            }
        }
        let local_center = transform.point(center);
        let bbox_mm = combine_boxes(&pad_boxes).or_else(|| {
            Some(BBox::new(
                local_center.x - 0.8,
                local_center.y - 0.8,
                local_center.x + 0.8,
                local_center.y + 0.8,
            ))
        });
        let (difficulty, reason) = crate::parser::classify_package_difficulty(&package);
        let designator = if designator.is_empty() {
            format!("U_{}", board.components.len() + 1)
        } else {
            designator
        };
        board.components.push(Component {
            id: component_id.clone(),
            designator: designator.clone(),
            name: value.clone(),
            package: package.clone(),
            side: side.into(),
            x_mm: local_center.x,
            y_mm: local_center.y,
            rotation_deg: angle,
            lcsc_part: lcsc.clone(),
            manufacturer: manufacturer.clone(),
            manufacturer_part: manufacturer_part.clone(),
            part_class: part_class.clone(),
            bbox_mm,
            difficulty: difficulty.clone(),
            difficulty_reason: reason.clone(),
        });
        let item = bom_groups
            .entry((value.clone(), package.clone(), lcsc.clone()))
            .or_insert_with(|| BomItem {
                comment: value.clone(),
                footprint: package.clone(),
                lcsc_part: lcsc.clone(),
                manufacturer: manufacturer.clone(),
                manufacturer_part: manufacturer_part.clone(),
                part_class: part_class.clone(),
                difficulty: difficulty.clone(),
                solder_tip: reason.clone(),
                ..BomItem::default()
            });
        if !item.designator.is_empty() {
            item.designator.push(',');
        }
        item.designator.push_str(&designator);
        item.quantity += 1;
    }
    board.bom = bom_groups.into_values().collect();

    for record in standalone_pads {
        let pos = transform.point(Point::new(
            number_at(&record.body, "centerX", 0.0),
            number_at(&record.body, "centerY", 0.0),
        ));
        let default_pad = record
            .body
            .get("defaultPad")
            .cloned()
            .unwrap_or_else(|| json!({}));
        let hole = record
            .body
            .get("hole")
            .cloned()
            .unwrap_or_else(|| json!({}));
        let hole_diameter =
            number_at(&hole, "width", 0.0).max(number_at(&hole, "height", 0.0)) * MIL_TO_MM;
        let layer = record
            .body
            .get("layerId")
            .and_then(Value::as_u64)
            .unwrap_or(12);
        board.pads.push(Pad {
            id: value_id(record.head.get("id").unwrap_or(&Value::Null)),
            shape: string_at(&default_pad, "padType")
                .unwrap_or_else(|| "ELLIPSE".into())
                .to_uppercase(),
            x_mm: pos.x,
            y_mm: pos.y,
            width_mm: number_at(&default_pad, "width", 50.0) * MIL_TO_MM,
            height_mm: number_at(&default_pad, "height", 50.0) * MIL_TO_MM,
            side: if layer == 12 || hole_diameter > 0.01 {
                "multi"
            } else if layer == 2 {
                "bottom"
            } else {
                "top"
            }
            .into(),
            rotation_deg: number_at(&record.body, "padAngle", 0.0),
            hole_diameter_mm: hole_diameter,
            net: string_at(&record.body, "netName").unwrap_or_default(),
            number: value_id(record.body.get("num").unwrap_or(&Value::Null)),
            polygon_pts_mm: Vec::new(),
        });
    }
    for track in tracks {
        let Some(layer) = pro_layer(track.layer) else {
            continue;
        };
        board.tracks.push(Track {
            id: track.id,
            points_mm: track
                .points
                .into_iter()
                .map(|p| transform.point(p))
                .collect(),
            layer: layer.into(),
            width_mm: (track.width * MIL_TO_MM).max(0.1),
            net: track.net,
            svg_path_mm: String::new(),
        });
    }
    for record in vias {
        let pos = transform.point(Point::new(
            number_at(&record.body, "centerX", 0.0),
            number_at(&record.body, "centerY", 0.0),
        ));
        board.vias.push(Via {
            id: value_id(record.head.get("id").unwrap_or(&Value::Null)),
            x_mm: pos.x,
            y_mm: pos.y,
            diameter_mm: number_at(&record.body, "viaDiameter", 24.0) * MIL_TO_MM,
            hole_diameter_mm: number_at(&record.body, "holeDiameter", 12.0) * MIL_TO_MM,
            net: string_at(&record.body, "netName").unwrap_or_default(),
            is_mechanical_hole: false,
        });
    }
    for record in pours {
        let layer = record
            .body
            .get("layerId")
            .and_then(Value::as_u64)
            .unwrap_or(1) as u32;
        let Some(layer_name) = pro_layer(layer) else {
            continue;
        };
        if !matches!(layer, 1 | 2) {
            continue;
        }
        let polygons_mm: Vec<Vec<Point>> =
            decode_pro_path(record.body.get("path").unwrap_or(&Value::Null))
                .into_iter()
                .filter(|r| r.len() >= 3)
                .map(|ring| ring.into_iter().map(|p| transform.point(p)).collect())
                .collect();
        if !polygons_mm.is_empty() {
            board.copper_zones.push(CopperZone {
                id: value_id(record.head.get("id").unwrap_or(&Value::Null)),
                layer: layer_name.into(),
                net: string_at(&record.body, "netName").unwrap_or_default(),
                polygons_mm,
                svg_path_mm: String::new(),
                is_outline_pour: true,
            });
        }
    }
    for record in strings {
        let layer = record
            .body
            .get("layerId")
            .and_then(Value::as_u64)
            .unwrap_or(3);
        if !matches!(layer, 3 | 4) {
            continue;
        }
        let pos = transform.point(Point::new(
            number_at(&record.body, "x", 0.0),
            number_at(&record.body, "y", 0.0),
        ));
        board.silkscreens.push(Silkscreen {
            id: value_id(record.head.get("id").unwrap_or(&Value::Null)),
            text: string_at(&record.body, "text").unwrap_or_default(),
            x_mm: pos.x,
            y_mm: pos.y,
            side: if layer == 4 { "bottom" } else { "top" }.into(),
            category: SILK_LOCKED_FUNCTIONAL.into(),
            font_size_mm: (number_at(&record.body, "fontSize", 50.0) * MIL_TO_MM).max(0.7),
            stroke_width_mm: (number_at(&record.body, "strokeWidth", 6.0) * MIL_TO_MM).max(0.12),
            rotation_deg: number_at(&record.body, "angle", 0.0),
            mirror: record
                .body
                .get("mirror")
                .and_then(Value::as_bool)
                .unwrap_or(false),
            visible: true,
            text_kind: "L".into(),
            locked: true,
            keep_by_default: true,
            ..Silkscreen::default()
        });
    }
    Ok(board)
}

#[derive(Clone, Copy)]
struct ProTransform {
    min_x: f64,
    max_y: f64,
}
impl ProTransform {
    fn point(self, p: Point) -> Point {
        Point::new(
            round_to((p.x - self.min_x) * MIL_TO_MM, 4),
            round_to((self.max_y - p.y) * MIL_TO_MM, 4),
        )
    }
}

fn transform_footprint_point(local: Point, center: Point, angle_deg: f64, mirror: bool) -> Point {
    let x = if mirror { -local.x } else { local.x };
    let angle = angle_deg.to_radians();
    Point::new(
        center.x + x * angle.cos() - local.y * angle.sin(),
        center.y + x * angle.sin() + local.y * angle.cos(),
    )
}

fn pro_layer(layer: u32) -> Option<&'static str> {
    match layer {
        1 => Some("top_copper"),
        2 => Some("bottom_copper"),
        3 => Some("top_silk"),
        4 => Some("bottom_silk"),
        11 => Some("outline"),
        _ => None,
    }
}

fn decode_pro_path(path: &Value) -> Vec<Vec<Point>> {
    let Some(array) = path.as_array() else {
        return Vec::new();
    };
    if array.is_empty() {
        return Vec::new();
    }
    if array[0].is_array() {
        return array.iter().flat_map(decode_pro_path).collect();
    }
    let first = array[0].as_str().unwrap_or("");
    if first == "R" && array.len() >= 5 {
        let (x, y, w, h) = (
            json_f64(&array[1]),
            json_f64(&array[2]),
            json_f64(&array[3]),
            json_f64(&array[4]),
        );
        return vec![vec![
            Point::new(x, y),
            Point::new(x + w, y),
            Point::new(x + w, y - h),
            Point::new(x, y - h),
        ]];
    }
    if first == "CIRCLE" && array.len() >= 4 {
        return vec![circle_points(
            json_f64(&array[1]),
            json_f64(&array[2]),
            json_f64(&array[3]).abs(),
            28,
        )];
    }
    let mut points = Vec::new();
    let mut i = 0;
    while i < array.len() {
        if let Some(command) = array[i].as_str() {
            let upper = command.to_uppercase();
            if upper == "ARC" || upper.starts_with("ARC") {
                let angle = if upper == "ARC" && array.get(i + 1).is_some_and(Value::is_number) {
                    let angle = json_f64(&array[i + 1]);
                    i += 2;
                    angle
                } else {
                    i += 1;
                    upper[3..].parse().unwrap_or(0.0)
                };
                if i + 1 < array.len() && array[i].is_number() && array[i + 1].is_number() {
                    let end = Point::new(json_f64(&array[i]), json_f64(&array[i + 1]));
                    if let Some(start) = points.last().copied() {
                        if angle.abs() > 1.0 {
                            points.extend(interpolate_arc(start, end, angle, 8));
                        } else {
                            points.push(end);
                        }
                    } else {
                        points.push(end);
                    }
                    i += 2;
                }
            } else if upper == "C" && i + 6 < array.len() {
                points.push(Point::new(json_f64(&array[i + 5]), json_f64(&array[i + 6])));
                i += 7;
            } else {
                i += 1;
            }
        } else if array[i].is_number() && array.get(i + 1).is_some_and(Value::is_number) {
            points.push(Point::new(json_f64(&array[i]), json_f64(&array[i + 1])));
            i += 2;
        } else {
            i += 1;
        }
    }
    if points.len() > 3 {
        let first = points[0];
        let last = *points.last().unwrap();
        if (first.x - last.x).hypot(first.y - last.y) < 1e-4 {
            points.pop();
        }
    }
    if points.len() >= 2 {
        vec![points]
    } else {
        Vec::new()
    }
}

fn json_f64(value: &Value) -> f64 {
    value
        .as_f64()
        .or_else(|| value.as_str().and_then(|v| v.parse().ok()))
        .unwrap_or(0.0)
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
