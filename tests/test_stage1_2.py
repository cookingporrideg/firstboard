# -*- coding: utf-8 -*-
"""
FirstBoard (一板成真) — 阶段一 & 阶段二 真实联网端到端验收测试
=============================================================================
运行方式：
    D:\\Software\\Miniconda\\python.exe D:\\AI\\firstboard\\tests\\test_stage1_2.py

覆盖真实联网案例：
- Case 0: 多模型兼容解耦层 (`LLMAdapter`) 环境变量与零配置平滑降级验证；
- Case 1: 真实 B站硬件 DIY 视频链接（含无直达链接的语义反推 `BV1Rru4zrER5` 小智AI小方块 + 置顶评论藏链接的 `BV1VP4y1x7A3` IN8-2辉光钟）
          -> 自动经 B站公开 API 提取信息并在 `oshwhub.com` 匹配真实开源工程 + 板外防漏买配件提醒 + 固件附件；
- Case 2: 无项目名的小白纯模糊外观描述（模拟评论区没写名字的视频：『刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，不知道叫啥』）
          -> 准确反推 `HoloCubic / 透明小电视` 并在 `oshwhub.com` 检索到真实开源工程与分光棱镜等板外配件提示；
- Case 3: 冷门/虚构跨界硬件描述（『赛博朋克磁悬浮沙漏辉光摆件』）
          -> 触发 `fallback_mode=True` 异常软兜底，按**视觉外观与互动玩法相似**返回 `oshwhub.com` 上 Top 3 真实可做、高完整度桌面摆件开源项目及相似点说明。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

# 确保控制台 UTF-8 输出不乱码，且可直接从任意工作目录运行
for _stream in (sys.stdout, sys.stderr):
    if hasattr(_stream, "reconfigure"):
        _stream.reconfigure(encoding="utf-8", errors="replace")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from src.ingest import ingest_hardware_seed
from src.llm_adapter import LLMAdapter, LLMConfig
from src.oshwhub import OshwHubClient, fetch_std_document_primitives, search_oshwhub


def _print_project_card(idx: int, proj) -> None:
    print(f"  [{idx}] {proj.name} ({'专业版 Pro' if proj.is_pro else '标准版 Std'})")
    print(f"      链接: {proj.url}")
    print(f"      作者: {proj.author} | 协议: {proj.license} | 浏览: {proj.views} | 点赞: {proj.likes} | 收藏: {proj.stars}")
    print(f"      编辑器直达: {proj.editor_url}")
    print(f"      PCB UUIDs: {proj.pcb_uuids} | 原理图 UUIDs: {proj.schematic_uuids} | BOM元件数: {proj.bom_count}")
    print(f"      新手完整度评分: {proj.completeness_score}/100")
    if proj.similarity_reason:
        print(f"      ★ 外观/玩法相似点: {proj.similarity_reason}")
    print(f"      ★ 板外配件防漏买提醒 ({len(proj.extra_parts)} 项):")
    for ep in proj.extra_parts[:4]:
        print(f"         - [{ep.category}] {ep.name} ({ep.spec_clue}) -> {ep.buying_tip}")
    fw_names = [a.name for a in proj.firmware_Attachments]
    print(f"      ★ 固件/资料附件 ({len(fw_names)} 项): {fw_names[:4]} | 外部代码仓: {proj.external_code_links[:2]}")


def test_case0_llm_adapter_decoupling() -> None:
    print("\n" + "=" * 78)
    print("Case 0: 多模型兼容解耦层 (src/llm_adapter.py) 自检")
    print("=" * 78)
    adapter = LLMAdapter()
    status = adapter.status_summary()
    print("  当前激活推理后端:", status["active_backend"])
    print("  支持环境变量:", status["env_keys_supported"])
    print("  内置硬件特征原型库数量:", status["builtin_archetype_count"])
    assert status["builtin_archetype_count"] >= 10, "内置硬件特征词典数量不足"

    # 验证当配置了一个不可达的自定义 OpenAI 兼容端点时，依然能无报错平滑降级到内置推理器
    bad_cfg = LLMConfig(
        base_url="http://127.0.0.1:59999/v1",
        api_key="sk-test-dummy",
        model="deepseek-chat",
        timeout_sec=0.5,
    )
    fallback_adapter = LLMAdapter(config=bad_cfg)
    res = fallback_adapter.infer_hardware_seed("桌面敲击功德+1的小木鱼屏幕挂件")
    print("  自定义端点离线降级测试 -> 推断项目:", res["inferred_project_name"], "| 后端标记:", res["llm_backend"])
    assert "木鱼" in res["inferred_project_name"]
    print("  [PASS] Case 0 通过！")


def test_case1_real_bilibili_hardware_video(client: OshwHubClient) -> None:
    print("\n" + "=" * 78)
    print("Case 1: 真实 B站硬件 DIY 作品链接 -> 自动提取信息并匹配立创开源广场真实工程")
    print("=" * 78)

    # 1A: 简介无开源链接、纯靠标题+标签+高赞评论语义匹配的小智AI小方块视频
    bili_url_semantic = "https://www.bilibili.com/video/BV1Rru4zrER5"
    seed1 = ingest_hardware_seed(bili_url_semantic)
    print(f"  [1A 语义反推] 输入链接: {bili_url_semantic}")
    print(f"  B站标题: {seed1.extracted_title} (UP主: {seed1.author_name})")
    print(f"  B站标签: {seed1.extracted_tags[:6]}")
    print(f"  高赞评论摘要: {seed1.top_comments[:2]}")
    print(f"  推断项目名: {seed1.inferred_project_name} | 检索词: {seed1.search_queries}")

    assert seed1.source_type == "bilibili"
    assert seed1.extracted_title, "未能从 B站公开 API 获取视频标题"

    res1 = search_oshwhub(seed1, limit=3, client=client)
    assert not res1.fallback_mode, "真实热门B站硬件作品不应误入 fallback_mode"
    assert len(res1.projects) >= 1, "未在 oshwhub.com 匹配到小智AI开源工程"
    top1 = res1.projects[0]
    _print_project_card(1, top1)
    assert "小智" in top1.name
    assert len(top1.extra_parts) >= 1, "未能提取板外防漏买配件提醒"
    assert top1.editor_url.startswith("https://"), "缺少嘉立创EDA编辑器打开链接"

    # 1B: UP主把立创开源广场链接藏在『置顶评论』里的真实辉光钟 DIY 视频
    bili_url_pinned = "https://www.bilibili.com/video/BV1VP4y1x7A3"
    seed1b = ingest_hardware_seed(bili_url_pinned)
    print(f"\n  [1B 置顶评论捕获] 输入链接: {bili_url_pinned}")
    print(f"  B站标题: {seed1b.extracted_title} | 置顶评论发现开源直链: {seed1b.direct_oshwhub_urls}")
    res1b = search_oshwhub(seed1b, limit=2, client=client)
    assert len(res1b.projects) >= 1
    _print_project_card(1, res1b.projects[0])
    assert any("辉光" in ep.name or "外壳" in ep.name for ep in res1b.projects[0].extra_parts), "未识别出辉光管/胡桃木外壳等板外核心件"
    print("  [PASS] Case 1 通过！")


def test_case2_novice_vague_visual_description(client: OshwHubClient) -> None:
    print("\n" + "=" * 78)
    print("Case 2: 无项目名的小白纯模糊外观描述 -> 准确反推项目名并检索开源工程 + 板外配件")
    print("=" * 78)

    vague_desc = "刷到一个桌面透明小方块棱镜屏幕，里面有个太空人转圈显示天气，不知道叫啥"
    seed2 = ingest_hardware_seed(vague_desc)
    print(f"  用户输入: {vague_desc}")
    print(f"  反推标准项目名: {seed2.inferred_project_name}")
    print(f"  生成精确搜索词: {seed2.search_queries}")
    print(f"  视觉/玩法标签: {seed2.visual_tags}")
    print(f"  核心模块线索: {seed2.core_modules}")

    assert any("holocubic" in q.lower() or "透明小电视" in q for q in seed2.search_queries), "未能从外观描述反推出 HoloCubic / 透明小电视"

    res2 = search_oshwhub(seed2, limit=3, client=client)
    assert not res2.fallback_mode, "HoloCubic 透明小电视在立创开源广场应精确命中"
    assert len(res2.projects) >= 1
    for i, p in enumerate(res2.projects[:2], 1):
        _print_project_card(i, p)

    top2 = res2.projects[0]
    assert ("holocubic" in top2.name.lower()) or ("透明" in top2.name) or ("小电视" in top2.name)
    assert len(top2.pcb_uuids) >= 1 or len(top2.all_attachments) >= 1
    assert len(top2.extra_parts) >= 1

    # 额外验证与阶段三的衔接：若命中标准版 PCB UUID，测试免登录拉取底层 PCB 图元 JSON
    if not top2.is_pro and top2.pcb_uuids:
        raw_doc = fetch_std_document_primitives(top2.pcb_uuids[0])
        assert raw_doc is not None and "dataStr" in raw_doc, "标准版 PCB 图元接口拉取失败"
        print(f"  [阶段三衔接验证] 成功免登录拉取 PCB ({top2.pcb_uuids[0]}) 图元 JSON，包含键: {list(raw_doc['dataStr'].keys())[:6]}")

    print("  [PASS] Case 2 通过！")


def test_case3_cold_fictional_visual_fallback(client: OshwHubClient) -> None:
    print("\n" + "=" * 78)
    print("Case 3: 冷门/虚构跨界酷炫硬件描述 -> 触发异常软兜底 (fallback_mode=True) Top 3 视觉近似推荐")
    print("=" * 78)

    fantasy_desc = "赛博朋克磁悬浮沙漏辉光摆件"
    seed3 = ingest_hardware_seed(fantasy_desc)
    print(f"  用户输入: {fantasy_desc}")
    print(f"  复合幻想判定 is_compound_novel: {seed3.is_compound_novel}")
    print(f"  尝试精确检索词: {seed3.search_queries}")
    print(f"  按外观与玩法提取的近似标签 (visual_tags): {seed3.visual_tags}")

    res3 = search_oshwhub(seed3, limit=5, client=client)
    print(f"  fallback_mode: {res3.fallback_mode}")
    print(f"  软兜底提示语: {res3.fallback_notice}")

    assert res3.fallback_mode is True, "虚构跨界硬件描述应当触发 fallback_mode=True 软兜底"
    assert len(res3.projects) == 3, f"视觉近似软兜底应返回 Top 3 项目，实际返回 {len(res3.projects)}"

    for i, p in enumerate(res3.projects, 1):
        _print_project_card(i, p)
        assert p.fallback_mode is True
        assert p.similarity_reason, "近似推荐项目必须附带外观/玩法相似点说明"
        assert p.url.startswith("https://oshwhub.com/")

    print("  [PASS] Case 3 通过！")


def main() -> int:
    print("🚀 启动「一板成真 FirstBoard」阶段一 & 阶段二 真实联网集成测试...")
    client = OshwHubClient(min_interval_sec=0.25)
    test_case0_llm_adapter_decoupling()
    test_case1_real_bilibili_hardware_video(client)
    test_case2_novice_vague_visual_description(client)
    test_case3_cold_fictional_visual_fallback(client)
    print("\n" + "=" * 78)
    print("✅ 全部 4 组（含 3 大真实联网核心场景 + 多模型解耦测试）100% 运行通过！")
    print("=" * 78)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
