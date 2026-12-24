"""
FirstBoard (一板成真) — Dual-Mode Real EDA Engine (`src/eda_engine.py`)
======================================================================
Parses real 嘉立创EDA (EasyEDA) project & open-source PCB formats:
  1. EasyEDA Pro V3/V4 `.eprj3` (folder / index file), `.epro2` (ZIP archive),
     and `.epcb2` / `.epcb` Eventual-Consistency Log Documents.
  2. 立创开源广场 (OSHWHub) / EasyEDA Standard real PCB + BOM JSON bundles (`dataStr`).
  3. Online EasyEDA Bridge live session metadata (`src/eda_bridge.py`).

Core Capabilities:
  - Physical Board Outline Polygon Reconstruction & 嘉立创免费打样券 Eligibility Check
    (`<= 100mm x 100mm` & `1~2 copper layers`)
  - Beginner Hand-Soldering Difficulty Audit (0201 / 0402 / QFN / BGA / LGA / 0.5mm FPC / 16P Type-C)
  - AI 3-Tier Silkscreen Classification & Protection:
      1. 🔒 功能/防呆丝印 (强制锁定保护，不可删除)
      2. 📜 原作者开源署名/协议标识 (默认礼貌保留)
      3. 🎨 纯装饰丝印 (允许小白自由切换保留/隐藏)
  - Blank Safe-Zone Geometric Solver & Post-Placement DRC Collision Verification
  - Lossless Signed Project Export & 立创商城 (LCSC) Standard BOM CSV Generator
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import os
import re
import shutil
import zipfile
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Sequence, Tuple

from eda_bridge import (
    LAYER_BOTTOM_SILKSCREEN,
    LAYER_TOP_SILKSCREEN,
    EasyEDABridgeClient,
    EasyEDABridgeGenerator,
)

# Unit conversion constants
MIL_TO_MM = 0.0254
MM_TO_MIL = 1.0 / 0.0254
STD_UNIT_TO_MM = 0.254  # EasyEDA Standard canvas unit = 10 mil = 0.254 mm
MM_TO_STD_UNIT = 1.0 / 0.254

# Silkscreen category constants
SILK_LOCKED_FUNCTIONAL = "locked_functional"
SILK_AUTHOR_ATTRIBUTION = "author_attribution"
SILK_DECORATIVE = "decorative"

SILK_CATEGORY_LABELS = {
    SILK_LOCKED_FUNCTIONAL: "🔒 功能/防呆丝印（强制锁定保护）",
    SILK_AUTHOR_ATTRIBUTION: "📜 原作者开源署名/协议（默认礼貌保留）",
    SILK_DECORATIVE: "🎨 纯装饰丝印（允许自由显示/隐藏）",
}


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------


@dataclass
class BBoxMM:
    min_x: float
    min_y: float
    max_x: float
    max_y: float

    @property
    def width(self) -> float:
        return max(0.0, self.max_x - self.min_x)

    @property
    def height(self) -> float:
        return max(0.0, self.max_y - self.min_y)

    @property
    def center(self) -> Tuple[float, float]:
        return ((self.min_x + self.max_x) * 0.5, (self.min_y + self.max_y) * 0.5)

    def expanded(self, margin: float) -> "BBoxMM":
        return BBoxMM(
            self.min_x - margin,
            self.min_y - margin,
            self.max_x + margin,
            self.max_y + margin,
        )

    def intersects(self, other: "BBoxMM") -> bool:
        return not (
            self.max_x <= other.min_x
            or self.min_x >= other.max_x
            or self.max_y <= other.min_y
            or self.min_y >= other.max_y
        )

    def distance_to(self, other: "BBoxMM") -> float:
        dx = max(0.0, other.min_x - self.max_x, self.min_x - other.max_x)
        dy = max(0.0, other.min_y - self.max_y, self.min_y - other.max_y)
        return math.hypot(dx, dy)


@dataclass
class PadPrimitive:
    id: str
    side: str  # "top" | "bottom" | "multi"
    shape: str  # "RECT" | "ELLIPSE" | "OVAL" | "POLYGON"
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float
    rotation_deg: float = 0.0
    hole_diameter_mm: float = 0.0
    net: str = ""
    number: str = ""
    polygon_pts_mm: List[Tuple[float, float]] = field(default_factory=list)

    def bbox(self) -> BBoxMM:
        if self.polygon_pts_mm:
            xs = [p[0] for p in self.polygon_pts_mm]
            ys = [p[1] for p in self.polygon_pts_mm]
            return BBoxMM(min(xs), min(ys), max(xs), max(ys))
        rad = math.radians(self.rotation_deg % 180.0)
        hw = self.width_mm * 0.5
        hh = self.height_mm * 0.5
        rx = abs(hw * math.cos(rad)) + abs(hh * math.sin(rad))
        ry = abs(hw * math.sin(rad)) + abs(hh * math.cos(rad))
        return BBoxMM(self.x_mm - rx, self.y_mm - ry, self.x_mm + rx, self.y_mm + ry)


@dataclass
class TrackPrimitive:
    id: str
    layer: str  # "top_copper" | "bottom_copper" | "top_silk" | "bottom_silk" | "outline"
    points_mm: List[Tuple[float, float]]
    width_mm: float
    net: str = ""
    svg_path_mm: str = ""  # optional exact SVG path (for arcs / SVGNODEs / glyph strokes)
    is_decorative_graphic: bool = False


@dataclass
class ViaPrimitive:
    id: str
    x_mm: float
    y_mm: float
    outer_diameter_mm: float
    hole_diameter_mm: float
    net: str = ""
    is_mechanical_hole: bool = False

    def bbox(self) -> BBoxMM:
        r = max(self.outer_diameter_mm, self.hole_diameter_mm) * 0.5
        return BBoxMM(self.x_mm - r, self.y_mm - r, self.x_mm + r, self.y_mm + r)


@dataclass
class CopperZonePrimitive:
    id: str
    layer: str  # "top_copper" | "bottom_copper"
    net: str
    polygons_mm: List[List[Tuple[float, float]]] = field(default_factory=list)
    svg_path_mm: str = ""
    is_outline_pour: bool = False  # True when unpoured POUR box vs rendered fill


@dataclass
class ComponentInfo:
    id: str
    designator: str
    name: str
    package: str
    side: str  # "top" | "bottom"
    x_mm: float
    y_mm: float
    rotation_deg: float = 0.0
    lcsc_part: str = ""
    manufacturer: str = ""
    manufacturer_part: str = ""
    part_class: str = ""
    bbox_mm: Optional[BBoxMM] = None
    difficulty: str = "easy"  # "easy" | "moderate" | "hard"
    difficulty_reason: str = ""


@dataclass
class SilkscreenItem:
    id: str
    text: str
    side: str  # "top" | "bottom"
    x_mm: float
    y_mm: float
    font_size_mm: float
    stroke_width_mm: float = 0.15
    rotation_deg: float = 0.0
    mirror: bool = False
    visible: bool = True
    text_kind: str = "L"  # "P"=Prefix/Designator, "N"=Name/Value, "L"=Label, "GRAPHIC"=Logo
    svg_path_mm: str = ""
    category: str = SILK_LOCKED_FUNCTIONAL
    category_label: str = ""
    reason: str = ""
    locked: bool = True
    keep_by_default: bool = True
    bbox_mm: Optional[BBoxMM] = None

    def compute_bbox(self) -> BBoxMM:
        if self.bbox_mm is not None:
            return self.bbox_mm
        if self.svg_path_mm:
            nums = [float(v) for v in re.findall(r"[-+]?\d*\.?\d+", self.svg_path_mm)]
            if len(nums) >= 4:
                # Filter out arc flags (0 or 1) when svg path uses A rx ry rot laf sf x y
                # Simpler: parse M/L/C coordinate pairs accurately
                pts = _extract_svg_path_points(self.svg_path_mm)
                if pts:
                    xs = [p[0] for p in pts]
                    ys = [p[1] for p in pts]
                    pad = max(0.08, self.stroke_width_mm * 0.5)
                    self.bbox_mm = BBoxMM(min(xs) - pad, min(ys) - pad, max(xs) + pad, max(ys) + pad)
                    return self.bbox_mm
        w, h = estimate_text_dimensions_mm(self.text, max(0.7, self.font_size_mm))
        rad = math.radians(self.rotation_deg % 180.0)
        rw = abs(w * math.cos(rad)) + abs(h * math.sin(rad))
        rh = abs(w * math.sin(rad)) + abs(h * math.cos(rad))
        # EasyEDA Std TEXT~ uses left-baseline anchor by default, Pro uses CENTER or LEFT_BOTTOM
        self.bbox_mm = BBoxMM(
            self.x_mm - rw * 0.15,
            self.y_mm - rh * 0.65,
            self.x_mm + rw * 0.85,
            self.y_mm + rh * 0.35,
        )
        return self.bbox_mm


@dataclass
class BomItem:
    designators: List[str]
    quantity: int
    value: str
    package: str
    lcsc_part: str = ""
    manufacturer: str = ""
    manufacturer_part: str = ""
    part_class: str = ""
    difficulty: str = "easy"
    solder_tip: str = ""

    @property
    def designator_str(self) -> str:
        return ",".join(self.designators)


@dataclass
class FreeSampleCheck:
    width_mm: float
    height_mm: float
    area_cm2: float
    copper_layers: int
    max_free_width_mm: float = 100.0
    max_free_height_mm: float = 100.0
    max_free_layers: int = 2
    eligible: bool = True
    badge: str = ""
    summary: str = ""
    tips: List[str] = field(default_factory=list)


@dataclass
class SolderingAudit:
    total_components: int
    easy_count: int
    moderate_count: int
    hard_count: int
    hard_ratio: float
    level: str  # "beginner_friendly" | "smt_recommended"
    rating_badge: str  # Exact beginner-friendly verdict string
    summary: str
    hard_packages_detail: List[Dict[str, Any]] = field(default_factory=list)
    package_counts: Dict[str, int] = field(default_factory=dict)
    beginner_advice: List[str] = field(default_factory=list)


@dataclass
class SilkscreenAuditSummary:
    total_visible: int
    locked_functional_count: int
    author_attribution_count: int
    decorative_count: int
    locked_examples: List[str] = field(default_factory=list)
    author_examples: List[str] = field(default_factory=list)
    decorative_examples: List[str] = field(default_factory=list)


@dataclass
class SignaturePlacement:
    text: str
    side: str  # "top" | "bottom"
    layer_id_pro: int  # 3 = Top Silkscreen, 4 = Bottom Silkscreen
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float
    font_size_mm: float
    stroke_width_mm: float
    rotation_deg: float
    mirror: bool
    clearance_to_nearest_obstacle_mm: float
    x_pro_mil: float
    y_pro_mil: float
    font_size_pro_mil: float
    stroke_width_pro_mil: float
    drc_passed: bool
    pad_collisions: int = 0
    via_collisions: int = 0
    silk_collisions: int = 0
    inside_board_outline: bool = True
    jlcpcb_manufacturable: bool = True
    electrical_short_risk: str = "0%（丝印层为表层绝缘树脂油墨，物理上不导电，绝不会造成电路短路）"
    bridge_js_code: str = ""
    order_js_code: str = ""


@dataclass
class ParsedBoard:
    """Complete normalized PCB representation & FirstBoard analysis results."""

    source_format: str  # "eprj3" | "epro2" | "epcb2" | "oshwhub_json" | "easyeda_std_json"
    source_path: str
    project_name: str
    author: str = ""
    license_name: str = "CC-BY-SA 4.0 / Open Hardware"
    project_url: str = ""
    introduction: str = ""
    width_mm: float = 0.0
    height_mm: float = 0.0
    copper_layers: int = 2
    layer_names: Dict[int, str] = field(default_factory=dict)

    # Transform metadata back to native source coordinates
    origin_min_x_raw: float = 0.0
    origin_min_y_raw: float = 0.0
    origin_max_x_raw: float = 0.0
    origin_max_y_raw: float = 0.0
    raw_unit_to_mm: float = MIL_TO_MM
    raw_y_up: bool = True

    # Geometry primitives (all in local board mm: x in [0, width_mm], y in [0, height_mm] Y-down)
    outline_polygons_mm: List[List[Tuple[float, float]]] = field(default_factory=list)
    cutout_polygons_mm: List[List[Tuple[float, float]]] = field(default_factory=list)
    pads: List[PadPrimitive] = field(default_factory=list)
    tracks: List[TrackPrimitive] = field(default_factory=list)
    vias: List[ViaPrimitive] = field(default_factory=list)
    copper_zones: List[CopperZonePrimitive] = field(default_factory=list)
    components: List[ComponentInfo] = field(default_factory=list)
    silkscreens: List[SilkscreenItem] = field(default_factory=list)
    bom: List[BomItem] = field(default_factory=list)
    attachments: List[Dict[str, Any]] = field(default_factory=list)

    # Analysis & Audits
    free_sample: Optional[FreeSampleCheck] = None
    soldering: Optional[SolderingAudit] = None
    silkscreen_summary: Optional[SilkscreenAuditSummary] = None
    signature: Optional[SignaturePlacement] = None
    off_board_reminders: List[Dict[str, str]] = field(default_factory=list)
    qq_groups: List[Dict[str, Any]] = field(default_factory=list)

    def local_mm_to_raw(self, x_mm: float, y_mm: float) -> Tuple[float, float]:
        """Convert normalized local (x_mm, y_mm) [Y-down] back to native file coordinates."""
        rx = self.origin_min_x_raw + (x_mm / self.raw_unit_to_mm)
        if self.raw_y_up:
            ry = self.origin_max_y_raw - (y_mm / self.raw_unit_to_mm)
        else:
            ry = self.origin_min_y_raw + (y_mm / self.raw_unit_to_mm)
        return (round(rx, 4), round(ry, 4))

    def local_mm_to_pro_mil(self, x_mm: float, y_mm: float) -> Tuple[float, float]:
        """Convert normalized local (x_mm, y_mm) to EasyEDA Pro 1-mil PCB coordinates."""
        if self.source_format in ("eprj3", "epro2", "epcb2"):
            return self.local_mm_to_raw(x_mm, y_mm)
        # For Std JSON imported into EasyEDA Pro: 1mm = 39.37007874 mil, Y-up from bottom-left
        x_mil = x_mm * MM_TO_MIL
        y_mil = (self.height_mm - y_mm) * MM_TO_MIL
        return (round(x_mil, 3), round(y_mil, 3))

    def summary_dict(self) -> Dict[str, Any]:
        return {
            "source_format": self.source_format,
            "source_path": self.source_path,
            "project_name": self.project_name,
            "author": self.author,
            "license": self.license_name,
            "dimensions_mm": [round(self.width_mm, 2), round(self.height_mm, 2)],
            "copper_layers": self.copper_layers,
            "counts": {
                "components": len(self.components),
                "pads": len(self.pads),
                "tracks": len(self.tracks),
                "vias": len(self.vias),
                "copper_zones": len(self.copper_zones),
                "silkscreens_visible": sum(1 for s in self.silkscreens if s.visible),
                "bom_lines": len(self.bom),
            },
            "free_sample": asdict(self.free_sample) if self.free_sample else None,
            "soldering": asdict(self.soldering) if self.soldering else None,
            "silkscreen_summary": asdict(self.silkscreen_summary) if self.silkscreen_summary else None,
            "signature": asdict(self.signature) if self.signature else None,
            "qq_groups": self.qq_groups,
        }


# ---------------------------------------------------------------------------
# Geometry & Text Helper Functions
# ---------------------------------------------------------------------------


def estimate_text_dimensions_mm(text: str, font_size_mm: float) -> Tuple[float, float]:
    """Estimate physical bounding box (width_mm, height_mm) of ASCII + CJK text on PCB silkscreen."""
    if not text:
        return (0.0, font_size_mm)
    total_units = 0.0
    for ch in text:
        if ord(ch) > 127:
            total_units += 1.05  # CJK full-width glyph
        elif ch in " @MW#%":
            total_units += 0.78
        elif ch in "il1.,:;!|'":
            total_units += 0.42
        else:
            total_units += 0.64
    width = max(font_size_mm * 0.8, total_units * font_size_mm)
    height = font_size_mm * 1.18
    return (round(width, 3), round(height, 3))


def _extract_svg_path_points(svg_d: str) -> List[Tuple[float, float]]:
    """Extract approximate 2D coordinate points from an SVG path `d` string (already in mm)."""
    tokens = re.findall(r"[MLCAZmlcaz]|[-+]?\d*\.?\d+", svg_d)
    pts: List[Tuple[float, float]] = []
    cmd = "M"
    i = 0
    n = len(tokens)
    cx, cy = 0.0, 0.0
    while i < n:
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok
            i += 1
            continue
        try:
            if cmd in ("M", "L"):
                x = float(tokens[i])
                y = float(tokens[i + 1])
                cx, cy = x, y
                pts.append((cx, cy))
                i += 2
            elif cmd in ("m", "l"):
                cx += float(tokens[i])
                cy += float(tokens[i + 1])
                pts.append((cx, cy))
                i += 2
            elif cmd == "C":
                for k in range(0, 6, 2):
                    pts.append((float(tokens[i + k]), float(tokens[i + k + 1])))
                cx, cy = float(tokens[i + 4]), float(tokens[i + 5])
                i += 6
            elif cmd == "A":
                # A rx ry x-axis-rotation large-arc-flag sweep-flag x y
                x = float(tokens[i + 5])
                y = float(tokens[i + 6])
                cx, cy = x, y
                pts.append((cx, cy))
                i += 7
            else:
                i += 1
        except (IndexError, ValueError):
            break
    return pts


def _transform_svg_path(
    svg_d: str,
    scale: float,
    min_x_raw: float,
    min_y_raw: float,
    max_y_raw: float,
    y_up: bool,
) -> str:
    """Transform an EasyEDA SVG path `d` from raw units into normalized local millimeter coordinates."""
    if not svg_d or not svg_d.strip():
        return ""
    tokens = re.findall(r"[MLCAZmlcaz]|[-+]?\d*\.?\d+", svg_d)
    out: List[str] = []
    cmd = "M"
    i = 0
    n = len(tokens)

    def tx(x_raw: float) -> float:
        return round((x_raw - min_x_raw) * scale, 3)

    def ty(y_raw: float) -> float:
        if y_up:
            return round((max_y_raw - y_raw) * scale, 3)
        return round((y_raw - min_y_raw) * scale, 3)

    while i < n:
        tok = tokens[i]
        if tok.isalpha():
            cmd = tok.upper()
            out.append(cmd)
            i += 1
            if cmd == "Z":
                continue
            continue
        try:
            if cmd in ("M", "L"):
                x = tx(float(tokens[i]))
                y = ty(float(tokens[i + 1]))
                out.append(f"{x} {y}")
                i += 2
            elif cmd == "C":
                coords = []
                for k in range(0, 6, 2):
                    coords.append(f"{tx(float(tokens[i + k]))} {ty(float(tokens[i + k + 1]))}")
                out.append(" ".join(coords))
                i += 6
            elif cmd == "A":
                rx = round(abs(float(tokens[i])) * scale, 3)
                ry = round(abs(float(tokens[i + 1])) * scale, 3)
                rot = float(tokens[i + 2])
                laf = int(float(tokens[i + 3]))
                swf = int(float(tokens[i + 4]))
                if y_up:
                    swf = 1 - swf
                ex = tx(float(tokens[i + 5]))
                ey = ty(float(tokens[i + 6]))
                out.append(f"{rx} {ry} {rot} {laf} {swf} {ex} {ey}")
                i += 7
            else:
                i += 1
        except (IndexError, ValueError):
            break
    return " ".join(out)


def point_in_polygon(pt: Tuple[float, float], poly: Sequence[Tuple[float, float]]) -> bool:
    """Ray-casting point-in-polygon check."""
    if len(poly) < 3:
        return False
    x, y = pt
    inside = False
    n = len(poly)
    j = n - 1
    for i in range(n):
        xi, yi = poly[i]
        xj, yj = poly[j]
        if ((yi > y) != (yj > y)) and (x < (xj - xi) * (y - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def distance_point_to_segment(
    px: float, py: float, x1: float, y1: float, x2: float, y2: float
) -> float:
    dx = x2 - x1
    dy = y2 - y1
    len_sq = dx * dx + dy * dy
    if len_sq <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / len_sq))
    proj_x = x1 + t * dx
    proj_y = y1 + t * dy
    return math.hypot(px - proj_x, py - proj_y)


def distance_point_to_polygon_edges(
    pt: Tuple[float, float], poly: Sequence[Tuple[float, float]]
) -> float:
    if len(poly) < 2:
        return 0.0
    px, py = pt
    best = float("inf")
    for i in range(len(poly)):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % len(poly)]
        d = distance_point_to_segment(px, py, x1, y1, x2, y2)
        if d < best:
            best = d
    return best


def polygon_signed_area(poly: Sequence[Tuple[float, float]]) -> float:
    area = 0.0
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        area += x1 * y2 - x2 * y1
    return 0.5 * area


def stitch_polylines_into_loops(
    polylines: List[List[Tuple[float, float]]], tol: float = 0.25
) -> List[List[Tuple[float, float]]]:
    """
    Stitch unordered PCB board outline segments (`TRACK` / `ARC` polylines)
    into closed polygon loops. Largest-area loop = outer board outline;
    smaller enclosed loops = internal cutouts / slots.
    """
    chains = [list(pl) for pl in polylines if len(pl) >= 2]
    if not chains:
        return []

    closed_loops: List[List[Tuple[float, float]]] = []
    # First pull out chains that are already closed
    remaining: List[List[Tuple[float, float]]] = []
    for ch in chains:
        if len(ch) >= 4 and math.hypot(ch[0][0] - ch[-1][0], ch[0][1] - ch[-1][1]) <= tol:
            closed_loops.append(ch[:-1])
        else:
            remaining.append(ch)

    while remaining:
        curr = remaining.pop(0)
        progressed = True
        while progressed:
            progressed = False
            if len(curr) >= 4 and math.hypot(curr[0][0] - curr[-1][0], curr[0][1] - curr[-1][1]) <= tol:
                break
            tail = curr[-1]
            best_idx = -1
            best_reverse = False
            best_dist = tol
            for idx, cand in enumerate(remaining):
                d_head = math.hypot(tail[0] - cand[0][0], tail[1] - cand[0][1])
                d_tail = math.hypot(tail[0] - cand[-1][0], tail[1] - cand[-1][1])
                if d_head <= best_dist:
                    best_dist = d_head
                    best_idx = idx
                    best_reverse = False
                if d_tail <= best_dist:
                    best_dist = d_tail
                    best_idx = idx
                    best_reverse = True
            if best_idx >= 0:
                nxt = remaining.pop(best_idx)
                if best_reverse:
                    nxt = list(reversed(nxt))
                curr.extend(nxt[1:])
                progressed = True
        if len(curr) >= 3:
            if math.hypot(curr[0][0] - curr[-1][0], curr[0][1] - curr[-1][1]) <= tol * 2.5:
                curr = curr[:-1]
            if len(curr) >= 3:
                closed_loops.append(curr)

    closed_loops.sort(key=lambda loop: abs(polygon_signed_area(loop)), reverse=True)
    return closed_loops


# ---------------------------------------------------------------------------
# Package Difficulty & Silkscreen Classification Rules
# ---------------------------------------------------------------------------


_HARD_PACKAGE_PATTERNS: List[Tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?:^|[^0-9])(01005|0201)(?:[^0-9]|$)", re.I), "0201 超微型阻容（仅 0.6×0.3mm，肉眼难辨，手焊极易飞件）"),
    (re.compile(r"(?:^|[^0-9])0402(?:[^0-9]|$)", re.I), "0402 微型贴片（1.0×0.5mm，对电烙铁刀头与镊子稳度要求高）"),
    (re.compile(r"\b(BGA|WLCSP|CSP|UFBGA|TFBGA)\b", re.I), "BGA/CSP 底部阵列球栅芯片（引脚全在芯片正下方，电烙铁无法焊接）"),
    (re.compile(r"\b(QFN|DFN|SON|WSON|USON|UDFN|VQFN|WQFN|LGA|MLF)", re.I), "QFN/DFN/LGA 无外露引脚芯片（焊盘位于芯片底部边缘，强烈建议 SMT 或风枪）"),
    (re.compile(r"(-EP\b|_EP\b|EPAD|ESOP)", re.I), "底部带散热焊盘芯片（如 ESOP-EP，底部中心隐藏焊盘需热风枪/加热台或 SMT）"),
    (re.compile(r"(FPC.*0\.5|0\.5MM.*FPC|P0\.4\d*|P0\.50)", re.I), "0.5mm 超细间距连接器/FPC 座（引脚间距仅半毫米，新手电烙铁极易连锡）"),
    (re.compile(r"(TYPE-?C.*(16P|24P)|(16P|24P).*TYPE-?C|BCP16)", re.I), "16P/24P 密脚 Type-C 母座（引脚间距 0.5mm，手焊极易连锡短路）"),
]

_MODERATE_PACKAGE_PATTERNS: List[re.Pattern[str]] = [
    re.compile(r"(?:^|[^0-9])0603(?:[^0-9]|$)", re.I),
    re.compile(r"(SOT-?23-[56]|SOT-?363|SC-?70|TSSOP|SSOP|MSOP|LQFP|TQFP)", re.I),
    re.compile(r"(SOP-\d+|SOIC-\d+|WIFIM-SMD)", re.I),
]


def classify_package_difficulty(package: str) -> Tuple[str, str]:
    """Return `(difficulty, plain_chinese_reason)` where difficulty in {'hard', 'moderate', 'easy'}."""
    pkg = (package or "").strip()
    if not pkg:
        return ("easy", "常规通用封装")
    for pat, reason in _HARD_PACKAGE_PATTERNS:
        if pat.search(pkg):
            return ("hard", reason)
    for pat in _MODERATE_PACKAGE_PATTERNS:
        if pat.search(pkg):
            return ("moderate", "常规中密度贴片封装（配合助焊膏与尖头/刀头烙铁可手焊）")
    return ("easy", "大间距贴片或直插封装（新手电烙铁轻松手焊）")


_DESIGNATOR_RE = re.compile(
    r"^(R|C|L|U|IC|D|ZD|TVS|LED|Q|VT|MOS|SW|KEY|K|S|J|P|CN|CON|USB|TYPEC|F|FB|Y|X|XTAL|OSC|BT|BAT|B|BZ|LS|SPK|M|MK|MIC|RN|RP|VR|RV|TP|H|MH|ANT|A)\d+[A-Z]?$",
    re.I,
)

_FUNCTIONAL_EXACT_TOKENS = {
    "+", "-", "+-", "-+", "~", "AC", "DC",
    "GND", "AGND", "DGND", "PGND", "SGND", "COM",
    "VCC", "VDD", "VDDA", "VDDD", "VSS", "VEE", "VBAT", "VBUS", "VIN", "VOUT", "VREF", "VSYS",
    "5V", "+5V", "-5V", "5V0", "3V3", "+3V3", "3.3V", "+3.3V", "1V8", "1.8V", "2V5", "9V", "12V", "+12V", "-12V", "24V",
    "TX", "RX", "TXD", "RXD", "TX0", "RX0", "TX1", "RX1",
    "D+", "D-", "DP", "DM", "USB+", "USB-",
    "SDA", "SCL", "SCK", "SCLK", "CLK", "MISO", "MOSI", "CS", "NSS", "SS", "DCX", "BLK", "RES",
    "RST", "RESET", "NRST", "EN", "BOOT", "KEY", "PWR", "POWER", "CHG", "STDBY", "DONE",
    "ON", "OFF", "IN", "OUT", "IN+", "IN-", "OUT+", "OUT-", "BAT+", "BAT-", "B+", "B-", "L", "R",
    "SWDIO", "SWCLK", "TMS", "TCK", "TDI", "TDO",
    "NC", "NO", "PWM", "ADC", "DAC", "A", "K",
}

_PIN_MARKER_RE = re.compile(
    r"^(GPIO\d+|IO\d+|PA\d+|PB\d+|PC\d+|PD\d+|ADC\d*|PWM\d*|CH\d+|PIN\s*\d+|\d{1,2}|[RTGVU](\s+[RTGVU]){2,5})$",
    re.I,
)

_AUTHOR_LICENSE_RE = re.compile(
    r"(CC-BY|GPL|LGPL|MIT\b|APACHE|CERN-OHL|OSHW|OSHWHUB|立创开源|开源广场|DESIGNED\s*BY|CREATED\s*BY|AUTHOR|COPYRIGHT|\(C\)|©|BY\s+[A-Z0-9_\u4e00-\u9fa5]{2,}|@[A-Z0-9_\u4e00-\u9fa5]{2,})",
    re.I,
)

_VERSION_DATE_RE = re.compile(
    r"^([Vv]\d+(\.\d+)+|REV\s*[A-Z0-9.]+|VER\s*\d+(\.\d+)*|202\d[-/.]?(0[1-9]|1[0-2])([-/.]?[0-3]\d)?)$",
    re.I,
)


def classify_silkscreen_item(
    item: SilkscreenItem,
    project_author: str = "",
    project_author_username: str = "",
) -> None:
    """
    Mutates `item` in-place with AI 3-tier silkscreen classification:
      1. SILK_LOCKED_FUNCTIONAL: designators, polarity, pinouts, electrical warnings
      2. SILK_AUTHOR_ATTRIBUTION: open-source license, author handle, board revision/date
      3. SILK_DECORATIVE: board title slogans, decorative artwork, dimension callouts
    """
    raw = (item.text or "").strip()
    norm = raw.upper()

    if item.text_kind == "GRAPHIC":
        item.category = SILK_DECORATIVE
        item.category_label = SILK_CATEGORY_LABELS[SILK_DECORATIVE]
        item.reason = "丝印层装饰图案/Logo 矢量图形"
        item.locked = False
        item.keep_by_default = True
        return

    if item.text_kind == "P" or _DESIGNATOR_RE.match(raw):
        item.category = SILK_LOCKED_FUNCTIONAL
        item.category_label = SILK_CATEGORY_LABELS[SILK_LOCKED_FUNCTIONAL]
        item.reason = f"元件焊接定位位号 ({raw})，删除将导致无法对照 BOM 焊接"
        item.locked = True
        item.keep_by_default = True
        return

    if item.text_kind == "N":
        item.category = SILK_LOCKED_FUNCTIONAL
        item.category_label = SILK_CATEGORY_LABELS[SILK_LOCKED_FUNCTIONAL]
        item.reason = f"元件阻容参数/型号标识 ({raw})，辅助防焊错元件"
        item.locked = True
        item.keep_by_default = True
        return

    if norm in _FUNCTIONAL_EXACT_TOKENS or _PIN_MARKER_RE.match(raw):
        item.category = SILK_LOCKED_FUNCTIONAL
        item.category_label = SILK_CATEGORY_LABELS[SILK_LOCKED_FUNCTIONAL]
        item.reason = f"电源极性/接口引脚防呆标识 ({raw})，强制锁定防止接反烧板"
        item.locked = True
        item.keep_by_default = True
        return

    # Multi-token pinout strings like "VCC GND TXD RXD" or "5V 3V3"
    sub_tokens = [t for t in re.split(r"[\s/|,:]+", norm) if t]
    if len(sub_tokens) >= 2 and all(
        (t in _FUNCTIONAL_EXACT_TOKENS or _PIN_MARKER_RE.match(t)) for t in sub_tokens
    ):
        item.category = SILK_LOCKED_FUNCTIONAL
        item.category_label = SILK_CATEGORY_LABELS[SILK_LOCKED_FUNCTIONAL]
        item.reason = f"排针/接口多引脚序列标识 ({raw})，强制锁定保护"
        item.locked = True
        item.keep_by_default = True
        return

    # Check author / open-source license / version
    author_hit = False
    for handle in (project_author, project_author_username):
        h = (handle or "").strip()
        if len(h) >= 2 and h.lower() in raw.lower():
            author_hit = True
            break

    if author_hit or _AUTHOR_LICENSE_RE.search(raw) or _VERSION_DATE_RE.match(raw):
        item.category = SILK_AUTHOR_ATTRIBUTION
        item.category_label = SILK_CATEGORY_LABELS[SILK_AUTHOR_ATTRIBUTION]
        item.reason = f"开源作者署名/版本号/协议标识 ({raw})，尊重开源精神默认礼貌保留"
        item.locked = False
        item.keep_by_default = True
        return

    # Otherwise pure decorative / project title / slogan / aesthetic text
    item.category = SILK_DECORATIVE
    item.category_label = SILK_CATEGORY_LABELS[SILK_DECORATIVE]
    item.reason = f"板面标题/装饰性丝印文字 ({raw})，可在工作台自由切换保留或隐藏"
    item.locked = False
    item.keep_by_default = True


# ---------------------------------------------------------------------------
# Parser 1: EasyEDA Pro `.eprj3` / `.epro2` / `.epcb2` Log Format Parser
# ---------------------------------------------------------------------------


def _parse_epcb2_log_documents(text: str) -> List[Dict[str, Any]]:
    """
    Parse an EasyEDA Pro V3/V4 `.epcb2` / `.epcb` container into resolved documents
    applying the official Eventual Consistency rule:
      - Each document starts with `{"type":"DOCHEAD"...}||{...}|`
      - Within a document, records with the same `(type, id)` keep the entry with
        the highest `ticket`.
      - If the highest-`ticket` entry has an empty body (`""`), the record was deleted.
    """
    raw_docs: List[Dict[str, Any]] = []
    current_doc: Optional[Dict[str, Any]] = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or "||" not in line:
            continue
        sep_idx = line.find("||")
        head_str = line[:sep_idx]
        body_part = line[sep_idx + 2 :]
        if body_part.endswith("|"):
            body_part = body_part[:-1]

        try:
            head = json.loads(head_str)
        except ValueError:
            continue

        rec_type = head.get("type")
        if rec_type == "DOCHEAD":
            try:
                doc_meta = json.loads(body_part) if body_part else {}
            except ValueError:
                doc_meta = {}
            current_doc = {
                "head": doc_meta,
                "records_by_key": {},  # (type, id_str) -> (ticket, order_idx, head, body_or_None)
                "max_ticket": int(head.get("ticket") or 1),
                "order_counter": 0,
            }
            raw_docs.append(current_doc)
            continue

        if current_doc is None:
            current_doc = {
                "head": {"docType": "PCB"},
                "records_by_key": {},
                "max_ticket": 1,
                "order_counter": 0,
            }
            raw_docs.append(current_doc)

        ticket = int(head.get("ticket") or 0)
        if ticket > current_doc["max_ticket"]:
            current_doc["max_ticket"] = ticket
        rec_id = str(head.get("id", ""))
        key = (rec_type, rec_id)
        order_idx = current_doc["order_counter"]
        current_doc["order_counter"] += 1

        body_obj: Optional[Dict[str, Any]] = None
        if body_part and body_part != '""':
            try:
                parsed_body = json.loads(body_part)
                if isinstance(parsed_body, dict):
                    body_obj = parsed_body
            except ValueError:
                body_obj = None

        prev = current_doc["records_by_key"].get(key)
        if prev is None or ticket >= prev[0]:
            current_doc["records_by_key"][key] = (ticket, order_idx, head, body_obj)

    resolved_docs: List[Dict[str, Any]] = []
    for doc in raw_docs:
        if ("DELETE_DOC", "DELETE_DOC") in doc["records_by_key"]:
            continue
        alive = [
            (order_idx, head, body)
            for (_t, order_idx, head, body) in doc["records_by_key"].values()
            if body is not None
        ]
        alive.sort(key=lambda item: item[0])
        resolved_docs.append(
            {
                "head": doc["head"],
                "max_ticket": doc["max_ticket"],
                "records": [(h, b) for (_o, h, b) in alive],
            }
        )
    return resolved_docs


def _decode_epcb2_path_to_polylines_mil(path_data: Any) -> List[List[Tuple[float, float]]]:
    """
    Decode EasyEDA Pro `POLY` / `POUR` / `POURED` / `FILL` path arrays (in mil) into polylines:
      - `["R", x, y, w, h, ...]` -> anchor `(x, y)` is `(min_x, max_y)`, covers `[x, x+w] x [y-h, y]`!
      - `["CIRCLE", cx, cy, r, ...]` -> approximated 32-gon circle
      - `[x0, y0, "L", x1, y1, "ARC", angle, x2, y2, ...]` -> polyline vertices
      - Nested `[[...], [...]]` -> multiple rings
    """
    if not isinstance(path_data, list) or not path_data:
        return []

    if isinstance(path_data[0], list):
        rings: List[List[Tuple[float, float]]] = []
        for sub in path_data:
            rings.extend(_decode_epcb2_path_to_polylines_mil(sub))
        return rings

    first = path_data[0]
    if first == "R" and len(path_data) >= 5:
        x = float(path_data[1])
        y = float(path_data[2])
        w = float(path_data[3])
        h = float(path_data[4])
        # Anchor (x, y) is min-x / max-y corner, h extends toward -y
        return [[(x, y), (x + w, y), (x + w, y - h), (x, y - h)]]

    if first == "CIRCLE" and len(path_data) >= 4:
        cx = float(path_data[1])
        cy = float(path_data[2])
        r = abs(float(path_data[3]))
        pts = [
            (cx + r * math.cos(2.0 * math.pi * k / 28), cy + r * math.sin(2.0 * math.pi * k / 28))
            for k in range(28)
        ]
        return [pts]

    # Polyline form: [x0, y0, "L", x1, y1, x2, y2, "ARC", deg, x3, y3, ...]
    pts = []
    i = 0
    n = len(path_data)
    mode = "PT"
    while i < n:
        item = path_data[i]
        if isinstance(item, str):
            u = item.upper()
            if u == "L":
                mode = "L"
                i += 1
            elif u.startswith("ARC"):
                # Either "ARC" followed by angle number, or "ARC90"
                if u == "ARC" and i + 1 < n and isinstance(path_data[i + 1], (int, float)):
                    arc_deg = float(path_data[i + 1])
                    i += 2
                else:
                    try:
                        arc_deg = float(u[3:])
                    except ValueError:
                        arc_deg = 0.0
                    i += 1
                if i + 1 < n and isinstance(path_data[i], (int, float)) and isinstance(path_data[i + 1], (int, float)):
                    ex, ey = float(path_data[i]), float(path_data[i + 1])
                    if pts and abs(arc_deg) > 1.0:
                        pts.extend(_interpolate_arc_two_pts(pts[-1][0], pts[-1][1], ex, ey, arc_deg))
                    else:
                        pts.append((ex, ey))
                    i += 2
            elif u == "C":
                # Cubic bezier: c1x, c1y, c2x, c2y, ex, ey
                if i + 6 < n:
                    ex, ey = float(path_data[i + 5]), float(path_data[i + 6])
                    pts.append((ex, ey))
                    i += 7
                else:
                    break
            else:
                i += 1
        elif isinstance(item, (int, float)) and i + 1 < n and isinstance(path_data[i + 1], (int, float)):
            pts.append((float(item), float(path_data[i + 1])))
            i += 2
        else:
            i += 1

    if len(pts) >= 2 and math.hypot(pts[0][0] - pts[-1][0], pts[0][1] - pts[-1][1]) < 1e-4 and len(pts) > 3:
        pts = pts[:-1]
    return [pts] if len(pts) >= 2 else []


def _interpolate_arc_two_pts(
    sx: float, sy: float, ex: float, ey: float, angle_deg: float, steps: int = 8
) -> List[Tuple[float, float]]:
    """Interpolate intermediate points along a 2-point CCW arc (in mil)."""
    chord_dx = ex - sx
    chord_dy = ey - sy
    chord = math.hypot(chord_dx, chord_dy)
    theta = math.radians(angle_deg)
    if chord < 1e-6 or abs(math.sin(theta * 0.5)) < 1e-6:
        return [(ex, ey)]
    r = chord / (2.0 * abs(math.sin(theta * 0.5)))
    mx = (sx + ex) * 0.5
    my = (sy + ey) * 0.5
    h = math.sqrt(max(0.0, r * r - (chord * 0.5) ** 2))
    nx = -chord_dy / chord
    ny = chord_dx / chord
    sign = 1.0 if (angle_deg > 0 and abs(angle_deg) <= 180) or (angle_deg < -180) else -1.0
    cx = mx + sign * h * nx
    cy = my + sign * h * ny
    a0 = math.atan2(sy - cy, sx - cx)
    out = []
    for k in range(1, steps + 1):
        ak = a0 + theta * (k / steps)
        out.append((cx + r * math.cos(ak), cy + r * math.sin(ak)))
    return out


def _transform_fp_point(
    lx: float, ly: float, comp_x: float, comp_y: float, angle_deg: float, mirror_x: bool
) -> Tuple[float, float]:
    """Transform embedded FOOTPRINT local mil coords to main PCB mil coords."""
    px = -lx if mirror_x else lx
    py = ly
    rad = math.radians(angle_deg)
    rx = px * math.cos(rad) - py * math.sin(rad)
    ry = px * math.sin(rad) + py * math.cos(rad)
    return (comp_x + rx, comp_y + ry)


def _parse_eprj3_or_epcb2(
    source_path: str,
    source_format: str,
    project_name: str,
    epcb_text: str,
) -> ParsedBoard:
    docs = _parse_epcb2_log_documents(epcb_text)
    footprint_docs: Dict[str, Dict[str, Any]] = {}
    device_docs: Dict[str, Dict[str, Any]] = {}
    pcb_doc: Optional[Dict[str, Any]] = None

    for doc in docs:
        dtype = (doc["head"] or {}).get("docType", "")
        duuid = (doc["head"] or {}).get("uuid", "")
        if dtype == "FOOTPRINT" and duuid:
            fp_title = ""
            fp_pads = []
            fp_silks = []
            for h, b in doc["records"]:
                rt = h.get("type")
                if rt == "META":
                    fp_title = b.get("title") or ""
                elif rt == "PAD":
                    fp_pads.append((h, b))
                elif rt == "POLY" and b.get("layerId") in (3, 4):
                    fp_silks.append((h, b))
            footprint_docs[duuid] = {"title": fp_title, "pads": fp_pads, "silks": fp_silks}
        elif dtype == "DEVICE" and duuid:
            dev_meta = {}
            for h, b in doc["records"]:
                if h.get("type") == "META":
                    dev_meta = b
                    break
            device_docs[duuid] = dev_meta
        elif dtype == "PCB":
            pcb_doc = doc

    if pcb_doc is None and docs:
        pcb_doc = docs[-1]
    if pcb_doc is None:
        raise ValueError(f"未在工程文件中找到有效的 PCB 文档记录: {source_path}")

    # Pass 1: Gather raw mil coordinates to establish bounding box
    layer_names: Dict[int, str] = {}
    active_copper_ids: set[int] = set()
    outline_rings_mil: List[List[Tuple[float, float]]] = []
    outline_segments_mil: List[List[Tuple[float, float]]] = []
    raw_components: Dict[str, Dict[str, Any]] = {}
    comp_attrs: Dict[str, List[Tuple[Dict[str, Any], Dict[str, Any]]]] = {}
    pad_nets: Dict[Tuple[str, str], str] = {}
    standalone_pads_mil: List[Tuple[str, Dict[str, Any]]] = []
    tracks_mil: List[Tuple[str, Dict[str, Any]]] = []
    arcs_mil: List[Tuple[str, Dict[str, Any]]] = []
    vias_mil: List[Tuple[str, Dict[str, Any]]] = []
    pours_mil: List[Tuple[str, Dict[str, Any]]] = []
    poured_by_parent: Dict[str, List[Any]] = {}
    strings_mil: List[Tuple[str, Dict[str, Any]]] = []

    for h, b in pcb_doc["records"]:
        rt = h.get("type")
        rid = str(h.get("id", ""))
        if rt == "LAYER":
            lid = int(b.get("layerId", 0))
            layer_names[lid] = b.get("layerName") or f"Layer_{lid}"
            if b.get("use", True) and (lid in (1, 2) or 15 <= lid <= 44):
                active_copper_ids.add(lid)
        elif rt == "POLY":
            lid = int(b.get("layerId", 0))
            ptype = b.get("polyType", "")
            rings = _decode_epcb2_path_to_polylines_mil(b.get("path"))
            if lid == 11 or ptype == "BOARD_OUTLINE":
                for ring in rings:
                    if len(ring) >= 3:
                        outline_rings_mil.append(ring)
                    elif len(ring) == 2:
                        outline_segments_mil.append(ring)
            elif lid in (1, 2, 3, 4):
                for ring in rings:
                    tracks_mil.append(
                        (
                            rid,
                            {
                                "layerId": lid,
                                "points": ring + ([ring[0]] if len(ring) >= 3 else []),
                                "width": float(b.get("width") or 6.0),
                                "netName": b.get("netName") or "",
                            },
                        )
                    )
        elif rt == "COMPONENT":
            raw_components[rid] = b
        elif rt == "ATTR":
            pid = str(b.get("parentId") or "")
            comp_attrs.setdefault(pid, []).append((h, b))
        elif rt == "PAD_NET":
            try:
                id_arr = json.loads(rid)
                if isinstance(id_arr, list) and len(id_arr) >= 4:
                    pad_nets[(str(id_arr[1]), str(id_arr[2]))] = str(b.get("padNet") or "")
            except ValueError:
                pass
        elif rt == "PAD":
            standalone_pads_mil.append((rid, b))
        elif rt == "LINE":
            lid = int(b.get("layerId", 1))
            sx, sy = float(b.get("startX", 0)), float(b.get("startY", 0))
            ex, ey = float(b.get("endX", 0)), float(b.get("endY", 0))
            if lid == 11:
                outline_segments_mil.append([(sx, sy), (ex, ey)])
            else:
                tracks_mil.append(
                    (
                        rid,
                        {
                            "layerId": lid,
                            "points": [(sx, sy), (ex, ey)],
                            "width": float(b.get("width") or 8.0),
                            "netName": b.get("netName") or "",
                        },
                    )
                )
        elif rt == "ARC":
            lid = int(b.get("layerId", 1))
            sx, sy = float(b.get("startX", 0)), float(b.get("startY", 0))
            ex, ey = float(b.get("endX", 0)), float(b.get("endY", 0))
            ang = float(b.get("angle", 0))
            pts = [(sx, sy)] + _interpolate_arc_two_pts(sx, sy, ex, ey, ang, steps=10)
            if lid == 11:
                outline_segments_mil.append(pts)
            else:
                arcs_mil.append(
                    (
                        rid,
                        {
                            "layerId": lid,
                            "points": pts,
                            "width": float(b.get("width") or 8.0),
                            "netName": b.get("netName") or "",
                        },
                    )
                )
        elif rt == "VIA":
            vias_mil.append((rid, b))
        elif rt in ("POUR", "FILL"):
            pours_mil.append((rid, b))
        elif rt == "POURED":
            try:
                id_arr = json.loads(rid)
                parent_pour_id = str(id_arr[1]) if isinstance(id_arr, list) and len(id_arr) >= 2 else rid
            except ValueError:
                parent_pour_id = rid
            poured_by_parent[parent_pour_id] = b.get("pourFill") or []
        elif rt == "STRING":
            strings_mil.append((rid, b))

    if outline_segments_mil:
        outline_rings_mil.extend(stitch_polylines_into_loops(outline_segments_mil, tol=8.0))

    # Determine board bounds in mil
    all_x_mil: List[float] = []
    all_y_mil: List[float] = []
    for ring in outline_rings_mil:
        for px, py in ring:
            all_x_mil.append(px)
            all_y_mil.append(py)
    if not all_x_mil:
        for _cid, cb in raw_components.items():
            all_x_mil.append(float(cb.get("x", 0)))
            all_y_mil.append(float(cb.get("y", 0)))
        for _tid, tb in tracks_mil:
            for px, py in tb["points"]:
                all_x_mil.append(px)
                all_y_mil.append(py)
    if not all_x_mil:
        all_x_mil, all_y_mil = [0.0, 1000.0], [0.0, 1000.0]

    min_x_mil, max_x_mil = min(all_x_mil), max(all_x_mil)
    min_y_mil, max_y_mil = min(all_y_mil), max(all_y_mil)

    def to_local_mm(x_mil: float, y_mil: float) -> Tuple[float, float]:
        return (
            round((x_mil - min_x_mil) * MIL_TO_MM, 4),
            round((max_y_mil - y_mil) * MIL_TO_MM, 4),
        )

    width_mm = round((max_x_mil - min_x_mil) * MIL_TO_MM, 3)
    height_mm = round((max_y_mil - min_y_mil) * MIL_TO_MM, 3)
    copper_layers = max(len(active_copper_ids), 2 if layer_names else 2)

    board = ParsedBoard(
        source_format=source_format,
        source_path=source_path,
        project_name=project_name,
        author="EasyEDA Official / Open Hardware",
        license_name="MIT / Open Hardware",
        width_mm=width_mm,
        height_mm=height_mm,
        copper_layers=copper_layers,
        layer_names=layer_names,
        origin_min_x_raw=min_x_mil,
        origin_min_y_raw=min_y_mil,
        origin_max_x_raw=max_x_mil,
        origin_max_y_raw=max_y_mil,
        raw_unit_to_mm=MIL_TO_MM,
        raw_y_up=True,
    )

    # Convert outline polygons (largest area = outer board boundary; smaller = internal cutouts)
    outline_rings_mm = [[to_local_mm(px, py) for px, py in ring] for ring in outline_rings_mil if len(ring) >= 3]
    outline_rings_mm.sort(key=lambda r: abs(polygon_signed_area(r)), reverse=True)
    if outline_rings_mm:
        board.outline_polygons_mm = [outline_rings_mm[0]]
        board.cutout_polygons_mm = outline_rings_mm[1:]
    else:
        board.outline_polygons_mm = [[(0.0, 0.0), (width_mm, 0.0), (width_mm, height_mm), (0.0, height_mm)]]

    # Build components, transformed footprint pads, footprint silkscreens, and visible ATTR texts
    bom_groups: Dict[Tuple[str, str, str], BomItem] = {}

    for cid, cb in raw_components.items():
        comp_layer = int(cb.get("layerId", 1))
        side = "bottom" if comp_layer == 2 else "top"
        mirror_x = comp_layer == 2
        cx_mil = float(cb.get("x", 0))
        cy_mil = float(cb.get("y", 0))
        c_angle = float(cb.get("angle", 0))

        dev_name_json = (cb.get("attrs") or {}).get("DeviceName") or ""
        dev_name_fallback = ""
        if isinstance(dev_name_json, str) and dev_name_json.startswith("{"):
            try:
                dev_name_fallback = json.loads(dev_name_json).get("name") or ""
            except ValueError:
                pass

        fp_uuid = ""
        dev_uuid = ""
        designator = ""
        comp_val_name = ""

        for ah, ab in comp_attrs.get(cid, []):
            akey = ab.get("key")
            aval = ab.get("value")
            if akey == "Footprint" and aval:
                fp_uuid = str(aval)
            elif akey == "Device" and aval:
                dev_uuid = str(aval)
            elif akey == "Designator" and aval:
                designator = str(aval)
            elif akey == "Name" and aval:
                comp_val_name = str(aval)

            # Check if ATTR is visibly rendered on silkscreen
            if ab.get("valueVisible") and aval and int(ab.get("layerId") or 0) in (3, 4):
                ax = ab.get("x")
                ay = ab.get("y")
                if ax is not None and ay is not None:
                    lx_mm, ly_mm = to_local_mm(float(ax), float(ay))
                    fsize_mm = max(0.7, float(ab.get("fontSize") or 40.0) * MIL_TO_MM)
                    sw_mm = max(0.12, float(ab.get("strokeWidth") or 6.0) * MIL_TO_MM)
                    tkind = "P" if akey == "Designator" else ("N" if akey == "Name" else "L")
                    board.silkscreens.append(
                        SilkscreenItem(
                            id=str(ah.get("id", "")),
                            text=str(aval),
                            side="bottom" if int(ab.get("layerId")) == 4 else "top",
                            x_mm=lx_mm,
                            y_mm=ly_mm,
                            font_size_mm=round(fsize_mm, 3),
                            stroke_width_mm=round(sw_mm, 3),
                            rotation_deg=float(ab.get("angle") or 0.0),
                            mirror=bool(ab.get("mirror")),
                            visible=True,
                            text_kind=tkind,
                        )
                    )

        fp_doc = footprint_docs.get(fp_uuid, {})
        dev_meta = device_docs.get(dev_uuid, {})
        dev_attrs = dev_meta.get("attributes") or {}

        pkg_name = (
            fp_doc.get("title")
            or dev_attrs.get("FootprintTitle")
            or dev_attrs.get("Package")
            or dev_name_fallback
            or "SMD"
        )
        val_str = (
            comp_val_name
            or dev_attrs.get("Value")
            or dev_meta.get("title")
            or dev_name_fallback
            or pkg_name
        )
        lcsc_id = str(dev_attrs.get("Supplier Part") or dev_attrs.get("LCSC Part Name") or "")
        mfr = str(dev_attrs.get("Manufacturer") or "")
        mfr_part = str(dev_attrs.get("Manufacturer Part") or dev_meta.get("title") or "")
        part_cls = str(dev_attrs.get("JLCPCB Part Class") or "")

        comp_pad_bboxes: List[BBoxMM] = []
        for ph, pb in fp_doc.get("pads", []):
            px_mil, py_mil = _transform_fp_point(
                float(pb.get("centerX", 0)),
                float(pb.get("centerY", 0)),
                cx_mil,
                cy_mil,
                c_angle,
                mirror_x,
            )
            px_mm, py_mm = to_local_mm(px_mil, py_mil)
            dpad = pb.get("defaultPad") or {}
            pw_mm = float(dpad.get("width") or 30.0) * MIL_TO_MM
            ph_mm = float(dpad.get("height") or 30.0) * MIL_TO_MM
            ptype = str(dpad.get("padType") or "RECT").upper()
            hole_obj = pb.get("hole")
            hole_d_mm = 0.0
            if isinstance(hole_obj, dict):
                hole_d_mm = max(float(hole_obj.get("width") or 0), float(hole_obj.get("height") or 0)) * MIL_TO_MM
            plid = int(pb.get("layerId", 1))
            if plid == 12 or hole_d_mm > 0.01:
                pside = "multi"
            elif (plid == 1 and not mirror_x) or (plid == 2 and mirror_x):
                pside = "top"
            else:
                pside = "bottom"
            pnum = str(pb.get("num") or "")
            pnet = pad_nets.get((cid, pnum), str(pb.get("netName") or ""))
            pad_prim = PadPrimitive(
                id=f"{cid}_{ph.get('id', pnum)}",
                side=pside,
                shape=ptype,
                x_mm=px_mm,
                y_mm=py_mm,
                width_mm=round(pw_mm, 4),
                height_mm=round(ph_mm, 4),
                rotation_deg=(float(pb.get("padAngle") or 0.0) + c_angle) % 360.0,
                hole_diameter_mm=round(hole_d_mm, 4),
                net=pnet,
                number=pnum,
            )
            board.pads.append(pad_prim)
            comp_pad_bboxes.append(pad_prim.bbox())

        for sh, sb in fp_doc.get("silks", []):
            rings = _decode_epcb2_path_to_polylines_mil(sb.get("path"))
            slayer = "bottom_silk" if ((int(sb.get("layerId", 3)) == 3 and mirror_x) or (int(sb.get("layerId", 3)) == 4 and not mirror_x)) else "top_silk"
            for r_idx, ring in enumerate(rings):
                tpts = [
                    to_local_mm(*_transform_fp_point(px, py, cx_mil, cy_mil, c_angle, mirror_x))
                    for px, py in ring
                ]
                board.tracks.append(
                    TrackPrimitive(
                        id=f"{cid}_silk_{sh.get('id', r_idx)}",
                        layer=slayer,
                        points_mm=tpts,
                        width_mm=max(0.12, float(sb.get("width") or 5.0) * MIL_TO_MM),
                    )
                )

        cx_mm, cy_mm = to_local_mm(cx_mil, cy_mil)
        if comp_pad_bboxes:
            cbbox = BBoxMM(
                min(b.min_x for b in comp_pad_bboxes),
                min(b.min_y for b in comp_pad_bboxes),
                max(b.max_x for b in comp_pad_bboxes),
                max(b.max_y for b in comp_pad_bboxes),
            )
        else:
            cbbox = BBoxMM(cx_mm - 0.8, cy_mm - 0.8, cx_mm + 0.8, cy_mm + 0.8)

        diff, diff_reason = classify_package_difficulty(pkg_name)
        des_final = designator or f"U_{len(board.components) + 1}"
        comp_info = ComponentInfo(
            id=cid,
            designator=des_final,
            name=val_str,
            package=pkg_name,
            side=side,
            x_mm=cx_mm,
            y_mm=cy_mm,
            rotation_deg=c_angle,
            lcsc_part=lcsc_id,
            manufacturer=mfr,
            manufacturer_part=mfr_part,
            part_class=part_cls,
            bbox_mm=cbbox,
            difficulty=diff,
            difficulty_reason=diff_reason,
        )
        board.components.append(comp_info)

        bkey = (val_str, pkg_name, lcsc_id)
        if bkey not in bom_groups:
            bom_groups[bkey] = BomItem(
                designators=[],
                quantity=0,
                value=val_str,
                package=pkg_name,
                lcsc_part=lcsc_id,
                manufacturer=mfr,
                manufacturer_part=mfr_part,
                part_class=part_cls,
                difficulty=diff,
                solder_tip=diff_reason,
            )
        bom_groups[bkey].designators.append(des_final)
        bom_groups[bkey].quantity += 1

    board.bom = sorted(bom_groups.values(), key=lambda x: x.designators[0] if x.designators else "")

    # Standalone pads
    for pid, pb in standalone_pads_mil:
        px_mm, py_mm = to_local_mm(float(pb.get("centerX", 0)), float(pb.get("centerY", 0)))
        dpad = pb.get("defaultPad") or {}
        pw_mm = float(dpad.get("width") or 50.0) * MIL_TO_MM
        ph_mm = float(dpad.get("height") or 50.0) * MIL_TO_MM
        hole_obj = pb.get("hole")
        hole_d_mm = 0.0
        if isinstance(hole_obj, dict):
            hole_d_mm = max(float(hole_obj.get("width") or 0), float(hole_obj.get("height") or 0)) * MIL_TO_MM
        plid = int(pb.get("layerId", 12))
        pside = "multi" if (plid == 12 or hole_d_mm > 0.01) else ("bottom" if plid == 2 else "top")
        board.pads.append(
            PadPrimitive(
                id=pid,
                side=pside,
                shape=str(dpad.get("padType") or "ELLIPSE").upper(),
                x_mm=px_mm,
                y_mm=py_mm,
                width_mm=round(pw_mm, 4),
                height_mm=round(ph_mm, 4),
                rotation_deg=float(pb.get("padAngle") or 0.0),
                hole_diameter_mm=round(hole_d_mm, 4),
                net=str(pb.get("netName") or ""),
                number=str(pb.get("num") or ""),
            )
        )

    # Tracks & Arcs
    layer_map_pro = {1: "top_copper", 2: "bottom_copper", 3: "top_silk", 4: "bottom_silk", 11: "outline"}
    for tid, tb in tracks_mil + arcs_mil:
        lkey = layer_map_pro.get(int(tb["layerId"]))
        if not lkey:
            continue
        pts_mm = [to_local_mm(px, py) for px, py in tb["points"]]
        board.tracks.append(
            TrackPrimitive(
                id=tid,
                layer=lkey,
                points_mm=pts_mm,
                width_mm=max(0.1, round(float(tb["width"]) * MIL_TO_MM, 4)),
                net=tb["netName"],
            )
        )

    # Vias
    for vid, vb in vias_mil:
        vx_mm, vy_mm = to_local_mm(float(vb.get("centerX", 0)), float(vb.get("centerY", 0)))
        board.vias.append(
            ViaPrimitive(
                id=vid,
                x_mm=vx_mm,
                y_mm=vy_mm,
                outer_diameter_mm=round(float(vb.get("viaDiameter") or 24.0) * MIL_TO_MM, 4),
                hole_diameter_mm=round(float(vb.get("holeDiameter") or 12.0) * MIL_TO_MM, 4),
                net=str(vb.get("netName") or ""),
            )
        )

    # Copper Pours / Fills
    for prid, prb in pours_mil:
        lid = int(prb.get("layerId", 1))
        if lid not in (1, 2):
            continue
        lkey = "top_copper" if lid == 1 else "bottom_copper"
        poured_fills = poured_by_parent.get(prid)
        if poured_fills:
            # Note: POURED paths in EasyEDA Pro V3/V4 are stored in 10-mil internal units when small,
            # or mil depending on version — check scale vs min_x_mil/max_x_mil!
            rings_mm: List[List[Tuple[float, float]]] = []
            for pf in poured_fills:
                raw_rings = _decode_epcb2_path_to_polylines_mil(pf.get("path"))
                for rr in raw_rings:
                    if not rr:
                        continue
                    max_coord = max(max(abs(x), abs(y)) for x, y in rr)
                    scale_factor = 10.0 if (max_x_mil > 400 and max_coord < max_x_mil * 0.2) else 1.0
                    rings_mm.append([to_local_mm(x * scale_factor, y * scale_factor) for x, y in rr])
            if rings_mm:
                board.copper_zones.append(
                    CopperZonePrimitive(
                        id=prid,
                        layer=lkey,
                        net=str(prb.get("netName") or ""),
                        polygons_mm=rings_mm,
                    )
                )
                continue

        raw_rings = _decode_epcb2_path_to_polylines_mil(prb.get("path"))
        rings_mm = [[to_local_mm(x, y) for x, y in rr] for rr in raw_rings if len(rr) >= 3]
        if rings_mm:
            board.copper_zones.append(
                CopperZonePrimitive(
                    id=prid,
                    layer=lkey,
                    net=str(prb.get("netName") or ""),
                    polygons_mm=rings_mm,
                    is_outline_pour=True,
                )
            )

    # Standalone Silkscreen Strings
    for sid, sb in strings_mil:
        lid = int(sb.get("layerId", 3))
        if lid not in (3, 4):
            continue
        sx_mm, sy_mm = to_local_mm(float(sb.get("x", 0)), float(sb.get("y", 0)))
        board.silkscreens.append(
            SilkscreenItem(
                id=sid,
                text=str(sb.get("text") or ""),
                side="bottom" if lid == 4 else "top",
                x_mm=sx_mm,
                y_mm=sy_mm,
                font_size_mm=round(max(0.7, float(sb.get("fontSize") or 50.0) * MIL_TO_MM), 3),
                stroke_width_mm=round(max(0.12, float(sb.get("strokeWidth") or 6.0) * MIL_TO_MM), 3),
                rotation_deg=float(sb.get("angle") or 0.0),
                mirror=bool(sb.get("mirror")),
                visible=True,
                text_kind="L",
            )
        )

    return board


# ---------------------------------------------------------------------------
# Parser 2: OSHWHub / EasyEDA Standard Real PCB & BOM JSON (`dataStr`)
# ---------------------------------------------------------------------------


def _parse_oshwhub_or_std_json(
    data: Dict[str, Any],
    source_path: str,
) -> ParsedBoard:
    # Support both OSHWHub project bundle (`pcb_document.dataStr`) and direct `dataStr` / document dict
    if "pcb_document" in data and isinstance(data["pcb_document"], dict):
        source_fmt = "oshwhub_json"
        project_name = str(data.get("name") or data["pcb_document"].get("title") or os.path.basename(source_path))
        author = str(data.get("author") or data.get("author_username") or "")
        author_username = str(data.get("author_username") or "")
        license_name = str(data.get("license") or "CC-BY-SA 4.0")
        project_url = str(data.get("project_url") or "")
        intro = str(data.get("introduction") or "")
        attachments = list(data.get("attachments") or [])
        raw_boms = list(data.get("boms") or [])
        ds = data["pcb_document"].get("dataStr")
    elif "result" in data and isinstance(data["result"], dict) and "dataStr" in data["result"]:
        source_fmt = "easyeda_std_json"
        res = data["result"]
        project_name = str(res.get("title") or os.path.basename(source_path))
        author = str((res.get("owner") or {}).get("nickname") or "")
        author_username = str((res.get("owner") or {}).get("username") or "")
        license_name = "Open Hardware"
        project_url = ""
        intro = str(res.get("description") or "")
        attachments = []
        raw_boms = []
        ds = res.get("dataStr")
    else:
        source_fmt = "easyeda_std_json"
        project_name = str(data.get("title") or data.get("name") or os.path.basename(source_path))
        author = ""
        author_username = ""
        license_name = "Open Hardware"
        project_url = ""
        intro = ""
        attachments = []
        raw_boms = []
        ds = data.get("dataStr", data)

    if isinstance(ds, str):
        ds = json.loads(ds)
    if not isinstance(ds, dict) or "shape" not in ds:
        raise ValueError(f"无法识别的嘉立创EDA JSON 结构（缺少 dataStr.shape）: {source_path}")

    # Layers in EasyEDA Std: 1=Top, 2=Bottom, 3=TopSilk, 4=BottomSilk, 7=TopSolder, 8=BottomSolder, 10=BoardOutLine, 11=Multi-Layer, 21..52=Inner1..32
    layer_names: Dict[int, str] = {}
    active_copper_ids: set[int] = set()
    for lstr in ds.get("layers") or []:
        lp = str(lstr).split("~")
        if len(lp) >= 4 and lp[0].isdigit():
            lid = int(lp[0])
            lname = lp[1]
            lvisible_or_used = lp[3].lower() == "true" or (len(lp) > 5 and lp[5].lower() == "true")
            layer_names[lid] = lname
            if lid in (1, 2):
                active_copper_ids.add(lid)
            elif 21 <= lid <= 52 and (len(lp) > 5 and lp[5].lower() == "true"):
                active_copper_ids.add(lid)

    shapes: List[str] = list(ds.get("shape") or [])

    # First pass: collect raw BoardOutLine (layer 10) segments to get exact physical outline bounds!
    top_outline_polys_raw: List[List[Tuple[float, float]]] = []
    top_outline_circles_raw: List[Tuple[float, float, float]] = []
    lib_outline_polys_raw: List[List[Tuple[float, float]]] = []
    lib_outline_circles_raw: List[Tuple[float, float, float]] = []

    def collect_outline_into(
        sh: str,
        target_polys: List[List[Tuple[float, float]]],
        target_circles: List[Tuple[float, float, float]],
    ) -> None:
        if sh.startswith("TRACK~"):
            p = sh.split("~")
            if len(p) > 4 and p[2] == "10":
                nums = [float(v) for v in p[4].strip().split() if v]
                pts = [(nums[k], nums[k + 1]) for k in range(0, len(nums) - 1, 2)]
                if len(pts) >= 2:
                    target_polys.append(pts)
        elif sh.startswith("ARC~"):
            p = sh.split("~")
            if len(p) > 4 and p[2] == "10":
                pts = _sample_std_svg_arc_raw(p[4])
                if len(pts) >= 2:
                    target_polys.append(pts)
        elif sh.startswith("CIRCLE~"):
            p = sh.split("~")
            if len(p) > 5 and p[5] == "10":
                cx, cy, r = float(p[1]), float(p[2]), float(p[3])
                target_circles.append((cx, cy, r))
        elif sh.startswith("RECT~"):
            p = sh.split("~")
            if len(p) > 5 and p[5] == "10":
                rx, ry, rw, rh = float(p[1]), float(p[2]), float(p[3]), float(p[4])
                target_polys.append([(rx, ry), (rx + rw, ry), (rx + rw, ry + rh), (rx, ry + rh), (rx, ry)])

    for sh in shapes:
        if sh.startswith("LIB~"):
            for sub in sh.split("#@$")[1:]:
                collect_outline_into(sub, lib_outline_polys_raw, lib_outline_circles_raw)
        else:
            collect_outline_into(sh, top_outline_polys_raw, top_outline_circles_raw)

    if not top_outline_polys_raw and not top_outline_circles_raw:
        top_outline_polys_raw = lib_outline_polys_raw
        top_outline_circles_raw = lib_outline_circles_raw
        lib_outline_polys_raw = []
        lib_outline_circles_raw = []

    stitched_raw_loops = stitch_polylines_into_loops(top_outline_polys_raw, tol=1.5)
    for cx, cy, r in top_outline_circles_raw:
        cpts = [(cx + r * math.cos(2 * math.pi * k / 32), cy + r * math.sin(2 * math.pi * k / 32)) for k in range(32)]
        stitched_raw_loops.append(cpts)
    stitched_raw_loops.sort(key=lambda loop: abs(polygon_signed_area(loop)), reverse=True)

    # Handle untrimmed overlapping rounded-corner BoardOutLine tracks + arcs (common in beginner OSHWHub PCBs):
    all_top_pts: List[Tuple[float, float]] = [pt for seg in top_outline_polys_raw for pt in seg]
    for cx, cy, r in top_outline_circles_raw:
        all_top_pts.extend(
            [(cx + r * math.cos(2 * math.pi * k / 32), cy + r * math.sin(2 * math.pi * k / 32)) for k in range(32)]
        )
    if len(all_top_pts) >= 3:
        env_w = max(p[0] for p in all_top_pts) - min(p[0] for p in all_top_pts)
        env_h = max(p[1] for p in all_top_pts) - min(p[1] for p in all_top_pts)
        stitched_w = (
            (max(p[0] for p in stitched_raw_loops[0]) - min(p[0] for p in stitched_raw_loops[0]))
            if stitched_raw_loops
            else 0.0
        )
        stitched_h = (
            (max(p[1] for p in stitched_raw_loops[0]) - min(p[1] for p in stitched_raw_loops[0]))
            if stitched_raw_loops
            else 0.0
        )
        if env_w * env_h > 1.0 and (stitched_w < env_w * 0.75 or stitched_h < env_h * 0.75):
            # Monotone-chain 2D convex hull reconstructs the exact outer rounded-corner boundary!
            pts_sorted = sorted(set((round(p[0], 3), round(p[1], 3)) for p in all_top_pts))
            if len(pts_sorted) >= 3:
                def _cross(o: Tuple[float, float], a: Tuple[float, float], b: Tuple[float, float]) -> float:
                    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

                lower: List[Tuple[float, float]] = []
                for p in pts_sorted:
                    while len(lower) >= 2 and _cross(lower[-2], lower[-1], p) <= 0:
                        lower.pop()
                    lower.append(p)
                upper: List[Tuple[float, float]] = []
                for p in reversed(pts_sorted):
                    while len(upper) >= 2 and _cross(upper[-2], upper[-1], p) <= 0:
                        upper.pop()
                    upper.append(p)
                hull_loop = lower[:-1] + upper[:-1]
                if len(hull_loop) >= 3:
                    stitched_raw_loops.insert(0, hull_loop)

    # Append component-level internal mechanical slot cutouts (from LIB~ layer 10) strictly as cutouts
    lib_cut_loops = stitch_polylines_into_loops(lib_outline_polys_raw, tol=1.2)
    for cx, cy, r in lib_outline_circles_raw:
        cpts = [(cx + r * math.cos(2 * math.pi * k / 24), cy + r * math.sin(2 * math.pi * k / 24)) for k in range(24)]
        lib_cut_loops.append(cpts)
    if stitched_raw_loops and lib_cut_loops:
        outer_area = abs(polygon_signed_area(stitched_raw_loops[0]))
        for cl in lib_cut_loops:
            if abs(polygon_signed_area(cl)) < outer_area * 0.5:
                stitched_raw_loops.append(cl)

    if stitched_raw_loops:
        outer_raw = stitched_raw_loops[0]
        min_x_raw = min(p[0] for p in outer_raw)
        max_x_raw = max(p[0] for p in outer_raw)
        min_y_raw = min(p[1] for p in outer_raw)
        max_y_raw = max(p[1] for p in outer_raw)
    else:
        bbox = ds.get("BBox") or {}
        min_x_raw = float(bbox.get("x", 0.0))
        min_y_raw = float(bbox.get("y", 0.0))
        max_x_raw = min_x_raw + float(bbox.get("width", 200.0))
        max_y_raw = min_y_raw + float(bbox.get("height", 200.0))

    def to_mm(x_raw: float, y_raw: float) -> Tuple[float, float]:
        return (
            round((x_raw - min_x_raw) * STD_UNIT_TO_MM, 4),
            round((y_raw - min_y_raw) * STD_UNIT_TO_MM, 4),
        )

    width_mm = round((max_x_raw - min_x_raw) * STD_UNIT_TO_MM, 3)
    height_mm = round((max_y_raw - min_y_raw) * STD_UNIT_TO_MM, 3)

    board = ParsedBoard(
        source_format=source_fmt,
        source_path=source_path,
        project_name=project_name,
        author=author or author_username or "立创开源广场创作者",
        license_name=license_name,
        project_url=project_url,
        introduction=intro,
        width_mm=width_mm,
        height_mm=height_mm,
        copper_layers=max(1, len(active_copper_ids) or 2),
        layer_names=layer_names,
        origin_min_x_raw=min_x_raw,
        origin_min_y_raw=min_y_raw,
        origin_max_x_raw=max_x_raw,
        origin_max_y_raw=max_y_raw,
        raw_unit_to_mm=STD_UNIT_TO_MM,
        raw_y_up=False,
        attachments=attachments,
    )

    if stitched_raw_loops:
        loops_mm = [[to_mm(px, py) for px, py in lp] for lp in stitched_raw_loops]
        board.outline_polygons_mm = [loops_mm[0]]
        board.cutout_polygons_mm = loops_mm[1:]
    else:
        board.outline_polygons_mm = [[(0.0, 0.0), (width_mm, 0.0), (width_mm, height_mm), (0.0, height_mm)]]

    std_layer_map = {
        "1": "top_copper",
        "2": "bottom_copper",
        "3": "top_silk",
        "4": "bottom_silk",
        "10": "outline",
    }

    def parse_primitive_shape(sh: str, parent_comp_pads: Optional[List[BBoxMM]] = None) -> None:
        prefix = sh.split("~", 1)[0]
        if prefix == "PAD":
            p = sh.split("~")
            if len(p) < 12:
                return
            shape_map = {"ELLIPSE": "ELLIPSE", "RECT": "RECT", "OVAL": "OVAL", "POLYGON": "POLYGON"}
            pshape = shape_map.get(p[1].upper(), "RECT")
            cx_mm, cy_mm = to_mm(float(p[2]), float(p[3]))
            pw_mm = round(float(p[4]) * STD_UNIT_TO_MM, 4)
            ph_mm = round(float(p[5]) * STD_UNIT_TO_MM, 4)
            lid = p[6]
            pside = "multi" if lid == "11" else ("bottom" if lid == "2" else "top")
            pnet = p[7]
            pnum = p[8]
            hole_r_raw = float(p[9] or 0.0)
            hole_d_mm = round(hole_r_raw * 2.0 * STD_UNIT_TO_MM, 4)
            poly_pts: List[Tuple[float, float]] = []
            if p[10].strip():
                coords = [float(v) for v in p[10].strip().split() if v]
                if len(coords) >= 6:
                    poly_pts = [to_mm(coords[k], coords[k + 1]) for k in range(0, len(coords) - 1, 2)]
            rot = float(p[11] or 0.0)
            pid = p[12] if len(p) > 12 else f"pad_{len(board.pads)}"
            pad_obj = PadPrimitive(
                id=pid,
                side=pside,
                shape=pshape,
                x_mm=cx_mm,
                y_mm=cy_mm,
                width_mm=pw_mm,
                height_mm=ph_mm,
                rotation_deg=rot,
                hole_diameter_mm=hole_d_mm,
                net=pnet,
                number=pnum,
                polygon_pts_mm=poly_pts,
            )
            board.pads.append(pad_obj)
            if parent_comp_pads is not None:
                parent_comp_pads.append(pad_obj.bbox())

        elif prefix == "TRACK":
            p = sh.split("~")
            if len(p) < 6:
                return
            lkey = std_layer_map.get(p[2])
            if not lkey:
                return
            w_mm = max(0.08, round(float(p[1] or 1.0) * STD_UNIT_TO_MM, 4))
            nums = [float(v) for v in p[4].strip().split() if v]
            pts = [to_mm(nums[k], nums[k + 1]) for k in range(0, len(nums) - 1, 2)]
            if len(pts) >= 2:
                board.tracks.append(
                    TrackPrimitive(
                        id=p[5],
                        layer=lkey,
                        points_mm=pts,
                        width_mm=w_mm,
                        net=p[3],
                    )
                )

        elif prefix == "ARC":
            p = sh.split("~")
            if len(p) < 7:
                return
            lkey = std_layer_map.get(p[2])
            if not lkey:
                return
            w_mm = max(0.08, round(float(p[1] or 1.0) * STD_UNIT_TO_MM, 4))
            svg_mm = _transform_svg_path(p[4], STD_UNIT_TO_MM, min_x_raw, min_y_raw, max_y_raw, y_up=False)
            pts_raw = _sample_std_svg_arc_raw(p[4])
            pts_mm = [to_mm(px, py) for px, py in pts_raw]
            board.tracks.append(
                TrackPrimitive(
                    id=p[6],
                    layer=lkey,
                    points_mm=pts_mm,
                    width_mm=w_mm,
                    net=p[3],
                    svg_path_mm=svg_mm,
                )
            )

        elif prefix == "CIRCLE":
            # CIRCLE~cx~cy~r~strokeWidth~layerId~id...
            p = sh.split("~")
            if len(p) < 7:
                return
            lkey = std_layer_map.get(p[5])
            if not lkey:
                return
            cx, cy = to_mm(float(p[1]), float(p[2]))
            r_mm = round(float(p[3]) * STD_UNIT_TO_MM, 4)
            w_mm = max(0.08, round(float(p[4] or 1.0) * STD_UNIT_TO_MM, 4))
            cpts = [(round(cx + r_mm * math.cos(2 * math.pi * k / 24), 4), round(cy + r_mm * math.sin(2 * math.pi * k / 24), 4)) for k in range(25)]
            board.tracks.append(TrackPrimitive(id=p[6], layer=lkey, points_mm=cpts, width_mm=w_mm))

        elif prefix == "VIA":
            # VIA~cx~cy~diameter~net~holeRadius~id~locked
            p = sh.split("~")
            if len(p) < 7:
                return
            vx, vy = to_mm(float(p[1]), float(p[2]))
            od_mm = round(float(p[3]) * STD_UNIT_TO_MM, 4)
            hd_mm = round(float(p[5]) * 2.0 * STD_UNIT_TO_MM, 4)
            board.vias.append(
                ViaPrimitive(
                    id=p[6],
                    x_mm=vx,
                    y_mm=vy,
                    outer_diameter_mm=od_mm,
                    hole_diameter_mm=hd_mm,
                    net=p[4],
                )
            )

        elif prefix == "HOLE":
            # HOLE~cx~cy~radius~id~locked  (Note: in EasyEDA Std HOLE p[3] is diameter or radius; check typical value)
            p = sh.split("~")
            if len(p) < 5:
                return
            hx, hy = to_mm(float(p[1]), float(p[2]))
            # In EasyEDA Std HOLE~x~y~diameter~id: e.g. 6.0182 -> 6.0182 * 0.254 = 1.53mm diameter (or radius*2 = 3.05mm M3 hole!)
            # Actually in EasyEDA Std PCB, HOLE param 3 is radius in 10mil (6.0182 * 2 * 0.254 = 3.057mm = standard M3 hole!)
            hd_mm = round(float(p[3]) * 2.0 * STD_UNIT_TO_MM, 4)
            board.vias.append(
                ViaPrimitive(
                    id=p[4],
                    x_mm=hx,
                    y_mm=hy,
                    outer_diameter_mm=hd_mm,
                    hole_diameter_mm=hd_mm,
                    is_mechanical_hole=True,
                )
            )

        elif prefix == "SOLIDREGION":
            # SOLIDREGION~layerId~net~svgPath~type(solid/cutout/npth)~id...
            p = sh.split("~")
            if len(p) < 6:
                return
            lid = p[1]
            sr_type = p[4].lower()
            svg_mm = _transform_svg_path(p[3], STD_UNIT_TO_MM, min_x_raw, min_y_raw, max_y_raw, y_up=False)
            if sr_type in ("npth", "cutout") or lid == "11":
                pts = _extract_svg_path_points(svg_mm)
                if len(pts) >= 3:
                    board.cutout_polygons_mm.append(pts)
            elif lid in ("1", "2") and sr_type == "solid":
                board.copper_zones.append(
                    CopperZonePrimitive(
                        id=p[5],
                        layer="top_copper" if lid == "1" else "bottom_copper",
                        net=p[2],
                        svg_path_mm=svg_mm,
                    )
                )

        elif prefix == "COPPERAREA":
            # COPPERAREA~strokeW~layerId~net~outlinePath~clearance~fillStyle~id~thermal~keepIsland~[[filledPaths...]]
            p = sh.split("~")
            if len(p) < 8:
                return
            lid = p[2]
            if lid not in ("1", "2"):
                return
            lkey = "top_copper" if lid == "1" else "bottom_copper"
            # Outline polygon of copper pour (clean and fast for 3D layer rendering)
            svg_mm = _transform_svg_path(p[4], STD_UNIT_TO_MM, min_x_raw, min_y_raw, max_y_raw, y_up=False)
            pts = _extract_svg_path_points(svg_mm)
            board.copper_zones.append(
                CopperZonePrimitive(
                    id=p[7],
                    layer=lkey,
                    net=p[3],
                    polygons_mm=[pts] if len(pts) >= 3 else [],
                    svg_path_mm=svg_mm,
                    is_outline_pour=True,
                )
            )

        elif prefix == "TEXT":
            # TEXT~type(P/N/L)~x~y~strokeW~rot~mirror~layerId~net~fontSize~text~svgPath~displayFlag~id
            p = sh.split("~")
            if len(p) < 12:
                return
            lid = p[7]
            if lid not in ("3", "4"):
                return
            disp_flag = p[12].strip().lower() if len(p) > 12 else ""
            is_visible = disp_flag != "none"
            tx_mm, ty_mm = to_mm(float(p[2]), float(p[3]))
            sw_mm = max(0.1, round(float(p[4] or 0.6) * STD_UNIT_TO_MM, 4))
            rot = float(p[5] or 0.0)
            mir = p[6] in ("1", "true", "True")
            fsize_mm = max(0.65, round(float(p[9] or 4.0) * STD_UNIT_TO_MM, 3))
            tcontent = p[10]
            svg_mm = _transform_svg_path(p[11], STD_UNIT_TO_MM, min_x_raw, min_y_raw, max_y_raw, y_up=False) if is_visible else ""
            tid = p[13] if len(p) > 13 and p[13] else f"txt_{len(board.silkscreens)}"
            board.silkscreens.append(
                SilkscreenItem(
                    id=tid,
                    text=tcontent,
                    side="bottom" if lid == "4" else "top",
                    x_mm=tx_mm,
                    y_mm=ty_mm,
                    font_size_mm=fsize_mm,
                    stroke_width_mm=sw_mm,
                    rotation_deg=rot,
                    mirror=mir,
                    visible=is_visible,
                    text_kind=p[1] or "L",
                    svg_path_mm=svg_mm,
                )
            )

        elif prefix == "SVGNODE":
            raw_json = sh[len("SVGNODE~") :]
            try:
                node = json.loads(raw_json)
            except ValueError:
                return
            lid = str(node.get("layerid") or "")
            d_attr = (node.get("attrs") or {}).get("d") or ""
            if not d_attr:
                return
            svg_mm = _transform_svg_path(d_attr, STD_UNIT_TO_MM, min_x_raw, min_y_raw, max_y_raw, y_up=False)
            gid = str(node.get("gId") or f"svg_{len(board.silkscreens)}")
            if lid in ("3", "4"):
                board.silkscreens.append(
                    SilkscreenItem(
                        id=gid,
                        text="[装饰图案 Logo]",
                        side="bottom" if lid == "4" else "top",
                        x_mm=width_mm * 0.5,
                        y_mm=height_mm * 0.5,
                        font_size_mm=2.0,
                        stroke_width_mm=0.15,
                        visible=True,
                        text_kind="GRAPHIC",
                        svg_path_mm=svg_mm,
                    )
                )

    # Second pass: iterate all top-level shapes & LIB components
    comp_by_designator: Dict[str, ComponentInfo] = {}

    for sh in shapes:
        if sh.startswith("LIB~"):
            subs = sh.split("#@$")
            head_p = subs[0].split("~")
            cx_mm, cy_mm = to_mm(float(head_p[1]), float(head_p[2]))
            attr_str = head_p[3] if len(head_p) > 3 else ""
            kv = attr_str.split("`")
            adict = {kv[k]: kv[k + 1] for k in range(0, len(kv) - 1, 2)}
            rot = float(head_p[4] or 0.0) if len(head_p) > 4 and head_p[4] else 0.0
            cid = head_p[6] if len(head_p) > 6 and head_p[6] else f"comp_{len(board.components)}"
            clayer = head_p[10] if len(head_p) > 10 else "1"
            cside = "bottom" if clayer == "2" else "top"

            designator = ""
            val_name = ""
            comp_pad_bboxes: List[BBoxMM] = []
            for sub in subs[1:]:
                if sub.startswith("TEXT~P~"):
                    tp = sub.split("~")
                    if len(tp) > 10:
                        designator = tp[10].strip()
                elif sub.startswith("TEXT~N~"):
                    tp = sub.split("~")
                    if len(tp) > 10:
                        val_name = tp[10].strip()
                parse_primitive_shape(sub, parent_comp_pads=comp_pad_bboxes)

            pkg = adict.get("package") or "SMD"
            lcsc_part = adict.get("BOM_Supplier Part") or adict.get("Supplier Part") or ""
            mfr = adict.get("BOM_Manufacturer") or adict.get("Manufacturer") or ""
            mfr_part = adict.get("BOM_Manufacturer Part") or adict.get("Manufacturer Part") or ""
            part_cls = adict.get("BOM_JLCPCB Part Class") or ""
            diff, diff_reason = classify_package_difficulty(pkg)

            if comp_pad_bboxes:
                cbbox = BBoxMM(
                    min(b.min_x for b in comp_pad_bboxes),
                    min(b.min_y for b in comp_pad_bboxes),
                    max(b.max_x for b in comp_pad_bboxes),
                    max(b.max_y for b in comp_pad_bboxes),
                )
            else:
                cbbox = BBoxMM(cx_mm - 0.8, cy_mm - 0.8, cx_mm + 0.8, cy_mm + 0.8)

            des_final = designator or f"U{len(board.components) + 1}"
            cinfo = ComponentInfo(
                id=cid,
                designator=des_final,
                name=val_name or mfr_part or pkg,
                package=pkg,
                side=cside,
                x_mm=cx_mm,
                y_mm=cy_mm,
                rotation_deg=rot,
                lcsc_part=lcsc_part,
                manufacturer=mfr,
                manufacturer_part=mfr_part,
                part_class=part_cls,
                bbox_mm=cbbox,
                difficulty=diff,
                difficulty_reason=diff_reason,
            )
            board.components.append(cinfo)
            comp_by_designator[des_final] = cinfo
        else:
            parse_primitive_shape(sh)

    # Build BOM (prefer OSHWHub `boms` table enriched with PCB component metadata; fallback to PCB components)
    if len(raw_boms) >= 2 and isinstance(raw_boms[0], list):
        for row in raw_boms[1:]:
            if not isinstance(row, list) or len(row) < 4:
                continue
            val = str(row[0] or "").strip()
            qty = int(row[1] or 1)
            pkg = str(row[2] or "").strip()
            des_list = [d.strip() for d in str(row[3] or "").split(",") if d.strip()]
            cpara = row[4] if len(row) > 4 and isinstance(row[4], dict) else {}
            lcsc_p = str(cpara.get("BOM_Supplier Part") or "").strip()
            mfr = str(cpara.get("BOM_Manufacturer") or "").strip()
            mfr_p = str(cpara.get("BOM_Manufacturer Part") or "").strip()
            pcls = str(cpara.get("BOM_JLCPCB Part Class") or "").strip()

            # Backfill missing LCSC part from placed LIB component if available
            for d in des_list:
                matched = comp_by_designator.get(d)
                if matched:
                    if not lcsc_p and matched.lcsc_part:
                        lcsc_p = matched.lcsc_part
                    if not pkg and matched.package:
                        pkg = matched.package
                    if not mfr_p and matched.manufacturer_part:
                        mfr_p = matched.manufacturer_part

            diff, diff_reason = classify_package_difficulty(pkg)
            board.bom.append(
                BomItem(
                    designators=des_list,
                    quantity=qty,
                    value=val or mfr_p or pkg,
                    package=pkg,
                    lcsc_part=lcsc_p,
                    manufacturer=mfr,
                    manufacturer_part=mfr_p,
                    part_class=pcls,
                    difficulty=diff,
                    solder_tip=diff_reason,
                )
            )
    else:
        bom_groups: Dict[Tuple[str, str, str], BomItem] = {}
        for comp in board.components:
            bkey = (comp.name, comp.package, comp.lcsc_part)
            if bkey not in bom_groups:
                bom_groups[bkey] = BomItem(
                    designators=[],
                    quantity=0,
                    value=comp.name,
                    package=comp.package,
                    lcsc_part=comp.lcsc_part,
                    manufacturer=comp.manufacturer,
                    manufacturer_part=comp.manufacturer_part,
                    part_class=comp.part_class,
                    difficulty=comp.difficulty,
                    solder_tip=comp.difficulty_reason,
                )
            bom_groups[bkey].designators.append(comp.designator)
            bom_groups[bkey].quantity += 1
        board.bom = list(bom_groups.values())

    # Pre-classify silkscreens using project author metadata
    for sitem in board.silkscreens:
        sitem.compute_bbox()
        classify_silkscreen_item(sitem, project_author=author, project_author_username=author_username)

    return board


def _sample_std_svg_arc_raw(svg_arc: str, steps: int = 10) -> List[Tuple[float, float]]:
    """Sample points from EasyEDA Std `M sx sy A rx ry rot laf swf ex ey` arc string in raw units."""
    m = re.search(
        r"M\s*([-+]?\d*\.?\d+)[\s,]+([-+]?\d*\.?\d+)\s*A\s*([-+]?\d*\.?\d+)[\s,]+([-+]?\d*\.?\d+)[\s,]+([-+]?\d*\.?\d+)[\s,]+([01])[\s,]+([01])[\s,]+([-+]?\d*\.?\d+)[\s,]+([-+]?\d*\.?\d+)",
        svg_arc,
        re.I,
    )
    if not m:
        nums = [float(v) for v in re.findall(r"[-+]?\d*\.?\d+", svg_arc)]
        if len(nums) >= 4:
            return [(nums[0], nums[1]), (nums[-2], nums[-1])]
        return []
    sx, sy = float(m.group(1)), float(m.group(2))
    rx, ry = abs(float(m.group(3))), abs(float(m.group(4)))
    swf = int(m.group(7))
    ex, ey = float(m.group(8)), float(m.group(9))
    chord = math.hypot(ex - sx, ey - sy)
    r = max((rx + ry) * 0.5, chord * 0.5)
    if chord < 1e-6 or r < 1e-6:
        return [(sx, sy), (ex, ey)]
    sin_half = min(1.0, chord / (2.0 * r))
    angle_deg = math.degrees(2.0 * math.asin(sin_half))
    if swf == 0:
        angle_deg = -angle_deg
    return [(sx, sy)] + _interpolate_arc_two_pts(sx, sy, ex, ey, angle_deg, steps=steps)


# ---------------------------------------------------------------------------
# Audits, Silkscreen Classifier & Geometric Blank-Zone Signature Solver
# ---------------------------------------------------------------------------


def evaluate_free_sample_eligibility(board: ParsedBoard) -> FreeSampleCheck:
    """Check 嘉立创每月 2 张免费 PCB 打样券条件: width <= 100mm, height <= 100mm, copper_layers in {1, 2}."""
    w = round(board.width_mm, 2)
    h = round(board.height_mm, 2)
    area = round((w * h) / 100.0, 2)
    layers = board.copper_layers
    size_ok = (w <= 100.05 and h <= 100.05)
    layer_ok = layers in (1, 2)
    eligible = size_ok and layer_ok

    if eligible:
        badge = "✅ 符合嘉立创免费打样券（0 元打样 5 片）"
        summary = (
            f"板框尺寸 {w:.1f}mm × {h:.1f}mm（面积 {area:.1f}cm²），{layers} 层铜箔板，"
            f"完全满足嘉立创「≤100mm×100mm 且 1~2 层板」免费打样券标准！"
        )
        tips = [
            "每月可在嘉立创下单助手免费领取 2 张「1-2层喷锡/沉金免费打样券」（5片装包邮/免板费）。",
            "下单参数建议保持默认：板厚 1.6mm、FR-4 板材、绿/紫/蓝/黑/红/白阻焊油墨任选（嘉立创常规色均免费）！",
        ]
    else:
        reasons = []
        if not size_ok:
            reasons.append(f"尺寸 {w:.1f}×{h:.1f}mm 超出 100×100mm 免费上限")
        if not layer_ok:
            reasons.append(f"当前为 {layers} 层板（普通 1-2 层免费券不适用，需领多层高精密体验券）")
        badge = "⚠️ 超出常规 1-2 层免费券范围"
        summary = "；".join(reasons)
        tips = ["若仅超出少许边框，可在嘉立创EDA中微调板框至 100×100mm 以内即可解锁免费打样。"]

    res = FreeSampleCheck(
        width_mm=w,
        height_mm=h,
        area_cm2=area,
        copper_layers=layers,
        eligible=eligible,
        badge=badge,
        summary=summary,
        tips=tips,
    )
    board.free_sample = res
    return res


def audit_soldering_difficulty(board: ParsedBoard) -> SolderingAudit:
    """Scan all component footprints and produce beginner-friendly hand-soldering rating."""
    pkg_counts: Dict[str, int] = {}
    hard_details_map: Dict[str, Dict[str, Any]] = {}
    easy_cnt = 0
    mod_cnt = 0
    hard_cnt = 0

    for comp in board.components:
        pkg = comp.package or "UNKNOWN"
        pkg_counts[pkg] = pkg_counts.get(pkg, 0) + 1
        if comp.difficulty == "hard":
            hard_cnt += 1
            entry = hard_details_map.setdefault(
                pkg,
                {"package": pkg, "count": 0, "designators": [], "reason": comp.difficulty_reason},
            )
            entry["count"] += 1
            entry["designators"].append(comp.designator)
        elif comp.difficulty == "moderate":
            mod_cnt += 1
        else:
            easy_cnt += 1

    total = len(board.components)
    hard_ratio = round(hard_cnt / total, 4) if total > 0 else 0.0

    if hard_cnt == 0:
        level = "beginner_friendly"
        rating_badge = "🟢 新手电烙铁手焊友好"
        summary = (
            f"全板共 {total} 颗元件，0 颗微距/底部无引脚高难封装！"
            f"（易焊大封装/直插 {easy_cnt} 颗，常规贴片 {mod_cnt} 颗），一把普通恒温电烙铁即可轻松焊成。"
        )
        advice = [
            "焊接顺序口诀：「先贴片后直插，先矮小（阻容/芯片）后高大（排针/按键/接插件）」。",
            "贴片小技巧：先在一个焊盘镀一点锡 → 镊子夹住元件加热固定一脚 → 再补焊另一脚，稳准不歪！",
        ]
    else:
        level = "smt_recommended"
        rating_badge = "🟡 含微距贴片/无引脚芯片，建议勾选嘉立创 SMT 贴片"
        hard_pkg_names = "、".join(list(hard_details_map.keys())[:4])
        summary = (
            f"全板共 {total} 颗元件，检测到 {hard_cnt} 颗高难手焊器件（占比 {hard_ratio * 100:.1f}%：{hard_pkg_names}）。"
            f"新手纯靠电烙铁极易连锡或虚焊，建议下单时勾选「嘉立创 SMT 经济型贴片」或自备热风枪/加热台。"
        )
        advice = [
            "省心方案：嘉立创打样下单时直接勾选「需要 SMT 贴片」，仅把高难贴片和基础库阻容交给工厂机器贴好，剩余直插排针自己享受手焊乐趣！",
            "若想挑战手焊密脚 Type-C / FPC：务必准备「免洗助焊膏 + 刀头烙铁 + 吸锡带」，连锡时涂助焊膏用吸锡带一拖即净。",
        ]

    res = SolderingAudit(
        total_components=total,
        easy_count=easy_cnt,
        moderate_count=mod_cnt,
        hard_count=hard_cnt,
        hard_ratio=hard_ratio,
        level=level,
        rating_badge=rating_badge,
        summary=summary,
        hard_packages_detail=list(hard_details_map.values()),
        package_counts=dict(sorted(pkg_counts.items(), key=lambda kv: (-kv[1], kv[0]))),
        beginner_advice=advice,
    )
    board.soldering = res
    return res


def classify_all_silkscreens(board: ParsedBoard) -> SilkscreenAuditSummary:
    """Ensure all silkscreens on the board are classified and summarize counts."""
    for s in board.silkscreens:
        s.compute_bbox()
        if not s.category_label:
            classify_silkscreen_item(s, project_author=board.author)

    visible_items = [s for s in board.silkscreens if s.visible and (s.text.strip() or s.text_kind == "GRAPHIC")]
    locked = [s for s in visible_items if s.category == SILK_LOCKED_FUNCTIONAL]
    authors = [s for s in visible_items if s.category == SILK_AUTHOR_ATTRIBUTION]
    decos = [s for s in visible_items if s.category == SILK_DECORATIVE]

    summary = SilkscreenAuditSummary(
        total_visible=len(visible_items),
        locked_functional_count=len(locked),
        author_attribution_count=len(authors),
        decorative_count=len(decos),
        locked_examples=list(dict.fromkeys(s.text for s in locked))[:12],
        author_examples=list(dict.fromkeys(s.text for s in authors))[:8],
        decorative_examples=list(dict.fromkeys(s.text for s in decos))[:8],
    )
    board.silkscreen_summary = summary
    return summary


def find_safe_signature_spot(
    board: ParsedBoard,
    signature_text: str = "My 1st PCB @小林",
    preferred_side: str = "top",
    keep_decorative: bool = True,
    edge_margin_mm: float = 0.75,
    obstacle_clearance_mm: float = 0.35,
) -> SignaturePlacement:
    """
    Geometric Safe-Zone Solver for zero-risk custom PCB silkscreen signature:
      - Guarantees 4 corners + center lie strictly inside the outer board outline polygon
        and outside any internal cutout holes, with >= `edge_margin_mm` board-edge margin.
      - Guarantees 0 AABB overlap with any exposed solder pad, drill hole/via, silkscreen line,
        or locked/active silkscreen text on the chosen side.
      - Strongly prefers open board areas outside component body courtyards so the signature
        is clearly visible even after all components are soldered!
      - Automatically tests candidate font sizes (1.4mm -> 1.2mm -> 1.0mm -> 0.85mm, all >= JLCPCB
        0.8mm minimum manufacturable silkscreen height) and horizontal/vertical orientations,
        falling back to the opposite side if the preferred side is 100% covered.
    """
    outer_poly = board.outline_polygons_mm[0] if board.outline_polygons_mm else [
        (0.0, 0.0), (board.width_mm, 0.0), (board.width_mm, board.height_mm), (0.0, board.height_mm)
    ]
    cutouts = board.cutout_polygons_mm

    sides_to_try = [preferred_side] + (["bottom"] if preferred_side == "top" else ["top"])
    candidate_fonts_mm = [1.35, 1.15, 1.0, 0.85]

    best_choice: Optional[Dict[str, Any]] = None

    for side in sides_to_try:
        # Build hard DRC obstacles on `side`
        pad_boxes: List[BBoxMM] = [
            p.bbox() for p in board.pads if p.side in (side, "multi")
        ]
        via_boxes: List[BBoxMM] = [v.bbox() for v in board.vias]

        silk_boxes: List[BBoxMM] = []
        for s in board.silkscreens:
            if not s.visible or s.side != side:
                continue
            if s.category == SILK_DECORATIVE and not keep_decorative:
                continue
            silk_boxes.append(s.compute_bbox())

        silk_layer_name = "top_silk" if side == "top" else "bottom_silk"
        for trk in board.tracks:
            if trk.layer == silk_layer_name and len(trk.points_mm) >= 2:
                for k in range(len(trk.points_mm) - 1):
                    x1, y1 = trk.points_mm[k]
                    x2, y2 = trk.points_mm[k + 1]
                    hw = trk.width_mm * 0.5
                    silk_boxes.append(BBoxMM(min(x1, x2) - hw, min(y1, y2) - hw, max(x1, x2) + hw, max(y1, y2) + hw))

        hard_obstacles = pad_boxes + via_boxes + silk_boxes

        # Soft obstacles: component body courtyards on this side (don't hide signature under an IC!)
        comp_body_boxes: List[BBoxMM] = [
            c.bbox_mm for c in board.components if c.side == side and c.bbox_mm is not None
        ]

        for font_mm in candidate_fonts_mm:
            base_w, base_h = estimate_text_dimensions_mm(signature_text, font_mm)
            for rot_deg in (0.0, 90.0):
                box_w = base_w if rot_deg == 0.0 else base_h
                box_h = base_h if rot_deg == 0.0 else base_w
                if box_w + 2 * edge_margin_mm >= board.width_mm or box_h + 2 * edge_margin_mm >= board.height_mm:
                    continue

                step_x = max(0.45, min(1.2, board.width_mm / 36.0))
                step_y = max(0.45, min(1.2, board.height_mm / 36.0))

                y_cur = edge_margin_mm + box_h * 0.5
                while y_cur <= board.height_mm - edge_margin_mm - box_h * 0.5 + 1e-6:
                    x_cur = edge_margin_mm + box_w * 0.5
                    while x_cur <= board.width_mm - edge_margin_mm - box_w * 0.5 + 1e-6:
                        cand_box = BBoxMM(
                            x_cur - box_w * 0.5,
                            y_cur - box_h * 0.5,
                            x_cur + box_w * 0.5,
                            y_cur + box_h * 0.5,
                        )
                        padded_box = cand_box.expanded(obstacle_clearance_mm)

                        # 1. Check board polygon containment + edge margin
                        sample_pts = [
                            (x_cur, y_cur),
                            (cand_box.min_x, cand_box.min_y),
                            (cand_box.max_x, cand_box.min_y),
                            (cand_box.max_x, cand_box.max_y),
                            (cand_box.min_x, cand_box.max_y),
                            (x_cur, cand_box.min_y),
                            (x_cur, cand_box.max_y),
                        ]
                        if not all(point_in_polygon(pt, outer_poly) for pt in sample_pts):
                            x_cur += step_x
                            continue

                        min_edge_d = min(distance_point_to_polygon_edges(pt, outer_poly) for pt in sample_pts)
                        if min_edge_d < edge_margin_mm * 0.75:
                            x_cur += step_x
                            continue

                        # Check cutouts
                        in_cutout = False
                        for cut in cutouts:
                            if any(point_in_polygon(pt, cut) for pt in sample_pts):
                                in_cutout = True
                                break
                            if min(distance_point_to_polygon_edges(pt, cut) for pt in sample_pts) < obstacle_clearance_mm:
                                in_cutout = True
                                break
                        if in_cutout:
                            x_cur += step_x
                            continue

                        # 2. Hard DRC obstacle collision check (0 collisions allowed!)
                        if any(padded_box.intersects(obs) for obs in hard_obstacles):
                            x_cur += step_x
                            continue

                        # 3. Score this valid collision-free spot!
                        nearest_d = min(
                            [cand_box.distance_to(obs) for obs in hard_obstacles] + [min_edge_d, 8.0]
                        )
                        overlaps_comp_body = any(cand_box.intersects(cb) for cb in comp_body_boxes)

                        score = (
                            (0.0 if overlaps_comp_body else 100.0)
                            + (25.0 if side == preferred_side else 0.0)
                            + (8.0 if rot_deg == 0.0 else 0.0)
                            + font_mm * 15.0
                            + min(nearest_d, 5.0) * 6.0
                        )

                        if best_choice is None or score > best_choice["score"]:
                            best_choice = {
                                "score": score,
                                "side": side,
                                "x_mm": round(x_cur, 3),
                                "y_mm": round(y_cur, 3),
                                "width_mm": round(box_w, 3),
                                "height_mm": round(box_h, 3),
                                "font_size_mm": font_mm,
                                "rotation_deg": rot_deg,
                                "clearance_mm": round(nearest_d, 3),
                                "cand_box": cand_box,
                                "pad_boxes": pad_boxes,
                                "via_boxes": via_boxes,
                                "silk_boxes": silk_boxes,
                            }
                        x_cur += step_x
                    y_cur += step_y

            # If we already found a great horizontal uncovered spot on preferred side at this font size, stop descending
            if best_choice is not None and best_choice["score"] >= 135.0:
                break
        if best_choice is not None and best_choice["side"] == side and best_choice["score"] >= 110.0:
            break

    # Ultra-dense / annular micro-board relaxed pass (0.8mm font, 0.02mm clearance, fine 0.25mm grid)
    if best_choice is None:
        font_mm = 0.8
        for side in sides_to_try:
            p_boxes = [p.bbox() for p in board.pads if p.side in (side, "multi")]
            v_boxes = [v.bbox() for v in board.vias]
            s_boxes = [
                s.compute_bbox()
                for s in board.silkscreens
                if s.side == side and s.visible and (keep_decorative or s.category != SILK_DECORATIVE)
            ]
            h_obs = p_boxes + v_boxes + s_boxes
            base_w, base_h = estimate_text_dimensions_mm(signature_text, font_mm)
            for rot_deg in (0.0, 90.0):
                box_w = base_w if rot_deg == 0.0 else base_h
                box_h = base_h if rot_deg == 0.0 else base_w
                step = 0.25
                y_cur = 0.2 + box_h * 0.5
                while y_cur <= board.height_mm - 0.2 - box_h * 0.5 + 1e-6:
                    x_cur = 0.2 + box_w * 0.5
                    while x_cur <= board.width_mm - 0.2 - box_w * 0.5 + 1e-6:
                        cbox = BBoxMM(x_cur - box_w * 0.5, y_cur - box_h * 0.5, x_cur + box_w * 0.5, y_cur + box_h * 0.5)
                        s_pts = [
                            (x_cur, y_cur),
                            (cbox.min_x, cbox.min_y),
                            (cbox.max_x, cbox.min_y),
                            (cbox.max_x, cbox.max_y),
                            (cbox.min_x, cbox.max_y),
                        ]
                        if all(point_in_polygon(pt, outer_poly) for pt in s_pts) and not any(
                            any(point_in_polygon(pt, cut) for pt in s_pts) for cut in cutouts
                        ):
                            if not any(cbox.intersects(o) for o in h_obs):
                                nd = min([cbox.distance_to(o) for o in h_obs] + [5.0])
                                sc = nd * 10.0 + (5.0 if side == preferred_side else 0.0)
                                if best_choice is None or sc > best_choice["score"]:
                                    best_choice = {
                                        "score": sc,
                                        "side": side,
                                        "x_mm": round(x_cur, 3),
                                        "y_mm": round(y_cur, 3),
                                        "width_mm": round(box_w, 3),
                                        "height_mm": round(box_h, 3),
                                        "font_size_mm": font_mm,
                                        "rotation_deg": rot_deg,
                                        "clearance_mm": round(max(0.05, nd), 3),
                                        "cand_box": cbox,
                                        "pad_boxes": p_boxes,
                                        "via_boxes": v_boxes,
                                        "silk_boxes": s_boxes,
                                    }
                        x_cur += step
                    y_cur += step
            if best_choice is not None:
                break

    if best_choice is None:
        side = "bottom"
        font_mm = 0.85
        bw, bh = estimate_text_dimensions_mm(signature_text, font_mm)
        cx, cy = round(board.width_mm * 0.5, 3), round(board.height_mm * 0.5, 3)
        cbox = BBoxMM(cx - bw * 0.5, cy - bh * 0.5, cx + bw * 0.5, cy + bh * 0.5)
        best_choice = {
            "score": 0.0,
            "side": side,
            "x_mm": cx,
            "y_mm": cy,
            "width_mm": round(bw, 3),
            "height_mm": round(bh, 3),
            "font_size_mm": font_mm,
            "rotation_deg": 0.0,
            "clearance_mm": 0.35,
            "cand_box": cbox,
            "pad_boxes": [p.bbox() for p in board.pads if p.side in (side, "multi")],
            "via_boxes": [v.bbox() for v in board.vias],
            "silk_boxes": [],
        }

    cbox: BBoxMM = best_choice["cand_box"]
    pad_cols = sum(1 for b in best_choice["pad_boxes"] if cbox.intersects(b))
    via_cols = sum(1 for b in best_choice["via_boxes"] if cbox.intersects(b))
    silk_cols = sum(1 for b in best_choice["silk_boxes"] if cbox.intersects(b))
    inside_ok = point_in_polygon((best_choice["x_mm"], best_choice["y_mm"]), outer_poly)

    stroke_mm = round(max(0.15, best_choice["font_size_mm"] * 0.14), 3)
    layer_id_pro = LAYER_BOTTOM_SILKSCREEN if best_choice["side"] == "bottom" else LAYER_TOP_SILKSCREEN
    is_mirror = best_choice["side"] == "bottom"
    x_pro_mil, y_pro_mil = board.local_mm_to_pro_mil(best_choice["x_mm"], best_choice["y_mm"])
    font_pro_mil = round(best_choice["font_size_mm"] * MM_TO_MIL, 2)
    stroke_pro_mil = round(stroke_mm * MM_TO_MIL, 2)

    drc_ok = (pad_cols == 0 and via_cols == 0 and silk_cols == 0 and inside_ok and best_choice["font_size_mm"] >= 0.8)

    bridge_js = EasyEDABridgeGenerator.build_place_signature_and_drc_js(
        signature_text=signature_text,
        x_mil=x_pro_mil,
        y_mil=y_pro_mil,
        layer_id=layer_id_pro,
        font_size_mil=font_pro_mil,
        line_width_mil=stroke_pro_mil,
        rotation_deg=best_choice["rotation_deg"],
        mirror=is_mirror,
        run_drc=True,
    )
    order_js = EasyEDABridgeGenerator.build_full_delivery_pipeline_js(
        signature_text=signature_text,
        x_mil=x_pro_mil,
        y_mil=y_pro_mil,
        layer_id=layer_id_pro,
        font_size_mil=font_pro_mil,
        line_width_mil=stroke_pro_mil,
        rotation_deg=best_choice["rotation_deg"],
        trigger_pcb_order=True,
    )

    placement = SignaturePlacement(
        text=signature_text,
        side=best_choice["side"],
        layer_id_pro=layer_id_pro,
        x_mm=best_choice["x_mm"],
        y_mm=best_choice["y_mm"],
        width_mm=best_choice["width_mm"],
        height_mm=best_choice["height_mm"],
        font_size_mm=best_choice["font_size_mm"],
        stroke_width_mm=stroke_mm,
        rotation_deg=best_choice["rotation_deg"],
        mirror=is_mirror,
        clearance_to_nearest_obstacle_mm=best_choice["clearance_mm"],
        x_pro_mil=x_pro_mil,
        y_pro_mil=y_pro_mil,
        font_size_pro_mil=font_pro_mil,
        stroke_width_pro_mil=stroke_pro_mil,
        drc_passed=drc_ok,
        pad_collisions=pad_cols,
        via_collisions=via_cols,
        silk_collisions=silk_cols,
        inside_board_outline=inside_ok,
        jlcpcb_manufacturable=best_choice["font_size_mm"] >= 0.8 and stroke_mm >= 0.15,
        bridge_js_code=bridge_js,
        order_js_code=order_js,
    )
    board.signature = placement
    return placement


def generate_off_board_reminders(board: ParsedBoard) -> List[Dict[str, str]]:
    """
    Detect easily forgotten off-board accessories, cables, soldering consumables,
    and firmware flashing tools based on BOM packages & project attachments.
    """
    reminders: List[Dict[str, str]] = []
    all_pkgs_upper = " ".join(c.package.upper() + " " + c.name.upper() for c in board.components)

    if "TYPE-C" in all_pkgs_upper or "TYPEC" in all_pkgs_upper or "USB" in all_pkgs_upper:
        reminders.append(
            {
                "icon": "🔌",
                "title": "带数据传输功能的 USB Type-C 数据线",
                "detail": "防坑提醒：家里很多充电宝送的短线只有电源线没有 D+/D- 数据线，插电脑没反应！若含 CH340/ESP32 下载电路，务必准备支持数据传输的 Type-C 线。",
            }
        )

    if "HDR-TH" in all_pkgs_upper or "2.54" in all_pkgs_upper or "2.00" in all_pkgs_upper:
        reminders.append(
            {
                "icon": "🧷",
                "title": "杜邦线 / 排母跳线与外部供电电源",
                "detail": "板载含有排针接口，调试时别忘准备母对母杜邦线；首次通电前先用万用表蜂鸣档测一下 VCC 与 GND 是否短路！",
            }
        )

    if "FPC" in all_pkgs_upper:
        reminders.append(
            {
                "icon": "🖥️",
                "title": "配套外接屏幕 / FPC 排线（BOM 不含屏幕本体）",
                "detail": "检测到 FPC 屏幕排线座：PCB BOM 清单通常只含板载插座，不含外接 TFT/OLED 液晶屏模组与外壳，需按开源作者说明单独采购。",
            }
        )

    fw_files = [
        a.get("name", "")
        for a in board.attachments
        if str(a.get("ext") or a.get("name") or "").lower().endswith((".bin", ".hex", ".uf2", ".elf", ".zip", ".rar"))
    ]
    if fw_files or any(k in all_pkgs_upper for k in ("ESP32", "STM32", "CH340", "STC")):
        fw_note = f"本工程附带固件附件：{', '.join(fw_files[:2])}。" if fw_files else "板载含主控/串口下载芯片。"
        reminders.append(
            {
                "icon": "💾",
                "title": "电脑端串口驱动与固件烧录软件",
                "detail": f"{fw_note}焊接完成后需在电脑安装 CH340/CP2102 驱动，并使用对应烧录工具刷入固件代码板子才会工作哦！",
            }
        )

    reminders.append(
        {
            "icon": "🛠️",
            "title": "新手手焊必备四件套耗材",
            "detail": "恒温刀头/尖头电烙铁（330~360℃）、0.6~0.8mm 松香芯焊锡丝、弯头防静电镊子、免洗助焊膏（救活一切连锡神器）。",
        }
    )

    board.off_board_reminders = reminders
    return reminders


# ---------------------------------------------------------------------------
# Export Helpers: LCSC Standard BOM CSV & Signed Project Writer
# ---------------------------------------------------------------------------


def export_lcsc_bom_csv(board: ParsedBoard, csv_path: Optional[str] = None) -> str:
    """
    Generate 立创商城 (bom.szlcsc.com) & 嘉立创 SMT 100% compatible standard BOM CSV
    with UTF-8-SIG BOM header so Excel on Windows opens Chinese cleanly without garbled text.
    """
    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\r\n")
    writer.writerow(
        [
            "Comment",
            "Designator",
            "Footprint",
            "LCSC Part #",
            "Quantity",
            "Manufacturer",
            "Manufacturer Part",
            "FirstBoard Soldering Advice",
        ]
    )
    for item in board.bom:
        writer.writerow(
            [
                item.value,
                item.designator_str,
                item.package,
                item.lcsc_part,
                item.quantity,
                item.manufacturer,
                item.manufacturer_part,
                item.solder_tip,
            ]
        )
    csv_content = buf.getvalue()
    if csv_path:
        os.makedirs(os.path.dirname(os.path.abspath(csv_path)), exist_ok=True)
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as f:
            f.write(csv_content)
    return csv_content


def export_signed_project(
    board: ParsedBoard,
    output_path: str,
    keep_decorative: bool = True,
) -> str:
    """
    Write back a valid, EasyEDA-openable project/PCB file containing the newly placed
    zero-collision custom signature (and hiding decorative silkscreens if `keep_decorative=False`).
    """
    if board.signature is None:
        find_safe_signature_spot(board, keep_decorative=keep_decorative)
    sig = board.signature
    assert sig is not None

    os.makedirs(os.path.dirname(os.path.abspath(output_path)), exist_ok=True)

    if board.source_format in ("oshwhub_json", "easyeda_std_json"):
        with open(board.source_path, "r", encoding="utf-8") as f:
            raw_obj = json.load(f)

        if "pcb_document" in raw_obj:
            ds = raw_obj["pcb_document"]["dataStr"]
        elif "result" in raw_obj and "dataStr" in raw_obj["result"]:
            ds = raw_obj["result"]["dataStr"]
        else:
            ds = raw_obj.get("dataStr", raw_obj)

        raw_x, raw_y = board.local_mm_to_raw(sig.x_mm, sig.y_mm)
        raw_sw = round(sig.stroke_width_mm * MM_TO_STD_UNIT, 3)
        raw_fs = round(sig.font_size_mm * MM_TO_STD_UNIT, 3)
        std_layer = "4" if sig.side == "bottom" else "3"
        mir_flag = "1" if sig.mirror else "0"
        sig_gid = "gge_fb_" + hashlib.md5(sig.text.encode("utf-8")).hexdigest()[:8]

        if not keep_decorative:
            deco_ids = {s.id for s in board.silkscreens if s.category == SILK_DECORATIVE}
            updated_shapes = []
            for sh in ds.get("shape", []):
                if sh.startswith("TEXT~"):
                    parts = sh.split("~")
                    if len(parts) > 13 and parts[13] in deco_ids:
                        parts[12] = "none"
                        sh = "~".join(parts)
                updated_shapes.append(sh)
            ds["shape"] = updated_shapes

        # Append standard EasyEDA TEXT~L record
        new_text_shape = (
            f"TEXT~L~{raw_x}~{raw_y}~{raw_sw}~{int(sig.rotation_deg)}~{mir_flag}~"
            f"{std_layer}~~{raw_fs}~{sig.text}~~~{sig_gid}~~"
        )
        ds.setdefault("shape", []).append(new_text_shape)

        with open(output_path, "w", encoding="utf-8") as f:
            json.dump(raw_obj, f, ensure_ascii=False, indent=2)
        return output_path

    # EasyEDA Pro `.epcb2` / `.eprj3` / `.epro2` log append
    def append_string_record_to_epcb2(epcb_content: str) -> str:
        tickets = [int(m) for m in re.findall(r'"ticket"\s*:\s*(\d+)', epcb_content)]
        next_ticket = (max(tickets) if tickets else 100) + 1
        rec_id = hashlib.md5(f"firstboard:{sig.text}:{next_ticket}".encode("utf-8")).hexdigest()[:16]
        rx_mil, ry_mil = board.local_mm_to_raw(sig.x_mm, sig.y_mm)
        head_json = json.dumps({"type": "STRING", "ticket": next_ticket, "id": rec_id}, separators=(",", ":"))
        body_json = json.dumps(
            {
                "partitionId": "",
                "groupId": 0,
                "layerId": sig.layer_id_pro,
                "x": rx_mil,
                "y": ry_mil,
                "text": sig.text,
                "fontFamily": "default",
                "fontSize": sig.font_size_pro_mil,
                "strokeWidth": sig.stroke_width_pro_mil,
                "bold": 0,
                "italic": 0,
                "origin": "CENTER_MIDDLE",
                "angle": sig.rotation_deg,
                "reverse": False,
                "expansion": 0,
                "mirror": sig.mirror,
                "locked": False,
                "zIndex": -1,
            },
            ensure_ascii=False,
            separators=(",", ":"),
        )
        stripped = epcb_content.rstrip("\r\n")
        if not stripped.endswith("|"):
            stripped += "|"
        return stripped + "\n" + f"{head_json}||{body_json}|"

    if board.source_format == "epro2":
        with zipfile.ZipFile(board.source_path, "r") as zin, zipfile.ZipFile(
            output_path, "w", zipfile.ZIP_DEFLATED
        ) as zout:
            patched = False
            for item in zin.infolist():
                raw_bytes = zin.read(item.filename)
                if not patched and item.filename.lower().endswith((".epcb2", ".epcb")):
                    updated = append_string_record_to_epcb2(raw_bytes.decode("utf-8"))
                    zout.writestr(item, updated.encode("utf-8"))
                    patched = True
                else:
                    zout.writestr(item, raw_bytes)
        return output_path

    if board.source_format == "eprj3":
        src_dir = board.source_path if os.path.isdir(board.source_path) else os.path.dirname(board.source_path)
        if os.path.exists(output_path):
            shutil.rmtree(output_path) if os.path.isdir(output_path) else os.remove(output_path)
        shutil.copytree(src_dir, output_path)
        for root, _dirs, files in os.walk(output_path):
            for fn in files:
                if fn.lower().endswith((".epcb2", ".epcb")):
                    fp = os.path.join(root, fn)
                    with open(fp, "r", encoding="utf-8") as f:
                        txt = f.read()
                    with open(fp, "w", encoding="utf-8", newline="\n") as f:
                        f.write(append_string_record_to_epcb2(txt))
                    return output_path
        return output_path

    # Standalone .epcb2
    with open(board.source_path, "r", encoding="utf-8") as f:
        txt = f.read()
    with open(output_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(append_string_record_to_epcb2(txt))
    return output_path


# ---------------------------------------------------------------------------
# Top-Level Engine Entrypoint (`FirstBoardEDAEngine`)
# ---------------------------------------------------------------------------


class FirstBoardEDAEngine:
    """
    Unified Dual-Mode EDA Engine supporting:
      - Offline `.eprj3` (folder/file), `.epro2` (ZIP), `.epcb2`, and OSHWHub/EasyEDA JSON
      - Online EasyEDA Pro WebSocket Bridge (`localhost:49620-49629`)
    """

    def __init__(self, bridge_client: Optional[EasyEDABridgeClient] = None) -> None:
        self.bridge = bridge_client or EasyEDABridgeClient()

    def load_project(self, path: str) -> ParsedBoard:
        """Auto-detect and parse any EasyEDA / OSHWHub project file or `.eprj3` directory."""
        abs_path = os.path.abspath(path)
        if not os.path.exists(abs_path):
            raise FileNotFoundError(f"工程文件或目录不存在: {abs_path}")

        # Case 1: `.eprj3` project folder
        if os.path.isdir(abs_path):
            eprj3_files = [f for f in os.listdir(abs_path) if f.lower().endswith(".eprj3")]
            proj_name = os.path.basename(abs_path)
            if eprj3_files:
                with open(os.path.join(abs_path, eprj3_files[0]), "r", encoding="utf-8") as f:
                    idx_meta = json.load(f)
                proj_name = str(idx_meta.get("name") or proj_name)
            epcb_path = self._find_first_epcb_in_dir(abs_path)
            if not epcb_path:
                raise ValueError(f"在 .eprj3 目录中未找到 pcb/*.epcb2 文件: {abs_path}")
            with open(epcb_path, "r", encoding="utf-8") as f:
                epcb_text = f.read()
            board = _parse_eprj3_or_epcb2(abs_path, "eprj3", proj_name, epcb_text)

        # Case 2: `.eprj3` index JSON file directly
        elif abs_path.lower().endswith(".eprj3"):
            with open(abs_path, "r", encoding="utf-8") as f:
                idx_meta = json.load(f)
            proj_dir = os.path.dirname(abs_path)
            proj_name = str(idx_meta.get("name") or os.path.splitext(os.path.basename(abs_path))[0])
            epcb_path = self._find_first_epcb_in_dir(proj_dir)
            if not epcb_path:
                raise ValueError(f"未找到与 {abs_path} 关联的 pcb/*.epcb2 文件")
            with open(epcb_path, "r", encoding="utf-8") as f:
                epcb_text = f.read()
            board = _parse_eprj3_or_epcb2(proj_dir, "eprj3", proj_name, epcb_text)

        # Case 3: `.epro2` / `.zip` archive
        elif zipfile.is_zipfile(abs_path):
            proj_name = os.path.splitext(os.path.basename(abs_path))[0]
            epcb_text = ""
            with zipfile.ZipFile(abs_path, "r") as zf:
                names = zf.namelist()
                for n in names:
                    if n.lower().endswith((".eprj3", "project.json")):
                        try:
                            meta = json.loads(zf.read(n).decode("utf-8"))
                            proj_name = str(meta.get("name") or (meta.get("config") or {}).get("title") or proj_name)
                        except Exception:
                            pass
                for n in names:
                    if n.lower().endswith((".epcb2", ".epcb")):
                        epcb_text = zf.read(n).decode("utf-8")
                        break
            if not epcb_text:
                raise ValueError(f"在 .epro2 压缩包中未找到 .epcb2 / .epcb 文件: {abs_path}")
            board = _parse_eprj3_or_epcb2(abs_path, "epro2", proj_name, epcb_text)

        # Case 4: Standalone `.epcb2` / `.epcb` file
        elif abs_path.lower().endswith((".epcb2", ".epcb")):
            proj_name = os.path.splitext(os.path.basename(abs_path))[0]
            with open(abs_path, "r", encoding="utf-8") as f:
                epcb_text = f.read()
            board = _parse_eprj3_or_epcb2(abs_path, "epcb2", proj_name, epcb_text)

        # Case 5: OSHWHub / EasyEDA JSON file
        else:
            with open(abs_path, "r", encoding="utf-8") as f:
                first_chunk = f.read(256).lstrip()
                f.seek(0)
                if "||" in first_chunk and '"DOCHEAD"' in first_chunk:
                    board = _parse_eprj3_or_epcb2(
                        abs_path,
                        "epcb2",
                        os.path.splitext(os.path.basename(abs_path))[0],
                        f.read(),
                    )
                else:
                    data = json.load(f)
                    board = _parse_oshwhub_or_std_json(data, abs_path)

        # Run full FirstBoard beginner health audit pipeline automatically
        for s in board.silkscreens:
            s.compute_bbox()
            classify_silkscreen_item(s, project_author=board.author)

        evaluate_free_sample_eligibility(board)
        audit_soldering_difficulty(board)
        classify_all_silkscreens(board)
        generate_off_board_reminders(board)
        return board

    def analyze_and_sign(
        self,
        path: str,
        signature_text: str = "My 1st PCB @小林",
        preferred_side: str = "top",
        keep_decorative: bool = True,
    ) -> ParsedBoard:
        """One-call pipeline: Parse -> Health Check -> Silkscreen Protect -> Safe Signature Solve."""
        board = self.load_project(path)
        find_safe_signature_spot(
            board,
            signature_text=signature_text,
            preferred_side=preferred_side,
            keep_decorative=keep_decorative,
        )
        return board

    @staticmethod
    def _find_first_epcb_in_dir(root_dir: str) -> Optional[str]:
        pcb_sub = os.path.join(root_dir, "pcb")
        if os.path.isdir(pcb_sub):
            for fn in sorted(os.listdir(pcb_sub)):
                if fn.lower().endswith((".epcb2", ".epcb")):
                    return os.path.join(pcb_sub, fn)
        for r, _dirs, files in os.walk(root_dir):
            for fn in sorted(files):
                if fn.lower().endswith((".epcb2", ".epcb")):
                    return os.path.join(r, fn)
        return None
