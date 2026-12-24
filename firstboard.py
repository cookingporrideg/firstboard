# -*- coding: utf-8 -*-
"""
FirstBoard (一板成真) — 端到端主控 Agent CLI (firstboard.py)
==============================================================
面向零基础小白的「短视频种草 → 人生第一块 PCB」硬件复刻启蒙 Agent（嘉立创EDA AI Agent 赛道）。

端到端四步闭环：
  Stage 1 (`src/ingest.py`)       : B站/公众号/抖音口令/本地视频/模糊外观描述 -> 硬件特征与视觉标签提取
  Stage 2 (`src/oshwhub.py`)      : 立创开源广场精准匹配 + 板外配件防漏买提取 + 搜不到同款时同外观近似 Top 3 软兜底
  Stage 3 (`src/eda_engine.py`)   : 拉取真实 PCB 工程 (.eprj3/.epro2/OSHWHub JSON) -> 免费券&手焊体检 -> AI丝印三分类保护 + 零碰撞安全落签
  Stage 4 (`src/visualizer_3d.py`): 生成 7 层交互式 3D 爆炸剖视工作台 HTML + 立创商城标准 BOM CSV + EasyEDA Bridge 一键下单脚本

用法示例：
  python firstboard.py doctor
  python firstboard.py run --input "https://www.bilibili.com/video/BV1VP4y1x7A3" --signature "FirstBoard @小林"
  python firstboard.py run --input "刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，不知道叫啥" --signature "My 1st PCB"
  python firstboard.py run --input "赛博朋克磁悬浮沙漏辉光摆件" --signature "Cyber @2026"
  python firstboard.py run --project-file "samples/eprj3_official_demo" --signature "Hello JLC!"
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import webbrowser
from dataclasses import asdict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))
SRC_DIR = os.path.join(ROOT_DIR, "src")
for _p in (ROOT_DIR, SRC_DIR):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from src import (  # noqa: E402
    EasyEDABridgeClient,
    FirstBoardEDAEngine,
    HardwareSeed,
    LLMAdapter,
    OshwHubClient,
    OshwProject,
    OshwSearchResult,
    ParsedBoard,
    export_lcsc_bom_csv,
    export_signed_project,
    fetch_std_document_primitives,
    generate_interactive_3d_html,
    ingest_hardware_seed,
    search_oshwhub,
)
from src.oshwhub import OSHWHUB_BASE, OSHWHUB_HEADERS  # noqa: E402


def _slugify(text: str, max_len: int = 36) -> str:
    cleaned = re.sub(r"[^\w\u4e00-\u9fa5\-]+", "_", (text or "board").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    return (cleaned[:max_len] or "firstboard_project").strip("_")


def _fetch_raw_project_boms(project_uuid: str, timeout: float = 10.0) -> List[Any]:
    """拉取 OSHWHub 标准版工程完整原始二维 `boms` 数组，供 `FirstBoardEDAEngine` 无损构建全量 BOM。"""
    try:
        resp = requests.get(
            f"{OSHWHUB_BASE}/api/project/{project_uuid}",
            headers=OSHWHUB_HEADERS,
            timeout=timeout,
        )
        if resp.status_code == 200:
            body = resp.json()
            res = body.get("result") or {}
            raw_boms = res.get("boms")
            if isinstance(raw_boms, str) and raw_boms.strip():
                parsed = json.loads(raw_boms)
                if isinstance(parsed, list):
                    return parsed
            elif isinstance(raw_boms, list):
                return raw_boms
    except Exception:
        pass
    return []


def acquire_parseable_project_file(
    proj: OshwProject,
    work_dir: str,
) -> Optional[str]:
    """
    将选中的立创开源广场 `OshwProject` 落地为本地 `FirstBoardEDAEngine` 可直接解析的真实工程文件：
    1. 若附件中自带 `.epro2` / `.epro` 专业版离线工程包 -> 下载到本地直接解析；
    2. 若工程包含标准版 `pcb_uuids` (`not proj.is_pro`) -> 拉取底层完整矢量图元 `dataStr` 与全量 `boms` 组装为本地 bundle JSON；
    3. 若无法直接获取底层几何图元则返回 `None`（由上层自动顺延至下一个含完整图元的候选工程或二次补充同款标准版图元）。
    """
    os.makedirs(work_dir, exist_ok=True)
    slug = _slugify(proj.name)

    # 优先检查附件是否直接提供专业版 .epro2 离线包
    for att in proj.all_attachments:
        if att.ext.lower() == "epro2" and att.download_url:
            dest_epro2 = os.path.join(work_dir, f"{slug}.epro2")
            try:
                r = requests.get(att.download_url, headers=OSHWHUB_HEADERS, timeout=20)
                if r.status_code == 200 and len(r.content) > 512:
                    with open(dest_epro2, "wb") as f:
                        f.write(r.content)
                    return dest_epro2
            except Exception:
                pass

    # 标准版工程：免登录直取底层 PCB 图元 JSON (`dataStr`) + 全量 BOM
    # 若工程内含多块 PCB（如 [13mm传感器小副板, 90mm主控母板]），自动选取面积/图元数最大的主 PCB！
    if not proj.is_pro and proj.pcb_uuids:
        best_pcb_doc: Optional[Dict[str, Any]] = None
        best_pcb_score: float = -1.0
        for pcb_uid in proj.pcb_uuids[:5]:
            pcb_doc = fetch_std_document_primitives(pcb_uid)
            if pcb_doc and pcb_doc.get("dataStr"):
                ds_raw = pcb_doc["dataStr"]
                ds_obj = json.loads(ds_raw) if isinstance(ds_raw, str) else ds_raw
                if isinstance(ds_obj, dict):
                    bb = ds_obj.get("BBox") or {}
                    area = float(bb.get("width") or 0.0) * float(bb.get("height") or 0.0)
                    shape_cnt = len(ds_obj.get("shape") or [])
                    cand_score = area + shape_cnt * 10.0
                    if cand_score > best_pcb_score:
                        best_pcb_score = cand_score
                        best_pcb_doc = pcb_doc
        if best_pcb_doc is not None:
            raw_boms = _fetch_raw_project_boms(proj.project_uuid)
            bundle = {
                "project_uuid": proj.project_uuid,
                "name": proj.name,
                "author": proj.author,
                "author_username": proj.author_username,
                "license": proj.license,
                "project_url": proj.url,
                "introduction": proj.introduction,
                "attachments": [a.to_dict() for a in proj.all_attachments],
                "boms": raw_boms,
                "pcb_document": best_pcb_doc,
            }
            dest_json = os.path.join(work_dir, f"{slug}_oshwhub_bundle.json")
            with open(dest_json, "w", encoding="utf-8") as f:
                json.dump(bundle, f, ensure_ascii=False, indent=2)
            return dest_json

    return None


def enrich_board_with_oshwhub_context(
    board: ParsedBoard,
    proj: OshwProject,
    search_res: Optional[OshwSearchResult] = None,
) -> None:
    """将阶段二从立创开源广场正文中挖掘的『板外配件防漏买提示』『固件链接』『视觉近似说明』注入 `ParsedBoard`。"""
    existing_titles = {r.get("title", "") for r in board.off_board_reminders}
    prepended: List[Dict[str, str]] = []

    if search_res and search_res.fallback_mode and proj.similarity_reason:
        prepended.append(
            {
                "icon": "✨",
                "title": "同外观 / 同互动效果精选推荐说明",
                "detail": proj.similarity_reason,
            }
        )

    if proj.qq_groups:
        board.qq_groups = [group.to_dict() for group in proj.qq_groups]
        group_bits = []
        for group in proj.qq_groups:
            if group.url:
                group_bits.append(group.url + (f"（群号 {group.number}）" if group.number else ""))
            elif group.number:
                group_bits.append(f"群号 {group.number}（项目页未提供邀请链接）")
        prepended.append(
            {
                "icon": "💬",
                "title": "项目 QQ 交流群（来自开源项目页）",
                "detail": "；".join(group_bits),
            }
        )

    for ep in proj.extra_parts:
        title = f"板外必配防漏买：{ep.name}（{ep.category}）"
        if title not in existing_titles:
            prepended.append(
                {
                    "icon": "🛒",
                    "title": title,
                    "detail": f"规格线索：{ep.spec_clue} ｜ 采购建议：{ep.buying_tip}",
                }
            )
            existing_titles.add(title)

    if proj.firmware_attachments or proj.external_code_links:
        fw_names = [a.name for a in proj.firmware_attachments[:3]]
        links = proj.external_code_links[:2]
        parts_txt = []
        if fw_names:
            parts_txt.append("开源帖附件含：" + "、".join(fw_names))
        if links:
            parts_txt.append("代码/固件仓库：" + " ， ".join(links))
        prepended.append(
            {
                "icon": "💾",
                "title": "烧录固件与开源资料包已就绪（防焊完变砖）",
                "detail": " ； ".join(parts_txt) + f"（原帖地址：{proj.url}）",
            }
        )

    board.off_board_reminders = prepended + board.off_board_reminders
    if proj.url and not board.project_url:
        board.project_url = proj.url


def discover_firstboard_candidates(
    user_input: str,
    limit: int = 5,
    llm: Optional[LLMAdapter] = None,
) -> Tuple[HardwareSeed, OshwSearchResult]:
    """执行种草识别与开源候选发现，供 CLI、Web Agent 与 Skill 复用。"""
    if not user_input or not user_input.strip():
        raise ValueError("请输入视频/文章链接、平台分享口令或硬件外观描述。")
    seed = ingest_hardware_seed(user_input.strip(), llm=llm or LLMAdapter())
    search_res = search_oshwhub(seed, limit=max(1, min(limit, 10)), client=OshwHubClient())
    if not search_res.projects:
        raise RuntimeError(f"未能在立创开源广场检索到可用开源工程（尝试词：{search_res.tried_queries}）")
    return seed, search_res


def run_firstboard_pipeline(
    user_input: Optional[str] = None,
    project_file: Optional[str] = None,
    signature_text: str = "FirstBoard @小林",
    preferred_side: str = "top",
    keep_decorative: bool = True,
    pick_index: int = 0,
    output_dir: Optional[str] = None,
    open_browser: bool = False,
    discovery: Optional[Tuple[HardwareSeed, OshwSearchResult]] = None,
    strict_pick: bool = False,
    require_safe_signature: bool = False,
) -> Dict[str, Any]:
    """
    执行「一板成真 FirstBoard」完整四步闭环，返回结构化运行报告字典。
    支持：
      - 模式 A（全链路种草模式）：传入 `user_input`（视频链接 / 公众号 / 抖音口令 / 小白外观描述 / 本地视频）
      - 模式 B（直接工程模式）：传入 `project_file`（本地 `.eprj3` 目录 / `.epro2` 压缩包 / `.epcb2` / OSHWHub JSON）
    """
    if not user_input and not project_file:
        raise ValueError("必须提供 `user_input`（种草链接/描述）或 `project_file`（本地工程路径）之一。")
    if user_input and project_file:
        raise ValueError("`user_input` 与 `project_file` 必须恰好提供一个，不能同时传入。")

    base_out = os.path.abspath(output_dir or os.path.join(ROOT_DIR, "output"))
    os.makedirs(base_out, exist_ok=True)

    llm = LLMAdapter()
    engine = FirstBoardEDAEngine()

    seed: Optional[HardwareSeed] = None
    search_res: Optional[OshwSearchResult] = None
    selected_project: Optional[OshwProject] = None
    local_pcb_source: Optional[str] = None

    if project_file:
        local_pcb_source = os.path.abspath(project_file)
        run_slug = _slugify(Path(local_pcb_source).stem)
        run_dir = os.path.join(base_out, run_slug)
        os.makedirs(run_dir, exist_ok=True)
    else:
        assert user_input is not None
        # ---- Stage 1-2: 识别与候选发现；Web 多轮会话直接复用已确认的上下文 ----
        if discovery is not None:
            seed, search_res = discovery
        else:
            seed, search_res = discover_firstboard_candidates(user_input, llm=llm)

        # 按用户指定 pick_index 优先尝试，若该工程为纯云端无公开图元则自动顺延或拉取同主题标准版图元
        ordered_candidates = list(search_res.projects)
        if strict_pick:
            if not 0 <= pick_index < len(ordered_candidates):
                raise ValueError(f"候选序号 {pick_index} 超出范围。")
            ordered_candidates = [ordered_candidates[pick_index]]
        elif 0 <= pick_index < len(ordered_candidates):
            chosen_first = ordered_candidates.pop(pick_index)
            ordered_candidates.insert(0, chosen_first)

        temp_cache_dir = os.path.join(base_out, "_fetched_projects")
        for cand in ordered_candidates:
            fetched = acquire_parseable_project_file(cand, temp_cache_dir)
            if fetched:
                selected_project = cand
                local_pcb_source = fetched
                break

        # 若候选均为云端 Pro 工程（无离线 .epro2 附件），自动补充检索同关键词的 std 标准版开源工程以获取真实 7 层几何图元
        if local_pcb_source is None and not strict_pick:
            fallback_kw = (
                (selected_project.name if selected_project else "")
                or search_res.matched_query
                or (seed.search_queries[0] if seed.search_queries else seed.inferred_project_name)
            )
            cli = OshwHubClient()
            for q_try in [fallback_kw] + list(seed.search_queries[:2]) + list(seed.visual_tags[:2]):
                if not q_try:
                    continue
                _, std_raw = cli.search_raw(q_try, page=1, page_size=5, origin="std")
                for it in std_raw[:3]:
                    uid = str(it.get("uuid") or "")
                    if not uid:
                        continue
                    p_std = cli.fetch_project_detail(uid)
                    if p_std:
                        fetched = acquire_parseable_project_file(p_std, temp_cache_dir)
                        if fetched:
                            if search_res.fallback_mode:
                                p_std.fallback_mode = True
                                p_std.similarity_reason = ordered_candidates[0].similarity_reason
                            selected_project = p_std
                            local_pcb_source = fetched
                            break
                if local_pcb_source:
                    break

        if local_pcb_source is None:
            if strict_pick:
                chosen_name = ordered_candidates[0].name if ordered_candidates else "所选工程"
                raise RuntimeError(f"《{chosen_name}》未开放可下载的 PCB 图元，已停止执行且未替换为其他工程；请返回选择其他候选。")
            raise RuntimeError("检索到的候选工程均未开放可下载的 PCB 图元数据。")

        assert selected_project is not None
        run_slug = _slugify(selected_project.name)
        run_dir = os.path.join(base_out, run_slug)
        os.makedirs(run_dir, exist_ok=True)

    # ---- Stage 3: 真实 EDA 引擎体检 + AI 丝印三分类保护 + 空白安全区零碰撞签名 ----
    board = engine.analyze_and_sign(
        local_pcb_source,
        signature_text=signature_text,
        preferred_side=preferred_side,
        keep_decorative=keep_decorative,
    )
    if selected_project is not None:
        enrich_board_with_oshwhub_context(board, selected_project, search_res)

    if require_safe_signature:
        signature_audit = board.summary_dict().get("signature") or {}
        collision_count = sum(
            int(signature_audit.get(key) or 0)
            for key in ("pad_collisions", "via_collisions", "silk_collisions")
        )
        if not signature_audit.get("drc_passed") or collision_count:
            raise RuntimeError(
                f"本地几何避障预检未通过（碰撞 {collision_count} 处），已停止导出签名工程、3D 工作台和 BOM；请缩短签名或更换丝印面后重试。"
            )

    # 导出无损回写签名后的工程文件
    if board.source_format == "eprj3":
        signed_proj_path = os.path.join(run_dir, f"{run_slug}_signed_eprj3")
    elif board.source_format == "epro2":
        signed_proj_path = os.path.join(run_dir, f"{run_slug}_signed.epro2")
    elif board.source_format == "epcb2":
        signed_proj_path = os.path.join(run_dir, f"{run_slug}_signed.epcb2")
    else:
        signed_proj_path = os.path.join(run_dir, f"{run_slug}_signed.json")

    export_signed_project(board, signed_proj_path, keep_decorative=keep_decorative)

    # ---- Stage 4: 生成 7 层交互式 3D 爆炸剖视工作台 HTML + 立创商城标准 BOM CSV ----
    html_out_path = os.path.join(run_dir, f"{run_slug}_3d_workbench.html")
    bom_csv_path = os.path.join(run_dir, f"{run_slug}_bom_lcsc.csv")
    generate_interactive_3d_html(
        board,
        output_html_path=html_out_path,
        bom_csv_output_path=bom_csv_path,
    )

    bridge_status = engine.bridge.get_status(timeout=0.2).to_dict()

    report: Dict[str, Any] = {
        "agent": "FirstBoard (一板成真) v1.2",
        "llm_backend": seed.llm_backend if seed else llm.active_backend,
        "execution_policy": {"strict_pick": strict_pick, "require_safe_signature": require_safe_signature},
        "stage1_seed": seed.to_dict() if seed else None,
        "stage2_oshwhub": {
            "fallback_mode": search_res.fallback_mode if search_res else False,
            "fallback_notice": search_res.fallback_notice if search_res else "",
            "matched_query": search_res.matched_query if search_res else "",
            "candidate_count": len(search_res.projects) if search_res else 0,
            "selected_project": selected_project.to_dict() if selected_project else None,
        }
        if search_res
        else None,
        "stage3_eda_audit": board.summary_dict(),
        "stage4_deliverables": {
            "run_dir": run_dir,
            "workbench_3d_html": html_out_path,
            "lcsc_bom_csv": bom_csv_path,
            "signed_project_path": signed_proj_path,
            "off_board_reminders_count": len(board.off_board_reminders),
            "lcsc_bom_portal": "https://bom.szlcsc.com",
            "jlc_soldering_tool_menu": "嘉立创EDA专业版 -> 顶部菜单 [工具] -> [焊接辅助工具]",
            "easyeda_bridge": bridge_status,
        },
    }

    report_json_path = os.path.join(run_dir, f"{run_slug}_e2e_report.json")
    report["stage4_deliverables"]["report_json"] = report_json_path
    report_tmp_path = report_json_path + ".tmp"
    with open(report_tmp_path, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    os.replace(report_tmp_path, report_json_path)

    if open_browser:
        webbrowser.open(Path(html_out_path).as_uri())

    return report


def run_doctor() -> int:
    """本机环境、大模型后端与嘉立创EDA专业版 Bridge 连通性自检。"""
    print("=" * 68)
    print("🩺 FirstBoard (一板成真) — 环境与嘉立创EDA接入自检 (doctor)")
    print("=" * 68)

    print(f"[Python]     {sys.executable} ({sys.version.split()[0]})")
    node_bin = shutil.which("node") or "未在 PATH 中检测到"
    ffmpeg_bin = (
        "D:\\software\\ffmpeg\\bin\\ffmpeg.exe"
        if os.path.exists("D:\\software\\ffmpeg\\bin\\ffmpeg.exe")
        else (shutil.which("ffmpeg") or "未检测到")
    )
    print(f"[Node.js]    {node_bin}")
    print(f"[FFmpeg]     {ffmpeg_bin}")

    eda_candidates = [
        r"D:\Software\lceda-pro\lceda-pro.exe",
        r"C:\Program Files\lceda-pro\lceda-pro.exe",
        r"C:\Users\Public\Desktop\嘉立创EDA(专业版).lnk",
    ]
    found_eda = [p for p in eda_candidates if os.path.exists(p)]
    print(f"[嘉立创EDA]  {found_eda[0] if found_eda else '未检测到桌面快捷方式（仍可使用离线 .eprj3 / Web 模式）'}")

    llm = LLMAdapter()
    print(f"[模型后端]   {llm.active_backend}")

    bridge = EasyEDABridgeClient()
    b_stat = bridge.get_status(timeout=0.2)
    if b_stat.bridge_running:
        print(
            f"[EDA Bridge] 🟢 在线 (端口 {b_stat.port}, EDA窗口已连接={b_stat.eda_connected})"
        )
    else:
        print(
            "[EDA Bridge] 🟡 当前离线（离线 .eprj3/.epro2/JSON 解析与 3D 剖视工作台可 100% 独立运行；"
            "开启嘉立创EDA专业版 run-api-gateway 扩展后即可一键在线落签与拉起下单）"
        )
    print("=" * 68)
    return 0


def _print_pipeline_summary(rep: Dict[str, Any]) -> None:
    print("\n" + "=" * 72)
    print("🎉 FirstBoard (一板成真) — 四步闭环执行完成！")
    print("=" * 72)
    print(f"🤖 推理后端 : {rep['llm_backend']}")

    s1 = rep.get("stage1_seed")
    if s1:
        print(f"🎬 [阶段1 种草识别] 来源={s1['source_type']} | 识别项目={s1['inferred_project_name']}")
        print(f"   视觉外观标签 : {', '.join(s1.get('visual_tags', []))}")

    s2 = rep.get("stage2_oshwhub")
    if s2:
        mode_str = "🟡 同外观近似 Top 3 软兜底" if s2["fallback_mode"] else "🟢 精准开源项目匹配"
        sel = s2.get("selected_project") or {}
        print(f"🔎 [阶段2 开源匹配] {mode_str} -> 《{sel.get('name', '')}》 (作者: {sel.get('author', '')})")
        print(f"   开源广场链接 : {sel.get('url', '')} | 新手完整度: {sel.get('completeness_score', 0)}/100")
        for group in sel.get("qq_groups") or []:
            if group.get("url"):
                suffix = f"（群号 {group['number']}）" if group.get("number") else ""
                print(f"   QQ交流群    : {group['url']}{suffix}")
            elif group.get("number"):
                print(f"   QQ交流群    : 群号 {group['number']}（原帖未提供邀请链接）")
        if s2.get("fallback_notice"):
            print(f"   兜底提示     : {s2['fallback_notice']}")

    s3 = rep["stage3_eda_audit"]
    fs = s3.get("free_sample") or {}
    sd = s3.get("soldering") or {}
    sk = s3.get("silkscreen_summary") or {}
    sg = s3.get("signature") or {}
    dims = s3.get("dimensions_mm", [0, 0])
    print(f"📐 [阶段3 EDA体检] 板框 {dims[0]}mm × {dims[1]}mm ({s3.get('copper_layers')}层) -> {fs.get('badge')}")
    print(f"   焊接难度评级 : {sd.get('rating_badge')}")
    print(
        f"   AI丝印三分类 : 🔒功能防呆锁定 {sk.get('locked_functional_count', 0)} 处 | "
        f"📜作者署名保留 {sk.get('author_attribution_count', 0)} 处 | "
        f"🎨可选装饰丝印 {sk.get('decorative_count', 0)} 处"
    )
    print(
        f"   专属安全签名 : 『{sg.get('text')}』 -> 落位 ({sg.get('x_mm')}, {sg.get('y_mm')})mm [{sg.get('side')}] | "
        f"最近障碍净距 {sg.get('clearance_to_nearest_obstacle_mm')}mm | DRC通过={sg.get('drc_passed')}"
    )

    s4 = rep["stage4_deliverables"]
    print("🚀 [阶段4 交付产物]")
    print(f"   1. 7层 3D 爆炸剖视交互工作台 : {s4['workbench_3d_html']}")
    print(f"   2. 立创商城一键配单 BOM CSV  : {s4['lcsc_bom_csv']}")
    print(f"   3. 签名回写后可导入工程文件  : {s4['signed_project_path']}")
    print(f"   4. 结构化验收报告 JSON       : {s4['report_json']}")
    print("=" * 72)


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="firstboard",
        description="一板成真 FirstBoard — 从短视频种草到人生第一块 PCB 的硬件复刻启蒙 Agent",
    )
    sub = parser.add_subparsers(dest="cmd")

    sub.add_parser("doctor", help="检查本机环境、模型后端与嘉立创EDA Bridge 状态")

    p_run = sub.add_parser("run", help="运行端到端种草复刻与 3D 分层工作台生成流水线")
    p_run.add_argument("--input", "-i", type=str, default=None, help="B站/公众号/抖音口令/本地视频路径/小白模糊外观描述")
    p_run.add_argument("--project-file", "-p", type=str, default=None, help="直接指定本地 .eprj3 / .epro2 / .epcb2 / JSON 工程文件")
    p_run.add_argument("--signature", "-s", type=str, default="FirstBoard @小林", help="印在丝印层安全区的专属纪念签名")
    p_run.add_argument("--side", choices=["top", "bottom"], default="top", help="优先落签丝印面（默认 top）")
    p_run.add_argument("--hide-decorative", action="store_true", help="隐藏原工程纯装饰性丝印（功能防呆丝印与作者署名始终保护）")
    p_run.add_argument("--pick", type=int, default=0, help="候选开源项目序号（默认 0 自动优选最佳可解析工程）")
    p_run.add_argument("--output-dir", "-o", type=str, default=None, help="输出产物根目录（默认 D:\\AI\\firstboard\\output）")
    p_run.add_argument("--open", action="store_true", help="生成后自动在默认浏览器打开 3D 分层剖视工作台")

    p_web = sub.add_parser("web", help="启动本地 Web 多轮对话式 FirstBoard Agent")
    p_web.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机回环 127.0.0.1）")
    p_web.add_argument("--port", type=int, default=8765, help="监听端口（默认 8765，0 表示自动分配）")
    p_web.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    p_web.add_argument("--allow-remote", action="store_true", help="明确允许绑定非回环地址（公网/局域网使用前请自行加访问控制）")

    args = parser.parse_args(argv)
    if args.cmd == "doctor":
        return run_doctor()
    if args.cmd == "web":
        from src.web_server import run_web_server

        return run_web_server(host=args.host, port=args.port, open_browser=args.open, allow_remote=args.allow_remote)
    if args.cmd == "run":
        rep = run_firstboard_pipeline(
            user_input=args.input,
            project_file=args.project_file,
            signature_text=args.signature,
            preferred_side=args.side,
            keep_decorative=not args.hide_decorative,
            pick_index=args.pick,
            output_dir=args.output_dir,
            open_browser=args.open,
        )
        _print_pipeline_summary(rep)
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
