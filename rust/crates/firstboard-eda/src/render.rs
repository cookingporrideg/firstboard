use crate::export::{bom_csv_string, ensure_parent, export_bom_csv};
use crate::geometry::find_safe_signature_spot;
use crate::model::*;
use anyhow::{bail, Context, Result};
use serde_json::{json, Map, Value};
use std::fmt::Write as FmtWrite;
use std::fs;
use std::path::{Path, PathBuf};

const LAYER_ORDER: [(&str, &str, &str, &str, bool); 7] = [
    (
        "top_silk",
        "顶层丝印层 (Top Silkscreen)",
        "不导电白油墨 · 专属签名层",
        "#f8fafc",
        false,
    ),
    (
        "top_mask",
        "顶层阻焊层 (Top Solder Mask)",
        "防短路绝缘漆 · 仅焊盘开窗",
        "#22c55e",
        false,
    ),
    (
        "top_copper",
        "顶层铜箔信号层 (Top Copper)",
        "真正导电层 · 走线与焊盘",
        "#f59e0b",
        true,
    ),
    (
        "fr4_core",
        "FR-4 玻纤绝缘芯板 (Core Substrate)",
        "1.6mm 坚硬骨架 · 绝缘隔热",
        "#d97706",
        false,
    ),
    (
        "bottom_copper",
        "底层铜箔信号层 (Bottom Copper)",
        "背面导电层 · 走线与 GND 覆铜",
        "#eab308",
        true,
    ),
    (
        "bottom_mask",
        "底层阻焊层 (Bottom Solder Mask)",
        "背面绝缘油墨 · 防刮防短路",
        "#16a34a",
        false,
    ),
    (
        "bottom_silk",
        "底层丝印层 (Bottom Silkscreen)",
        "背面引脚说明 · 镜像文字层",
        "#e2e8f0",
        false,
    ),
];

pub fn render_workbench<P: AsRef<Path>>(
    board: &Board,
    html_path: P,
    bom_path: impl AsRef<Path>,
    template_path: impl AsRef<Path>,
) -> Result<PathBuf> {
    let generated;
    let board = if board.signature.is_some() {
        board
    } else {
        let mut clone = board.clone();
        find_safe_signature_spot(&mut clone, &SignaturePreferences::default());
        generated = clone;
        &generated
    };
    let signature = board.signature.as_ref().context("缺少签名位置")?;
    let html_path = html_path.as_ref();
    let bom_path = bom_path.as_ref();
    let template_path = template_path.as_ref();
    export_bom_csv(board, bom_path)?;
    let bom_csv = bom_csv_string(board)?;
    let template = fs::read_to_string(template_path)
        .with_context(|| format!("读取工作台模板 {}", template_path.display()))?;
    for marker in [
        "const FB_CONFIG = /*__FIRSTBOARD_CONFIG__*/;",
        "<!--__FIRSTBOARD_LAYERS__-->",
        "__PROJECT_NAME__",
    ] {
        if !template.contains(marker) {
            bail!("工作台模板缺少标记 {marker}: {}", template_path.display());
        }
    }

    let margin = (board.width_mm.max(board.height_mm) * 0.06).max(2.2);
    let view_box = format!(
        "{:.2} {:.2} {:.2} {:.2}",
        -margin,
        -margin,
        board.width_mm + margin * 2.0,
        board.height_mm + margin * 2.0
    );
    let svgs = build_seven_layer_svgs(board, &view_box);
    let mut layers_html = String::new();
    let mut layer_config = Map::new();
    for (index, ((key, name, badge, color, conductive), svg)) in
        LAYER_ORDER.iter().zip(svgs.iter()).enumerate()
    {
        let stats = layer_stats(board, key);
        let science = layer_science(key);
        write!(
            layers_html,
            "<div class=\"layer-plate\" id=\"plate-{key}\" data-layer=\"{key}\" data-idx=\"{index}\" onclick=\"focusLayer('{key}', event)\"><div class=\"plate-tag\"><span class=\"plate-num\">L{}</span> {}</div>{svg}</div>",
            index + 1,
            escape_html(name.split(" (").next().unwrap_or(name)),
        )?;
        layer_config.insert(
            (*key).into(),
            json!({
                "index": index + 1,
                "name": name,
                "badge": badge,
                "conductive": conductive,
                "stats": stats,
                "science": science,
                "color": color,
            }),
        );
    }

    let summary = board.summary_json();
    let config = json!({
        "projectName": board.project_name,
        "sourceFormat": board.source_format,
        "sourcePath": board.source_path,
        "projectUrl": board.project_url,
        "author": board.author,
        "license": board.license,
        "widthMm": round_to(board.width_mm, 2),
        "heightMm": round_to(board.height_mm, 2),
        "signature": {
            "text": signature.text,
            "side": signature.side,
            "xMm": signature.x_mm,
            "yMm": signature.y_mm,
            "xProMil": signature.x_pro_mil,
            "yProMil": signature.y_pro_mil,
            "fontSizeMm": signature.font_size_mm,
            "fontSizeProMil": signature.font_size_pro_mil,
            "strokeWidthProMil": signature.stroke_width_pro_mil,
            "rotationDeg": signature.rotation_deg,
            "drcPassed": signature.drc_passed,
            "padCollisions": signature.pad_collisions,
            "viaCollisions": signature.via_collisions,
            "silkCollisions": signature.silk_collisions,
            "insideBoardOutline": signature.inside_board_outline,
            "clearanceMm": round_to(signature.clearance_to_nearest_obstacle_mm, 3),
            "jlcpcbManufacturable": signature.jlcpcb_manufacturable,
        },
        "bomCsv": bom_csv,
        "bomFileName": format!("FirstBoard_{}_LCSC_BOM.csv", safe_file_name(&board.project_name)),
        "qqGroups": board.qq_groups.iter().map(|g| json!({
            "label": g.label,
            "url": g.url,
            "number": g.number,
            "source": g.source,
        })).collect::<Vec<_>>(),
        "offBoardReminders": board.off_board_reminders,
        "freeSample": summary.get("free_sample").cloned().unwrap_or(Value::Null),
        "drcNonBlocking": true,
        "bridgePortStart": 49620,
        "bridgePortEnd": 49629,
        "bridgeScriptPath": "D:\\AITools\\skills\\easyeda-api\\scripts\\bridge-server.mjs",
        "extensionUrl": "https://ext.lceda.cn/item/oshwhub/run-api-gateway",
        "layers": layer_config,
    });
    let config_json = serde_json::to_string(&config)?
        .replace('&', "\\u0026")
        .replace('<', "\\u003c")
        .replace('>', "\\u003e")
        .replace('\u{2028}', "\\u2028")
        .replace('\u{2029}', "\\u2029");
    let html = template
        .replace(
            "const FB_CONFIG = /*__FIRSTBOARD_CONFIG__*/;",
            &format!("const FB_CONFIG = {config_json};"),
        )
        .replace("<!--__FIRSTBOARD_LAYERS__-->", &layers_html)
        .replace("__PROJECT_NAME__", &escape_html(&board.project_name));
    ensure_parent(html_path)?;
    fs::write(html_path, html).with_context(|| format!("写入工作台 {}", html_path.display()))?;
    Ok(html_path.to_path_buf())
}

fn build_seven_layer_svgs(board: &Board, view_box: &str) -> Vec<String> {
    let signature = board.signature.as_ref().expect("signature required");
    let board_path = board_compound_path(board);
    let top_pads: Vec<&Pad> = board
        .pads
        .iter()
        .filter(|p| matches!(p.side.as_str(), "top" | "multi"))
        .collect();
    let bottom_pads: Vec<&Pad> = board
        .pads
        .iter()
        .filter(|p| matches!(p.side.as_str(), "bottom" | "multi"))
        .collect();

    let mut top_silk = vec![format!("<path d=\"{board_path}\" fill=\"rgba(255,255,255,0.02)\" stroke=\"rgba(255,255,255,0.28)\" stroke-width=\"0.18\" stroke-dasharray=\"0.6 0.4\" fill-rule=\"evenodd\" />")];
    top_silk.extend(
        board
            .tracks
            .iter()
            .filter(|t| t.layer == "top_silk")
            .map(|t| track_svg(t, "#e2e8f0")),
    );
    top_silk.extend(
        board
            .silkscreens
            .iter()
            .filter(|s| s.visible && s.side == "top")
            .map(silk_svg),
    );
    top_silk.push(signature_svg(signature, true));

    let mut bottom_silk = vec![format!("<path d=\"{board_path}\" fill=\"rgba(255,255,255,0.02)\" stroke=\"rgba(255,255,255,0.25)\" stroke-width=\"0.18\" stroke-dasharray=\"0.6 0.4\" fill-rule=\"evenodd\" />")];
    bottom_silk.extend(
        board
            .tracks
            .iter()
            .filter(|t| t.layer == "bottom_silk")
            .map(|t| track_svg(t, "#cbd5e1")),
    );
    bottom_silk.extend(
        board
            .silkscreens
            .iter()
            .filter(|s| s.visible && s.side == "bottom")
            .map(silk_svg),
    );
    bottom_silk.push(signature_svg(signature, false));

    let top_mask = solder_mask_svg(board, &top_pads, &board_path, true);
    let bottom_mask = solder_mask_svg(board, &bottom_pads, &board_path, false);
    let top_copper = copper_svg(board, &top_pads, &board_path, true);
    let bottom_copper = copper_svg(board, &bottom_pads, &board_path, false);

    let mut drill_paths = String::new();
    for pad in board.pads.iter().filter(|p| p.hole_diameter_mm > 0.05) {
        drill_paths.push_str(&circle_subpath(
            pad.x_mm,
            pad.y_mm,
            pad.hole_diameter_mm * 0.5,
        ));
    }
    for via in &board.vias {
        drill_paths.push_str(&circle_subpath(
            via.x_mm,
            via.y_mm,
            (via.hole_diameter_mm * 0.5).max(0.12),
        ));
    }
    let core = format!("<path d=\"{board_path} {drill_paths}\" fill=\"#b48a4e\" fill-opacity=\"0.93\" stroke=\"#eab308\" stroke-width=\"0.28\" fill-rule=\"evenodd\" />");

    [
        ("top_silk", top_silk.concat()),
        ("top_mask", top_mask),
        ("top_copper", top_copper),
        ("fr4_core", core),
        ("bottom_copper", bottom_copper),
        ("bottom_mask", bottom_mask),
        ("bottom_silk", bottom_silk.concat()),
    ].into_iter().map(|(key, inner)| format!("<svg class=\"pcb-layer-svg\" data-layer=\"{key}\" viewBox=\"{view_box}\" xmlns=\"http://www.w3.org/2000/svg\">{inner}</svg>")).collect()
}

fn board_compound_path(board: &Board) -> String {
    let mut paths = Vec::new();
    if board.outline.len() >= 3 {
        paths.push(points_path(&board.outline, true));
    }
    paths.extend(
        board
            .cutouts
            .iter()
            .filter(|p| p.len() >= 3)
            .map(|p| points_path(p, true)),
    );
    if paths.is_empty() {
        paths.push(points_path(
            &crate::parser::rectangle_points(board.width_mm, board.height_mm),
            true,
        ));
    }
    paths.join(" ")
}

fn points_path(points: &[Point], closed: bool) -> String {
    let Some(first) = points.first() else {
        return String::new();
    };
    let mut path = format!("M {:.3} {:.3}", first.x, first.y);
    for point in points.iter().skip(1) {
        write!(path, " L {:.3} {:.3}", point.x, point.y).unwrap();
    }
    if closed {
        path.push_str(" Z");
    }
    path
}

fn pad_svg(pad: &Pad, fill: &str, expand: f64) -> String {
    if !pad.polygon_pts_mm.is_empty() && expand == 0.0 {
        let points = pad
            .polygon_pts_mm
            .iter()
            .map(|p| format!("{:.3},{:.3}", p.x, p.y))
            .collect::<Vec<_>>()
            .join(" ");
        return format!("<polygon points=\"{points}\" fill=\"{fill}\" />");
    }
    let width = (pad.width_mm + expand * 2.0).max(0.12);
    let height = (pad.height_mm + expand * 2.0).max(0.12);
    let rotation = if pad.rotation_deg.abs() > 0.2 {
        format!(
            " transform=\"rotate({:.1} {:.3} {:.3})\"",
            pad.rotation_deg, pad.x_mm, pad.y_mm
        )
    } else {
        String::new()
    };
    if pad.shape == "ELLIPSE" {
        format!("<ellipse cx=\"{:.3}\" cy=\"{:.3}\" rx=\"{:.3}\" ry=\"{:.3}\" fill=\"{fill}\"{rotation} />", pad.x_mm, pad.y_mm, width * 0.5, height * 0.5)
    } else {
        let radius = if pad.shape == "OVAL" {
            width.min(height) * 0.5
        } else {
            width.min(height) * 0.12
        };
        format!("<rect x=\"{:.3}\" y=\"{:.3}\" width=\"{width:.3}\" height=\"{height:.3}\" rx=\"{radius:.3}\" fill=\"{fill}\"{rotation} />", pad.x_mm - width * 0.5, pad.y_mm - height * 0.5)
    }
}

fn track_svg(track: &Track, color: &str) -> String {
    if !track.svg_path_mm.is_empty() {
        return format!("<path d=\"{}\" fill=\"none\" stroke=\"{color}\" stroke-width=\"{:.3}\" stroke-linecap=\"round\" stroke-linejoin=\"round\" />", track.svg_path_mm, track.width_mm.max(0.1));
    }
    if track.points_mm.len() < 2 {
        return String::new();
    }
    let points = track
        .points_mm
        .iter()
        .map(|p| format!("{:.3},{:.3}", p.x, p.y))
        .collect::<Vec<_>>()
        .join(" ");
    format!("<polyline points=\"{points}\" fill=\"none\" stroke=\"{color}\" stroke-width=\"{:.3}\" stroke-linecap=\"round\" stroke-linejoin=\"round\" />", track.width_mm.max(0.1))
}

fn silk_svg(item: &Silkscreen) -> String {
    let class = match item.category.as_str() {
        SILK_DECORATIVE => "silk-decorative",
        SILK_AUTHOR_ATTRIBUTION => "silk-author",
        _ => "silk-locked",
    };
    let color = if item.category == SILK_AUTHOR_ATTRIBUTION {
        "#fde68a"
    } else {
        "#f8fafc"
    };
    if !item.svg_path_mm.is_empty() {
        return format!("<g class=\"{class}\"><path d=\"{}\" fill=\"none\" stroke=\"{color}\" stroke-width=\"{:.3}\" stroke-linecap=\"round\" stroke-linejoin=\"round\" /></g>", item.svg_path_mm, item.stroke_width_mm.max(0.11));
    }
    if item.text.trim().is_empty() {
        return String::new();
    }
    let mut transform = format!("translate({:.3} {:.3})", item.x_mm, item.y_mm);
    if item.rotation_deg.abs() > 0.2 {
        write!(transform, " rotate({:.1})", -item.rotation_deg).unwrap();
    }
    if item.mirror {
        transform.push_str(" scale(-1 1)");
    }
    format!("<g class=\"{class}\" transform=\"{transform}\"><text x=\"0\" y=\"0\" fill=\"{color}\" font-size=\"{:.3}\" font-family=\"Consolas,'Microsoft YaHei',monospace\" font-weight=\"700\" dominant-baseline=\"central\" text-anchor=\"middle\">{}</text></g>", item.font_size_mm.max(0.75), escape_html(&item.text))
}

fn signature_svg(signature: &SignaturePlacement, top: bool) -> String {
    let suffix = if top { "top" } else { "bottom" };
    let display = if (signature.side == "top") == top {
        "inline"
    } else {
        "none"
    };
    let mirror = if !top { " scale(-1 1)" } else { "" };
    format!("<g id=\"svg-sig-{suffix}\" class=\"user-signature-group\" style=\"display:{display}\" transform=\"translate({:.3} {:.3}) rotate({:.1}){mirror}\"><rect id=\"svg-sig-box-{suffix}\" x=\"{:.3}\" y=\"{:.3}\" width=\"{:.3}\" height=\"{:.3}\" rx=\"0.35\" fill=\"rgba(16,185,129,0.22)\" stroke=\"#34d399\" stroke-width=\"0.16\" stroke-dasharray=\"0.35 0.2\" /><text id=\"svg-sig-text-{suffix}\" x=\"0\" y=\"0\" fill=\"#ffffff\" stroke=\"#fde047\" stroke-width=\"0.05\" font-size=\"{:.3}\" font-family=\"'Microsoft YaHei',Consolas,sans-serif\" font-weight=\"800\" dominant-baseline=\"central\" text-anchor=\"middle\">{}</text></g>",
        signature.x_mm, signature.y_mm, -signature.rotation_deg, -signature.width_mm * 0.54, -signature.height_mm * 0.58,
        signature.width_mm * 1.08, signature.height_mm * 1.16, signature.font_size_mm, escape_html(&signature.text))
}

fn solder_mask_svg(board: &Board, pads: &[&Pad], board_path: &str, top: bool) -> String {
    let id = if top {
        "mask-top-solder"
    } else {
        "mask-bot-solder"
    };
    let mut openings = pads
        .iter()
        .map(|p| pad_svg(p, "#000000", 0.06))
        .collect::<String>();
    for via in board.vias.iter().filter(|v| v.is_mechanical_hole) {
        write!(
            openings,
            "<circle cx=\"{:.3}\" cy=\"{:.3}\" r=\"{:.3}\" fill=\"#000000\" />",
            via.x_mm,
            via.y_mm,
            via.hole_diameter_mm * 0.52
        )
        .unwrap();
    }
    format!("<defs><mask id=\"{id}\"><rect x=\"-20\" y=\"-20\" width=\"{:.2}\" height=\"{:.2}\" fill=\"#ffffff\" />{openings}</mask></defs><path class=\"solder-mask-fill\" d=\"{board_path}\" fill=\"var(--mask-color,#0f7a43)\" fill-opacity=\"0.84\" stroke=\"var(--mask-stroke,#22c55e)\" stroke-width=\"0.2\" fill-rule=\"evenodd\" mask=\"url(#{id})\" />", board.width_mm + 40.0, board.height_mm + 40.0)
}

fn copper_svg(board: &Board, pads: &[&Pad], board_path: &str, top: bool) -> String {
    let layer = if top { "top_copper" } else { "bottom_copper" };
    let mut elements = vec![format!("<path d=\"{board_path}\" fill=\"rgba(245,158,11,0.03)\" stroke=\"rgba(245,158,11,0.28)\" stroke-width=\"0.14\" fill-rule=\"evenodd\" />")];
    for zone in board.copper_zones.iter().filter(|z| z.layer == layer) {
        if !zone.svg_path_mm.is_empty() {
            elements.push(format!("<path d=\"{}\" fill=\"#d97706\" fill-opacity=\"0.28\" stroke=\"#f59e0b\" stroke-width=\"0.1\" />", zone.svg_path_mm));
        } else {
            elements.extend(zone.polygons_mm.iter().map(|p| format!("<path d=\"{}\" fill=\"#d97706\" fill-opacity=\"0.28\" stroke=\"#f59e0b\" stroke-width=\"0.1\" />", points_path(p, true))));
        }
    }
    elements.extend(
        board
            .tracks
            .iter()
            .filter(|t| t.layer == layer)
            .map(|t| track_svg(t, if top { "#f59e0b" } else { "#eab308" })),
    );
    for pad in pads {
        elements.push(pad_svg(pad, "#fbbf24", 0.0));
        if pad.hole_diameter_mm > 0.05 {
            elements.push(format!(
                "<circle cx=\"{:.3}\" cy=\"{:.3}\" r=\"{:.3}\" fill=\"#0b1120\" />",
                pad.x_mm,
                pad.y_mm,
                pad.hole_diameter_mm * 0.5
            ));
        }
    }
    for via in board.vias.iter().filter(|v| !v.is_mechanical_hole) {
        elements.push(format!("<circle cx=\"{:.3}\" cy=\"{:.3}\" r=\"{:.3}\" fill=\"#fbbf24\" /><circle cx=\"{:.3}\" cy=\"{:.3}\" r=\"{:.3}\" fill=\"#0b1120\" />", via.x_mm, via.y_mm, via.diameter_mm * 0.5, via.x_mm, via.y_mm, via.hole_diameter_mm * 0.5));
    }
    elements.concat()
}

fn circle_subpath(x: f64, y: f64, radius: f64) -> String {
    format!(" M {:.3} {:.3} a {radius:.3} {radius:.3} 0 1 0 {:.3} 0 a {radius:.3} {radius:.3} 0 1 0 {:.3} 0", x - radius, y, radius * 2.0, -radius * 2.0)
}

fn layer_stats(board: &Board, key: &str) -> String {
    match key {
        "top_silk" => format!(
            "正面丝印 {} 处 + 专属签名位",
            board
                .silkscreens
                .iter()
                .filter(|s| s.visible && s.side == "top")
                .count()
        ),
        "bottom_silk" => format!(
            "背面丝印标识 {} 处",
            board
                .silkscreens
                .iter()
                .filter(|s| s.visible && s.side == "bottom")
                .count()
        ),
        "top_mask" => format!(
            "精确开窗 {} 处焊盘",
            board
                .pads
                .iter()
                .filter(|p| matches!(p.side.as_str(), "top" | "multi"))
                .count()
        ),
        "bottom_mask" => format!(
            "露铜开窗 {} 处焊盘",
            board
                .pads
                .iter()
                .filter(|p| matches!(p.side.as_str(), "bottom" | "multi"))
                .count()
        ),
        "top_copper" => format!(
            "正面走线 {} 段 · 覆铜 {} 区",
            board
                .tracks
                .iter()
                .filter(|t| t.layer == "top_copper")
                .count(),
            board
                .copper_zones
                .iter()
                .filter(|z| z.layer == "top_copper")
                .count()
        ),
        "bottom_copper" => format!(
            "背面走线 {} 段 · 覆铜 {} 区",
            board
                .tracks
                .iter()
                .filter(|t| t.layer == "bottom_copper")
                .count(),
            board
                .copper_zones
                .iter()
                .filter(|z| z.layer == "bottom_copper")
                .count()
        ),
        _ => format!(
            "板框 {:.1}×{:.1}mm · 钻孔/过孔 {} 个",
            board.width_mm,
            board.height_mm,
            board.vias.len()
        ),
    }
}

fn layer_science(key: &str) -> &'static str {
    match key {
        "top_silk" => "丝印是阻焊层上方的绝缘油墨，不导电；签名几何预检仅供参考，不阻断导出。",
        "bottom_silk" => "背面白色说明文字常用于引脚定义和作者署名，正面透视时会显示为镜像。",
        "top_mask" | "bottom_mask" => "阻焊层覆盖铜线防氧化和连锡，只在焊盘位置开窗露铜。",
        "top_copper" | "bottom_copper" => {
            "铜箔走线连接元件并通过过孔换层，大片覆铜常用于 GND 与散热。"
        }
        _ => "FR-4 玻纤芯板提供机械强度并隔离上下铜层，金属化过孔实现上下导通。",
    }
}

fn safe_file_name(name: &str) -> String {
    let result: String = name
        .chars()
        .map(|c| {
            if c.is_alphanumeric()
                || matches!(c, '_' | '-')
                || ('\u{4e00}'..='\u{9fa5}').contains(&c)
            {
                c
            } else {
                '_'
            }
        })
        .collect();
    if result.is_empty() {
        "PCB".into()
    } else {
        result
    }
}

fn escape_html(value: &str) -> String {
    value
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
        .replace('\'', "&#39;")
}
