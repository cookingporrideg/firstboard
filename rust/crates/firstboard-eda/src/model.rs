use serde::{Deserialize, Serialize};
use serde_json::{json, Value};

pub const MIL_TO_MM: f64 = 0.0254;
pub const MM_TO_MIL: f64 = 1.0 / MIL_TO_MM;
pub const STD_UNIT_TO_MM: f64 = 0.254;
pub const MM_TO_STD_UNIT: f64 = 1.0 / STD_UNIT_TO_MM;
pub const SILK_LOCKED_FUNCTIONAL: &str = "locked_functional";
pub const SILK_AUTHOR_ATTRIBUTION: &str = "author_attribution";
pub const SILK_DECORATIVE: &str = "decorative";

#[derive(Debug, Clone, Copy, Serialize, Deserialize, Default, PartialEq)]
#[serde(default)]
pub struct Point {
    pub x: f64,
    pub y: f64,
}

impl Point {
    pub const fn new(x: f64, y: f64) -> Self {
        Self { x, y }
    }
}

#[derive(Debug, Clone, Copy, Serialize, Deserialize, Default, PartialEq)]
#[serde(default)]
pub struct BBox {
    pub min_x: f64,
    pub min_y: f64,
    pub max_x: f64,
    pub max_y: f64,
}

impl BBox {
    pub const fn new(min_x: f64, min_y: f64, max_x: f64, max_y: f64) -> Self {
        Self {
            min_x,
            min_y,
            max_x,
            max_y,
        }
    }

    pub fn width(self) -> f64 {
        (self.max_x - self.min_x).max(0.0)
    }

    pub fn height(self) -> f64 {
        (self.max_y - self.min_y).max(0.0)
    }

    pub fn expanded(self, margin: f64) -> Self {
        Self::new(
            self.min_x - margin,
            self.min_y - margin,
            self.max_x + margin,
            self.max_y + margin,
        )
    }

    /// Strict overlap: touching edges do not count as a collision.
    pub fn intersects(self, other: Self) -> bool {
        !(self.max_x <= other.min_x
            || self.min_x >= other.max_x
            || self.max_y <= other.min_y
            || self.min_y >= other.max_y)
    }

    pub fn distance_to(self, other: Self) -> f64 {
        let dx = (other.min_x - self.max_x)
            .max(self.min_x - other.max_x)
            .max(0.0);
        let dy = (other.min_y - self.max_y)
            .max(self.min_y - other.max_y)
            .max(0.0);
        dx.hypot(dy)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Pad {
    pub id: String,
    pub shape: String,
    pub x_mm: f64,
    pub y_mm: f64,
    pub width_mm: f64,
    pub height_mm: f64,
    pub side: String,
    pub rotation_deg: f64,
    pub hole_diameter_mm: f64,
    pub net: String,
    pub number: String,
    pub polygon_pts_mm: Vec<Point>,
}

impl Pad {
    pub fn bbox(&self) -> BBox {
        if !self.polygon_pts_mm.is_empty() {
            return points_bbox(&self.polygon_pts_mm);
        }
        let rad = self.rotation_deg.rem_euclid(180.0).to_radians();
        let hw = self.width_mm * 0.5;
        let hh = self.height_mm * 0.5;
        let rx = (hw * rad.cos()).abs() + (hh * rad.sin()).abs();
        let ry = (hw * rad.sin()).abs() + (hh * rad.cos()).abs();
        BBox::new(
            self.x_mm - rx,
            self.y_mm - ry,
            self.x_mm + rx,
            self.y_mm + ry,
        )
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Track {
    pub id: String,
    pub points_mm: Vec<Point>,
    pub layer: String,
    pub width_mm: f64,
    pub net: String,
    pub svg_path_mm: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Via {
    pub id: String,
    pub x_mm: f64,
    pub y_mm: f64,
    pub diameter_mm: f64,
    pub hole_diameter_mm: f64,
    pub net: String,
    pub is_mechanical_hole: bool,
}

impl Via {
    pub fn bbox(&self) -> BBox {
        let r = self.diameter_mm.max(self.hole_diameter_mm) * 0.5;
        BBox::new(self.x_mm - r, self.y_mm - r, self.x_mm + r, self.y_mm + r)
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct CopperZone {
    pub id: String,
    pub layer: String,
    pub net: String,
    pub polygons_mm: Vec<Vec<Point>>,
    pub svg_path_mm: String,
    pub is_outline_pour: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Component {
    pub id: String,
    pub designator: String,
    pub name: String,
    pub package: String,
    pub side: String,
    pub x_mm: f64,
    pub y_mm: f64,
    pub rotation_deg: f64,
    pub lcsc_part: String,
    pub manufacturer: String,
    pub manufacturer_part: String,
    pub part_class: String,
    pub bbox_mm: Option<BBox>,
    pub difficulty: String,
    pub difficulty_reason: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Silkscreen {
    pub id: String,
    pub text: String,
    pub x_mm: f64,
    pub y_mm: f64,
    pub side: String,
    pub category: String,
    pub font_size_mm: f64,
    pub stroke_width_mm: f64,
    pub rotation_deg: f64,
    pub mirror: bool,
    pub visible: bool,
    pub text_kind: String,
    pub svg_path_mm: String,
    pub locked: bool,
    pub keep_by_default: bool,
}

impl Silkscreen {
    pub fn bbox(&self) -> BBox {
        if !self.svg_path_mm.is_empty() {
            let points = crate::geometry::svg_path_points(&self.svg_path_mm);
            if !points.is_empty() {
                let mut bbox = points_bbox(&points);
                let pad = self.stroke_width_mm.max(0.16) * 0.5;
                bbox = bbox.expanded(pad);
                return bbox;
            }
        }
        let (w, h) =
            crate::geometry::estimate_text_dimensions_mm(&self.text, self.font_size_mm.max(0.7));
        let rad = self.rotation_deg.rem_euclid(180.0).to_radians();
        let rw = (w * rad.cos()).abs() + (h * rad.sin()).abs();
        let rh = (w * rad.sin()).abs() + (h * rad.cos()).abs();
        BBox::new(
            self.x_mm - rw * 0.15,
            self.y_mm - rh * 0.65,
            self.x_mm + rw * 0.85,
            self.y_mm + rh * 0.35,
        )
    }
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct BomItem {
    pub comment: String,
    pub designator: String,
    pub footprint: String,
    pub lcsc_part: String,
    pub quantity: u32,
    pub manufacturer: String,
    pub manufacturer_part: String,
    pub part_class: String,
    pub difficulty: String,
    pub solder_tip: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
#[serde(default)]
pub struct Reminder {
    pub icon: String,
    pub title: String,
    pub detail: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct SignaturePlacement {
    pub text: String,
    pub side: String,
    pub layer_id_pro: u32,
    pub x_mm: f64,
    pub y_mm: f64,
    pub width_mm: f64,
    pub height_mm: f64,
    pub font_size_mm: f64,
    pub stroke_width_mm: f64,
    pub rotation_deg: f64,
    pub mirror: bool,
    pub keep_decorative: bool,
    pub drc_passed: bool,
    pub pad_collisions: u32,
    pub via_collisions: u32,
    pub silk_collisions: u32,
    pub inside_board_outline: bool,
    pub jlcpcb_manufacturable: bool,
    pub clearance_to_nearest_obstacle_mm: f64,
    pub x_pro_mil: f64,
    pub y_pro_mil: f64,
    pub font_size_pro_mil: f64,
    pub stroke_width_pro_mil: f64,
    pub electrical_short_risk: String,
}

impl Default for SignaturePlacement {
    fn default() -> Self {
        Self {
            side: "top".into(),
            layer_id_pro: 3,
            font_size_mm: 1.0,
            stroke_width_mm: 0.15,
            inside_board_outline: true,
            jlcpcb_manufacturable: true,
            electrical_short_risk:
                "0%（丝印层为表层绝缘树脂油墨，物理上不导电，绝不会造成电路短路）".into(),
            text: String::new(),
            x_mm: 0.0,
            y_mm: 0.0,
            width_mm: 0.0,
            height_mm: 0.0,
            rotation_deg: 0.0,
            mirror: false,
            keep_decorative: true,
            drc_passed: false,
            pad_collisions: 0,
            via_collisions: 0,
            silk_collisions: 0,
            clearance_to_nearest_obstacle_mm: 0.0,
            x_pro_mil: 0.0,
            y_pro_mil: 0.0,
            font_size_pro_mil: 0.0,
            stroke_width_pro_mil: 0.0,
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Board {
    pub source_format: String,
    pub source_path: String,
    pub project_name: String,
    pub author: String,
    pub license: String,
    pub project_url: String,
    pub introduction: String,
    pub width_mm: f64,
    pub height_mm: f64,
    pub copper_layers: u32,
    pub outline: Vec<Point>,
    pub cutouts: Vec<Vec<Point>>,
    pub pads: Vec<Pad>,
    pub tracks: Vec<Track>,
    pub vias: Vec<Via>,
    pub copper_zones: Vec<CopperZone>,
    pub components: Vec<Component>,
    pub silkscreens: Vec<Silkscreen>,
    pub bom: Vec<BomItem>,
    pub attachments: Vec<Value>,
    pub signature: Option<SignaturePlacement>,
    pub keep_decorative: bool,
    pub off_board_reminders: Vec<Reminder>,
    pub qq_groups: Vec<firstboard_core::QQGroupContact>,
    pub origin_min_x_raw: f64,
    pub origin_min_y_raw: f64,
    pub origin_max_x_raw: f64,
    pub origin_max_y_raw: f64,
    pub raw_unit_to_mm: f64,
    pub raw_y_up: bool,
    #[serde(skip)]
    pub raw_source: Value,
}

impl Default for Board {
    fn default() -> Self {
        Self {
            source_format: String::new(),
            source_path: String::new(),
            project_name: String::new(),
            author: String::new(),
            license: String::new(),
            project_url: String::new(),
            introduction: String::new(),
            width_mm: 0.0,
            height_mm: 0.0,
            copper_layers: 0,
            outline: Vec::new(),
            cutouts: Vec::new(),
            pads: Vec::new(),
            tracks: Vec::new(),
            vias: Vec::new(),
            copper_zones: Vec::new(),
            components: Vec::new(),
            silkscreens: Vec::new(),
            bom: Vec::new(),
            attachments: Vec::new(),
            signature: None,
            keep_decorative: true,
            off_board_reminders: Vec::new(),
            qq_groups: Vec::new(),
            origin_min_x_raw: 0.0,
            origin_min_y_raw: 0.0,
            origin_max_x_raw: 0.0,
            origin_max_y_raw: 0.0,
            raw_unit_to_mm: 0.0,
            raw_y_up: false,
            raw_source: Value::Null,
        }
    }
}

impl Board {
    pub fn local_mm_to_raw(&self, x_mm: f64, y_mm: f64) -> (f64, f64) {
        let unit = if self.raw_unit_to_mm.abs() < 1e-9 {
            STD_UNIT_TO_MM
        } else {
            self.raw_unit_to_mm
        };
        let rx = self.origin_min_x_raw + x_mm / unit;
        let ry = if self.raw_y_up {
            self.origin_max_y_raw - y_mm / unit
        } else {
            self.origin_min_y_raw + y_mm / unit
        };
        (round_to(rx, 4), round_to(ry, 4))
    }

    pub fn local_mm_to_pro_mil(&self, x_mm: f64, y_mm: f64) -> (f64, f64) {
        if matches!(self.source_format.as_str(), "eprj3" | "epro2" | "epcb2") {
            self.local_mm_to_raw(x_mm, y_mm)
        } else {
            (
                round_to(x_mm * MM_TO_MIL, 3),
                round_to((self.height_mm - y_mm) * MM_TO_MIL, 3),
            )
        }
    }

    pub fn summary_json(&self) -> Value {
        let hard_count = self
            .components
            .iter()
            .filter(|c| c.difficulty == "hard")
            .count();
        let moderate_count = self
            .components
            .iter()
            .filter(|c| c.difficulty == "moderate")
            .count();
        let easy_count = self
            .components
            .len()
            .saturating_sub(hard_count + moderate_count);
        let visible_silk = self.silkscreens.iter().filter(|s| s.visible).count();
        let locked_silk = self
            .silkscreens
            .iter()
            .filter(|s| s.visible && s.category == SILK_LOCKED_FUNCTIONAL)
            .count();
        let author_silk = self
            .silkscreens
            .iter()
            .filter(|s| s.visible && s.category == SILK_AUTHOR_ATTRIBUTION)
            .count();
        let decorative_silk = self
            .silkscreens
            .iter()
            .filter(|s| s.visible && s.category == SILK_DECORATIVE)
            .count();
        let free_sample = self.width_mm <= 100.05
            && self.height_mm <= 100.05
            && matches!(self.copper_layers, 1 | 2);
        json!({
            "source_format": self.source_format,
            "source_path": self.source_path,
            "project_name": self.project_name,
            "author": self.author,
            "license": self.license,
            "project_url": self.project_url,
            "dimensions_mm": [round_to(self.width_mm, 2), round_to(self.height_mm, 2)],
            "copper_layers": self.copper_layers,
            "counts": {
                "components": self.components.len(),
                "pads": self.pads.len(),
                "tracks": self.tracks.len(),
                "vias": self.vias.len(),
                "copper_zones": self.copper_zones.len(),
                "silkscreens_visible": visible_silk,
                "bom_lines": self.bom.len(),
            },
            "free_sample": {
                "eligible": free_sample,
                "width_mm": round_to(self.width_mm, 2),
                "height_mm": round_to(self.height_mm, 2),
                "area_cm2": round_to(self.width_mm * self.height_mm / 100.0, 2),
                "copper_layers": self.copper_layers,
            },
            "soldering": {
                "total_components": self.components.len(),
                "easy_count": easy_count,
                "moderate_count": moderate_count,
                "hard_count": hard_count,
                "hard_ratio": if self.components.is_empty() { 0.0 } else { hard_count as f64 / self.components.len() as f64 },
                "level": if hard_count == 0 { "beginner_friendly" } else { "smt_recommended" },
                "rating_badge": if hard_count == 0 { "🟢 新手电烙铁手焊友好" } else { "🟡 含微距贴片/无引脚芯片，建议勾选嘉立创 SMT 贴片" },
            },
            "silkscreen_summary": {
                "total_visible": visible_silk,
                "locked_functional_count": locked_silk,
                "author_attribution_count": author_silk,
                "decorative_count": decorative_silk,
            },
            "signature": self.signature,
            "keep_decorative": self.keep_decorative,
            "off_board_reminders": self.off_board_reminders,
            "qq_groups": self.qq_groups,
        })
    }
}

pub fn points_bbox(points: &[Point]) -> BBox {
    if points.is_empty() {
        return BBox::default();
    }
    let (mut min_x, mut min_y) = (f64::INFINITY, f64::INFINITY);
    let (mut max_x, mut max_y) = (f64::NEG_INFINITY, f64::NEG_INFINITY);
    for p in points {
        min_x = min_x.min(p.x);
        min_y = min_y.min(p.y);
        max_x = max_x.max(p.x);
        max_y = max_y.max(p.y);
    }
    BBox::new(min_x, min_y, max_x, max_y)
}

pub(crate) fn round_to(value: f64, digits: i32) -> f64 {
    let factor = 10_f64.powi(digits);
    (value * factor).round() / factor
}

#[derive(Debug, Clone)]
pub struct SignaturePreferences {
    pub text: String,
    pub preferred_side: String,
    pub keep_decorative: bool,
}

impl Default for SignaturePreferences {
    fn default() -> Self {
        Self {
            text: "FirstBoard @小林".into(),
            preferred_side: "top".into(),
            keep_decorative: true,
        }
    }
}
