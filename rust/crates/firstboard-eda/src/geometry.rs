use crate::model::*;
use std::sync::OnceLock;

#[derive(Debug, Clone)]
struct Candidate {
    score: f64,
    side: String,
    x_mm: f64,
    y_mm: f64,
    width_mm: f64,
    height_mm: f64,
    font_size_mm: f64,
    rotation_deg: f64,
    clearance_mm: f64,
}

pub fn estimate_text_dimensions_mm(text: &str, font_size_mm: f64) -> (f64, f64) {
    if text.is_empty() {
        return (0.0, font_size_mm);
    }
    let mut units = 0.0;
    for ch in text.chars() {
        units += if !ch.is_ascii() {
            1.05
        } else if " @MW#%".contains(ch) {
            0.78
        } else if "il1.,:;!|'".contains(ch) {
            0.42
        } else {
            0.64
        };
    }
    (
        round_to((units * font_size_mm).max(font_size_mm * 0.8), 3),
        font_size_mm * 1.18,
    )
}

pub fn point_in_polygon(point: Point, polygon: &[Point]) -> bool {
    if polygon.len() < 3 {
        return false;
    }
    let mut inside = false;
    let mut j = polygon.len() - 1;
    for i in 0..polygon.len() {
        let a = polygon[i];
        let b = polygon[j];
        if ((a.y > point.y) != (b.y > point.y))
            && point.x
                < (b.x - a.x) * (point.y - a.y)
                    / ((b.y - a.y).abs().max(1e-12) * (b.y - a.y).signum())
                    + a.x
        {
            inside = !inside;
        }
        j = i;
    }
    inside
}

pub fn distance_point_to_segment(p: Point, a: Point, b: Point) -> f64 {
    let dx = b.x - a.x;
    let dy = b.y - a.y;
    let len_sq = dx * dx + dy * dy;
    if len_sq <= 1e-12 {
        return (p.x - a.x).hypot(p.y - a.y);
    }
    let t = (((p.x - a.x) * dx + (p.y - a.y) * dy) / len_sq).clamp(0.0, 1.0);
    (p.x - a.x - t * dx).hypot(p.y - a.y - t * dy)
}

pub fn distance_point_to_polygon_edges(point: Point, polygon: &[Point]) -> f64 {
    if polygon.len() < 2 {
        return 0.0;
    }
    (0..polygon.len())
        .map(|i| distance_point_to_segment(point, polygon[i], polygon[(i + 1) % polygon.len()]))
        .fold(f64::INFINITY, f64::min)
}

pub fn polygon_signed_area(polygon: &[Point]) -> f64 {
    if polygon.len() < 3 {
        return 0.0;
    }
    let mut area = 0.0;
    for i in 0..polygon.len() {
        let a = polygon[i];
        let b = polygon[(i + 1) % polygon.len()];
        area += a.x * b.y - b.x * a.y;
    }
    area * 0.5
}

pub fn stitch_polylines_into_loops(polylines: &[Vec<Point>], tolerance: f64) -> Vec<Vec<Point>> {
    let mut remaining = Vec::<Vec<Point>>::new();
    let mut closed = Vec::<Vec<Point>>::new();
    for chain in polylines.iter().filter(|p| p.len() >= 2) {
        if chain.len() >= 4 && point_distance(chain[0], *chain.last().unwrap()) <= tolerance {
            closed.push(chain[..chain.len() - 1].to_vec());
        } else {
            remaining.push(chain.clone());
        }
    }

    while !remaining.is_empty() {
        let mut current = remaining.remove(0);
        loop {
            if current.len() >= 4
                && point_distance(current[0], *current.last().unwrap()) <= tolerance
            {
                break;
            }
            let tail = *current.last().unwrap();
            let mut best: Option<(usize, bool, f64)> = None;
            for (idx, candidate) in remaining.iter().enumerate() {
                for (reverse, other) in [(false, candidate[0]), (true, *candidate.last().unwrap())]
                {
                    let distance = point_distance(tail, other);
                    if distance <= tolerance && best.as_ref().map_or(true, |b| distance < b.2) {
                        best = Some((idx, reverse, distance));
                    }
                }
            }
            let Some((idx, reverse, _)) = best else { break };
            let mut next = remaining.remove(idx);
            if reverse {
                next.reverse();
            }
            current.extend(next.into_iter().skip(1));
        }
        if current.len() >= 4
            && point_distance(current[0], *current.last().unwrap()) <= tolerance * 2.5
        {
            current.pop();
        }
        if current.len() >= 3 {
            closed.push(current);
        }
    }
    closed.sort_by(|a, b| {
        polygon_signed_area(b)
            .abs()
            .total_cmp(&polygon_signed_area(a).abs())
    });
    closed
}

fn point_distance(a: Point, b: Point) -> f64 {
    (a.x - b.x).hypot(a.y - b.y)
}

pub fn svg_path_points(path: &str) -> Vec<Point> {
    static TOKEN_RE: OnceLock<regex::Regex> = OnceLock::new();
    let re = TOKEN_RE.get_or_init(|| {
        regex::Regex::new(r"[A-Za-z]|[-+]?(?:\d*\.\d+|\d+\.?\d*)(?:[eE][-+]?\d+)?").unwrap()
    });
    let tokens: Vec<&str> = re.find_iter(path).map(|m| m.as_str()).collect();
    let mut points = Vec::new();
    let mut command = 'M';
    let mut i = 0;
    let mut current = Point::default();
    while i < tokens.len() {
        if tokens[i].chars().next().is_some_and(char::is_alphabetic) {
            command = tokens[i].chars().next().unwrap();
            i += 1;
            continue;
        }
        let number = |offset: usize| tokens.get(i + offset).and_then(|v| v.parse::<f64>().ok());
        match command {
            'M' | 'L' => {
                let (Some(x), Some(y)) = (number(0), number(1)) else {
                    break;
                };
                current = Point::new(x, y);
                points.push(current);
                i += 2;
            }
            'm' | 'l' => {
                let (Some(x), Some(y)) = (number(0), number(1)) else {
                    break;
                };
                current = Point::new(current.x + x, current.y + y);
                points.push(current);
                i += 2;
            }
            'C' | 'c' => {
                let (Some(x4), Some(y4)) = (number(4), number(5)) else {
                    break;
                };
                for k in [0, 2, 4] {
                    if let (Some(x), Some(y)) = (number(k), number(k + 1)) {
                        let p = if command == 'c' {
                            Point::new(current.x + x, current.y + y)
                        } else {
                            Point::new(x, y)
                        };
                        points.push(p);
                    }
                }
                current = if command == 'c' {
                    Point::new(current.x + x4, current.y + y4)
                } else {
                    Point::new(x4, y4)
                };
                i += 6;
            }
            'A' | 'a' => {
                let (Some(x), Some(y)) = (number(5), number(6)) else {
                    break;
                };
                current = if command == 'a' {
                    Point::new(current.x + x, current.y + y)
                } else {
                    Point::new(x, y)
                };
                points.push(current);
                i += 7;
            }
            'Z' | 'z' => i += 1,
            _ => i += 1,
        }
    }
    points
}

fn obstacles(
    board: &Board,
    side: &str,
    keep_decorative: bool,
) -> (Vec<BBox>, Vec<BBox>, Vec<BBox>, Vec<BBox>) {
    let pads = board
        .pads
        .iter()
        .filter(|p| p.side == side || p.side == "multi")
        .map(Pad::bbox)
        .collect();
    let vias = board.vias.iter().map(Via::bbox).collect();
    let mut silks: Vec<BBox> = board
        .silkscreens
        .iter()
        .filter(|s| {
            s.visible && s.side == side && (keep_decorative || s.category != SILK_DECORATIVE)
        })
        .map(Silkscreen::bbox)
        .collect();
    let silk_layer = if side == "top" {
        "top_silk"
    } else {
        "bottom_silk"
    };
    for track in board.tracks.iter().filter(|t| t.layer == silk_layer) {
        for pair in track.points_mm.windows(2) {
            let mut bbox = points_bbox(pair);
            bbox = bbox.expanded((track.width_mm * 0.5).max(0.04));
            silks.push(bbox);
        }
    }
    let components = board
        .components
        .iter()
        .filter(|c| c.side == side)
        .filter_map(|c| c.bbox_mm)
        .collect();
    (pads, vias, silks, components)
}

/// Native geometric grid search. DRC is always recorded, never used to block export.
pub fn find_safe_signature_spot(
    board: &mut Board,
    preferences: &SignaturePreferences,
) -> SignaturePlacement {
    let outer = if board.outline.len() >= 3 {
        board.outline.clone()
    } else {
        vec![
            Point::new(0.0, 0.0),
            Point::new(board.width_mm, 0.0),
            Point::new(board.width_mm, board.height_mm),
            Point::new(0.0, board.height_mm),
        ]
    };
    let preferred = if preferences.preferred_side.eq_ignore_ascii_case("bottom") {
        "bottom"
    } else {
        "top"
    };
    let sides = if preferred == "top" {
        vec!["top", "bottom"]
    } else {
        vec!["bottom", "top"]
    };
    let mut best: Option<Candidate> = None;

    for side in &sides {
        let (pad_boxes, via_boxes, silk_boxes, component_boxes) =
            obstacles(board, side, preferences.keep_decorative);
        let mut hard = pad_boxes.clone();
        hard.extend(via_boxes.iter().copied());
        hard.extend(silk_boxes.iter().copied());

        for font_mm in [1.35, 1.15, 1.0, 0.85] {
            let (base_w, base_h) = estimate_text_dimensions_mm(&preferences.text, font_mm);
            for rotation in [0.0, 90.0] {
                let (box_w, box_h) = if rotation == 0.0 {
                    (base_w, base_h)
                } else {
                    (base_h, base_w)
                };
                let edge_margin = 0.75;
                if box_w + 2.0 * edge_margin >= board.width_mm
                    || box_h + 2.0 * edge_margin >= board.height_mm
                {
                    continue;
                }
                let step_x = (board.width_mm / 36.0).clamp(0.45, 1.2);
                let step_y = (board.height_mm / 36.0).clamp(0.45, 1.2);
                let mut y = edge_margin + box_h * 0.5;
                while y <= board.height_mm - edge_margin - box_h * 0.5 + 1e-6 {
                    let mut x = edge_margin + box_w * 0.5;
                    while x <= board.width_mm - edge_margin - box_w * 0.5 + 1e-6 {
                        let candidate_box = BBox::new(
                            x - box_w * 0.5,
                            y - box_h * 0.5,
                            x + box_w * 0.5,
                            y + box_h * 0.5,
                        );
                        let samples = candidate_samples(candidate_box, x, y);
                        let inside = samples.iter().all(|p| point_in_polygon(*p, &outer));
                        if inside {
                            let edge_distance = samples
                                .iter()
                                .map(|p| distance_point_to_polygon_edges(*p, &outer))
                                .fold(f64::INFINITY, f64::min);
                            let cutout_hit = board.cutouts.iter().any(|cut| {
                                samples.iter().any(|p| point_in_polygon(*p, cut))
                                    || samples
                                        .iter()
                                        .map(|p| distance_point_to_polygon_edges(*p, cut))
                                        .fold(f64::INFINITY, f64::min)
                                        < 0.35
                            });
                            let padded = candidate_box.expanded(0.35);
                            if edge_distance >= edge_margin * 0.75
                                && !cutout_hit
                                && !hard.iter().any(|o| padded.intersects(*o))
                            {
                                let nearest = hard
                                    .iter()
                                    .map(|o| candidate_box.distance_to(*o))
                                    .chain([edge_distance, 8.0])
                                    .fold(f64::INFINITY, f64::min);
                                let component_overlap =
                                    component_boxes.iter().any(|o| candidate_box.intersects(*o));
                                let score = if component_overlap { 0.0 } else { 100.0 }
                                    + if *side == preferred { 25.0 } else { 0.0 }
                                    + if rotation == 0.0 { 8.0 } else { 0.0 }
                                    + font_mm * 15.0
                                    + nearest.min(5.0) * 6.0;
                                if best.as_ref().map_or(true, |b| score > b.score) {
                                    best = Some(Candidate {
                                        score,
                                        side: (*side).into(),
                                        x_mm: round_to(x, 3),
                                        y_mm: round_to(y, 3),
                                        width_mm: round_to(box_w, 3),
                                        height_mm: round_to(box_h, 3),
                                        font_size_mm: font_mm,
                                        rotation_deg: rotation,
                                        clearance_mm: round_to(nearest, 3),
                                    });
                                }
                            }
                        }
                        x += step_x;
                    }
                    y += step_y;
                }
            }
            if best.as_ref().is_some_and(|b| b.score >= 135.0) {
                break;
            }
        }
        if best
            .as_ref()
            .is_some_and(|b| b.side == *side && b.score >= 110.0)
        {
            break;
        }
    }

    // Dense-board fallback: still geometric, but with a finer grid and smaller font.
    if best.is_none() {
        for side in &sides {
            let (pads, vias, silks, _) = obstacles(board, side, preferences.keep_decorative);
            let mut hard = pads;
            hard.extend(vias);
            hard.extend(silks);
            let font_mm = 0.8;
            let (base_w, base_h) = estimate_text_dimensions_mm(&preferences.text, font_mm);
            for rotation in [0.0, 90.0] {
                let (box_w, box_h) = if rotation == 0.0 {
                    (base_w, base_h)
                } else {
                    (base_h, base_w)
                };
                let mut y = 0.2 + box_h * 0.5;
                while y <= board.height_mm - 0.2 - box_h * 0.5 + 1e-6 {
                    let mut x = 0.2 + box_w * 0.5;
                    while x <= board.width_mm - 0.2 - box_w * 0.5 + 1e-6 {
                        let candidate_box = BBox::new(
                            x - box_w * 0.5,
                            y - box_h * 0.5,
                            x + box_w * 0.5,
                            y + box_h * 0.5,
                        );
                        let samples = candidate_samples(candidate_box, x, y);
                        if samples.iter().all(|p| point_in_polygon(*p, &outer))
                            && !board
                                .cutouts
                                .iter()
                                .any(|cut| samples.iter().any(|p| point_in_polygon(*p, cut)))
                            && !hard.iter().any(|o| candidate_box.intersects(*o))
                        {
                            let nearest = hard
                                .iter()
                                .map(|o| candidate_box.distance_to(*o))
                                .chain([5.0])
                                .fold(f64::INFINITY, f64::min);
                            let score = nearest * 10.0 + if *side == preferred { 5.0 } else { 0.0 };
                            if best.as_ref().map_or(true, |b| score > b.score) {
                                best = Some(Candidate {
                                    score,
                                    side: (*side).into(),
                                    x_mm: round_to(x, 3),
                                    y_mm: round_to(y, 3),
                                    width_mm: round_to(box_w, 3),
                                    height_mm: round_to(box_h, 3),
                                    font_size_mm: font_mm,
                                    rotation_deg: rotation,
                                    clearance_mm: round_to(nearest.max(0.05), 3),
                                });
                            }
                        }
                        x += 0.25;
                    }
                    y += 0.25;
                }
            }
            if best.is_some() {
                break;
            }
        }
    }

    let choice = best.unwrap_or_else(|| {
        let (width_mm, height_mm) = estimate_text_dimensions_mm(&preferences.text, 0.85);
        Candidate {
            score: 0.0,
            side: "bottom".into(),
            x_mm: round_to(board.width_mm * 0.5, 3),
            y_mm: round_to(board.height_mm * 0.5, 3),
            width_mm: round_to(width_mm, 3),
            height_mm: round_to(height_mm, 3),
            font_size_mm: 0.85,
            rotation_deg: 0.0,
            clearance_mm: 0.0,
        }
    });

    // Recompute actual (not padded) collisions for the final placement. A failed
    // precheck is descriptive only; callers may still export the project.
    let (pad_boxes, via_boxes, silk_boxes, _) =
        obstacles(board, &choice.side, preferences.keep_decorative);
    let candidate_box = BBox::new(
        choice.x_mm - choice.width_mm * 0.5,
        choice.y_mm - choice.height_mm * 0.5,
        choice.x_mm + choice.width_mm * 0.5,
        choice.y_mm + choice.height_mm * 0.5,
    );
    let samples = candidate_samples(candidate_box, choice.x_mm, choice.y_mm);
    let pad_collisions = pad_boxes
        .iter()
        .filter(|o| candidate_box.intersects(**o))
        .count() as u32;
    let via_collisions = via_boxes
        .iter()
        .filter(|o| candidate_box.intersects(**o))
        .count() as u32;
    let silk_collisions = silk_boxes
        .iter()
        .filter(|o| candidate_box.intersects(**o))
        .count() as u32;
    let inside = samples.iter().all(|p| point_in_polygon(*p, &outer))
        && !board
            .cutouts
            .iter()
            .any(|cut| samples.iter().any(|p| point_in_polygon(*p, cut)));
    let stroke_width_mm = round_to((choice.font_size_mm * 0.14).max(0.15), 3);
    let (x_pro_mil, y_pro_mil) = board.local_mm_to_pro_mil(choice.x_mm, choice.y_mm);
    let placement = SignaturePlacement {
        text: preferences.text.clone(),
        side: choice.side.clone(),
        layer_id_pro: if choice.side == "bottom" { 4 } else { 3 },
        x_mm: choice.x_mm,
        y_mm: choice.y_mm,
        width_mm: choice.width_mm,
        height_mm: choice.height_mm,
        font_size_mm: choice.font_size_mm,
        stroke_width_mm,
        rotation_deg: choice.rotation_deg,
        mirror: choice.side == "bottom",
        keep_decorative: preferences.keep_decorative,
        drc_passed: pad_collisions == 0
            && via_collisions == 0
            && silk_collisions == 0
            && inside
            && choice.font_size_mm >= 0.8,
        pad_collisions,
        via_collisions,
        silk_collisions,
        inside_board_outline: inside,
        jlcpcb_manufacturable: choice.font_size_mm >= 0.8 && stroke_width_mm >= 0.15,
        clearance_to_nearest_obstacle_mm: choice.clearance_mm,
        x_pro_mil,
        y_pro_mil,
        font_size_pro_mil: round_to(choice.font_size_mm * MM_TO_MIL, 2),
        stroke_width_pro_mil: round_to(stroke_width_mm * MM_TO_MIL, 2),
        ..SignaturePlacement::default()
    };
    board.signature = Some(placement.clone());
    placement
}

fn candidate_samples(bbox: BBox, x: f64, y: f64) -> [Point; 7] {
    [
        Point::new(x, y),
        Point::new(bbox.min_x, bbox.min_y),
        Point::new(bbox.max_x, bbox.min_y),
        Point::new(bbox.max_x, bbox.max_y),
        Point::new(bbox.min_x, bbox.max_y),
        Point::new(x, bbox.min_y),
        Point::new(x, bbox.max_y),
    ]
}
