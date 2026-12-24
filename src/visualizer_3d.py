"""
FirstBoard (一板成真) — Interactive 3D Exploded Layer Stackup & JLC Delivery Workbench
=======================================================================================
Generates a zero-dependency, standalone HTML5 interactive hardware workbench from a
real parsed `ParsedBoard` (`src/eda_engine.py`):

- Module A: True-geometry 7-Layer 3D Exploded PCB Stackup (CSS3 3D + Precision Vector SVGs)
    1. Top Silkscreen (顶层丝印层 - white ink, highlighted user signature, live decorative toggle)
    2. Top Solder Mask (顶层阻焊层 - customizable JLC ink color with real pad window cutouts)
    3. Top Copper (顶层铜箔信号层 - real conductive traces, pours, SMD/TH pads)
    4. FR-4 Core Substrate (FR-4 玻纤绝缘芯板 - true board outline, cutouts & drill holes)
    5. Bottom Copper (底层铜箔信号层 - back traces, GND pour & pads)
    6. Bottom Solder Mask (底层阻焊层 - back insulating mask with pad window cutouts)
    7. Bottom Silkscreen (底层丝印层 - back pinout labels & mirrored signature preview)
- Module B: Beginner Health Check Report Card (免费打样券绿标判定 + 手焊难度评级 + 丝印三分类保护 & DRC 0 冲突)
- Module C: JLC One-Stop Delivery Zone (LCSC BOM Table + Standard BOM CSV Download + `bom.szlcsc.com`
  + Live EasyEDA Pro Bridge One-Click Sign/DRC/`placePcbOrder` + 嘉立创EDA「焊接辅助工具」指引 + 板外配件防漏提醒)
"""

from __future__ import annotations

import html
import json
import os
import re
from typing import Any, Dict, List, Optional, Sequence, Tuple

from eda_bridge import (
    DEFAULT_SKILL_BRIDGE_SCRIPT,
    EXTENSION_DOWNLOAD_URL,
    PORT_END,
    PORT_START,
)
from eda_engine import (
    SILK_AUTHOR_ATTRIBUTION,
    SILK_DECORATIVE,
    SILK_LOCKED_FUNCTIONAL,
    PadPrimitive,
    ParsedBoard,
    SilkscreenItem,
    TrackPrimitive,
    export_lcsc_bom_csv,
    find_safe_signature_spot,
)


def _pts_to_svg_d(pts: Sequence[Tuple[float, float]], closed: bool = True) -> str:
    if not pts:
        return ""
    segs = [f"M {pts[0][0]:.3f} {pts[0][1]:.3f}"]
    for px, py in pts[1:]:
        segs.append(f"L {px:.3f} {py:.3f}")
    if closed:
        segs.append("Z")
    return " ".join(segs)


def _build_board_compound_path_d(board: ParsedBoard) -> str:
    """Compound SVG path of outer board outline + internal cutout loops (for `fill-rule='evenodd'`)."""
    parts: List[str] = []
    for poly in board.outline_polygons_mm:
        if len(poly) >= 3:
            parts.append(_pts_to_svg_d(poly, closed=True))
    for cut in board.cutout_polygons_mm:
        if len(cut) >= 3:
            parts.append(_pts_to_svg_d(cut, closed=True))
    if not parts:
        w, h = board.width_mm, board.height_mm
        return f"M 0 0 L {w:.3f} 0 L {w:.3f} {h:.3f} L 0 {h:.3f} Z"
    return " ".join(parts)


def _pad_svg_element(pad: PadPrimitive, fill_color: str, expand_mm: float = 0.0) -> str:
    """Render a single pad (or solder mask window opening expanded by `expand_mm`) as SVG markup."""
    if pad.polygon_pts_mm and expand_mm == 0.0:
        pts_attr = " ".join(f"{x:.3f},{y:.3f}" for x, y in pad.polygon_pts_mm)
        return f'<polygon points="{pts_attr}" fill="{fill_color}" />'

    w = max(0.12, pad.width_mm + 2.0 * expand_mm)
    h = max(0.12, pad.height_mm + 2.0 * expand_mm)
    cx, cy = pad.x_mm, pad.y_mm
    rot = pad.rotation_deg % 360.0
    tf = f' transform="rotate({rot:.1f} {cx:.3f} {cy:.3f})"' if abs(rot) > 0.2 else ""

    if pad.shape == "ELLIPSE":
        return f'<ellipse cx="{cx:.3f}" cy="{cy:.3f}" rx="{w * 0.5:.3f}" ry="{h * 0.5:.3f}" fill="{fill_color}"{tf} />'
    if pad.shape == "OVAL":
        r = min(w, h) * 0.5
        return (
            f'<rect x="{cx - w * 0.5:.3f}" y="{cy - h * 0.5:.3f}" width="{w:.3f}" height="{h:.3f}" '
            f'rx="{r:.3f}" ry="{r:.3f}" fill="{fill_color}"{tf} />'
        )
    rx = min(w, h) * 0.12
    return (
        f'<rect x="{cx - w * 0.5:.3f}" y="{cy - h * 0.5:.3f}" width="{w:.3f}" height="{h:.3f}" '
        f'rx="{rx:.3f}" ry="{rx:.3f}" fill="{fill_color}"{tf} />'
    )


def _track_svg_element(trk: TrackPrimitive, stroke_color: str, extra_cls: str = "") -> str:
    cls_attr = f' class="{extra_cls}"' if extra_cls else ""
    sw = max(0.1, trk.width_mm)
    if trk.svg_path_mm:
        return (
            f'<path{cls_attr} d="{trk.svg_path_mm}" fill="none" stroke="{stroke_color}" '
            f'stroke-width="{sw:.3f}" stroke-linecap="round" stroke-linejoin="round" />'
        )
    if len(trk.points_mm) < 2:
        return ""
    pts_str = " ".join(f"{x:.3f},{y:.3f}" for x, y in trk.points_mm)
    return (
        f'<polyline{cls_attr} points="{pts_str}" fill="none" stroke="{stroke_color}" '
        f'stroke-width="{sw:.3f}" stroke-linecap="round" stroke-linejoin="round" />'
    )


def _silk_item_svg_element(item: SilkscreenItem) -> str:
    if not item.visible:
        return ""
    cat_cls = (
        "silk-decorative"
        if item.category == SILK_DECORATIVE
        else ("silk-author" if item.category == SILK_AUTHOR_ATTRIBUTION else "silk-locked")
    )
    stroke_col = "#fde68a" if item.category == SILK_AUTHOR_ATTRIBUTION else "#f8fafc"
    safe_tip = html.escape(f"{item.category_label} | {item.text}: {item.reason}")

    if item.svg_path_mm:
        if item.text_kind == "GRAPHIC":
            return (
                f'<g class="{cat_cls}" data-tip="{safe_tip}">'
                f'<path d="{item.svg_path_mm}" fill="{stroke_col}" stroke="{stroke_col}" stroke-width="0.06" />'
                f"</g>"
            )
        return (
            f'<g class="{cat_cls}" data-tip="{safe_tip}">'
            f'<path d="{item.svg_path_mm}" fill="none" stroke="{stroke_col}" '
            f'stroke-width="{max(0.11, item.stroke_width_mm):.3f}" stroke-linecap="round" stroke-linejoin="round" />'
            f"</g>"
        )

    if not item.text.strip():
        return ""
    esc_txt = html.escape(item.text)
    fs = max(0.75, item.font_size_mm)
    rot_svg = (-item.rotation_deg) % 360.0
    transforms = [f"translate({item.x_mm:.3f} {item.y_mm:.3f})"]
    if abs(rot_svg) > 0.2:
        transforms.append(f"rotate({rot_svg:.1f})")
    if item.mirror:
        transforms.append("scale(-1 1)")
    tf_str = " ".join(transforms)
    return (
        f'<g class="{cat_cls}" data-tip="{safe_tip}" transform="{tf_str}">'
        f'<text x="0" y="0" fill="{stroke_col}" font-size="{fs:.3f}" '
        f'font-family="Consolas, \'Microsoft YaHei\', monospace" font-weight="700" '
        f'dominant-baseline="central" text-anchor="middle">{esc_txt}</text>'
        f"</g>"
    )


def _build_seven_layer_svgs(board: ParsedBoard, view_box: str) -> List[Dict[str, Any]]:
    """Construct the 7 precision vector SVGs and beginner educational metadata for Module A."""
    board_path_d = _build_board_compound_path_d(board)
    sig = board.signature
    assert sig is not None

    # Pre-bucket primitives
    top_pads = [p for p in board.pads if p.side in ("top", "multi")]
    bot_pads = [p for p in board.pads if p.side in ("bottom", "multi")]
    top_tracks = [t for t in board.tracks if t.layer == "top_copper"]
    bot_tracks = [t for t in board.tracks if t.layer == "bottom_copper"]
    top_zones = [z for z in board.copper_zones if z.layer == "top_copper"]
    bot_zones = [z for z in board.copper_zones if z.layer == "bottom_copper"]
    top_silk_tracks = [t for t in board.tracks if t.layer == "top_silk"]
    bot_silk_tracks = [t for t in board.tracks if t.layer == "bottom_silk"]
    top_silks = [s for s in board.silkscreens if s.visible and s.side == "top"]
    bot_silks = [s for s in board.silkscreens if s.visible and s.side == "bottom"]

    def wrap_svg(layer_key: str, inner: str) -> str:
        return (
            f'<svg class="pcb-layer-svg" data-layer="{layer_key}" viewBox="{view_box}" '
            f'xmlns="http://www.w3.org/2000/svg">{inner}</svg>'
        )

    # --- 1. Top Silkscreen ---
    sig_rot_svg = (-sig.rotation_deg) % 360.0
    top_sig_display = "inline" if sig.side == "top" else "none"
    bot_sig_display = "inline" if sig.side == "bottom" else "none"

    top_silk_els: List[str] = [
        f'<path d="{board_path_d}" fill="rgba(255,255,255,0.02)" stroke="rgba(255,255,255,0.28)" stroke-width="0.18" stroke-dasharray="0.6 0.4" fill-rule="evenodd" />'
    ]
    for trk in top_silk_tracks:
        top_silk_els.append(_track_svg_element(trk, "#e2e8f0"))
    for s in top_silks:
        top_silk_els.append(_silk_item_svg_element(s))

    # Glowing signature group on Top Silkscreen
    top_silk_els.append(
        f'<g id="svg-sig-top" class="user-signature-group" style="display:{top_sig_display}" '
        f'transform="translate({sig.x_mm:.3f} {sig.y_mm:.3f}) rotate({sig_rot_svg:.1f})">'
        f'<rect id="svg-sig-box-top" x="{-sig.width_mm * 0.54:.3f}" y="{-sig.height_mm * 0.58:.3f}" '
        f'width="{sig.width_mm * 1.08:.3f}" height="{sig.height_mm * 1.16:.3f}" rx="0.35" '
        f'fill="rgba(16,185,129,0.22)" stroke="#34d399" stroke-width="0.16" stroke-dasharray="0.35 0.2" />'
        f'<text id="svg-sig-text-top" x="0" y="0" fill="#ffffff" stroke="#fde047" stroke-width="0.05" '
        f'font-size="{sig.font_size_mm:.3f}" font-family="\'Microsoft YaHei\', Consolas, sans-serif" '
        f'font-weight="800" dominant-baseline="central" text-anchor="middle">{html.escape(sig.text)}</text>'
        f"</g>"
    )

    # --- 2. Top Solder Mask ---
    top_mask_cutouts = [_pad_svg_element(p, "#000000", expand_mm=0.06) for p in top_pads]
    for v in board.vias:
        if v.is_mechanical_hole:
            top_mask_cutouts.append(
                f'<circle cx="{v.x_mm:.3f}" cy="{v.y_mm:.3f}" r="{v.hole_diameter_mm * 0.52:.3f}" fill="#000000" />'
            )
    top_mask_inner = (
        f"<defs><mask id=\"mask-top-solder\">"
        f'<rect x="-20" y="-20" width="{board.width_mm + 40:.2f}" height="{board.height_mm + 40:.2f}" fill="#ffffff" />'
        f'{"".join(top_mask_cutouts)}'
        f"</mask></defs>"
        f'<path class="solder-mask-fill" d="{board_path_d}" fill="var(--mask-color, #0f7a43)" '
        f'fill-opacity="0.84" stroke="var(--mask-stroke, #22c55e)" stroke-width="0.2" '
        f'fill-rule="evenodd" mask="url(#mask-top-solder)" />'
    )

    # --- 3. Top Copper ---
    top_cu_els: List[str] = [
        f'<path d="{board_path_d}" fill="rgba(245,158,11,0.03)" stroke="rgba(245,158,11,0.28)" stroke-width="0.14" fill-rule="evenodd" />'
    ]
    for z in top_zones:
        op = "0.24" if z.is_outline_pour else "0.34"
        if z.svg_path_mm:
            top_cu_els.append(f'<path d="{z.svg_path_mm}" fill="#d97706" fill-opacity="{op}" stroke="#f59e0b" stroke-width="0.1" />')
        else:
            for ring in z.polygons_mm:
                top_cu_els.append(
                    f'<path d="{_pts_to_svg_d(ring)}" fill="#d97706" fill-opacity="{op}" stroke="#f59e0b" stroke-width="0.1" />'
                )
    for trk in top_tracks:
        top_cu_els.append(_track_svg_element(trk, "#f59e0b"))
    for p in top_pads:
        pad_col = "#fbbf24" if p.side == "multi" else "#f59e0b"
        top_cu_els.append(_pad_svg_element(p, pad_col))
        if p.hole_diameter_mm > 0.05:
            top_cu_els.append(
                f'<circle cx="{p.x_mm:.3f}" cy="{p.y_mm:.3f}" r="{p.hole_diameter_mm * 0.5:.3f}" fill="#0b1120" />'
            )
    for v in board.vias:
        if not v.is_mechanical_hole:
            top_cu_els.append(
                f'<circle cx="{v.x_mm:.3f}" cy="{v.y_mm:.3f}" r="{v.outer_diameter_mm * 0.5:.3f}" fill="#fbbf24" />'
                f'<circle cx="{v.x_mm:.3f}" cy="{v.y_mm:.3f}" r="{v.hole_diameter_mm * 0.5:.3f}" fill="#0b1120" />'
            )

    # --- 4. FR-4 Core Substrate ---
    drill_holes_d: List[str] = []
    for p in board.pads:
        if p.hole_diameter_mm > 0.05:
            r = p.hole_diameter_mm * 0.5
            cx, cy = p.x_mm, p.y_mm
            drill_holes_d.append(f"M {cx - r:.3f} {cy:.3f} a {r:.3f} {r:.3f} 0 1 0 {2 * r:.3f} 0 a {r:.3f} {r:.3f} 0 1 0 {-2 * r:.3f} 0")
    for v in board.vias:
        r = max(0.12, v.hole_diameter_mm * 0.5)
        cx, cy = v.x_mm, v.y_mm
        drill_holes_d.append(f"M {cx - r:.3f} {cy:.3f} a {r:.3f} {r:.3f} 0 1 0 {2 * r:.3f} 0 a {r:.3f} {r:.3f} 0 1 0 {-2 * r:.3f} 0")
    core_compound_d = board_path_d + (" " + " ".join(drill_holes_d) if drill_holes_d else "")
    core_inner = (
        f'<path d="{core_compound_d}" fill="#b48a4e" fill-opacity="0.93" '
        f'stroke="#eab308" stroke-width="0.28" fill-rule="evenodd" />'
    )

    # --- 5. Bottom Copper ---
    bot_cu_els: List[str] = [
        f'<path d="{board_path_d}" fill="rgba(56,189,248,0.03)" stroke="rgba(56,189,248,0.28)" stroke-width="0.14" fill-rule="evenodd" />'
    ]
    for z in bot_zones:
        op = "0.24" if z.is_outline_pour else "0.34"
        if z.svg_path_mm:
            bot_cu_els.append(f'<path d="{z.svg_path_mm}" fill="#b45309" fill-opacity="{op}" stroke="#d97706" stroke-width="0.1" />')
        else:
            for ring in z.polygons_mm:
                bot_cu_els.append(
                    f'<path d="{_pts_to_svg_d(ring)}" fill="#b45309" fill-opacity="{op}" stroke="#d97706" stroke-width="0.1" />'
                )
    for trk in bot_tracks:
        bot_cu_els.append(_track_svg_element(trk, "#eab308"))
    for p in bot_pads:
        bot_cu_els.append(_pad_svg_element(p, "#fbbf24"))
        if p.hole_diameter_mm > 0.05:
            bot_cu_els.append(
                f'<circle cx="{p.x_mm:.3f}" cy="{p.y_mm:.3f}" r="{p.hole_diameter_mm * 0.5:.3f}" fill="#0b1120" />'
            )
    for v in board.vias:
        if not v.is_mechanical_hole:
            bot_cu_els.append(
                f'<circle cx="{v.x_mm:.3f}" cy="{v.y_mm:.3f}" r="{v.outer_diameter_mm * 0.5:.3f}" fill="#fbbf24" />'
                f'<circle cx="{v.x_mm:.3f}" cy="{v.y_mm:.3f}" r="{v.hole_diameter_mm * 0.5:.3f}" fill="#0b1120" />'
            )

    # --- 6. Bottom Solder Mask ---
    bot_mask_cutouts = [_pad_svg_element(p, "#000000", expand_mm=0.06) for p in bot_pads]
    for v in board.vias:
        if v.is_mechanical_hole:
            bot_mask_cutouts.append(
                f'<circle cx="{v.x_mm:.3f}" cy="{v.y_mm:.3f}" r="{v.hole_diameter_mm * 0.52:.3f}" fill="#000000" />'
            )
    bot_mask_inner = (
        f"<defs><mask id=\"mask-bot-solder\">"
        f'<rect x="-20" y="-20" width="{board.width_mm + 40:.2f}" height="{board.height_mm + 40:.2f}" fill="#ffffff" />'
        f'{"".join(bot_mask_cutouts)}'
        f"</mask></defs>"
        f'<path class="solder-mask-fill" d="{board_path_d}" fill="var(--mask-color, #0f7a43)" '
        f'fill-opacity="0.82" stroke="var(--mask-stroke, #22c55e)" stroke-width="0.2" '
        f'fill-rule="evenodd" mask="url(#mask-bot-solder)" />'
    )

    # --- 7. Bottom Silkscreen ---
    bot_silk_els: List[str] = [
        f'<path d="{board_path_d}" fill="rgba(255,255,255,0.02)" stroke="rgba(255,255,255,0.25)" stroke-width="0.18" stroke-dasharray="0.6 0.4" fill-rule="evenodd" />'
    ]
    for trk in bot_silk_tracks:
        bot_silk_els.append(_track_svg_element(trk, "#cbd5e1"))
    for s in bot_silks:
        bot_silk_els.append(_silk_item_svg_element(s))

    bot_silk_els.append(
        f'<g id="svg-sig-bottom" class="user-signature-group" style="display:{bot_sig_display}" '
        f'transform="translate({sig.x_mm:.3f} {sig.y_mm:.3f}) rotate({sig_rot_svg:.1f}) scale(-1 1)">'
        f'<rect id="svg-sig-box-bottom" x="{-sig.width_mm * 0.54:.3f}" y="{-sig.height_mm * 0.58:.3f}" '
        f'width="{sig.width_mm * 1.08:.3f}" height="{sig.height_mm * 1.16:.3f}" rx="0.35" '
        f'fill="rgba(16,185,129,0.22)" stroke="#34d399" stroke-width="0.16" stroke-dasharray="0.35 0.2" />'
        f'<text id="svg-sig-text-bottom" x="0" y="0" fill="#ffffff" stroke="#fde047" stroke-width="0.05" '
        f'font-size="{sig.font_size_mm:.3f}" font-family="\'Microsoft YaHei\', Consolas, sans-serif" '
        f'font-weight="800" dominant-baseline="central" text-anchor="middle">{html.escape(sig.text)}</text>'
        f"</g>"
    )

    return [
        {
            "index": 1,
            "key": "top_silk",
            "name": "顶层丝印层 (Top Silkscreen)",
            "badge": "不导电白油墨 · 专属签名层",
            "color": "#f8fafc",
            "conductive": False,
            "stats": f"正面丝印 {len(top_silks)} 处 + 专属签名位",
            "science": "就像印在T恤上的白色图案！丝印层使用的是环氧树脂绝缘油墨，本身不导电，而且印在阻焊保护漆上方——所以在空白处签上名字不会碰到导电的铜线（签名几何预检仅供参考，不阻断导出）。",
            "svg": wrap_svg("top_silk", "".join(top_silk_els)),
        },
        {
            "index": 2,
            "key": "top_mask",
            "name": "顶层阻焊层 (Top Solder Mask)",
            "badge": "防短路绝缘漆 · 仅焊盘开窗",
            "color": "#22c55e",
            "conductive": False,
            "stats": f"保护整板铜线 · 精确开窗 {len(top_pads)} 处焊盘",
            "science": "俗称「绿油」（嘉立创免费支持绿/紫/蓝/黑/红/白6种颜色）。它把底下的铜导线严严实实盖住防止氧化和连锡短路，只在需要焊元件的「焊盘」位置留出窗口露出铜皮！",
            "svg": wrap_svg("top_mask", top_mask_inner),
        },
        {
            "index": 3,
            "key": "top_copper",
            "name": "顶层铜箔信号层 (Top Copper)",
            "badge": "真正导电层 · 走线与焊盘",
            "color": "#f59e0b",
            "conductive": True,
            "stats": f"正面铜走线 {len(top_tracks)} 段 · 焊盘 {len(top_pads)} 个 · 覆铜 {len(top_zones)} 区",
            "science": "这是电路板真正通电的「高速公路」！由 1oz（约 0.035mm 厚）纯铜蚀刻而成，电流就是沿着这些金色走线在芯片、电阻、电容之间流动的。",
            "svg": wrap_svg("top_copper", "".join(top_cu_els)),
        },
        {
            "index": 4,
            "key": "fr4_core",
            "name": "FR-4 玻纤绝缘芯板 (Core Substrate)",
            "badge": "1.6mm 坚硬骨架 · 绝缘隔热",
            "color": "#d97706",
            "conductive": False,
            "stats": f"板框 {board.width_mm:.1f}×{board.height_mm:.1f}mm · 贯穿钻孔/过孔 {len(board.vias)} 个",
            "science": "电路板坚硬结实的「骨骼」！由玻璃纤维布浸润环氧树脂压制而成（常规厚度 1.6mm），耐高温 300℃ 电烙铁不变形，把顶层铜箔与底层铜箔彻底绝缘隔开，靠钻孔内壁镀铜（过孔 Via）上下导通。",
            "svg": wrap_svg("fr4_core", core_inner),
        },
        {
            "index": 5,
            "key": "bottom_copper",
            "name": "底层铜箔信号层 (Bottom Copper)",
            "badge": "背面导电层 · 走线与 GND 覆铜",
            "color": "#eab308",
            "conductive": True,
            "stats": f"背面铜走线 {len(bot_tracks)} 段 · 焊盘 {len(bot_pads)} 个 · 覆铜 {len(bot_zones)} 区",
            "science": "双面板背面的第二层导电铜箔！当正面走线交叉绕不过去时，信号就钻进「过孔」来到背面继续走线；大片铜皮通常连接电源负极 GND，既抗干扰又帮芯片散热。",
            "svg": wrap_svg("bottom_copper", "".join(bot_cu_els)),
        },
        {
            "index": 6,
            "key": "bottom_mask",
            "name": "底层阻焊层 (Bottom Solder Mask)",
            "badge": "背面绝缘油墨 · 防刮防短路",
            "color": "#16a34a",
            "conductive": False,
            "stats": f"背面全面绝缘保护 · 露铜开窗 {len(bot_pads)} 处",
            "science": "保护板子背面铜皮的阻焊绝缘漆，让你把通电的电路板放在桌面上时背面铜线不会碰到金属异物短路，仅露出直插引脚或背面贴片焊盘。",
            "svg": wrap_svg("bottom_mask", bot_mask_inner),
        },
        {
            "index": 7,
            "key": "bottom_silk",
            "name": "底层丝印层 (Bottom Silkscreen)",
            "badge": "背面引脚说明 · 镜像文字层",
            "color": "#e2e8f0",
            "conductive": False,
            "stats": f"背面丝印标识 {len(bot_silks)} 处",
            "science": "印在板子背面的白色说明文字（常见排针引脚定义 VCC/GND/TX/RX 或开源作者纪念签名）。注意在 EDA 正面透视设计时背面文字是左右镜像的，翻转板子看就是正的啦！",
            "svg": wrap_svg("bottom_silk", "".join(bot_silk_els)),
        },
    ]


def generate_interactive_3d_html(
    board: ParsedBoard,
    output_html_path: str,
    bom_csv_output_path: Optional[str] = None,
) -> str:
    """
    Generate the complete standalone FirstBoard 3D Layer Stackup & One-Stop JLC Delivery HTML page.
    Returns the absolute path to the generated HTML file.
    """
    if board.signature is None:
        find_safe_signature_spot(board)
    sig = board.signature
    assert sig is not None
    assert board.free_sample is not None
    assert board.soldering is not None
    assert board.silkscreen_summary is not None

    bom_csv_text = export_lcsc_bom_csv(board, csv_path=bom_csv_output_path)

    margin = max(2.2, max(board.width_mm, board.height_mm) * 0.06)
    vb_x = -margin
    vb_y = -margin
    vb_w = board.width_mm + 2.0 * margin
    vb_h = board.height_mm + 2.0 * margin
    view_box = f"{vb_x:.2f} {vb_y:.2f} {vb_w:.2f} {vb_h:.2f}"

    layers_data = _build_seven_layer_svgs(board, view_box)

    # Aspect-ratio-aware plate sizing in px (fits nicely in 3D viewport)
    max_plate_px = 470.0
    if board.width_mm >= board.height_mm:
        plate_w_px = max_plate_px
        plate_h_px = max(220.0, round(max_plate_px * (vb_h / max(vb_w, 1e-3)), 1))
    else:
        plate_h_px = 430.0
        plate_w_px = max(240.0, round(430.0 * (vb_w / max(vb_h, 1e-3)), 1))

    # Build Layer Stack Cards & 3D Plates HTML
    plates_html_list: List[str] = []
    legend_html_list: List[str] = []
    layer_meta_js: Dict[str, Any] = {}

    for idx, lyr in enumerate(layers_data):
        lkey = lyr["key"]
        layer_meta_js[lkey] = {
            "index": lyr["index"],
            "name": lyr["name"],
            "badge": lyr["badge"],
            "conductive": lyr["conductive"],
            "stats": lyr["stats"],
            "science": lyr["science"],
            "color": lyr["color"],
        }
        plates_html_list.append(
            f'<div class="layer-plate" id="plate-{lkey}" data-layer="{lkey}" data-idx="{idx}" '
            f'onclick="focusLayer(\'{lkey}\', event)">'
            f'<div class="plate-tag"><span class="plate-num">L{lyr["index"]}</span> {html.escape(lyr["name"].split(" (")[0])}</div>'
            f'{lyr["svg"]}'
            f"</div>"
        )
        cond_pill = (
            '<span class="cond-pill cond-yes">⚡ 导电铜层</span>'
            if lyr["conductive"]
            else '<span class="cond-pill cond-no">🛡️ 绝缘不导电</span>'
        )
        legend_html_list.append(
            f'<div class="layer-item" id="legend-{lkey}" onclick="focusLayer(\'{lkey}\')">'
            f'<div class="layer-dot" style="background:{lyr["color"]}">{lyr["index"]}</div>'
            f'<div class="layer-item-body">'
            f'<div class="layer-item-title">{html.escape(lyr["name"])}</div>'
            f'<div class="layer-item-sub">{cond_pill} <span>{html.escape(lyr["badge"])}</span></div>'
            f"</div>"
            f"</div>"
        )

    # Build BOM Table Rows HTML
    bom_rows_html: List[str] = []
    for r_idx, bitem in enumerate(board.bom, start=1):
        lcsc = bitem.lcsc_part.strip()
        if lcsc:
            lcsc_link = (
                f'<a class="lcsc-link" href="https://so.szlcsc.com/global.html?k={html.escape(lcsc)}" '
                f'target="_blank" rel="noopener">{html.escape(lcsc)} ↗</a>'
            )
        else:
            search_kw = html.escape(f"{bitem.value} {bitem.package}".strip())
            lcsc_link = (
                f'<a class="lcsc-link lcsc-search" href="https://so.szlcsc.com/global.html?k={search_kw}" '
                f'target="_blank" rel="noopener">搜商城同规格 ↗</a>'
            )

        diff_badge = {
            "easy": '<span class="diff-tag diff-easy">🟢 易手焊</span>',
            "moderate": '<span class="diff-tag diff-mod">🔵 常规贴片</span>',
            "hard": '<span class="diff-tag diff-hard">🟡 建议SMT</span>',
        }.get(bitem.difficulty, '<span class="diff-tag diff-easy">🟢 易手焊</span>')

        bom_rows_html.append(
            f'<tr class="bom-row" id="bom-row-{r_idx}">'
            f'<td><input type="checkbox" class="solder-chk" onchange="toggleSolderRow({r_idx}, this.checked)" title="焊接完成打钩" /></td>'
            f'<td class="mono des-cell">{html.escape(bitem.designator_str)}</td>'
            f'<td><strong>{html.escape(bitem.value)}</strong></td>'
            f'<td class="mono">{html.escape(bitem.package)}</td>'
            f'<td class="qty-cell">{bitem.quantity}</td>'
            f"<td>{lcsc_link}</td>"
            f"<td>{diff_badge}</td>"
            f"</tr>"
        )

    # Hard packages detail HTML
    hard_pkgs_html = ""
    if board.soldering.hard_packages_detail:
        items = []
        for hp in board.soldering.hard_packages_detail:
            des_preview = ", ".join(hp["designators"][:5])
            if len(hp["designators"]) > 5:
                des_preview += f" 等{hp['count']}颗"
            items.append(
                f'<li><strong>{html.escape(hp["package"])}</strong>（位号: <code>{html.escape(des_preview)}</code>）：'
                f'{html.escape(hp["reason"])}</li>'
            )
        hard_pkgs_html = f'<ul class="hard-pkg-list">{"".join(items)}</ul>'

    # Silkscreen tag pills
    def make_pills(examples: List[str], cls: str, empty_txt: str) -> str:
        if not examples:
            return f'<span class="silk-pill {cls}">{html.escape(empty_txt)}</span>'
        return "".join(f'<span class="silk-pill {cls}">{html.escape(ex)}</span>' for ex in examples)

    locked_pills = make_pills(board.silkscreen_summary.locked_examples, "pill-locked", "无显式位号文本")
    author_pills = make_pills(board.silkscreen_summary.author_examples, "pill-author", "未检测到独立署名丝印")
    deco_pills = make_pills(board.silkscreen_summary.decorative_examples, "pill-deco", "无额外装饰标语")

    # Off-board reminders cards
    reminders_html = "".join(
        f'<div class="reminder-card">'
        f'<div class="rem-icon">{r["icon"]}</div>'
        f'<div><div class="rem-title">{html.escape(r["title"])}</div>'
        f'<div class="rem-detail">{html.escape(r["detail"])}</div></div>'
        f"</div>"
        for r in board.off_board_reminders
    )

    # JS Runtime Data Object
    total_comps = max(1, board.soldering.total_components)
    easy_pct = round(board.soldering.easy_count * 100.0 / total_comps, 1)
    mod_pct = round(board.soldering.moderate_count * 100.0 / total_comps, 1)
    hard_pct = round(board.soldering.hard_count * 100.0 / total_comps, 1)

    runtime_config = {
        "projectName": board.project_name,
        "sourceFormat": board.source_format,
        "widthMm": round(board.width_mm, 2),
        "heightMm": round(board.height_mm, 2),
        "signature": {
            "text": sig.text,
            "side": sig.side,
            "xMm": sig.x_mm,
            "yMm": sig.y_mm,
            "xProMil": sig.x_pro_mil,
            "yProMil": sig.y_pro_mil,
            "fontSizeMm": sig.font_size_mm,
            "fontSizeProMil": sig.font_size_pro_mil,
            "strokeWidthProMil": sig.stroke_width_pro_mil,
            "rotationDeg": sig.rotation_deg,
            # 几何预检仅作参考，不阻断导出；主线程可覆盖/补齐这些字段。
            "drcPassed": bool(getattr(sig, "drc_passed", False)),
            "padCollisions": int(getattr(sig, "pad_collisions", 0)),
            "viaCollisions": int(getattr(sig, "via_collisions", 0)),
            "silkCollisions": int(getattr(sig, "silk_collisions", 0)),
            "insideBoardOutline": bool(getattr(sig, "inside_board_outline", True)),
            "clearanceMm": round(float(getattr(sig, "clearance_to_nearest_obstacle_mm", 0.0)), 3),
        },
        "bomCsv": bom_csv_text,
        "bomFileName": f"FirstBoard_{re.sub(r'[^a-zA-Z0-9_\u4e00-\u9fa5-]+', '_', board.project_name)}_LCSC_BOM.csv",
        # 仅传递开源项目页提取的群联系信息；前端还会再次校验 QQ 官方域名。
        "qqGroups": [
            {
                "label": str(group.get("label") or "项目 QQ 交流群"),
                "url": str(group.get("url") or ""),
                "number": str(group.get("number") or ""),
                "source": str(group.get("source") or "立创开源广场项目页"),
            }
            for group in getattr(board, "qq_groups", [])
            if isinstance(group, dict)
        ],
        "bridgePortStart": PORT_START,
        "bridgePortEnd": PORT_END,
        "bridgeScriptPath": DEFAULT_SKILL_BRIDGE_SCRIPT,
        "extensionUrl": EXTENSION_DOWNLOAD_URL,
        "layers": layer_meta_js,
    }
    runtime_json = json.dumps(runtime_config, ensure_ascii=False)
    # JSON 进入内联 script 前转义标签边界与 JS 行分隔符，避免工程文本逃逸 script。
    runtime_json = (
        runtime_json.replace("&", "\\u0026").replace("<", "\\u003c").replace(">", "\\u003e")
        .replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    )

    free_cls = "status-pass" if board.free_sample.eligible else "status-warn"
    solder_cls = "status-pass" if board.soldering.level == "beginner_friendly" else "status-amber"
    proj_url_link = (
        f'<a href="{html.escape(board.project_url)}" target="_blank" rel="noopener" class="header-link">🔗 查看立创开源广场原工程 ↗</a>'
        if board.project_url
        else ""
    )

    full_html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>一板成真 FirstBoard — {html.escape(board.project_name)} 3D 分层剖视与嘉立创交付工作台</title>
<style>
  :root {{
    --bg-main: #070b14;
    --bg-card: rgba(15, 23, 42, 0.86);
    --bg-card-alt: rgba(30, 41, 59, 0.62);
    --border-subtle: rgba(148, 163, 184, 0.18);
    --text-main: #f1f5f9;
    --text-muted: #94a3b8;
    --accent-green: #10b981;
    --accent-blue: #38bdf8;
    --accent-amber: #f59e0b;
    --accent-purple: #a855f7;
    --mask-color: #0f7a43;
    --mask-stroke: #22c55e;
  }}
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  body {{
    font-family: "Microsoft YaHei", "PingFang SC", -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
    background: radial-gradient(circle at 18% 12%, #111c38 0%, #070b14 58%, #04070d 100%);
    color: var(--text-main);
    line-height: 1.55;
    min-height: 100vh;
    padding-bottom: 56px;
  }}
  a {{ color: var(--accent-blue); text-decoration: none; }}
  a:hover {{ text-decoration: underline; }}
  .mono {{ font-family: Consolas, "JetBrains Mono", monospace; }}

  /* Top Hero Header */
  .topbar {{
    position: sticky;
    top: 0;
    z-index: 100;
    backdrop-filter: blur(16px);
    background: rgba(7, 11, 20, 0.84);
    border-bottom: 1px solid var(--border-subtle);
    padding: 14px 28px;
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
  }}
  .brand-wrap {{ display: flex; align-items: center; gap: 14px; }}
  .brand-logo {{
    width: 42px; height: 42px; border-radius: 11px;
    background: linear-gradient(135deg, #10b981, #2563eb);
    display: flex; align-items: center; justify-content: center;
    font-weight: 900; font-size: 19px; color: #fff;
    box-shadow: 0 0 20px rgba(16, 185, 129, 0.35);
  }}
  .brand-title {{ font-size: 18px; font-weight: 800; letter-spacing: 0.3px; }}
  .brand-sub {{ font-size: 12.5px; color: var(--text-muted); display: flex; flex-wrap: wrap; gap: 10px; align-items: center; }}
  .meta-pill {{
    background: rgba(56, 189, 248, 0.13);
    border: 1px solid rgba(56, 189, 248, 0.3);
    color: #bae6fd;
    padding: 2px 9px;
    border-radius: 999px;
    font-size: 12px;
  }}
  .bridge-badge {{
    display: inline-flex; align-items: center; gap: 7px;
    padding: 6px 13px; border-radius: 999px; font-size: 12.5px; font-weight: 600;
    background: rgba(30, 41, 59, 0.9); border: 1px solid var(--border-subtle);
    cursor: pointer; transition: all 0.2s;
  }}
  .bridge-badge:hover {{ border-color: var(--accent-blue); }}
  .dot-status {{ width: 8px; height: 8px; border-radius: 50%; background: #f59e0b; }}
  .dot-status.online {{ background: #10b981; box-shadow: 0 0 8px #10b981; }}

  .container {{ max-width: 1420px; margin: 22px auto 0; padding: 0 22px; display: flex; flex-direction: column; gap: 24px; }}

  .section-card {{
    background: var(--bg-card);
    border: 1px solid var(--border-subtle);
    border-radius: 18px;
    padding: 22px 24px;
    box-shadow: 0 18px 42px rgba(0, 0, 0, 0.38);
  }}
  .section-header {{
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 12px; margin-bottom: 18px; padding-bottom: 12px;
    border-bottom: 1px solid rgba(148, 163, 184, 0.12);
  }}
  .section-title {{ font-size: 19px; font-weight: 800; display: flex; align-items: center; gap: 9px; }}
  .section-tag {{
    font-size: 11.5px; font-weight: 700; padding: 3px 10px; border-radius: 999px;
    background: rgba(16, 185, 129, 0.16); color: #6ee7b7; border: 1px solid rgba(16, 185, 129, 0.32);
  }}

  /* Module A: 3D Stackup Layout */
  .stackup-grid {{
    display: grid;
    grid-template-columns: 330px 1fr 340px;
    gap: 18px;
    align-items: stretch;
  }}
  @media (max-width: 1180px) {{
    .stackup-grid {{ grid-template-columns: 1fr; }}
  }}

  .layer-list {{ display: flex; flex-direction: column; gap: 8px; }}
  .layer-item {{
    display: flex; align-items: center; gap: 11px;
    padding: 9px 12px; border-radius: 12px;
    background: var(--bg-card-alt);
    border: 1px solid transparent;
    cursor: pointer; transition: all 0.18s;
  }}
  .layer-item:hover {{ border-color: rgba(56, 189, 248, 0.45); transform: translateX(3px); }}
  .layer-item.active {{
    background: rgba(16, 185, 129, 0.16);
    border-color: #34d399;
    box-shadow: 0 0 18px rgba(16, 185, 129, 0.18);
  }}
  .layer-dot {{
    width: 26px; height: 26px; border-radius: 8px;
    display: flex; align-items: center; justify-content: center;
    font-weight: 800; font-size: 12.5px; color: #0f172a; flex-shrink: 0;
  }}
  .layer-item-title {{ font-size: 13px; font-weight: 700; }}
  .layer-item-sub {{ font-size: 11.5px; color: var(--text-muted); display: flex; align-items: center; gap: 6px; margin-top: 2px; }}
  .cond-pill {{ font-size: 10.5px; padding: 1px 6px; border-radius: 5px; font-weight: 700; }}
  .cond-yes {{ background: rgba(245, 158, 11, 0.2); color: #fcd34d; }}
  .cond-no {{ background: rgba(16, 185, 129, 0.18); color: #6ee7b7; }}

  /* 3D Viewport */
  .viewport-3d {{
    position: relative;
    min-height: 560px;
    border-radius: 16px;
    background:
      radial-gradient(circle at 50% 45%, rgba(30, 64, 175, 0.22), rgba(7, 11, 20, 0.95) 72%),
      linear-gradient(rgba(148, 163, 184, 0.05) 1px, transparent 1px),
      linear-gradient(90deg, rgba(148, 163, 184, 0.05) 1px, transparent 1px);
    background-size: 100% 100%, 28px 28px, 28px 28px;
    border: 1px solid rgba(56, 189, 248, 0.22);
    overflow: hidden;
    display: flex;
    align-items: center;
    justify-content: center;
    perspective: 1500px;
    cursor: grab;
    user-select: none;
  }}
  .viewport-3d:active {{ cursor: grabbing; }}
  .viewport-hint {{
    position: absolute; top: 12px; left: 14px; z-index: 15;
    font-size: 12px; color: #cbd5e1;
    background: rgba(15, 23, 42, 0.78);
    border: 1px solid var(--border-subtle);
    padding: 5px 11px; border-radius: 999px;
    pointer-events: none;
  }}
  .camera-presets {{
    position: absolute; top: 12px; right: 14px; z-index: 15;
    display: flex; gap: 6px; flex-wrap: wrap;
  }}
  .mini-btn {{
    background: rgba(15, 23, 42, 0.85);
    color: #e2e8f0;
    border: 1px solid var(--border-subtle);
    border-radius: 8px;
    padding: 5px 10px;
    font-size: 11.5px;
    font-weight: 600;
    cursor: pointer;
    transition: all 0.16s;
  }}
  .mini-btn:hover {{ border-color: var(--accent-blue); color: #fff; background: rgba(37, 99, 235, 0.35); }}

  .scene-3d {{
    position: relative;
    width: {plate_w_px}px;
    height: {plate_h_px}px;
    transform-style: preserve-3d;
    transition: transform 0.12s ease-out;
  }}
  .layer-plate {{
    position: absolute;
    inset: 0;
    border-radius: 12px;
    background: rgba(15, 23, 42, 0.24);
    border: 1px solid rgba(255, 255, 255, 0.14);
    transform-style: preserve-3d;
    transition: transform 0.32s cubic-bezier(0.22, 1, 0.36, 1), opacity 0.25s, box-shadow 0.25s, border-color 0.25s;
    cursor: pointer;
  }}
  .layer-plate:hover {{
    border-color: rgba(56, 189, 248, 0.75);
    box-shadow: 0 0 24px rgba(56, 189, 248, 0.25);
  }}
  .layer-plate.focused {{
    border: 2px solid #34d399;
    box-shadow: 0 0 34px rgba(16, 185, 129, 0.45);
    opacity: 1 !important;
  }}
  .layer-plate.dimmed {{
    opacity: 0.22;
  }}
  .plate-tag {{
    position: absolute;
    left: -8px;
    top: 8px;
    transform: translateX(-100%);
    white-space: nowrap;
    font-size: 11px;
    font-weight: 700;
    color: #e2e8f0;
    background: rgba(15, 23, 42, 0.88);
    border: 1px solid rgba(148, 163, 184, 0.28);
    padding: 2px 8px;
    border-radius: 6px;
    pointer-events: none;
    opacity: 0.92;
  }}
  .plate-num {{ color: #34d399; margin-right: 3px; }}
  .pcb-layer-svg {{ width: 100%; height: 100%; display: block; overflow: visible; }}

  @keyframes pulseSig {{
    0%, 100% {{ filter: drop-shadow(0 0 2px #fde047) drop-shadow(0 0 5px #10b981); }}
    50% {{ filter: drop-shadow(0 0 6px #fde047) drop-shadow(0 0 11px #34d399); }}
  }}
  .user-signature-group {{ animation: pulseSig 2.2s infinite ease-in-out; }}

  /* Right Controls & Science Card */
  .controls-col {{ display: flex; flex-direction: column; gap: 13px; }}
  .ctrl-box {{
    background: var(--bg-card-alt);
    border: 1px solid var(--border-subtle);
    border-radius: 13px;
    padding: 13px 15px;
  }}
  .ctrl-label {{
    font-size: 12.5px; font-weight: 700; color: #cbd5e1;
    display: flex; justify-content: space-between; align-items: center;
    margin-bottom: 7px;
  }}
  input[type="range"] {{ width: 100%; accent-color: var(--accent-green); cursor: pointer; }}
  .text-input {{
    width: 100%; padding: 8px 11px; border-radius: 9px;
    background: rgba(7, 11, 20, 0.85); color: #fff;
    border: 1px solid rgba(148, 163, 184, 0.32); font-size: 13.5px; font-weight: 600;
  }}
  .text-input:focus {{ outline: none; border-color: var(--accent-green); }}

  .color-swatches {{ display: flex; gap: 8px; flex-wrap: wrap; margin-top: 6px; }}
  .swatch {{
    width: 26px; height: 26px; border-radius: 50%; cursor: pointer;
    border: 2px solid rgba(255,255,255,0.25); transition: transform 0.15s, border-color 0.15s;
  }}
  .swatch.active {{ transform: scale(1.16); border-color: #fff; box-shadow: 0 0 10px rgba(255,255,255,0.5); }}

  .science-box {{
    background: linear-gradient(145deg, rgba(16, 185, 129, 0.14), rgba(37, 99, 235, 0.12));
    border: 1px solid rgba(52, 211, 153, 0.35);
    border-radius: 13px;
    padding: 14px 15px;
    flex: 1;
  }}
  .science-title {{ font-size: 14px; font-weight: 800; color: #6ee7b7; margin-bottom: 6px; }}
  .science-stats {{ font-size: 12px; color: #bae6fd; margin-bottom: 8px; font-weight: 600; }}
  .science-desc {{ font-size: 12.8px; color: #e2e8f0; line-height: 1.6; }}

  /* Module B: Health Check Report Cards */
  .health-grid {{
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 18px;
  }}
  @media (max-width: 1080px) {{
    .health-grid {{ grid-template-columns: 1fr; }}
  }}
  .health-card {{
    background: var(--bg-card-alt);
    border: 1px solid var(--border-subtle);
    border-radius: 15px;
    padding: 18px;
    display: flex;
    flex-direction: column;
    gap: 11px;
  }}
  .status-banner {{
    padding: 9px 13px; border-radius: 11px; font-weight: 800; font-size: 14px;
    display: flex; align-items: center; gap: 8px;
  }}
  .status-pass {{ background: rgba(16, 185, 129, 0.18); border: 1px solid rgba(16, 185, 129, 0.42); color: #6ee7b7; }}
  .status-amber {{ background: rgba(245, 158, 11, 0.18); border: 1px solid rgba(245, 158, 11, 0.45); color: #fde68a; }}
  .status-warn {{ background: rgba(239, 68, 68, 0.18); border: 1px solid rgba(239, 68, 68, 0.45); color: #fca5a5; }}
  .status-neutral {{ background: rgba(148, 163, 184, 0.14); border: 1px solid rgba(148, 163, 184, 0.4); color: #e2e8f0; }}

  .kpi-row {{ display: flex; gap: 10px; flex-wrap: wrap; }}
  .kpi-chip {{
    flex: 1; min-width: 90px;
    background: rgba(7, 11, 20, 0.55);
    border: 1px solid rgba(148, 163, 184, 0.16);
    border-radius: 10px; padding: 8px 10px;
  }}
  .kpi-val {{ font-size: 17px; font-weight: 800; color: #fff; }}
  .kpi-lbl {{ font-size: 11.5px; color: var(--text-muted); }}

  .progress-stack {{
    height: 10px; border-radius: 999px; overflow: hidden;
    background: rgba(15, 23, 42, 0.9); display: flex;
  }}
  .hard-pkg-list {{ padding-left: 18px; font-size: 12.2px; color: #fde68a; display: flex; flex-direction: column; gap: 5px; }}
  .tip-list {{ padding-left: 18px; font-size: 12.3px; color: #cbd5e1; display: flex; flex-direction: column; gap: 5px; }}

  .silk-pill-wrap {{ display: flex; flex-wrap: wrap; gap: 5px; margin-top: 4px; }}
  .silk-pill {{ font-size: 11.5px; padding: 2px 8px; border-radius: 6px; font-family: Consolas, monospace; }}
  .pill-locked {{ background: rgba(56, 189, 248, 0.15); color: #7dd3fc; border: 1px solid rgba(56, 189, 248, 0.3); }}
  .pill-author {{ background: rgba(245, 158, 11, 0.15); color: #fcd34d; border: 1px solid rgba(245, 158, 11, 0.3); }}
  .pill-deco {{ background: rgba(168, 85, 247, 0.15); color: #d8b4fe; border: 1px solid rgba(168, 85, 247, 0.3); }}

  /* Module C: One-Stop Delivery Zone */
  .delivery-grid {{
    display: grid;
    grid-template-columns: 1.25fr 0.95fr;
    gap: 20px;
  }}
  @media (max-width: 1120px) {{
    .delivery-grid {{ grid-template-columns: 1fr; }}
  }}
  .btn-row {{ display: flex; flex-wrap: wrap; gap: 10px; margin-bottom: 14px; }}
  .action-btn {{
    display: inline-flex; align-items: center; justify-content: center; gap: 7px;
    padding: 10px 16px; border-radius: 11px; font-size: 13.5px; font-weight: 700;
    border: none; cursor: pointer; transition: all 0.18s; text-decoration: none !important;
  }}
  .btn-primary {{
    background: linear-gradient(135deg, #10b981, #059669); color: #fff;
    box-shadow: 0 6px 18px rgba(16, 185, 129, 0.28);
  }}
  .btn-primary:hover {{ transform: translateY(-1px); filter: brightness(1.08); }}
  .btn-blue {{
    background: linear-gradient(135deg, #2563eb, #1d4ed8); color: #fff;
    box-shadow: 0 6px 18px rgba(37, 99, 235, 0.28);
  }}
  .btn-blue:hover {{ transform: translateY(-1px); filter: brightness(1.08); }}
  .btn-outline {{
    background: rgba(30, 41, 59, 0.85); color: #e2e8f0;
    border: 1px solid rgba(148, 163, 184, 0.32);
  }}
  .btn-outline:hover {{ border-color: var(--accent-blue); color: #fff; }}

  .bom-table-wrap {{
    max-height: 410px; overflow: auto;
    border: 1px solid var(--border-subtle); border-radius: 12px;
    background: rgba(7, 11, 20, 0.6);
  }}
  table.bom-table {{ width: 100%; border-collapse: collapse; font-size: 12.8px; }}
  table.bom-table th {{
    position: sticky; top: 0; z-index: 5;
    background: #0f172a; color: #94a3b8; font-weight: 700;
    text-align: left; padding: 10px 11px; border-bottom: 1px solid var(--border-subtle);
  }}
  table.bom-table td {{ padding: 8px 11px; border-bottom: 1px solid rgba(148, 163, 184, 0.1); }}
  .bom-row.soldered {{ opacity: 0.45; text-decoration: line-through; }}
  .des-cell {{ max-width: 170px; word-break: break-all; color: #bae6fd; }}
  .qty-cell {{ font-weight: 800; color: #fff; }}
  .lcsc-link {{ font-family: Consolas, monospace; font-weight: 700; color: #38bdf8; }}
  .lcsc-search {{ font-family: inherit; font-weight: 600; color: #94a3b8; font-size: 12px; }}
  .diff-tag {{ font-size: 11px; padding: 2px 7px; border-radius: 999px; font-weight: 700; white-space: nowrap; }}
  .diff-easy {{ background: rgba(16, 185, 129, 0.16); color: #6ee7b7; }}
  .diff-mod {{ background: rgba(56, 189, 248, 0.16); color: #7dd3fc; }}
  .diff-hard {{ background: rgba(245, 158, 11, 0.2); color: #fde68a; }}

  .code-panel {{
    background: #050811; border: 1px solid rgba(56, 189, 248, 0.25);
    border-radius: 12px; padding: 12px 14px; margin-top: 10px;
  }}
  pre.js-code {{
    max-height: 190px; overflow: auto;
    font-family: Consolas, monospace; font-size: 11.8px; color: #a7f3d0;
    white-space: pre-wrap; line-height: 1.45;
  }}
  .bridge-log {{
    margin-top: 10px; padding: 9px 12px; border-radius: 9px;
    font-size: 12.5px; background: rgba(15, 23, 42, 0.9);
    border: 1px solid var(--border-subtle); color: #e2e8f0;
  }}

  .assist-box {{
    background: linear-gradient(135deg, rgba(37, 99, 235, 0.14), rgba(168, 85, 247, 0.12));
    border: 1px solid rgba(96, 165, 250, 0.35);
    border-radius: 13px; padding: 15px 16px; margin-top: 14px;
  }}
  .reminder-grid {{
    display: grid; grid-template-columns: repeat(auto-fit, minmax(290px, 1fr));
    gap: 13px; margin-top: 16px;
  }}
  .reminder-card {{
    display: flex; gap: 12px; align-items: flex-start;
    background: var(--bg-card-alt); border: 1px solid var(--border-subtle);
    border-radius: 13px; padding: 13px 15px;
  }}
  .rem-icon {{ font-size: 22px; line-height: 1.1; }}
  .rem-title {{ font-size: 13.5px; font-weight: 800; color: #f8fafc; margin-bottom: 3px; }}
  .rem-detail {{ font-size: 12.2px; color: #cbd5e1; }}

  /* ---- 小白三步导览（默认视图） ---- */
  .beginner-card {{ display: flex; flex-direction: column; gap: 16px; }}
  .tour {{ display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 12px; }}
  .tour-step {{
    display: flex; align-items: flex-start; gap: 12px; text-align: left;
    background: rgba(30, 41, 59, 0.72); color: #e2e8f0;
    border: 1px solid var(--border-subtle); border-radius: 14px;
    padding: 14px 16px; cursor: pointer; transition: all 0.18s; font-family: inherit;
  }}
  .tour-step:hover {{ border-color: var(--accent-blue); }}
  .tour-step.active {{
    background: rgba(16, 185, 129, 0.18); border-color: #34d399;
    box-shadow: 0 0 22px rgba(16, 185, 129, 0.2);
  }}
  .tour-num {{ font-size: 26px; line-height: 1.1; flex-shrink: 0; }}
  .tour-body strong {{ display: block; font-size: 17px; font-weight: 800; color: #fff; }}
  .tour-body small {{ display: block; margin-top: 5px; font-size: 13.5px; line-height: 1.55; color: #cbd5e1; }}
  .tour-status {{
    font-size: 14.5px; color: #e2e8f0; background: rgba(15, 23, 42, 0.75);
    border: 1px solid var(--border-subtle); border-radius: 12px; padding: 11px 14px; line-height: 1.6;
  }}
  .beginner-card .viewport-3d {{ min-height: 520px; }}
  .sig-callout {{
    background: linear-gradient(135deg, rgba(16, 185, 129, 0.16), rgba(37, 99, 235, 0.12));
    border: 1px solid rgba(52, 211, 153, 0.4); border-radius: 14px; padding: 14px 16px;
  }}
  .sig-callout-title {{ font-size: 15px; font-weight: 800; color: #6ee7b7; margin-bottom: 6px; }}
  .sig-callout-body {{ font-size: 14.5px; color: #f1f5f9; line-height: 1.7; overflow-wrap: anywhere; }}
  .qq-groups {{
    display: flex; flex-wrap: wrap; align-items: center; gap: 10px;
    border: 1px dashed rgba(148, 163, 184, 0.35); border-radius: 13px; padding: 12px 14px;
  }}
  .qq-groups[hidden] {{ display: none; }}
  .qq-title {{ font-size: 13.5px; font-weight: 700; color: #bae6fd; }}
  .qq-link {{
    font-size: 13.5px; font-weight: 700; color: #6ee7b7;
    border: 1px solid rgba(52, 211, 153, 0.45); border-radius: 999px; padding: 5px 12px;
  }}
  .qq-number {{
    font-size: 13.5px; color: #e2e8f0; background: rgba(15, 23, 42, 0.75);
    border-radius: 999px; padding: 5px 12px;
  }}
  [hidden] {{ display: none !important; }}

  /* ---- 进阶操作 / 工程师视图（默认收起） ---- */
  details.advanced {{
    border: 1px solid var(--border-subtle); border-radius: 16px;
    background: rgba(15, 23, 42, 0.55); padding: 6px 16px;
  }}
  details.advanced > summary {{
    cursor: pointer; padding: 13px 4px; font-size: 15px; font-weight: 800;
    color: #bae6fd; list-style: none;
  }}
  details.advanced > summary::-webkit-details-marker {{ display: none; }}
  details.advanced > summary::before {{ content: "＋ "; color: #34d399; }}
  details.advanced[open] > summary::before {{ content: "－ "; }}
  details.advanced > .section-card {{ margin: 14px 0; }}
  .advanced-grid {{
    display: grid; grid-template-columns: 340px 1fr; gap: 18px;
    align-items: start; padding-bottom: 14px;
  }}
  @media (max-width: 1180px) {{
    .advanced-grid {{ grid-template-columns: 1fr; }}
  }}
  @media (max-width: 900px) {{
    .topbar {{ padding: 12px 16px; }}
    .container {{ padding: 0 14px; margin-top: 16px; }}
    .section-card {{ padding: 18px 16px; }}
    .tour {{ grid-template-columns: 1fr; }}
    .beginner-card .viewport-3d {{ min-height: 400px; }}
    .plate-tag {{ display: none; }}
    .bom-table-wrap {{ max-height: 320px; }}
  }}
  @media (max-width: 560px) {{
    .viewport-hint {{ font-size: 11px; left: 8px; right: 8px; text-align: center; }}
    .tour-body strong {{ font-size: 16px; }}
  }}
</style>
</head>
<body>

<header class="topbar">
  <div class="brand-wrap">
    <div class="brand-logo">1st</div>
    <div>
      <div class="brand-title">一板成真 FirstBoard · {html.escape(board.project_name)}</div>
      <div class="brand-sub">
        <span>作者：{html.escape(board.author)}</span>
        <span class="meta-pill">协议：{html.escape(board.license_name)}</span>
        <span class="meta-pill">物理尺寸：{board.width_mm:.1f} × {board.height_mm:.1f} mm ({board.copper_layers}层板)</span>
        <span class="meta-pill">源格式：{html.escape(board.source_format.upper())}</span>
        {proj_url_link}
      </div>
    </div>
  </div>
</header>

<main class="container">

  <!-- ==================== MODULE A: 3D 爆炸分层剖视（小白三步导览） ==================== -->
  <section class="section-card beginner-card">
    <div class="section-header">
      <div class="section-title">
        <span>🔍 你的第一块板：先看整体，再拆开，最后找签名</span>
        <span class="section-tag">三步看懂</span>
      </div>
    </div>

    <div class="tour" role="group" aria-label="三步导览">
      <button type="button" class="tour-step active" id="tour-step-1" onclick="tourStep(1)">
        <span class="tour-num">①</span>
        <span class="tour-body"><strong>看整体</strong><small>板子合在一起的样子，就是你拿到手时看到的。</small></span>
      </button>
      <button type="button" class="tour-step" id="tour-step-2" onclick="tourStep(2)">
        <span class="tour-num">②</span>
        <span class="tour-body"><strong>拆开看看</strong><small>像掰开三明治一样把 7 层拉开，看看里面藏了什么。</small></span>
      </button>
      <button type="button" class="tour-step" id="tour-step-3" onclick="tourStep(3)">
        <span class="tour-num">③</span>
        <span class="tour-body"><strong>找到我的签名</strong><small>翻到印着你名字的那一面，看清它落在哪里。</small></span>
      </button>
    </div>

    <div class="tour-status" id="tour-status">现在看到的是整块板子。按住鼠标拖一拖可以转着看，滚轮可以放大缩小。</div>

    <!-- Center: Interactive CSS3D Vector SVG Viewport（大板图） -->
    <div class="viewport-3d" id="viewport-3d">
      <div class="viewport-hint">🖱️ 按住鼠标拖拽 360° 旋转 · 滚轮缩放 · 点击板层可单独聚焦</div>

      <div class="scene-3d" id="scene-3d">
        {"".join(plates_html_list)}
      </div>
    </div>

    <div class="sig-callout" id="sig-callout">
      <div class="sig-callout-title">✍️ 你的签名</div>
      <div class="sig-callout-body" id="sig-callout-text">点上面的「③ 找到我的签名」，我带你翻过去看它印在哪一面。</div>
    </div>

    <div class="qq-groups" id="qq-groups" hidden></div>

    <details class="advanced" id="advanced-3d">
      <summary>进阶操作 / 工程师视图（旋转视角 · 爆炸间距 · 7 层聚焦 · 阻焊颜色 · 签名实时预览）</summary>
      <div class="advanced-grid">
      <!-- Left: 7-Layer Stack Selector -->
      <div>
        <div style="font-size:12.5px; color:var(--text-muted); margin-bottom:9px;">
          👇 点击任意一层单独高亮聚焦，看懂印制电路板「三明治」构造：
        </div>
        <div class="layer-list">
          {"".join(legend_html_list)}
        </div>
      </div>

      <!-- Right: Sliders, Live Signature & Layer Science Explanation -->
      <div class="controls-col">
        <div class="ctrl-box">
          <div class="ctrl-label"><span>🎥 视角预设与一键爆炸</span></div>
          <div class="btn-row" style="margin-bottom:0;">
            <button class="mini-btn" onclick="setCamera(56, -28, 0, 1.0)">立体轴测</button>
            <button class="mini-btn" onclick="setCamera(0, 0, 0, 1.06)">正面俯视</button>
            <button class="mini-btn" onclick="setCamera(180, 0, 0, 1.06)">背面仰视</button>
            <button class="mini-btn" onclick="setCamera(76, -12, 68, 0.96)">侧面剖视</button>
            <button class="mini-btn" onclick="toggleExplodeDemo()">✨ 一键爆炸剖开 / 合拢复原</button>
            <button class="mini-btn" onclick="focusLayer('all')">👁️ 显示全部 7 层</button>
          </div>
        </div>

        <div class="ctrl-box">
          <div class="ctrl-label">
            <span>↕️ 垂直爆炸剖开间距</span>
            <span class="mono" id="lbl-gap">0 px</span>
          </div>
          <input type="range" id="slider-gap" min="0" max="76" value="0" oninput="update3DTransform()" />

          <div style="display:grid; grid-template-columns:1fr 1fr; gap:10px; margin-top:10px;">
            <div>
              <div class="ctrl-label"><span>俯仰角 X</span><span class="mono" id="lbl-rx">56°</span></div>
              <input type="range" id="slider-rx" min="0" max="180" value="56" oninput="update3DTransform()" />
            </div>
            <div>
              <div class="ctrl-label"><span>旋转角 Z</span><span class="mono" id="lbl-rz">-28°</span></div>
              <input type="range" id="slider-rz" min="-180" max="180" value="-28" oninput="update3DTransform()" />
            </div>
          </div>

          <div style="margin-top:10px;">
            <div class="ctrl-label"><span>🎨 嘉立创免费打样阻焊油墨颜色</span><span id="lbl-mask-name" style="color:#6ee7b7">经典绿</span></div>
            <div class="color-swatches">
              <div class="swatch active" style="background:#0f7a43" onclick="setMaskColor('#0f7a43','#22c55e','经典绿',this)" title="经典绿油"></div>
              <div class="swatch" style="background:#581c87" onclick="setMaskColor('#581c87','#a855f7','嘉立创紫',this)" title="嘉立创紫油"></div>
              <div class="swatch" style="background:#1e3a8a" onclick="setMaskColor('#1e3a8a','#38bdf8','科技蓝',this)" title="科技蓝油"></div>
              <div class="swatch" style="background:#18181b" onclick="setMaskColor('#18181b','#71717a','哑光黑',this)" title="哑光沉金黑"></div>
              <div class="swatch" style="background:#991b1b" onclick="setMaskColor('#991b1b','#f87171','中国红',this)" title="中国红油"></div>
              <div class="swatch" style="background:#cbd5e1" onclick="setMaskColor('#e2e8f0','#94a3b8','象牙白',this)" title="象牙白油"></div>
            </div>
          </div>
        </div>

        <div class="ctrl-box">
          <div class="ctrl-label">
            <span>✍️ 专属丝印签名预览</span>
            <span style="color:#6ee7b7; font-size:11.5px;">签名几何预检 · 仅供参考</span>
          </div>
          <input type="text" id="input-sig-text" class="text-input" value="{html.escape(sig.text)}" oninput="updateLiveSignature()" maxlength="32" />
          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; margin-top:9px; font-size:12.5px;">
            <label style="display:flex; align-items:center; gap:5px; cursor:pointer;">
              <input type="checkbox" id="chk-keep-deco" checked onchange="toggleDecorativeSilk(this.checked)" />
              <span>保留原装饰丝印 ({board.silkscreen_summary.decorative_count})</span>
            </label>
            <select id="sel-sig-side" onchange="updateLiveSignature()" style="background:#0f172a; color:#fff; border:1px solid #334155; border-radius:7px; padding:3px 7px; font-size:12px;">
              <option value="top" {"selected" if sig.side == "top" else ""}>印在顶层丝印 (L3)</option>
              <option value="bottom" {"selected" if sig.side == "bottom" else ""}>印在底层丝印 (L4)</option>
            </select>
          </div>
        </div>

        <div class="science-box" id="science-panel">
          <div class="science-title" id="sci-title">💡 1. 顶层丝印层 (Top Silkscreen)</div>
          <div class="science-stats" id="sci-stats">当前聚焦：白色绝缘油墨层 · 已落位专属签名「{html.escape(sig.text)}」</div>
          <div class="science-desc" id="sci-desc">
            丝印层只是印在电路板最外表面的<strong>不导电白色树脂油墨</strong>（底下还隔着一层绝缘阻焊漆）。程序已自动避开裸露焊盘与防呆位号，计算出空白区坐标
            <code>({sig.x_mm:.1f}mm, {sig.y_mm:.1f}mm)</code>；<strong>签名几何预检仅供参考，不阻断导出</strong>，最终请以 EDA 里的 DRC 结果为准。
          </div>
        </div>
      </div>
      </div>
    </details>
  </section>

  <!-- ==================== 板外配件防漏买提醒（小白可见） ==================== -->
  <section class="section-card">
    <div class="section-header">
      <div class="section-title">
        <span>🎒 别忘了这些：板子以外还要准备的东西</span>
        <span class="section-tag">防漏买</span>
      </div>
    </div>
    <div style="font-size:13.5px; color:var(--text-muted);">
      很多新手第一次打板只买了清单里的元件，结果板子焊好却发现缺线材或没刷固件点不亮——下面这些已经帮你排查过了：
    </div>
    <div class="reminder-grid">
      {reminders_html}
    </div>
  </section>

  <details class="advanced" id="advanced-engineer">
    <summary>进阶操作 / 工程师视图（体检报告 · BOM 焊接清单 · EDA 脚本与下单）</summary>

  <!-- ==================== MODULE B: BEGINNER HEALTH REPORT ==================== -->
  <section class="section-card">
    <div class="section-header">
      <div class="section-title">
        <span>🩺 模块 B：小白第一块板友好度体检报告卡</span>
        <span class="section-tag">打样成本 · 焊接难度 · 防呆丝印保护</span>
      </div>
    </div>

    <div class="health-grid">
      <!-- Card 1: Free Sample Coupon Check -->
      <div class="health-card">
        <div style="font-size:13px; font-weight:700; color:var(--text-muted);">🎟️ 嘉立创免费打样券合规判定</div>
        <div class="status-banner {free_cls}">{html.escape(board.free_sample.badge)}</div>
        <div class="kpi-row">
          <div class="kpi-chip">
            <div class="kpi-val">{board.width_mm:.1f}×{board.height_mm:.1f}<span style="font-size:12px">mm</span></div>
            <div class="kpi-lbl">真实板框尺寸 (上限100×100)</div>
          </div>
          <div class="kpi-chip">
            <div class="kpi-val">{board.copper_layers} 层板</div>
            <div class="kpi-lbl">铜箔层数 (免费券限1~2层)</div>
          </div>
        </div>
        <div style="font-size:12.5px; color:#e2e8f0;">{html.escape(board.free_sample.summary)}</div>
        <ul class="tip-list">
          {"".join(f"<li>{html.escape(t)}</li>" for t in board.free_sample.tips)}
        </ul>
      </div>

      <!-- Card 2: Soldering Difficulty Audit -->
      <div class="health-card">
        <div style="font-size:13px; font-weight:700; color:var(--text-muted);">🔥 新手电烙铁手焊难度体检</div>
        <div class="status-banner {solder_cls}">{html.escape(board.soldering.rating_badge)}</div>
        <div class="kpi-row">
          <div class="kpi-chip">
            <div class="kpi-val" style="color:#6ee7b7">{board.soldering.easy_count + board.soldering.moderate_count} 颗</div>
            <div class="kpi-lbl">新手可手焊封装</div>
          </div>
          <div class="kpi-chip">
            <div class="kpi-val" style="color:{'#fde68a' if board.soldering.hard_count else '#6ee7b7'}">{board.soldering.hard_count} 颗 ({board.soldering.hard_ratio * 100:.0f}%)</div>
            <div class="kpi-lbl">微距/底部焊盘高难封装</div>
          </div>
        </div>
        <div class="progress-stack" title="绿=易焊大封装，蓝=常规贴片，黄=高难微距/无引脚">
          <div style="width:{easy_pct}%; background:#10b981;"></div>
          <div style="width:{mod_pct}%; background:#38bdf8;"></div>
          <div style="width:{hard_pct}%; background:#f59e0b;"></div>
        </div>
        <div style="font-size:12.4px; color:#e2e8f0;">{html.escape(board.soldering.summary)}</div>
        {hard_pkgs_html}
      </div>

      <!-- Card 3: AI 3-Tier Silkscreen Protection & Signature Geometry Pre-check -->
      <div class="health-card">
        <div style="font-size:13px; font-weight:700; color:var(--text-muted);">🛡️ AI 丝印三分类保护 & 签名几何预检</div>
        <div class="status-banner status-neutral" id="sig-precheck-banner">
          🧭 几何预检仅供参考（不阻断导出）· 正在读取预检数据…
        </div>
        <div style="font-size:12.3px; display:flex; flex-direction:column; gap:8px;">
          <div>
            <div><strong>🔒 强制锁定功能/防呆丝印（{board.silkscreen_summary.locked_functional_count} 处，不可删除）</strong></div>
            <div class="silk-pill-wrap">{locked_pills}</div>
          </div>
          <div>
            <div><strong>📜 默认礼貌保留开源作者署名/协议（{board.silkscreen_summary.author_attribution_count} 处）</strong></div>
            <div class="silk-pill-wrap">{author_pills}</div>
          </div>
          <div>
            <div><strong>🎨 可自由切换纯装饰丝印（{board.silkscreen_summary.decorative_count} 处）</strong></div>
            <div class="silk-pill-wrap">{deco_pills}</div>
          </div>
          <div id="sig-precheck-detail" style="background:rgba(148,163,184,0.1); border:1px solid rgba(148,163,184,0.28); border-radius:9px; padding:7px 10px; color:#e2e8f0;">
            📍 签名落位坐标：<code>({sig.x_mm:.2f}mm, {sig.y_mm:.2f}mm)</code> / EDA <code>({sig.x_pro_mil:.1f}mil, {sig.y_pro_mil:.1f}mil)</code>，距最近焊盘/障碍净距 <strong>{sig.clearance_to_nearest_obstacle_mm:.2f}mm</strong>，字高 <strong>{sig.font_size_mm:.2f}mm</strong>（常规丝印字高建议 ≥ 0.8mm）。以上只是几何参考，不构成任何安全承诺，导出不受预检结果影响。
          </div>
        </div>
      </div>
    </div>
  </section>

  <!-- ==================== MODULE C: ONE-STOP JLC DELIVERY ZONE ==================== -->
  <section class="section-card">
    <div class="section-header">
      <div class="section-title">
        <span>🚀 模块 C：嘉立创一站式落地交付区（打板 · 配单 · 焊接防漏）</span>
        <span class="section-tag">从看懂图纸到实物到手闭环</span>
      </div>
    </div>

    <div class="delivery-grid">
      <!-- Left Column: BOM Table + LCSC One-Click Match -->
      <div>
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:10px; flex-wrap:wrap; gap:8px;">
          <div style="font-size:15px; font-weight:800;">📦 完整元器件 BOM 清单（共 {len(board.bom)} 项 / {sum(i.quantity for i in board.bom)} 颗元件）</div>
          <div style="font-size:12px; color:#6ee7b7;" id="solder-progress-lbl">已勾选焊接进度：0 / {len(board.bom)} 项</div>
        </div>

        <div class="btn-row">
          <button class="action-btn btn-primary" onclick="downloadLcscBomCsv()">
            📥 一键下载立创商城标准 BOM CSV
          </button>
          <a class="action-btn btn-blue" href="https://bom.szlcsc.com" target="_blank" rel="noopener">
            🛒 打开立创商城 BOM 智能配单 (bom.szlcsc.com) ↗
          </a>
          <button class="action-btn btn-outline" onclick="triggerBridgeComponentsOrder()">
            ⚡ EDA 内直接元件下单
          </button>
        </div>

        <div class="bom-table-wrap">
          <table class="bom-table">
            <thead>
              <tr>
                <th style="width:36px;">已焊</th>
                <th>位号 (Designator)</th>
                <th>名称/参数</th>
                <th>封装 (Package)</th>
                <th>数量</th>
                <th>立创商城编号</th>
                <th>手焊评级</th>
              </tr>
            </thead>
            <tbody>
              {"".join(bom_rows_html)}
            </tbody>
          </table>
        </div>
      </div>

      <!-- Right Column: EasyEDA Bridge Live Action + Soldering Assistant Guide -->
      <div>
        <div class="bridge-badge" onclick="probeEasyEDABridge(true)" title="点击重新检测本地嘉立创EDA专业版 Bridge 服务 (49620-49629)">
          <span class="dot-status" id="bridge-dot"></span>
          <span id="bridge-status-text">检测嘉立创EDA本地桥接...</span>
        </div>
        <div style="font-size:15px; font-weight:800; margin:10px 0;">
          🔌 嘉立创EDA专业版联动：一键落签 + DRC + 免费打样下单
        </div>

        <div class="btn-row">
          <button class="action-btn btn-primary" onclick="executeBridgeSignAndOrder(true)">
            🚀 一键写入签名 → 跑 DRC → 拉起 PCB 打样下单
          </button>
          <button class="action-btn btn-outline" onclick="executeBridgeSignAndOrder(false)">
            ✍️ 仅写入签名并跑 DRC
          </button>
          <button class="action-btn btn-outline" onclick="copyBridgeScript()">
            📋 复制 EDA 执行脚本
          </button>
        </div>

        <div class="bridge-log" id="bridge-action-log">
          💡 状态提示：点击上方按钮将自动连接本机 <code>localhost:49620-49629</code> 桥接服务，调用
          <code>eda.pcb_PrimitiveString.create</code> 写入签名、执行 <code>eda.pcb_Drc.check</code> 并拉起
          <code>eda.pcb_ManufactureData.placePcbOrder(true)</code>。
        </div>

        <div class="code-panel">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:6px; font-size:12px; color:#94a3b8;">
            <span>EasyEDA Pro 实时生成脚本（单位已自动换算为 1mil）：</span>
            <span id="copy-toast" style="color:#6ee7b7; font-weight:700;"></span>
          </div>
          <pre class="js-code" id="live-bridge-js">{html.escape(sig.order_js_code)}</pre>
        </div>

        <div id="bridge-offline-guide" style="margin-top:10px; font-size:12.2px; color:#cbd5e1; background:rgba(30,41,59,0.55); border:1px dashed rgba(148,163,184,0.3); border-radius:11px; padding:11px 13px;">
          <strong>🔧 未连接本地 Bridge 时的 30 秒开启指引：</strong>
          <ol style="padding-left:18px; margin-top:5px; display:flex; flex-direction:column; gap:4px;">
            <li>终端后台启动桥接服务：<code>node "{html.escape(DEFAULT_SKILL_BRIDGE_SCRIPT)}"</code></li>
            <li>在嘉立创EDA专业版安装并加载官方桥接扩展：<a href="{html.escape(EXTENSION_DOWNLOAD_URL)}" target="_blank" rel="noopener">{html.escape(EXTENSION_DOWNLOAD_URL)} ↗</a></li>
            <li>在嘉立创EDA中打开工程并切到 <strong>PCB 图页</strong>，回到本页点击「🚀 一键写入签名 → 拉起下单」即可！</li>
          </ol>
        </div>

        <!-- Soldering Assistant Direct Guide -->
        <div class="assist-box">
          <div style="font-size:14px; font-weight:800; color:#93c5fd; margin-bottom:6px;">
            🧭 嘉立创EDA官方「交互式焊接辅助工具」直达指引
          </div>
          <div style="font-size:12.4px; color:#e2e8f0; line-height:1.6;">
            板子和元器件快递到手后，不用对着密密麻麻的图纸找位号！按以下两步开启官方神器：<br/>
            1️⃣ 在<strong>嘉立创EDA专业版</strong>打开本 PCB 图页 → 点击顶部菜单栏 <strong>【工具 (Tools)】 → 【焊接辅助工具 (Soldering Assistant)】</strong>（也可点击【文件 → 导出 → 装配辅助文件】生成离线网页）。<br/>
            2️⃣ 点击列表里的任意电阻/芯片型号，画布上对应的焊盘就会<strong>高亮闪烁定位</strong>，焊完一颗打钩一颗，彻底告别焊错、漏焊！你也可以直接用左侧 BOM 表的复选框边焊边打钩。
          </div>
        </div>
      </div>
    </div>

  </section>

  </details>

</main>

<script>
const FB_CONFIG = {runtime_json};
let activeBridgePort = null;
let bridgeEdaConnected = false;
let currentZoom = 1.0;
let baseZoom = 1.0;
let zoomFactor = 1.0;
let focusedLayerKey = "all";
const PLATE_WIDTH_PX = {plate_w_px:.0f};

// ---- 3D Stackup Transform & Mouse Drag Orbit ----
function update3DTransform() {{
  const gap = parseFloat(document.getElementById("slider-gap").value || "44");
  const rx = parseFloat(document.getElementById("slider-rx").value || "56");
  const rz = parseFloat(document.getElementById("slider-rz").value || "-28");

  document.getElementById("lbl-gap").textContent = Math.round(gap) + " px";
  document.getElementById("lbl-rx").textContent = Math.round(rx) + "°";
  document.getElementById("lbl-rz").textContent = Math.round(rz) + "°";

  const scene = document.getElementById("scene-3d");
  scene.style.transform = `scale(${{currentZoom.toFixed(2)}}) rotateX(${{rx}}deg) rotateZ(${{rz}}deg)`;

  const plates = document.querySelectorAll(".layer-plate");
  const mid = (plates.length - 1) / 2.0;
  plates.forEach((plate) => {{
    const idx = parseFloat(plate.getAttribute("data-idx") || "0");
    const zOffset = (mid - idx) * gap;
    const isFocused = (focusedLayerKey !== "all" && plate.getAttribute("data-layer") === focusedLayerKey);
    const lift = isFocused ? 14 : 0;
    plate.style.transform = `translateZ(${{zOffset.toFixed(1)}}px) translateY(${{-lift}}px)`;
  }});
}}

function setCamera(rx, rz, gap, zoom) {{
  document.getElementById("slider-rx").value = rx;
  document.getElementById("slider-rz").value = rz;
  document.getElementById("slider-gap").value = gap;
  zoomFactor = zoom || 1.0;
  currentZoom = baseZoom * zoomFactor;
  update3DTransform();
}}

function computeBaseZoom() {{
  const vp = document.getElementById("viewport-3d");
  const avail = Math.max(220, (vp && vp.clientWidth ? vp.clientWidth : window.innerWidth) - 56);
  baseZoom = Math.max(0.42, Math.min(1.0, avail / PLATE_WIDTH_PX));
  currentZoom = baseZoom * zoomFactor;
}}

function toggleExplodeDemo() {{
  const slider = document.getElementById("slider-gap");
  const curr = parseFloat(slider.value || "0");
  slider.value = curr > 12 ? 3 : 56;
  update3DTransform();
}}

function focusLayer(layerKey, evt) {{
  if (evt) evt.stopPropagation();
  if (layerKey !== "all" && focusedLayerKey === layerKey) {{
    focusedLayerKey = "all";
  }} else {{
    focusedLayerKey = layerKey;
  }}

  document.querySelectorAll(".layer-plate").forEach((el) => {{
    const k = el.getAttribute("data-layer");
    el.classList.toggle("focused", focusedLayerKey !== "all" && k === focusedLayerKey);
    el.classList.toggle("dimmed", focusedLayerKey !== "all" && k !== focusedLayerKey);
  }});
  document.querySelectorAll(".layer-item").forEach((el) => {{
    el.classList.toggle("active", el.id === "legend-" + focusedLayerKey);
  }});

  const titleEl = document.getElementById("sci-title");
  const statsEl = document.getElementById("sci-stats");
  const descEl = document.getElementById("sci-desc");
  if (focusedLayerKey === "all") {{
    titleEl.textContent = "💡 全板 7 层完整叠层视图";
    statsEl.textContent = `物理尺寸 ${{FB_CONFIG.widthMm}} × ${{FB_CONFIG.heightMm}} mm · 点击任意一层查看导电性与工厂工艺科普`;
    descEl.textContent = "拖动上方「垂直爆炸剖开间距」滑块即可像做 CT 一样把电路板从上到下逐层拉开：最外两层是丝印白字，往里是彩色阻焊绝缘保护漆，再往里才是真正通电的顶/底层铜箔，最中间是坚硬的 FR-4 玻纤绝缘芯板。";
  }} else {{
    const info = FB_CONFIG.layers[focusedLayerKey];
    if (info) {{
      titleEl.textContent = `💡 ${{info.index}}. ${{info.name}}`;
      statsEl.textContent = `${{info.conductive ? "⚡ 导电层（走线与焊盘）" : "🛡️ 非导电绝缘层（不导电）"}} · ${{info.stats}}`;
      descEl.textContent = info.science;
    }}
  }}
  update3DTransform();
}}

// ---- 小白三步导览：看整体 / 拆开看看 / 找到我的签名 ----
function markTourStep(step) {{
  [1, 2, 3].forEach((n) => {{
    const btn = document.getElementById("tour-step-" + n);
    if (btn) btn.classList.toggle("active", n === step);
  }});
}}

function setTourStatus(text) {{
  const el = document.getElementById("tour-status");
  if (el) el.textContent = text;
}}

function tourStep(step) {{
  const gapEl = document.getElementById("slider-gap");
  const rxEl = document.getElementById("slider-rx");
  const rzEl = document.getElementById("slider-rz");

  if (step === 2) {{
    // ② 拆开看看：直接调用原有的爆炸剖开功能
    if (parseFloat(gapEl.value || "0") <= 12) toggleExplodeDemo();
    rxEl.value = 58;
    rzEl.value = -30;
    zoomFactor = 0.92;
    focusLayer("all");
    setTourStatus("现在把 7 层拉开了：最外面两层是白字丝印，往里是彩色保护漆，再往里才是真正通电的铜线。");
  }} else if (step === 3) {{
    focusSignature();
    return;
  }} else {{
    // ① 看整体：合拢 + 显示全部 7 层
    gapEl.value = 0;
    rxEl.value = 56;
    rzEl.value = -28;
    zoomFactor = 1.0;
    focusLayer("all");
    setTourStatus("现在看到的是整块板子。按住鼠标拖一拖可以转着看，滚轮可以放大缩小。");
  }}
  currentZoom = baseZoom * zoomFactor;
  update3DTransform();
  markTourStep(step);
}}

function focusSignature() {{
  const sideEl = document.getElementById("sel-sig-side");
  const side = sideEl ? sideEl.value : (FB_CONFIG.signature.side || "top");
  const layerKey = side === "bottom" ? "bottom_silk" : "top_silk";
  const gapEl = document.getElementById("slider-gap");
  const rxEl = document.getElementById("slider-rx");
  const rzEl = document.getElementById("slider-rz");

  gapEl.value = 0;
  rxEl.value = side === "bottom" ? 180 : 0;
  rzEl.value = 0;
  zoomFactor = 1.12;
  currentZoom = baseZoom * zoomFactor;

  if (focusedLayerKey !== layerKey) focusLayer(layerKey);

  const textEl = document.getElementById("sig-callout-text");
  if (textEl) {{
    const text = FB_CONFIG.signature.text || "";
    const sideLabel = side === "bottom" ? "背面（底层丝印）" : "正面（顶层丝印）";
    textEl.textContent = "签名文字：「" + text + "」｜印在：" + sideLabel + "｜坐标：(" + FB_CONFIG.signature.xMm + "mm, " + FB_CONFIG.signature.yMm + "mm)";
  }}
  setTourStatus("已经翻到印着你签名的那一面，并把其他层调暗了。签名几何预检仅供参考，不阻断导出。");
  markTourStep(3);
  update3DTransform();
}}

// ---- 签名几何预检：中性/警告显示，失败时绝不显示绿色通过样式 ----
function renderSignaturePrecheck() {{
  const banner = document.getElementById("sig-precheck-banner");
  if (!banner) return;
  const sig = (typeof FB_CONFIG !== "undefined" && FB_CONFIG && FB_CONFIG.signature) ? FB_CONFIG.signature : {{}};
  const toNum = (value) => (typeof value === "number" && isFinite(value)) ? value : null;
  const pick = (camel, snake) => (sig[camel] !== undefined ? sig[camel] : sig[snake]);
  const pad = toNum(pick("padCollisions", "pad_collisions"));
  const via = toNum(pick("viaCollisions", "via_collisions"));
  const silk = toNum(pick("silkCollisions", "silk_collisions"));
  const passedRaw = pick("drcPassed", "drc_passed");
  const passed = (typeof passedRaw === "boolean") ? passedRaw : null;

  const counts = [pad, via, silk].filter((v) => v !== null);
  const total = counts.reduce((acc, v) => acc + v, 0);
  const hasCounts = counts.length > 0;
  const failed = passed === false || (hasCounts && total > 0);

  banner.classList.remove("status-pass", "status-amber", "status-warn", "status-neutral");
  if (failed) {{
    banner.classList.add("status-warn");
    const parts = [];
    if (pad !== null) parts.push("焊盘冲突 " + pad);
    if (via !== null) parts.push("过孔冲突 " + via);
    if (silk !== null) parts.push("丝印冲突 " + silk);
    const detail = (hasCounts && total > 0)
      ? "：" + parts.join(" · ")
      : " · 预检未通过，未检出几何冲突";
    banner.textContent = "⚠️ 几何预检提示（仅供参考，不阻断导出）" + detail;
  }} else if (hasCounts) {{
    banner.classList.add("status-neutral");
    banner.textContent = "🧭 几何预检仅供参考（不阻断导出）· 当前未检出冲突";
  }} else {{
    banner.classList.add("status-neutral");
    banner.textContent = "🧭 几何预检仅供参考（不阻断导出）· 暂无预检数据";
  }}
}}

// ---- 可选 QQ 交流群（安全 DOM 创建，绝不使用 innerHTML） ----
const QQ_ALLOWED_HOSTS = ["qm.qq.com", "jq.qq.com", "qun.qq.com"];

function safeQqUrl(value) {{
  if (typeof value !== "string") return "";
  const raw = value.trim();
  if (!raw) return "";
  let parsed;
  try {{
    parsed = new URL(raw);
  }} catch (_e) {{
    return "";
  }}
  if (parsed.protocol !== "https:" && parsed.protocol !== "http:") return "";
  if (QQ_ALLOWED_HOSTS.indexOf(parsed.hostname.toLowerCase()) === -1) return "";
  return parsed.href;
}}

function renderQqGroups() {{
  const box = document.getElementById("qq-groups");
  if (!box) return;
  const raw = Array.isArray(FB_CONFIG.qqGroups)
    ? FB_CONFIG.qqGroups
    : (Array.isArray(window.FB_QQ_GROUPS) ? window.FB_QQ_GROUPS : []);
  box.textContent = "";
  const nodes = [];

  raw.forEach((item) => {{
    if (!item || typeof item !== "object") return;
    const url = safeQqUrl(item.url);
    const number = typeof item.number === "number" ? String(item.number) : (typeof item.number === "string" ? item.number.trim() : "");
    const label = (typeof item.label === "string" && item.label.trim()) ? item.label.trim() : "QQ交流群";
    if (url) {{
      const link = document.createElement("a");
      link.className = "qq-link";
      link.href = url;
      link.target = "_blank";
      link.rel = "noopener noreferrer";
      link.textContent = label;
      nodes.push(link);
      return;
    }}
    if (number) {{
      // 纯群号只做文本展示，绝不生成 href
      const span = document.createElement("span");
      span.className = "qq-number";
      span.textContent = "QQ群：" + number;
      nodes.push(span);
    }}
  }});

  if (!nodes.length) {{
    box.hidden = true;
    return;
  }}
  const title = document.createElement("div");
  title.className = "qq-title";
  title.textContent = "一起交流：";
  box.appendChild(title);
  nodes.forEach((node) => box.appendChild(node));
  box.hidden = false;
}}

// Drag & wheel interaction on 3D viewport
(function initViewportControls() {{
  const vp = document.getElementById("viewport-3d");
  let dragging = false;
  let lastX = 0;
  let lastY = 0;

  vp.addEventListener("mousedown", (e) => {{
    if (e.target.closest(".mini-btn")) return;
    dragging = true;
    lastX = e.clientX;
    lastY = e.clientY;
  }});
  window.addEventListener("mouseup", () => {{ dragging = false; }});
  window.addEventListener("mousemove", (e) => {{
    if (!dragging) return;
    const dx = e.clientX - lastX;
    const dy = e.clientY - lastY;
    lastX = e.clientX;
    lastY = e.clientY;
    const rxEl = document.getElementById("slider-rx");
    const rzEl = document.getElementById("slider-rz");
    let nextRx = Math.max(0, Math.min(180, parseFloat(rxEl.value) - dy * 0.45));
    let nextRz = parseFloat(rzEl.value) + dx * 0.55;
    if (nextRz > 180) nextRz -= 360;
    if (nextRz < -180) nextRz += 360;
    rxEl.value = nextRx;
    rzEl.value = nextRz;
    update3DTransform();
  }});
  vp.addEventListener("wheel", (e) => {{
    e.preventDefault();
    const delta = e.deltaY > 0 ? -0.07 : 0.07;
    zoomFactor = Math.max(0.55, Math.min(2.1, zoomFactor + delta));
    currentZoom = baseZoom * zoomFactor;
    update3DTransform();
  }}, {{ passive: false }});
}})();

// ---- Solder Mask Color, Decorative Silkscreen Toggle & Live Signature ----
function setMaskColor(fillHex, strokeHex, colorName, swatchEl) {{
  document.documentElement.style.setProperty("--mask-color", fillHex);
  document.documentElement.style.setProperty("--mask-stroke", strokeHex);
  document.getElementById("lbl-mask-name").textContent = colorName;
  document.querySelectorAll(".swatch").forEach((s) => s.classList.remove("active"));
  if (swatchEl) swatchEl.classList.add("active");
}}

function toggleDecorativeSilk(keep) {{
  document.querySelectorAll(".silk-decorative").forEach((el) => {{
    el.style.display = keep ? "" : "none";
  }});
}}

function buildDynamicBridgeJs(triggerOrder) {{
  const text = (document.getElementById("input-sig-text").value || "My 1st PCB").trim();
  const side = document.getElementById("sel-sig-side").value;
  const layerId = side === "bottom" ? 4 : 3;
  const isMirror = side === "bottom";
  const sig = FB_CONFIG.signature;
  return [
    'const project = await eda.dmt_Project.getCurrentProjectInfo();',
    'if (!project) return {{ ok: false, error: "请先在嘉立创EDA专业版打开目标工程" }};',
    'const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();',
    'if (!doc || doc.type !== "PCB") return {{ ok: false, error: "请先切换到 PCB 图页" }};',
    'const layers = await eda.pcb_Layer.getAllLayers();',
    `const sigPrim = await eda.pcb_PrimitiveString.create(${{layerId}}, ${{sig.xProMil}}, ${{sig.yProMil}}, ${{JSON.stringify(text)}}, "default", ${{sig.fontSizeProMil}}, ${{sig.strokeWidthProMil}}, 5, ${{sig.rotationDeg}}, false, 0, ${{isMirror}}, false);`,
    'const drcPassed = await eda.pcb_Drc.check(true, true, false);',
    triggerOrder ? 'let orderTriggered = false;\\nif (drcPassed) {{ orderTriggered = await eda.pcb_ManufactureData.placePcbOrder(true); }}' : 'const orderTriggered = false;',
    'eda.sys_Message.showToastMessage(drcPassed ? "✅ FirstBoard 专属签名写入成功，EDA DRC 检查通过！" : "⚠️ DRC 检查存在告警，请查看面板");',
    'return {{ ok: true, layerCount: (layers || []).length, signaturePlaced: Boolean(sigPrim), drcPassed, orderTriggered }};'
  ].join("\\n");
}}

function updateLiveSignature() {{
  const txt = document.getElementById("input-sig-text").value || " ";
  const side = document.getElementById("sel-sig-side").value;
  const topGrp = document.getElementById("svg-sig-top");
  const botGrp = document.getElementById("svg-sig-bottom");
  document.getElementById("svg-sig-text-top").textContent = txt;
  document.getElementById("svg-sig-text-bottom").textContent = txt;

  const approxUnits = Array.from(txt).reduce((acc, ch) => acc + (ch.charCodeAt(0) > 127 ? 1.05 : 0.65), 0);
  const wMm = Math.max(2.0, approxUnits * FB_CONFIG.signature.fontSizeMm * 1.08);
  ["top", "bottom"].forEach((s) => {{
    const box = document.getElementById("svg-sig-box-" + s);
    if (box) {{
      box.setAttribute("x", (-wMm * 0.5).toFixed(2));
      box.setAttribute("width", wMm.toFixed(2));
    }}
  }});

  topGrp.style.display = side === "top" ? "inline" : "none";
  botGrp.style.display = side === "bottom" ? "inline" : "none";
  document.getElementById("live-bridge-js").textContent = buildDynamicBridgeJs(true);
}}

// ---- BOM Download & Interactive Soldering Checklist ----
function downloadLcscBomCsv() {{
  const bomPrefix = "\\uFEFF";
  const blob = new Blob([bomPrefix + FB_CONFIG.bomCsv], {{ type: "text/csv;charset=utf-8;" }});
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = FB_CONFIG.bomFileName;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}}

function toggleSolderRow(rowIdx, checked) {{
  const tr = document.getElementById("bom-row-" + rowIdx);
  if (tr) tr.classList.toggle("soldered", checked);
  const total = document.querySelectorAll(".solder-chk").length;
  const done = document.querySelectorAll(".solder-chk:checked").length;
  document.getElementById("solder-progress-lbl").textContent = `已勾选焊接进度：${{done}} / ${{total}} 项`;
}}

// ---- EasyEDA Pro Local Bridge Discovery & Execution ----
async function probeEasyEDABridge(manualClick) {{
  const dot = document.getElementById("bridge-dot");
  const lbl = document.getElementById("bridge-status-text");
  const guide = document.getElementById("bridge-offline-guide");
  activeBridgePort = null;
  bridgeEdaConnected = false;
  if (FB_CONFIG.bridgeEnabled === false) {{
    dot.classList.remove("online");
    lbl.textContent = "Web 沙箱离线预览 · EDA 操作已禁用";
    guide.style.display = "none";
    return;
  }}

  for (let p = FB_CONFIG.bridgePortStart; p <= FB_CONFIG.bridgePortEnd; p++) {{
    try {{
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), 450);
      const resp = await fetch(`http://127.0.0.1:${{p}}/health`, {{ signal: ctrl.signal }});
      clearTimeout(timer);
      if (resp.ok) {{
        const data = await resp.json();
        if (data && data.service === "easyeda-bridge") {{
          activeBridgePort = p;
          bridgeEdaConnected = Boolean(data.edaConnected);
          break;
        }}
      }}
    }} catch (_e) {{}}
  }}

  if (activeBridgePort && bridgeEdaConnected) {{
    dot.classList.add("online");
    lbl.textContent = `已连接嘉立创EDA专业版 (端口 ${{activeBridgePort}})`;
    guide.style.display = "none";
  }} else if (activeBridgePort) {{
    dot.classList.remove("online");
    lbl.textContent = `Bridge 已运行(${{activeBridgePort}}) · 等待嘉立创EDA扩展连接`;
    guide.style.display = "block";
  }} else {{
    dot.classList.remove("online");
    lbl.textContent = "离线预览模式（点击重连嘉立创EDA Bridge）";
    guide.style.display = "block";
    if (manualClick) {{
      document.getElementById("bridge-action-log").innerHTML =
        "⚠️ 未检测到本地 49620-49629 端口上的 <code>easyeda-bridge</code> 服务。请参照下方 30 秒开启指引启动，或直接点击「📋 复制 EDA 执行脚本」。";
    }}
  }}
}}

async function executeBridgeCode(jsCode, actionTitle) {{
  const logEl = document.getElementById("bridge-action-log");
  if (FB_CONFIG.bridgeEnabled === false) {{
    logEl.textContent = "Web 沙箱预览已禁用 EDA 写入与下单；如需在线操作，请回到本地 CLI 打开工作台并单独确认。";
    return;
  }}
  await probeEasyEDABridge(false);
  if (!activeBridgePort || !bridgeEdaConnected) {{
    logEl.innerHTML =
      `🟡 当前未连接运行中的嘉立创EDA专业版窗口（无法直接远程执行「${{actionTitle}}」）。已为你生成最新可执行代码，可按下方指引连接 Bridge 或直接点击「📋 复制 EDA 执行脚本」！`;
    return;
  }}
  logEl.textContent = `⏳ 正在向嘉立创EDA专业版 (端口 ${{activeBridgePort}}) 发送「${{actionTitle}}」指令...`;
  try {{
    const resp = await fetch(`http://127.0.0.1:${{activeBridgePort}}/execute`, {{
      method: "POST",
      headers: {{ "Content-Type": "application/json" }},
      body: JSON.stringify({{ code: jsCode }})
    }});
    const res = await resp.json();
    if (res.success && (!res.result || res.result.ok !== false)) {{
      logEl.innerHTML = `✅ <strong>${{actionTitle}}执行成功！</strong> 返回结果：<code>${{JSON.stringify(res.result)}}</code>`;
    }} else {{
      const errMsg = (res.result && res.result.error) || res.error || "未知执行错误";
      logEl.innerHTML = `⚠️ 嘉立创EDA返回提示：<code>${{errMsg}}</code>`;
    }}
  }} catch (err) {{
    logEl.innerHTML = `❌ Bridge 通信异常：<code>${{String(err)}}</code>`;
  }}
}}

function executeBridgeSignAndOrder(triggerOrder) {{
  const code = buildDynamicBridgeJs(triggerOrder);
  document.getElementById("live-bridge-js").textContent = code;
  executeBridgeCode(code, triggerOrder ? "写入签名 + DRC + 拉起嘉立创PCB下单" : "写入专属签名 + DRC检查");
}}

function triggerBridgeComponentsOrder() {{
  const code = [
    'const doc = await eda.dmt_SelectControl.getCurrentDocumentInfo();',
    'if (!doc || doc.type !== "PCB") return {{ ok: false, error: "请先在嘉立创EDA中激活 PCB 图页" }};',
    'const ok = await eda.pcb_ManufactureData.placeComponentsOrder(true);',
    'return {{ ok }};'
  ].join("\\n");
  executeBridgeCode(code, "拉起立创商城元器件一键配单");
}}

async function copyBridgeScript() {{
  const code = document.getElementById("live-bridge-js").textContent;
  try {{
    await navigator.clipboard.writeText(code);
    const toast = document.getElementById("copy-toast");
    toast.textContent = "✅ 已复制到剪贴板！";
    setTimeout(() => {{ toast.textContent = ""; }}, 2400);
  }} catch (_e) {{}}
}}

// Initialize on load
computeBaseZoom();
tourStep(1);
updateLiveSignature();
renderSignaturePrecheck();
renderQqGroups();
probeEasyEDABridge(false);
window.addEventListener("resize", () => {{
  computeBaseZoom();
  update3DTransform();
}});
</script>
</body>
</html>
"""

    abs_out = os.path.abspath(output_html_path)
    os.makedirs(os.path.dirname(abs_out), exist_ok=True)
    with open(abs_out, "w", encoding="utf-8") as f:
        f.write(full_html)
    return abs_out
