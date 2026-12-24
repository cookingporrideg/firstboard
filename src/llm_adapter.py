# -*- coding: utf-8 -*-
"""
FirstBoard (一板成真) — 多模型兼容解耦层 (Multi-Model Compatible LLM Adapter)
=============================================================================
设计目标：
1. 任意 OpenAI 兼容大模型即插即用：
   通过环境变量 `FIRSTBOARD_LLM_BASE_URL`、`FIRSTBOARD_LLM_API_KEY`、`FIRSTBOARD_LLM_MODEL`
   配置任意厂商（DeepSeek / 通义千问 DashScope / 智谱 GLM / Kimi / SiliconFlow / OpenAI 等）。
2. 本机本地模型自动探测：
   自动探测 LM Studio (`http://127.0.0.1:1234/v1/models`)、Bionic 本地模型桥
   (`LOCAL_MODEL_API_BASE` / `REKIT_API_BASE`) 或 Ollama (`http://127.0.0.1:11434/v1/models`)，
   回环地址强制直连（绕过系统代理防止 502）。
3. 零配置平滑降级：
   当未配置云端 API Key 且本机未启动本地模型（或网络超时）时，平滑降级到内置的
   「高精度硬件特征词典与多模态外观-玩法规则推理器 (`RuleBasedHardwareReasoner`)」，
   确保零配置开箱 100% 跑通所有真实场景，配置任意大模型后自动获得深度语义理解加成。
"""

from __future__ import annotations

import base64
import json
import mimetypes
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests


@dataclass
class HardwareArchetype:
    """内置硬件种草品类原型：将小白感知的『外观/光效/屏幕/交互』映射到开源硬件标准词。"""

    key: str
    canonical_name: str
    trigger_groups: List[List[str]]  # 命中组越多得分越高（组内任一词命中即算该组命中）
    strong_aliases: List[str]        # 强特征直达词（命中即加高权重）
    search_queries: List[str]        # 精确检索候选词（用于 oshwhub 精确匹配）
    visual_tags: List[str]           # 外观表现与互动玩法检索标签（用于 fallback 按视觉相似推荐）
    visual_traits: List[str]         # 小白可感知的外观/交互特征描述（生成相似点说明）
    core_modules: List[str]          # 推断的核心硬件模块线索


HARDWARE_ARCHETYPES: List[HardwareArchetype] = [
    HardwareArchetype(
        key="holocubic",
        canonical_name="HoloCubic 透明小电视（分光棱镜桌面天气摆件）",
        trigger_groups=[
            ["透明", "水晶", "亚克力方块", "玻璃方块"],
            ["棱镜", "分光", "立方体", "小方块", "小电视", "悬浮画面", "全息"],
            ["太空人", "宇航员", "转圈", "天气", "时钟", "相册", "伪全息"],
        ],
        strong_aliases=["holocubic", "透明小电视", "分光棱镜", "棱镜小电视", "aio固件"],
        search_queries=["HoloCubic", "透明小电视", "桌面小电视 ESP32"],
        visual_tags=["透明小电视", "桌面小电视", "太空人 天气时钟", "桌面摆件 屏幕"],
        visual_traits=["晶莹透明立方体棱镜悬浮成像", "迷你彩屏动态太空人/天气动画", "高颜值桌面迷你数字摆件"],
        core_modules=[
            "ESP32-PICO-D4 / ESP32-S3 Wi-Fi主控",
            "1.3寸 240x240 IPS高清彩屏 (ST7789)",
            "25.4mm 半透半反光学分光棱镜",
            "MPU6050 六轴陀螺仪（倾斜切换画面交互）",
        ],
    ),
    HardwareArchetype(
        key="xiaozhi_ai",
        canonical_name="小智AI 桌面语音互动机器人",
        trigger_groups=[
            ["小智", "语音助手", "ai对话", "语音聊天", "大模型对话", "豆包语音"],
            ["小方块", "小板砖", "桌面机器人", "电子宠物", "眼神", "表情", "屏幕"],
        ],
        strong_aliases=["小智ai", "小方块小智", "moji", "虾哥小智", "ai桌面机器人"],
        search_queries=["小方块小智AI", "小智AI", "小智AI桌面机器人"],
        visual_tags=["小智AI", "桌面机器人 屏幕", "电子宠物", "桌面互动 屏幕"],
        visual_traits=["灵动大眼睛彩屏表情互动", "掌心迷你方块潮玩外观", "随时开口聊天的桌面陪伴宠物"],
        core_modules=[
            "ESP32-S3 神经网络语音主控",
            "1.54寸/1.3寸 240x240 IPS彩屏或圆形屏",
            "数字硅麦 (INMP441/MSM261) + I2S功放与腔体喇叭",
            "3.7V锂电池充放电管理与音量拨轮/按键",
        ],
    ),
    HardwareArchetype(
        key="nixie_clock",
        canonical_name="复古辉光管时钟 / 拟辉光桌面钟",
        trigger_groups=[
            ["辉光", "玻璃管", "世界线", "命运石之门", "暖橙色数字", "真空管"],
            ["时钟", "桌面", "摆件", "发光", "in-14", "in-8", "in8-2", "in-12", "qs30"],
        ],
        strong_aliases=["辉光钟", "辉光管时钟", "拟辉光", "in8-2", "in-14", "in-12", "qs30-1", "nixie"],
        search_queries=["辉光钟", "辉光管时钟", "RGB拟辉光时钟"],
        visual_tags=["辉光钟", "RGB辉光", "桌面时钟 灯光", "桌面摆件 灯光"],
        visual_traits=["赛博复古暖橙色层叠发光数字", "通透玻璃管罩光影氛围", "极客胡桃木/金属桌面时钟摆件"],
        core_modules=[
            "170V高压升压电路 + HV57708/K155ID1辉光驱动（或WS2812+雕刻导光片拟辉光）",
            "苏联IN-8-2 / IN-14 / 国产QS30辉光管",
            "DS3231 高精度RTC实时时钟 / ESP8266联网授时",
            "CNC胡桃木/阳极氧化铝定制外壳",
        ],
    ),
    HardwareArchetype(
        key="electronic_hourglass",
        canonical_name="LED重力感应电子沙漏摆件",
        trigger_groups=[
            ["沙漏", "粒子流落", "光点掉落"],
            ["翻转", "倒过来", "重力", "点阵", "发光", "计时", "摆件"],
        ],
        strong_aliases=["电子沙漏", "led沙漏", "赛博沙漏", "点阵沙漏"],
        search_queries=["电子沙漏", "赛博电子沙漏", "LED电子沙漏"],
        visual_tags=["电子沙漏", "LED点阵 摆件", "桌面摆件 灯光"],
        visual_traits=["翻转即触发流光颗粒逐粒滑落动效", "双联点阵几何发光视觉", "治愈系重力感应桌面互动玩具"],
        core_modules=[
            "双8x8 LED点阵屏 + MAX7219/74HC595驱动",
            "MPU6050陀螺仪或滚珠倾斜重力传感器",
            "STC8/STM32/ESP32 微控制器与锂电池供电",
        ],
    ),
    HardwareArchetype(
        key="maglev_ornament",
        canonical_name="磁悬浮无线发光桌面摆件",
        trigger_groups=[
            ["磁悬浮", "悬浮", "浮在空中", "隔空旋转"],
            ["发光", "月球", "灯泡", "飞碟", "摆件", "无线供电"],
        ],
        strong_aliases=["磁悬浮灯", "磁悬浮摆件", "无线供电磁悬浮", "磁悬浮月球"],
        search_queries=["磁悬浮灯", "磁悬浮", "无线供电磁悬浮"],
        visual_tags=["磁悬浮灯", "无线供电 灯光", "桌面摆件 灯光"],
        visual_traits=["反重力空中悬浮自转奇观", "隔空无线点亮暖光/炫彩灯效", "科幻感拉满的桌面视觉焦点"],
        core_modules=[
            "四角电磁推拉线圈 + 线性霍尔传感器双环PID控制",
            "XKT-510/高频无线供电发射与接收谐振线圈",
            "钕铁硼强磁浮子与无线LED灯珠",
        ],
    ),
    HardwareArchetype(
        key="pickup_spectrum_lamp",
        canonical_name="RGB音乐频谱拾音律动灯",
        trigger_groups=[
            ["拾音", "音乐", "声音", "节奏", "频谱", "律动"],
            ["灯条", "灯柱", "rgb", "彩灯", "跳动", "桌面氛围"],
        ],
        strong_aliases=["拾音灯", "音乐频谱灯", "律动灯", "音频频谱"],
        search_queries=["RGB拾音灯", "音乐频谱灯", "律动灯条"],
        visual_tags=["RGB 律动", "音乐频谱灯", "拾音灯", "桌面摆件 灯光"],
        visual_traits=["随音乐节拍实时跳动的炫彩光柱", "赛博朋克流光溢彩桌面氛围", "高灵敏声控光影互动体验"],
        core_modules=[
            "WS2812B 幻彩可寻址RGB灯珠阵列",
            "硅麦/驻极体麦克风前端放大电路",
            "ESP32/STM32 FFT音频频谱解算主控",
        ],
    ),
    HardwareArchetype(
        key="weather_pixel_clock",
        canonical_name="联网桌面天气时钟 / 像素信息屏",
        trigger_groups=[
            ["天气", "时钟", "粉丝数", "温湿度", "时间"],
            ["点阵", "像素", "桌面", "数码管", "max7219", "esp8266", "awtrix"],
        ],
        strong_aliases=["esp8266天气时钟", "awtrix", "像素时钟", "点阵天气时钟", "桌面天气时钟"],
        search_queries=["esp8266天气时钟", "桌面天气时钟", "Awtrix像素时钟"],
        visual_tags=["天气时钟", "像素时钟", "桌面时钟 屏幕", "RGB 律动"],
        visual_traits=["复古游戏风像素动态图标与时间同屏", "柔和匀光格栅灯效", "实用又吸睛的桌搭信息看板"],
        core_modules=[
            "ESP8266 / ESP32 Wi-Fi联网模组",
            "MAX7219点阵 / WS2812 8x32像素屏 / IPS彩屏",
            "3D打印遮光格栅 + 半透黑亚克力柔光面板",
        ],
    ),
    HardwareArchetype(
        key="eink_calendar",
        canonical_name="墨水屏桌面天气台历 / 单词卡",
        trigger_groups=[
            ["墨水屏", "电子纸", "水墨屏", "e-ink"],
            ["日历", "台历", "天气", "单词", "阅读", "桌面"],
        ],
        strong_aliases=["墨水屏日历", "墨水屏台历", "墨水屏天气", "电子纸日历"],
        search_queries=["墨水屏日历", "墨水屏桌面时钟", "电子纸台历"],
        visual_tags=["墨水屏 桌面", "墨水屏桌面时钟", "桌面时钟 屏幕"],
        visual_traits=["如同真实印刷纸张般的无频闪质感", "断电常显极简黑白红美学", "安静不刺眼的书桌文创摆件"],
        core_modules=[
            "ESP32 超低功耗深度睡眠主控",
            "2.13寸/2.9寸/4.2寸 SPI三色电子墨水屏",
            "FPC升压驱动电路与超薄聚合物锂电池",
        ],
    ),
    HardwareArchetype(
        key="wooden_fish",
        canonical_name="赛博电子木鱼（功德+1解压摆件）",
        trigger_groups=[
            ["木鱼", "功德", "敲击解压"],
            ["电子", "赛博", "+1", "按键", "屏幕"],
        ],
        strong_aliases=["电子木鱼", "赛博木鱼", "功德木鱼"],
        search_queries=["电子木鱼", "赛博电子木鱼"],
        visual_tags=["电子木鱼", "桌面解压 按键", "迷你OLED摆件"],
        visual_traits=["清脆机械按压手感配『功德+1』浮动动画", "掌心迷你发光潮玩挂件", "工位摸鱼解压互动神器"],
        core_modules=[
            "段落感青轴机械开关 + RGB轴灯",
            "0.96寸 SSD1306 OLED显示屏",
            "蜂鸣器/语音芯片 + 迷你单片机",
        ],
    ),
    HardwareArchetype(
        key="macro_knob_pad",
        canonical_name="多媒体旋钮宏键盘 / 客制化小键盘",
        trigger_groups=[
            ["旋钮", "小键盘", "宏键盘", "快捷键", "音量调节"],
            ["机械轴", "rgb", "剪辑", "摸鱼", "客制化"],
        ],
        strong_aliases=["旋钮小键盘", "宏键盘", "单手键盘", "多媒体旋钮", "smartknob", "力反馈旋钮"],
        search_queries=["旋钮小键盘", "客制化小键盘", "FOC力反馈旋钮"],
        visual_tags=["旋钮 键盘 RGB", "音量旋钮 桌面", "RGB 律动"],
        visual_traits=["金属滚花旋钮搭配炫彩RGB键轴底光", "咔哒解压手感与无极旋转交互", "实用效率桌搭外设"],
        core_modules=[
            "CH552G / RP2040 / STM32 USB-HID主控",
            "EC11旋转编码器（或无刷电机FOC力反馈+圆形屏）",
            "凯华热插拔机械轴座 + WS2812底灯",
        ],
    ),
    HardwareArchetype(
        key="pcb_light_painting",
        canonical_name="PCB透光画 / NFC发光名片摆件",
        trigger_groups=[
            ["灯光画", "透光画", "pcb画", "nfc名片", "碰一碰发光"],
            ["发光", "小夜灯", "彩色丝印", "卡片", "摆件"],
        ],
        strong_aliases=["pcb灯光画", "nfc发光名片", "pcb透光画"],
        search_queries=["PCB灯光画", "NFC发光名片", "彩色丝印摆件"],
        visual_tags=["PCB灯光画", "桌面摆件 灯光", "小夜灯 创意"],
        visual_traits=["不开灯是精致插画、开灯秒变层叠剪影夜景", "电路板铜箔透光艺术美学", "零门槛超薄发光桌面装饰"],
        core_modules=[
            "嘉立创双面沉金/彩色丝印镂空透光基材",
            "背部匀光LED灯带 + 触摸调光芯片 (SGL8022W)",
            "Type-C供电或NFC无源能量采集电路",
        ],
    ),
]


# 视觉/交互词素表：即使面对完全陌生的创意描述，也能提取面向小白感知的视觉与玩法标签
VISUAL_DIMENSION_KEYWORDS: Dict[str, Tuple[str, str]] = {
    "透明": ("透明小电视", "晶莹透明亚克力/棱镜通透外观"),
    "棱镜": ("透明小电视", "光学棱镜悬浮成像视觉"),
    "辉光": ("辉光钟", "赛博复古暖橙发光数字管光效"),
    "沙漏": ("电子沙漏", "重力翻转流光粒子滑落动效"),
    "磁悬浮": ("磁悬浮灯", "反重力隔空悬浮发光奇观"),
    "悬浮": ("磁悬浮灯", "科幻悬浮视觉造型"),
    "赛博": ("RGB 律动", "赛博朋克炫彩霓虹桌面氛围"),
    "霓虹": ("RGB 律动", "高饱和霓虹光效氛围"),
    "律动": ("RGB 律动", "随声音/节拍动态跳动光影"),
    "音乐": ("音乐频谱灯", "声光同步律动交互"),
    "屏幕": ("桌面小电视", "迷你高清彩屏动态画面"),
    "太空人": ("桌面小电视", "太空人旋转动态桌面主题"),
    "机器人": ("小智AI", "拟人化桌面萌宠互动形态"),
    "宠物": ("电子宠物", "桌面陪伴表情互动玩法"),
    "墨水屏": ("墨水屏桌面时钟", "极简纸质护眼常显外观"),
    "时钟": ("桌面天气时钟", "高颜值桌面时间光影摆件"),
    "旋钮": ("旋钮 键盘 RGB", "指尖旋转阻尼操控交互"),
    "灯光": ("桌面摆件 灯光", "桌面氛围光影点缀"),
    "摆件": ("桌面摆件 灯光", "精致小巧工位/书桌潮玩摆件"),
}


@dataclass
class LLMConfig:
    """多模型适配器运行时配置。"""

    base_url: str = ""
    api_key: str = ""
    model: str = ""
    timeout_sec: float = 25.0

    @classmethod
    def from_env(cls) -> "LLMConfig":
        return cls(
            base_url=os.environ.get("FIRSTBOARD_LLM_BASE_URL", "").strip(),
            api_key=os.environ.get("FIRSTBOARD_LLM_API_KEY", "").strip(),
            model=os.environ.get("FIRSTBOARD_LLM_MODEL", "").strip(),
            timeout_sec=float(os.environ.get("FIRSTBOARD_LLM_TIMEOUT", "25")),
        )


class RuleBasedHardwareReasoner:
    """
    内置高精度硬件特征词典与多模态规则推理器（零配置离线/兜底引擎）。
    核心原则：
    - 精确词 (`search_queries`) 忠实保留原文高区分度实体与匹配的经典项目名（复合冷门概念不拆散伪造精确命中）；
    - 视觉标签 (`visual_tags`) 严格按小白可感知的『外观造型 / 灯光氛围 / 屏幕动效 / 互动玩法』提取，不按底层电路拓扑推荐！
    """

    @staticmethod
    def _clean_title_phrase(text: str) -> str:
        text = re.sub(r"https?://\S+", " ", text)
        text = re.sub(r"【[^】]{1,12}】", " ", text)
        text = re.sub(r"\[[^\]]{1,12}\]", " ", text)
        return re.sub(r"\s+", " ", text).strip()

    @classmethod
    def infer(
        cls,
        raw_text: str,
        title: str = "",
        tags: Optional[List[str]] = None,
        comments: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        tags = tags or []
        comments = comments or []
        combined = " \n ".join([title, raw_text, " ".join(tags), " ".join(comments)]).strip()
        lowered = combined.lower()

        # 1. 对所有内置硬件原型打分
        scored: List[Tuple[float, HardwareArchetype]] = []
        for arch in HARDWARE_ARCHETYPES:
            score = 0.0
            for alias in arch.strong_aliases:
                if alias.lower() in lowered:
                    score += 6.0
                    if title and alias.lower() in title.lower():
                        score += 3.0
            matched_groups = 0
            for grp in arch.trigger_groups:
                if any(w.lower() in lowered for w in grp):
                    matched_groups += 1
                    score += 2.5
            if matched_groups >= 2:
                score += 3.0  # 多组外观特征共现（如“透明”+“棱镜”+“太空人”）强加分
            if score >= 4.5:
                scored.append((score, arch))

        scored.sort(key=lambda x: x[0], reverse=True)

        # 2. 判断是否属于「多概念跨界融合/幻想冷门描述」（例如同时包含 磁悬浮 + 沙漏 + 辉光 >= 2~3 个互斥物理形态且无明确已知标题）
        distinct_strong_archetypes = [a for s, a in scored if s >= 5.0]
        is_compound_novel = (
            not title
            and len(distinct_strong_archetypes) >= 3
            or (
                not title
                and len(distinct_strong_archetypes) >= 2
                and any(w in lowered for w in ["赛博朋克", "全息科幻", "量子", "反重力", "蒸汽朋克"])
                and len(cls._clean_title_phrase(raw_text)) <= 30
            )
        )

        search_queries: List[str] = []
        visual_tags: List[str] = []
        visual_traits: List[str] = []
        core_modules: List[str] = []
        inferred_name = ""
        confidence = 0.72

        # 提取显式型号/项目词（如 IN8-2辉光钟、esp8266天气时钟、小方块小智AI）
        clean_title = cls._clean_title_phrase(title)
        clean_raw = cls._clean_title_phrase(raw_text)

        if is_compound_novel:
            # 复合冷门/虚构硬件：先用完整原词去 oshwhub 尝试精确搜索（若真有大神做过则命中，否则优雅触发 fallback_mode=True）
            inferred_name = clean_raw
            core_phrase = re.sub(r"(赛博朋克|炫酷|酷炫|自制|桌面|摆件|创意|手工)", "", clean_raw).strip()
            search_queries.append(clean_raw)
            if core_phrase and len(core_phrase) >= 4 and core_phrase not in search_queries:
                search_queries.append(core_phrase)
            # 按视觉外观/互动玩法交错聚合各分量的首要 visual_tags，确保每个视觉维度均匀覆盖
            for round_i in range(2):
                for arch in distinct_strong_archetypes:
                    if round_i < len(arch.visual_tags):
                        vt = arch.visual_tags[round_i]
                        if vt not in visual_tags:
                            visual_tags.append(vt)
            for arch in distinct_strong_archetypes:
                for tr in arch.visual_traits[:1]:
                    if tr not in visual_traits:
                        visual_traits.append(tr)
                for cm in arch.core_modules[:2]:
                    if cm not in core_modules:
                        core_modules.append(cm)
            confidence = 0.65
        elif scored:
            top_score, top_arch = scored[0]
            inferred_name = top_arch.canonical_name
            confidence = min(0.96, 0.70 + top_score * 0.025)

            # 若输入来自带标题的视频/文章，提取标题中的高区分度硬件专有名词放最前
            title_specific = cls._extract_specific_hardware_phrases(clean_title, tags, comments)
            for q in title_specific:
                if q not in search_queries:
                    search_queries.append(q)

            for q in top_arch.search_queries:
                if q not in search_queries:
                    search_queries.append(q)

            for _, arch in scored[:2]:
                for vt in arch.visual_tags:
                    if vt not in visual_tags:
                        visual_tags.append(vt)
                for tr in arch.visual_traits:
                    if tr not in visual_traits:
                        visual_traits.append(tr)
                for cm in arch.core_modules:
                    if cm not in core_modules:
                        core_modules.append(cm)
        else:
            # 未命中预设原型：从标题/标签/外观词素中通用抽取
            title_specific = cls._extract_specific_hardware_phrases(clean_title or clean_raw, tags, comments)
            search_queries.extend(title_specific[:4])
            if not search_queries and clean_raw:
                search_queries.append(clean_raw[:24])
            inferred_name = search_queries[0] if search_queries else "创意开源硬件桌面作品"
            confidence = 0.58

        # 补充通用外观与交互词素（确保 visual_tags 始终丰富且面向小白感官）
        for kw, (v_tag, v_trait) in VISUAL_DIMENSION_KEYWORDS.items():
            if kw in lowered:
                if v_tag not in visual_tags:
                    visual_tags.append(v_tag)
                if v_trait not in visual_traits:
                    visual_traits.append(v_trait)

        if not visual_tags:
            visual_tags = ["桌面摆件 灯光", "桌面小电视", "RGB 律动"]
        if not visual_traits:
            visual_traits = ["高颜值桌面光影/屏幕动态视觉效果", "适合新手复刻的趣味桌面互动硬件"]
        if not core_modules:
            core_modules = ["ESP32/STM32微控制器主控", "Type-C供电与板载交互外设", "定制亚克力/3D打印结构外壳"]

        return {
            "inferred_project_name": inferred_name,
            "search_queries": search_queries[:5],
            "visual_tags": visual_tags[:6],
            "visual_traits": visual_traits[:5],
            "core_modules": core_modules[:6],
            "is_compound_novel": is_compound_novel,
            "confidence": round(confidence, 2),
        }

    @staticmethod
    def _extract_specific_hardware_phrases(
        title: str,
        tags: List[str],
        comments: List[str],
    ) -> List[str]:
        """从真实视频/文章标题与评论中提取具体硬件项目短语（如『小方块小智AI』、『IN8-2辉光钟』、『esp8266天气时钟』）。"""
        phrases: List[str] = []
        if not title:
            return phrases

        # 识别常见具体组合：如 "小方块...小智" -> "小方块小智AI"
        t_low = title.lower()
        if "小方块" in title and "小智" in title:
            phrases.append("小方块小智AI")
        if "小板砖" in title and "小智" in title:
            phrases.append("小板砖小智AI")

        # 提取型号+硬件名词，如 IN8-2辉光钟、ESP8266天气时钟、CH552小键盘、FOC旋钮
        model_hw = re.findall(
            r"([A-Za-z]{2,10}[-_]?\d{1,5}[A-Za-z0-9-]*\s*[\u4e00-\u9fa5]{2,8})",
            title,
        )
        for m in model_hw:
            cleaned = m.strip()
            if len(cleaned) >= 4 and cleaned not in phrases:
                phrases.append(cleaned)

        # 若标题本身简洁（<= 18 字），去掉【diy】/自制等前缀后直接作为候选词
        stripped = re.sub(
            r"^(自制|开源|DIY|diy|手搓|高颜值|超酷|百元|低成本)+[:：\s-]*",
            "",
            title,
        ).strip(" ！!。，,~～")
        if 2 <= len(stripped) <= 18 and stripped not in phrases:
            phrases.append(stripped)

        # 标签中的高信息量专有名词（排除宽泛标签）
        generic_tags = {
            "科技", "科技猎手", "原创", "diy", "手工", "手工diy", "技术宅", "单片机",
            "制作", "创意", "智能家居", "电子", "硬件", "嵌入式", "开源", "100件手工",
            "清华大学", "苏联", "人工智能",
        }
        for tg in tags:
            tg_s = tg.strip()
            if tg_s and tg_s.lower() not in generic_tags and len(tg_s) >= 2:
                if tg_s not in phrases:
                    phrases.append(tg_s)

        return phrases


class LLMAdapter:
    """
    多模型兼容解耦器：
    优先级：
    1) 环境变量显式配置的 OpenAI 兼容接口 (`FIRSTBOARD_LLM_BASE_URL` + `FIRSTBOARD_LLM_MODEL` / `FIRSTBOARD_LLM_API_KEY`)
    2) 自动探测本机运行中的 LM Studio (`127.0.0.1:1234`) / Bionic 本地模型 / Ollama (`127.0.0.1:11434`)
    3) 内置高精度硬件特征词典与多模态规则推理器 (`RuleBasedHardwareReasoner`)
    """

    _local_probe_cache: Optional[Tuple[str, str]] = None
    _local_probe_done: bool = False

    def __init__(self, config: Optional[LLMConfig] = None) -> None:
        self.config = config or LLMConfig.from_env()
        self.active_backend: str = "builtin_hardware_lexicon"
        self._resolved_endpoint: Optional[Tuple[str, str, str]] = None  # (base_url, api_key, model)
        self._resolve_backend()

    @staticmethod
    def _is_loopback(url: str) -> bool:
        return any(h in url for h in ("127.0.0.1", "localhost", "[::1]"))

    def _resolve_backend(self) -> None:
        # 1. 显式环境变量配置
        if self.config.base_url:
            base = self.config.base_url.rstrip("/")
            if not base.endswith("/v1") and "/compatible-mode/" not in base and "/paas/" not in base:
                # 兼容只填了 http://host:port 的写法
                if re.match(r"^https?://[^/]+$", base):
                    base = base + "/v1"
            model = self.config.model or self._probe_first_model(base, self.config.api_key) or "gpt-4o-mini"
            self._resolved_endpoint = (base, self.config.api_key or "EMPTY", model)
            self.active_backend = f"openai_compat:{model}@{base}"
            return

        # 2. 自动探测本机 LM Studio (127.0.0.1:1234) / Bionic 本地模型端口 / Ollama (11434)
        if not LLMAdapter._local_probe_done:
            LLMAdapter._local_probe_done = True
            candidates = []
            for env_key in ("LOCAL_MODEL_API_BASE", "REKIT_API_BASE"):
                val = os.environ.get(env_key, "").strip()
                if val:
                    candidates.append(val.rstrip("/") + ("/v1" if not val.rstrip("/").endswith("/v1") else ""))
            candidates.extend([
                "http://127.0.0.1:1234/v1",
                "http://127.0.0.1:11434/v1",
            ])
            seen = set()
            for base in candidates:
                if base in seen:
                    continue
                seen.add(base)
                model = self._probe_first_model(base, api_key="", timeout=0.6)
                if model:
                    LLMAdapter._local_probe_cache = (base, model)
                    break

        if LLMAdapter._local_probe_cache:
            base, model = LLMAdapter._local_probe_cache
            self._resolved_endpoint = (base, "local-no-key", model)
            self.active_backend = f"local_openai_compat:{model}@{base}"
        else:
            self._resolved_endpoint = None
            self.active_backend = "builtin_hardware_lexicon"

    @classmethod
    def _probe_first_model(cls, base_url: str, api_key: str = "", timeout: float = 1.2) -> Optional[str]:
        url = base_url.rstrip("/") + "/models"
        headers = {"Accept": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        kwargs: Dict[str, Any] = {"headers": headers, "timeout": timeout}
        if cls._is_loopback(url):
            kwargs["proxies"] = {"http": None, "https": None}
        try:
            resp = requests.get(url, **kwargs)
            if resp.status_code != 200:
                return None
            data = resp.json()
            models = [m.get("id", "") for m in (data.get("data") or []) if m.get("id")]
            if not models:
                return None
            chat_models = [m for m in models if "embed" not in m.lower() and "rerank" not in m.lower()]
            for m in chat_models:
                if any(k in m.lower() for k in ("qwen", "deepseek", "glm", "gpt", "claude", "yi", "chat", "instruct")):
                    return m
            return chat_models[0] if chat_models else models[0]
        except Exception:
            return None

    @staticmethod
    def _encode_local_image(path_str: str) -> Optional[str]:
        p = Path(path_str)
        if not p.is_file() or p.stat().st_size > 4 * 1024 * 1024:
            return None
        mime, _ = mimetypes.guess_type(str(p))
        mime = mime or "image/jpeg"
        b64 = base64.b64encode(p.read_bytes()).decode("ascii")
        return f"data:{mime};base64,{b64}"

    def chat_json(
        self,
        system_prompt: str,
        user_prompt: str,
        image_inputs: Optional[List[str]] = None,
    ) -> Optional[Dict[str, Any]]:
        """调用 OpenAI 兼容接口返回结构化 JSON；若未配置或调用失败则返回 None 由内置引擎接管。"""
        if not self._resolved_endpoint:
            return None

        base_url, api_key, model = self._resolved_endpoint
        url = base_url.rstrip("/") + "/chat/completions"
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        if api_key and api_key != "EMPTY":
            headers["Authorization"] = f"Bearer {api_key}"

        # Qwen3 本地推理软关闭超长思维链，加速结构化 JSON 输出
        effective_user = user_prompt
        if self._is_loopback(url) and "qwen3" in model.lower():
            effective_user = "/no_think\n" + user_prompt

        attempts: List[Any] = []
        if image_inputs:
            content_blocks: List[Dict[str, Any]] = [{"type": "text", "text": effective_user}]
            for img in image_inputs[:2]:
                img_url = img if img.startswith(("http://", "https://", "data:")) else self._encode_local_image(img)
                if img_url:
                    content_blocks.append({"type": "image_url", "image_url": {"url": img_url}})
            if len(content_blocks) > 1:
                attempts.append(content_blocks)
        attempts.append(effective_user)  # 纯文本回退（兼容不支持多模态的文本模型）

        kwargs: Dict[str, Any] = {"headers": headers, "timeout": self.config.timeout_sec}
        if self._is_loopback(url):
            kwargs["proxies"] = {"http": None, "https": None}

        for user_content in attempts:
            payload = {
                "model": model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_content},
                ],
                "temperature": 0.2,
                "max_tokens": 900,
            }
            try:
                resp = requests.post(url, json=payload, **kwargs)
                if resp.status_code != 200:
                    continue
                body = resp.json()
                raw_content = (
                    ((body.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
                )
                parsed = self._extract_json_dict(raw_content)
                if parsed:
                    return parsed
            except Exception:
                continue
        return None

    @staticmethod
    def _extract_json_dict(text: str) -> Optional[Dict[str, Any]]:
        if not text:
            return None
        # 剥离推理模型 <think>...</think>
        cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned.strip(), flags=re.I)
        try:
            obj = json.loads(cleaned)
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
        m = re.search(r"\{.*\}", cleaned, flags=re.S)
        if m:
            try:
                obj = json.loads(m.group(0))
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass
        return None

    def infer_hardware_seed(
        self,
        raw_text: str,
        title: str = "",
        tags: Optional[List[str]] = None,
        comments: Optional[List[str]] = None,
        image_inputs: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        融合『OpenAI 兼容大模型（若已配置/本地在线）』与『内置高精度硬件词典』，
        输出标准化的硬件种草推理结果。
        """
        rule_result = RuleBasedHardwareReasoner.infer(
            raw_text=raw_text,
            title=title,
            tags=tags,
            comments=comments,
        )

        if not self._resolved_endpoint:
            rule_result["llm_backend"] = self.active_backend
            return rule_result

        system_prompt = (
            "你是『一板成真 FirstBoard』硬件种草识别专家，帮助完全不懂电子工程的小白从短视频/图文中识别开源硬件项目。\n"
            "请严格输出 JSON 对象，包含以下字段：\n"
            "1. inferred_project_name: 推断的标准开源硬件项目名（如 'HoloCubic 透明小电视'、'小智AI语音桌面机器人'）。\n"
            "2. search_queries: 2~4个用于在立创开源广场(oshwhub.com)精确检索该同款项目的搜索词列表。"
            "注意：如果用户输入是包含多个跨界幻想概念的冷门/虚构作品（如同时要求磁悬浮+沙漏+辉光），search_queries必须保留完整复合词，不要拆成单个普通词！\n"
            "3. visual_tags: 3~5个用于在立创开源广场按『小白能感知的视觉外观、灯光氛围、屏幕动效、互动玩法』检索近似项目的简短搜索标签（严禁按电路拓扑或芯片型号分类，必须按外观与玩法！例如 '透明小电视'、'电子沙漏'、'辉光钟'、'RGB 律动'、'桌面摆件 灯光'）。\n"
            "4. visual_traits: 2~4句描述该作品吸引小白的视觉外观与交互体验特征。\n"
            "5. core_modules: 3~5个推断的核心硬件模块线索（主控、屏幕规格、光学/结构件、传感器等）。\n"
            "6. confidence: 0~1之间的置信度浮点数。"
        )
        user_prompt = (
            f"标题：{title or '（无标题）'}\n"
            f"标签：{', '.join(tags or []) or '（无）'}\n"
            f"置顶/高赞评论摘要：{' | '.join((comments or [])[:4]) or '（无）'}\n"
            f"描述文本：{raw_text}\n"
            "请直接返回 JSON，不要输出多余解释。"
        )

        llm_json = self.chat_json(system_prompt, user_prompt, image_inputs=image_inputs)
        if not llm_json:
            # 平滑降级到内置词典结果
            rule_result["llm_backend"] = f"{self.active_backend}->fallback:builtin_hardware_lexicon"
            return rule_result

        # 融合 LLM 输出与内置硬件词典校验（优势互补，确保检索词在 oshwhub 上高命中）
        def _merge_list(primary: Any, secondary: List[str], max_items: int = 6) -> List[str]:
            out: List[str] = []
            if isinstance(primary, list):
                for x in primary:
                    s = str(x).strip()
                    if s and s not in out:
                        out.append(s)
            for s in secondary:
                if s and s not in out:
                    out.append(s)
            return out[:max_items]

        if rule_result.get("is_compound_novel"):
            # 复合幻想词优先保持复合精确词在前，防止大模型拆词导致误判 100% 同款
            merged_queries = _merge_list(rule_result["search_queries"], llm_json.get("search_queries") or [], 4)
        else:
            merged_queries = _merge_list(llm_json.get("search_queries"), rule_result["search_queries"], 5)

        return {
            "inferred_project_name": str(llm_json.get("inferred_project_name") or rule_result["inferred_project_name"]).strip(),
            "search_queries": merged_queries,
            "visual_tags": _merge_list(llm_json.get("visual_tags"), rule_result["visual_tags"], 6),
            "visual_traits": _merge_list(llm_json.get("visual_traits"), rule_result["visual_traits"], 5),
            "core_modules": _merge_list(llm_json.get("core_modules"), rule_result["core_modules"], 6),
            "is_compound_novel": bool(rule_result.get("is_compound_novel", False)),
            "confidence": float(llm_json.get("confidence") or rule_result["confidence"]),
            "llm_backend": self.active_backend,
        }

    def status_summary(self) -> Dict[str, Any]:
        """返回当前多模型适配器状态，供 UI / 测试检查。"""
        return {
            "active_backend": self.active_backend,
            "is_external_llm": self._resolved_endpoint is not None,
            "configured_base_url": self.config.base_url or None,
            "configured_model": self.config.model or None,
            "resolved_base_url": self._resolved_endpoint[0] if self._resolved_endpoint else None,
            "resolved_model": self._resolved_endpoint[2] if self._resolved_endpoint else None,
            "env_keys_supported": [
                "FIRSTBOARD_LLM_BASE_URL",
                "FIRSTBOARD_LLM_API_KEY",
                "FIRSTBOARD_LLM_MODEL",
            ],
            "builtin_archetype_count": len(HARDWARE_ARCHETYPES),
        }
