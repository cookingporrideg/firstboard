# -*- coding: utf-8 -*-
"""
FirstBoard (一板成真) — 阶段二：立创开源广场真实检索与详情解析 (src/oshwhub.py)
=============================================================================
基于实测探测到的立创开源广场 (`https://oshwhub.com`) 公开接口构建：
1. 项目搜索接口：`GET https://oshwhub.com/api/project`
   参数：`keywords`, `page`, `pageSize`, `type` (`""`|`"views"`|`"like"`|`"collect"`|`"new"`), `origin` (`"all"`|`"pro"`|`"std"`)
2. 工程详情接口：`GET https://oshwhub.com/api/project/{uuid}`
   返回：工程元数据、HTML/Markdown 正文 (`content`)、附件列表 (`attachments`，真实下载源为 `https://image.lceda.cn{src}`)、
   标准版 BOM (`boms`)、标准版原理图/PCB 文档 (`version_documents`)。
3. 专业版板卡与 BOM 接口：`GET https://oshwhub.com/api/project/{uuid}/proImages`
   返回：专业版 `boards`（含 `sch` 原理图 UUID、`pcb` UUID、预览图、以及 `schematic.boms` / `pcb_info.boms`）。
4. 标准版原始图元接口（供阶段三无缝衔接）：`GET https://lceda.cn/api/documents/{doc_uuid}`
   无需登录直出 `dataStr`（含 `canvas`, `shape`, `layers`, `BBox`, `DRCRULE`, `components`）。
5. 编辑器一键打开链接：
   - 专业版 (`origin=="pro"`)：`https://pro.lceda.cn/editor#id={project_uuid}`
     （一键克隆到云端：`https://pro.lceda.cn/editor?cmd=projectSaveAsCloud#id={project_uuid}`）
   - 标准版 (`origin=="std"`)：`https://lceda.cn/editor#project_id={project_uuid}`

核心小白防踩坑增强：
- 自动提取『板外配件防漏买提示 (`extra_parts`)』：结合正文、附件模型与 BOM 接插件线索，精准揪出不在立创商城贴片阻容 BOM 里的屏幕裸屏、分光棱镜、锂电池、3D打印外壳/亚克力面板、喇叭、磁铁、辉光管等。
- 自动提取『固件与源码附件 (`firmware_attachments` / `firmware_Attachments`)』：汇总附件包中的 `.bin`/`.hex`/`固件`/`源码`/`上位机` 及正文中的 GitHub/Gitee/网盘地址。
- 搜不到 100% 同款时自动开启『同视觉外观 / 同互动玩法近似项目 Top 3 推荐 (`fallback_mode=True`)』：按小白能感知的外观/光效/屏幕/交互标签检索，优选资料完整度最高的新手友好开源项目并说明外观相似点。
"""

from __future__ import annotations

import html
import json
import re
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterator, List, Optional, Tuple
from urllib.parse import urlsplit

import requests
from bs4 import BeautifulSoup

from .ingest import HardwareSeed

OSHWHUB_BASE = "https://oshwhub.com"
LCEDA_IMAGE_CDN = "https://image.lceda.cn"
DEFAULT_COVER = "https://static.oshwhub.com/web-assets/oshwhub/images/default.png"

OSHWHUB_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://oshwhub.com/search",
}


def _normalize_cdn_url(url: str) -> str:
    if not url:
        return ""
    u = url.strip()
    if u.startswith("//"):
        return "https:" + u
    if u.startswith("/"):
        return LCEDA_IMAGE_CDN + u
    if u.startswith("http://"):
        return "https://" + u[len("http://"):]
    return u


def _html_to_plain_text(content: str) -> str:
    if not content:
        return ""
    if "<" in content and ">" in content:
        soup = BeautifulSoup(content, "html.parser")
        # 保留超链接 URL 以便提取 GitHub/Gitee/网盘地址
        extra_links = [
            a.get("href", "")
            for a in soup.find_all("a", href=True)
            if a.get("href", "").startswith("http")
        ]
        txt = soup.get_text("\n", strip=True)
        if extra_links:
            txt += "\n" + "\n".join(extra_links)
        return txt
    return content


@dataclass
class OshwDocumentRef:
    """工程内包含的原理图或 PCB 文档引用。"""

    doc_type: str          # "pcb" | "schematic" | "panel"
    uuid: str
    title: str
    editor_url: str
    thumb_url: str = ""
    raw_api_url: str = ""  # 标准版可直接拉取图元 JSON 的接口地址

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class OshwAttachment:
    """开源项目附件（固件、源码、3D外壳 STL、面板文件、说明书等）。"""

    name: str
    ext: str
    download_url: str
    size_bytes: int = 0
    download_count: int = 0
    category: str = "other"  # "firmware" | "shell_3d" | "bom_gerber" | "doc" | "other"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ExtraPartHint:
    """板外配件防漏买提示条目（不在标准贴片阻容 BOM 里的关键外购/定制件）。"""

    name: str
    category: str          # 显示模块 | 光学/外壳结构 | 电池与供电 | 电声/执行器 | 紧固与接插件 | 特色核心件
    spec_clue: str         # 从正文/附件/BOM 提取到的规格线索
    buying_tip: str        # 给小白的防漏买采购建议

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class QQGroupContact:
    """开源项目页面明确提供的 QQ 群邀请链接或群号。"""

    label: str = "项目 QQ 交流群"
    url: str = ""
    number: str = ""
    source: str = "立创开源广场项目页"

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class OshwProject:
    """立创开源广场真实项目解析结果。"""

    project_uuid: str
    name: str
    url: str
    cover_url: str
    author: str
    author_username: str
    license: str
    views: int
    likes: int
    stars: int
    forks: int = 0
    comments_count: int = 0
    is_pro: bool = False                 # True=嘉立创EDA专业版(pro), False=标准版(std)
    eda_origin: str = "std"              # "pro" | "std"
    introduction: str = ""
    editor_url: str = ""                 # 在编辑器中打开链接
    clone_editor_url: str = ""           # 专业版一键另存云端工程链接
    pcb_uuids: List[str] = field(default_factory=list)
    schematic_uuids: List[str] = field(default_factory=list)
    documents: List[OshwDocumentRef] = field(default_factory=list)
    bom_count: int = 0
    bom_preview: List[Dict[str, Any]] = field(default_factory=list)
    extra_parts: List[ExtraPartHint] = field(default_factory=list)
    firmware_attachments: List[OshwAttachment] = field(default_factory=list)
    all_attachments: List[OshwAttachment] = field(default_factory=list)
    external_code_links: List[str] = field(default_factory=list)
    reproduction_cost_cny: Optional[float] = None
    completeness_score: float = 0.0
    fallback_mode: bool = False
    similarity_reason: str = ""
    qq_groups: List[QQGroupContact] = field(default_factory=list)

    @property
    def title(self) -> str:
        return self.name

    @property
    def firmware_Attachments(self) -> List[OshwAttachment]:
        """兼容驼峰属性名 `firmware_Attachments`。"""
        return self.firmware_attachments

    def to_dict(self) -> Dict[str, Any]:
        d = asdict(self)
        d["firmware_Attachments"] = [a.to_dict() for a in self.firmware_attachments]
        return d


@dataclass
class OshwSearchResult:
    """
    `search_oshwhub` 返回结构：
    既支持直接读取 `.fallback_mode`、`.projects`、`.matched_query`，
    也实现了 `__iter__` / `__len__` / `__getitem__`，方便下游直接遍历项目列表！
    """

    projects: List[OshwProject] = field(default_factory=list)
    fallback_mode: bool = False
    matched_query: str = ""
    tried_queries: List[str] = field(default_factory=list)
    fallback_notice: str = ""

    def __iter__(self) -> Iterator[OshwProject]:
        return iter(self.projects)

    def __len__(self) -> int:
        return len(self.projects)

    def __getitem__(self, idx: int) -> OshwProject:
        return self.projects[idx]

    def __bool__(self) -> bool:
        return bool(self.projects)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "fallback_mode": self.fallback_mode,
            "matched_query": self.matched_query,
            "tried_queries": self.tried_queries,
            "fallback_notice": self.fallback_notice,
            "total_returned": len(self.projects),
            "projects": [p.to_dict() for p in self.projects],
        }


# =============================================================================
# 板外配件防漏买检测规则库（非标外购件 + 外壳模型 + BOM 座子反推裸件）
# =============================================================================

OFF_BOARD_PART_RULES: List[Tuple[str, str, re.Pattern[str], str]] = [
    (
        "IPS/TFT 彩色液晶屏幕模块",
        "显示模块",
        re.compile(
            r"(\d\.\d{1,2}\s*[寸英寸]+\s*(?:IPS|TFT|LCD|液晶|彩屏|圆形屏)?|(?:ST7789|ST7735|GC9A01|ILI9341)[^\n，。；,;]{0,18}|240\s*[*xX×]\s*240\s*(?:IPS|屏幕|液晶)?)",
            re.I,
        ),
        "屏幕裸屏/模块通常不在嘉立创SMT贴片BOM中，请核对尺寸、分辨率、驱动芯片型号及排线针数（如焊接式 vs 插接FPC）单独网购。",
    ),
    (
        "OLED 显示屏模块",
        "显示模块",
        re.compile(r"(\d\.\d{1,2}\s*[寸英寸]+\s*OLED|SSD1306|SH1106|OLED\s*(?:屏幕|显示屏|模块|裸屏))", re.I),
        "0.91/0.96/1.3寸 OLED 屏多为 4Pin(I2C) 或 7Pin(SPI) 成品小板/裸屏，注意核对引脚线序（GND与VCC顺序！）单独购买。",
    ),
    (
        "电子墨水屏 (E-Ink) 裸屏",
        "显示模块",
        re.compile(r"(\d\.\d{1,2}\s*[寸英寸]*\s*(?:三色|黑白)?墨水屏|电子纸裸屏|E-?ink\s*屏)", re.I),
        "墨水屏裸屏不在贴片BOM内，采购时务必核对寸数、FPC 24P排线型号与黑白/三色刷新驱动版本。",
    ),
    (
        "光学分光棱镜（半透半反立方体棱镜）",
        "光学/外壳结构",
        re.compile(r"(分光棱镜|半透半反(?:棱镜)?|合色棱镜|光学棱镜|\d{2}(?:\.\d)?\s*mm\s*棱镜|HoloCubic|透明小电视)", re.I),
        "透明小电视/伪全息摆件核心光学件（常见 25.4x25.4x25.4mm 1:1 半透半反分光棱镜，注意买『分光棱镜』而非普通合色棱镜）。",
    ),
    (
        "复古辉光管（苏联/国产高压数字管）",
        "特色核心件",
        re.compile(r"(IN-?\d{1,2}(?:-\d)?\s*辉光管?|QS30(?:-\d)?|QS18|辉光管)", re.I),
        "辉光管属于停产古董电真空器件，不在立创商城常规BOM中，需在闲鱼/淘宝按具体管型（如 IN-8-2 / IN-14 / QS30）单独配齐。",
    ),
    (
        "3.7V 聚合物锂电池 / 18650 电池",
        "电池与供电",
        re.compile(r"(\d{5,6}\s*(?:锂电池|软包电池|电池)|3\.7V\s*(?:锂电池|聚合物电池)|18650\s*电池|锂电池\s*\d+\s*mAh)", re.I),
        "电池属于禁运/非贴片物料，不会包含在立创商城元件BOM里；请按外壳仓位尺寸（如 602030 / 402030 软包锂电）及插头正负极线序另购。",
    ),
    (
        "扬声器 / 腔体喇叭",
        "电声/执行器",
        re.compile(r"(腔体喇叭|\d{4}\s*喇叭|[48]\s*[欧Ω]\s*\d+(?:\.\d+)?\s*W\s*(?:喇叭|扬声器)|小喇叭|扬声器)", re.I),
        "AI语音/音乐项目所需的腔体喇叭（如 2014 / 1510 / 8Ω 1W~2W 腔体扬声器）需按外壳预留槽位单独购买。",
    ),
    (
        "3D打印外壳 / 亚克力面板 / CNC外壳",
        "光学/外壳结构",
        re.compile(r"(3D\s*打印(?:外壳|结构|件)?|亚克力(?:外壳|面板|板|罩)|胡桃木(?:外壳|底座)?|CNC\s*(?:外壳|加工))", re.I),
        "外壳结构件不在电路板BOM中！可下载项目附件中的 .stl/.step 模型提交『嘉立创三维猴 3D打印』或『嘉立创FA面板定制』。",
    ),
    (
        "钕铁硼强磁铁",
        "紧固与接插件",
        re.compile(r"(强磁铁?|钕铁硼|磁铁\s*[DdΦφ]?\d+\s*[*xX×]\s*\d+|磁吸底座)", re.I),
        "磁吸外壳或磁悬浮项目常用的圆形钕铁硼磁铁需按直径×厚度规格单独网购，安装时注意N/S磁极方向。",
    ),
    (
        "M2/M3 螺丝、铜柱与螺母紧固件",
        "紧固与接插件",
        re.compile(r"(M[1234](?:\.\d)?\s*[*xX×]?\s*\d*\s*(?:螺丝|铜柱|螺母|热熔螺母)|滚花螺母|六角铜柱)", re.I),
        "双层板叠放或外壳固定所需的 M2/M3 螺丝、铜柱、热熔滚花螺母包建议备一盒通用规格套装。",
    ),
    (
        "排针 / 排母 / 弹簧顶针 (Pogo Pin)",
        "紧固与接插件",
        re.compile(r"(排针|排母|Pogo\s*Pin|弹簧顶针|FPC\s*延长线)", re.I),
        "上下板对插用的 2.54mm/1.27mm 排针排母或磁吸弹簧针，焊接前请核对高度防止顶住外壳。",
    ),
    (
        "机械键盘轴体与键帽 / 旋钮帽",
        "紧固与接插件",
        re.compile(r"(机械轴|矮轴|青轴|红轴|键帽|EC11\s*旋钮帽|铝合金旋钮帽)", re.I),
        "PCB BOM 里通常只有『热插拔轴座』和『EC11编码器本体』，上面的机械轴体、个性键帽和金属旋钮帽需另外购买！",
    ),
]


def _classify_attachment(name: str, ext: str) -> str:
    low = f"{name}.{ext}".lower()
    if any(
        k in low
        for k in (
            ".stl", ".step", ".stp", ".3mf", ".obj", ".sldprt", ".sldasm", ".iges", ".igs",
            ".dxf", ".dwg", ".epan", "外壳", "结构", "3d", "打印", "面板", "亚克力",
        )
    ):
        return "shell_3d"
    if any(k in low for k in (".bin", ".hex", ".uf2", ".elf", ".ino", ".epro", ".epro2", "固件", "源码", "代码", "程序", "上位机", "firmware", "flash", "烧录", "资料包")):
        return "firmware"
    if any(k in low for k in ("gerber", "bom", "坐标")):
        return "bom_gerber"
    if any(k in low for k in (".pdf", ".doc", ".md", "说明", "教程", "流程图", "指南", "壁纸")):
        return "doc"
    if ext.lower() in {"zip", "7z", "rar"}:
        # 开源硬件项目的综合压缩包大多含固件/外壳/说明
        return "firmware"
    return "other"


def _extract_external_code_links(plain_text: str) -> List[str]:
    if not plain_text:
        return []
    patterns = [
        r"https?://github\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",
        r"https?://gitee\.com/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+",
        r"https?://pan\.baidu\.com/s/[A-Za-z0-9_-]+",
        r"https?://pan\.quark\.cn/s/[A-Za-z0-9_-]+",
        r"https?://www\.123pan\.com/s/[A-Za-z0-9_-]+",
    ]
    found: List[str] = []
    for pat in patterns:
        for m in re.findall(pat, plain_text):
            u = m.rstrip(").,;，。；]")
            if u not in found:
                found.append(u)
    return found[:8]


def _extract_qq_group_contacts(plain_text: str) -> List[QQGroupContact]:
    """只提取项目页真实给出的 QQ 群链接/群号；绝不按群号伪造邀请链接。"""
    if not plain_text:
        return []
    plain_text = html.unescape(plain_text)
    contacts: List[QQGroupContact] = []
    seen_urls = set()
    seen_numbers = set()
    url_pattern = re.compile(r"https?://(?:qm|jq|qun)\.qq\.com/[^\s<>\"'，。；】）]+", re.I)
    number_pattern = re.compile(
        r"(?:QQ\s*(?:交流群|群)|Q\s*群|交流群|群号)\s*(?:号|号码)?\s*(?:为|是)?\s*[:：#＃]?\s*([1-9][0-9]{4,11})(?![0-9])",
        re.I,
    )

    for match in url_pattern.finditer(plain_text):
        url = match.group(0).rstrip(").,;，。；]")
        if url.startswith("http://"):
            url = "https://" + url[len("http://"):]
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if host not in {"qm.qq.com", "jq.qq.com", "qun.qq.com"}:
            continue
        if host == "qm.qq.com" and not (parts.path.startswith("/q/") or parts.path == "/cgi-bin/qm/qr"):
            continue
        if host == "jq.qq.com" and "k=" not in parts.query:
            continue
        if url in seen_urls:
            continue
        seen_urls.add(url)
        line_start = plain_text.rfind("\n", 0, match.start()) + 1
        context = plain_text[line_start:match.start()]
        number_matches = list(number_pattern.finditer(context))
        number = number_matches[-1].group(1) if number_matches else ""
        if number:
            seen_numbers.add(number)
        contacts.append(QQGroupContact(url=url, number=number))

    for match in number_pattern.finditer(plain_text):
        number = match.group(1)
        if number not in seen_numbers:
            seen_numbers.add(number)
            contacts.append(QQGroupContact(number=number))
    return contacts[:4]


def _extract_extra_parts(
    plain_text: str,
    attachments: List[OshwAttachment],
    bom_rows: List[Dict[str, Any]],
) -> List[ExtraPartHint]:
    """融合『正文硬件描述 + 附件3D外壳模型 + BOM座子反推』生成防漏买清单。"""
    hints: List[ExtraPartHint] = []
    seen_names = set()

    # 1. 正文规则扫描
    for part_name, category, pattern, tip in OFF_BOARD_PART_RULES:
        m = pattern.search(plain_text)
        if m and part_name not in seen_names:
            seen_names.add(part_name)
            clue = re.sub(r"\s+", " ", m.group(0)).strip()
            hints.append(
                ExtraPartHint(
                    name=part_name,
                    category=category,
                    spec_clue=f"正文提及：{clue}",
                    buying_tip=tip,
                )
            )

    # 2. 附件中的 3D外壳 (.stl/.step/.3mf/外壳包) 或立创面板文件 (.epan)
    shell_atts = [a.name for a in attachments if a.category == "shell_3d"]
    if shell_atts and "3D打印外壳 / 亚克力面板 / CNC外壳" not in seen_names:
        seen_names.add("3D打印外壳 / 亚克力面板 / CNC外壳")
        hints.append(
            ExtraPartHint(
                name="3D打印外壳 / 定制面板结构件",
                category="光学/外壳结构",
                spec_clue=f"项目附件含结构文件：{', '.join(shell_atts[:3])}",
                buying_tip="可直接下载附件中的外壳/面板文件，通过『嘉立创三维猴3D打印』或『嘉立创面板定制』一站式打样。",
            )
        )

    # 3. BOM 座子反推板外裸件（例如 BOM 里有 FPC 屏幕排线座，但正文没写明；或有电池座/轴座）
    bom_blob = " ".join(
        f"{r.get('name', '')} {r.get('footprint', '')}" for r in bom_rows
    ).lower()
    if ("fpc" in bom_blob) and not any("屏幕" in n or "墨水屏" in n for n in seen_names):
        hints.append(
            ExtraPartHint(
                name="FPC排线接口对应的显示屏裸屏",
                category="显示模块",
                spec_clue="BOM 含板载 FPC 排线连接座",
                buying_tip="BOM 仅包含焊在板上的 FPC 插座，对应的液晶屏/墨水屏裸屏需按工程说明单独采购。",
            )
        )
    if any(k in bom_blob for k in ("ph2.0", "sh1.0", "gh1.25", "bat", "电池座", "tp4056", "lth7")) and not any(
        "电池" in n for n in seen_names
    ):
        hints.append(
            ExtraPartHint(
                name="3.7V 锂电池（带匹配插头）",
                category="电池与供电",
                spec_clue="BOM 含锂电充电芯片/电池接口座",
                buying_tip="电路板自带锂电充放电电路，如需脱离 USB 线桌面无线摆放，请另购匹配插头尺寸的 3.7V 锂电池。",
            )
        )

    # 4. 保底提醒：Type-C 数据线（支持数据传输，非纯充电线，用于首次烧录固件）
    if not hints:
        hints.append(
            ExtraPartHint(
                name="支持数据传输的 USB 数据线 / 烧录器",
                category="电池与供电",
                spec_clue="首次刷写开源固件必备",
                buying_tip="请准备带 D+/D- 数据线的 Type-C 线（部分充电宝附赠短线仅能充电无法被电脑识别串口烧录）。",
            )
        )

    return hints


class OshwHubClient:
    """立创开源广场礼貌限速 HTTP 客户端。"""

    def __init__(self, min_interval_sec: float = 0.25, timeout_sec: float = 12.0) -> None:
        self.min_interval_sec = min_interval_sec
        self.timeout_sec = timeout_sec
        self._last_req_ts = 0.0
        self.session = requests.Session()
        self.session.headers.update(OSHWHUB_HEADERS)

    def _throttle(self) -> None:
        elapsed = time.time() - self._last_req_ts
        if elapsed < self.min_interval_sec:
            time.sleep(self.min_interval_sec - elapsed)
        self._last_req_ts = time.time()

    def _get_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        for attempt in range(2):
            self._throttle()
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout_sec)
                if resp.status_code == 200:
                    return resp.json()
            except Exception:
                if attempt == 1:
                    raise
                time.sleep(0.5)
        return {}

    def search_raw(
        self,
        keywords: str,
        page: int = 1,
        page_size: int = 8,
        sort_type: str = "",
        origin: str = "all",
    ) -> Tuple[int, List[Dict[str, Any]]]:
        """调用 `GET https://oshwhub.com/api/project` 搜索公开开源工程。"""
        data = self._get_json(
            f"{OSHWHUB_BASE}/api/project",
            params={
                "page": page,
                "pageSize": page_size,
                "type": sort_type,
                "origin": origin,
                "projectTag": "",
                "keywords": keywords,
            },
        )
        result = data.get("result") or {}
        return int(result.get("total") or 0), list(result.get("lists") or [])

    def resolve_uuid_from_url(self, project_url: str) -> Optional[str]:
        """将 `https://oshwhub.com/{owner}/{slug}` 解析为工程 `uuid`。"""
        m = re.search(r"oshwhub\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)", project_url)
        if not m:
            return None
        slug_path = m.group(1).strip("/")
        self._throttle()
        try:
            resp = self.session.get(
                f"{OSHWHUB_BASE}/{slug_path}",
                headers={**OSHWHUB_HEADERS, "Accept": "text/html,application/xhtml+xml,*/*"},
                timeout=self.timeout_sec,
            )
            if resp.status_code == 200:
                m_id = re.search(r"(?:projectid|&quot;projectid&quot;)\s*[:=]\s*(?:&quot;|\")([0-9a-f]{32})", resp.text)
                if m_id:
                    return m_id.group(1)
        except Exception:
            pass
        # 回退：按 slug 末段搜索匹配 path
        slug_tail = slug_path.split("/")[-1]
        _, items = self.search_raw(slug_tail, page_size=5)
        for it in items:
            if (it.get("path") or "").lower() == slug_path.lower():
                return it.get("uuid")
        return None

    def fetch_project_detail(self, project_uuid: str) -> Optional[OshwProject]:
        """获取工程完整详情（自动兼容嘉立创EDA专业版 `proImages` 与标准版 `version_documents`/`boms`）。"""
        data = self._get_json(f"{OSHWHUB_BASE}/api/project/{project_uuid}")
        res = data.get("result")
        if not isinstance(res, dict) or not res.get("uuid"):
            return None

        uid = str(res["uuid"])
        origin = str(res.get("origin") or "std").lower()
        is_pro = origin == "pro"
        path = str(res.get("path") or "").strip("/")
        url = f"{OSHWHUB_BASE}/{path}" if path else f"{OSHWHUB_BASE}/project/{uid}"
        cover_url = _normalize_cdn_url(res.get("thumb") or "") or DEFAULT_COVER

        owner = res.get("owner") or res.get("creator") or {}
        author = str(owner.get("nickname") or owner.get("username") or "开源创客")
        author_username = str(owner.get("username") or "")
        license_name = str(res.get("license") or "未声明协议")

        cnt = res.get("count") or {}
        views = int(cnt.get("views") or 0)
        likes = int(cnt.get("like") or 0)
        stars = int(cnt.get("star") or 0)
        forks = int(cnt.get("fork") or 0)
        comments_count = int(res.get("comments_count") or 0)

        editor_url = (
            f"https://pro.lceda.cn/editor#id={uid}"
            if is_pro
            else f"https://lceda.cn/editor#project_id={uid}"
        )
        clone_editor_url = (
            f"https://pro.lceda.cn/editor?cmd=projectSaveAsCloud#id={uid}"
            if is_pro
            else editor_url
        )

        # 解析原理图 / PCB UUID 与 BOM
        documents: List[OshwDocumentRef] = []
        pcb_uuids: List[str] = []
        sch_uuids: List[str] = []
        bom_rows: List[Dict[str, Any]] = []

        if is_pro:
            pi_data = self._get_json(f"{OSHWHUB_BASE}/api/project/{uid}/proImages")
            pi_res = pi_data.get("result") or {}
            for board in pi_res.get("boards") or []:
                sch_obj = board.get("schematic") or {}
                for doc in sch_obj.get("documents") or []:
                    d_uid = str(doc.get("uuid") or "")
                    if d_uid:
                        sch_uuids.append(d_uid)
                        documents.append(
                            OshwDocumentRef(
                                doc_type="schematic",
                                uuid=d_uid,
                                title=str(doc.get("display_title") or sch_obj.get("display_name") or "Schematic"),
                                editor_url=f"https://pro.lceda.cn/editor#id={uid},tab=*{d_uid}",
                                thumb_url=_normalize_cdn_url(doc.get("thumb") or ""),
                            )
                        )
                pcb_info = board.get("pcb_info") or {}
                p_uid = str(pcb_info.get("uuid") or board.get("pcb") or "")
                if p_uid:
                    pcb_uuids.append(p_uid)
                    documents.append(
                        OshwDocumentRef(
                            doc_type="pcb",
                            uuid=p_uid,
                            title=str(pcb_info.get("display_title") or board.get("name") or "PCB"),
                            editor_url=f"https://pro.lceda.cn/editor#id={uid},tab=*{p_uid}",
                            thumb_url=_normalize_cdn_url(pcb_info.get("thumb") or ""),
                        )
                    )
                if not bom_rows:
                    bom_holder = sch_obj.get("boms") or pcb_info.get("boms")
                    if isinstance(bom_holder, dict) and bom_holder.get("boms"):
                        try:
                            raw_pro_bom = json.loads(bom_holder["boms"])
                            if isinstance(raw_pro_bom, list):
                                for r in raw_pro_bom:
                                    if isinstance(r, dict):
                                        bom_rows.append({
                                            "name": str(r.get("Name") or r.get("Value") or ""),
                                            "designator": str(r.get("Designator") or ""),
                                            "footprint": str(r.get("Footprint") or ""),
                                            "quantity": r.get("Quantity", 1),
                                            "lcsc_part": str(r.get("Supplier Part") or r.get("Manufacturer Part") or ""),
                                        })
                        except Exception:
                            pass
            for op in pi_res.get("out_pcbs") or []:
                p_uid = str(op.get("uuid") or "")
                if p_uid and p_uid not in pcb_uuids:
                    pcb_uuids.append(p_uid)
                    documents.append(
                        OshwDocumentRef(
                            doc_type="pcb",
                            uuid=p_uid,
                            title=str(op.get("display_title") or op.get("display_name") or "PCB"),
                            editor_url=f"https://pro.lceda.cn/editor#id={uid},tab=*{p_uid}",
                            thumb_url=_normalize_cdn_url(op.get("thumb") or ""),
                        )
                    )
            for osch in pi_res.get("out_schematics") or []:
                for doc in osch.get("documents") or []:
                    d_uid = str(doc.get("uuid") or "")
                    if d_uid and d_uid not in sch_uuids:
                        sch_uuids.append(d_uid)
                        documents.append(
                            OshwDocumentRef(
                                doc_type="schematic",
                                uuid=d_uid,
                                title=str(doc.get("display_title") or osch.get("display_name") or "Schematic"),
                                editor_url=f"https://pro.lceda.cn/editor#id={uid},tab=*{d_uid}",
                                thumb_url=_normalize_cdn_url(doc.get("thumb") or ""),
                            )
                        )
        else:
            # 标准版 (std)：直接从 version_documents 与 boms 读取
            for vdoc in res.get("version_documents") or []:
                d_uid = str(vdoc.get("uuid") or "")
                if not d_uid:
                    continue
                is_pcb = int(vdoc.get("docType") or 0) == 3
                dtype = "pcb" if is_pcb else "schematic"
                if is_pcb:
                    pcb_uuids.append(d_uid)
                else:
                    sch_uuids.append(d_uid)
                documents.append(
                    OshwDocumentRef(
                        doc_type=dtype,
                        uuid=d_uid,
                        title=str(vdoc.get("title") or dtype.upper()),
                        editor_url=f"https://lceda.cn/editor#id={d_uid}",
                        thumb_url=_normalize_cdn_url(vdoc.get("thumb") or ""),
                        raw_api_url=f"https://lceda.cn/api/documents/{d_uid}",
                    )
                )
            raw_boms = res.get("boms")
            if raw_boms:
                try:
                    parsed = json.loads(raw_boms) if isinstance(raw_boms, str) else raw_boms
                    if isinstance(parsed, list) and len(parsed) > 1:
                        for row in parsed[1:]:
                            if isinstance(row, list) and len(row) >= 4:
                                custom = row[4] if len(row) > 4 and isinstance(row[4], dict) else {}
                                bom_rows.append({
                                    "name": str(row[0] or ""),
                                    "quantity": row[1],
                                    "footprint": str(row[2] or ""),
                                    "designator": str(row[3] or ""),
                                    "lcsc_part": str(custom.get("BOM_Supplier Part") or ""),
                                })
                except Exception:
                    pass

        # 解析附件列表
        all_attachments: List[OshwAttachment] = []
        firmware_attachments: List[OshwAttachment] = []
        for att in res.get("attachments") or []:
            a_name = str(att.get("name") or "").strip()
            a_ext = str(att.get("ext") or "").strip().lstrip(".")
            a_src = str(att.get("src") or "").strip()
            if not a_name or not a_src:
                continue
            dl_url = _normalize_cdn_url(a_src)
            cat = _classify_attachment(a_name, a_ext)
            obj = OshwAttachment(
                name=a_name,
                ext=a_ext,
                download_url=dl_url,
                size_bytes=int(att.get("size") or 0),
                download_count=int(att.get("download_count") or 0),
                category=cat,
            )
            all_attachments.append(obj)
            if cat in {"firmware", "doc"}:
                firmware_attachments.append(obj)

        # 解析正文文本、外部开源代码仓链接、板外防漏买配件
        intro = str(res.get("introduction") or "").strip()
        raw_content = str(res.get("content") or "")
        plain_body = _html_to_plain_text(raw_content)
        full_plain = f"{res.get('name', '')}\n{intro}\n{plain_body}"

        external_links = _extract_external_code_links(full_plain)
        qq_groups = _extract_qq_group_contacts(full_plain)
        extra_parts = _extract_extra_parts(full_plain, all_attachments, bom_rows)

        rep_cost_obj = res.get("reproduction_cost")
        rep_cost: Optional[float] = None
        if isinstance(rep_cost_obj, dict) and rep_cost_obj.get("total_cost"):
            try:
                rep_cost = float(rep_cost_obj["total_cost"])
            except Exception:
                pass

        completeness = self._compute_completeness_score(
            has_pcb=bool(pcb_uuids) or any(a.ext.lower() in {"epro", "epro2"} for a in all_attachments),
            has_sch=bool(sch_uuids) or any(a.ext.lower() in {"epro", "epro2"} for a in all_attachments),
            bom_count=len(bom_rows),
            has_firmware=bool(firmware_attachments or external_links),
            doc_len=len(plain_body),
            views=views,
            likes=likes,
            stars=stars,
            high_quality=bool(res.get("high_quality")),
        )

        return OshwProject(
            project_uuid=uid,
            name=str(res.get("name") or "").strip(),
            url=url,
            cover_url=cover_url,
            author=author,
            author_username=author_username,
            license=license_name,
            views=views,
            likes=likes,
            stars=stars,
            forks=forks,
            comments_count=comments_count,
            is_pro=is_pro,
            eda_origin=origin,
            introduction=intro[:300] or plain_body[:200],
            editor_url=editor_url,
            clone_editor_url=clone_editor_url,
            pcb_uuids=pcb_uuids,
            schematic_uuids=sch_uuids,
            documents=documents,
            bom_count=len(bom_rows),
            bom_preview=bom_rows[:15],
            extra_parts=extra_parts,
            firmware_attachments=firmware_attachments,
            all_attachments=all_attachments,
            external_code_links=external_links,
            qq_groups=qq_groups,
            reproduction_cost_cny=rep_cost,
            completeness_score=completeness,
        )

    @staticmethod
    def _compute_completeness_score(
        has_pcb: bool,
        has_sch: bool,
        bom_count: int,
        has_firmware: bool,
        doc_len: int,
        views: int,
        likes: int,
        stars: int,
        high_quality: bool,
    ) -> float:
        """评估开源项目对新手小白的『资料完整度与可复刻友好度』(0~100)。"""
        score = 0.0
        if has_pcb:
            score += 24.0
        if has_sch:
            score += 14.0
        if bom_count > 0:
            score += 16.0
        if has_firmware:
            score += 18.0
        if doc_len >= 500:
            score += 12.0
        elif doc_len >= 150:
            score += 6.0
        if high_quality:
            score += 5.0
        pop = min(11.0, (views / 4000.0) + (stars / 40.0) + (likes / 30.0))
        score += pop
        return round(min(100.0, score), 1)


def fetch_std_document_primitives(doc_uuid: str, timeout: float = 10.0) -> Optional[Dict[str, Any]]:
    """
    （供阶段三直接复用）无需登录拉取嘉立创EDA标准版原理图/PCB 的完整底层图元 JSON (`dataStr`)。
    包含：`head`, `canvas`, `shape`, `layers`, `objects`, `BBox`, `DRCRULE`, `components`。
    """
    resp = requests.get(
        f"https://lceda.cn/api/documents/{doc_uuid}",
        headers=OSHWHUB_HEADERS,
        timeout=timeout,
    )
    if resp.status_code != 200:
        return None
    body = resp.json()
    if body.get("success") and isinstance(body.get("result"), dict):
        return body["result"]
    return None


def fetch_oshwhub_project(project_uuid_or_url: str, client: Optional[OshwHubClient] = None) -> Optional[OshwProject]:
    """按工程 UUID 或 `https://oshwhub.com/{user}/{slug}` 链接直接拉取解析后的 `OshwProject`。"""
    cli = client or OshwHubClient()
    target = project_uuid_or_url.strip()
    if "oshwhub.com/" in target:
        resolved = cli.resolve_uuid_from_url(target)
        if not resolved:
            return None
        target = resolved
    return cli.fetch_project_detail(target)


def _is_strong_exact_match(query: str, item_name: str, item_intro: str) -> bool:
    """校验搜索结果是否真正命中精确项目词，防止擦边噪声把冷门复合词误判为 100% 同款。"""
    q_clean = re.sub(r"[\s_\-【】()（）\"'“”]+", "", query).lower()
    target = re.sub(r"[\s_\-【】()（）\"'“”]+", "", f"{item_name} {item_intro}").lower()
    if not q_clean:
        return False
    if q_clean in target:
        return True
    # 提取查询词中的核心英文词与中文二字词块，要求至少 65% 命中
    en_tokens = re.findall(r"[a-z0-9]{3,}", query.lower())
    zh_str = "".join(re.findall(r"[\u4e00-\u9fa5]+", query))
    zh_bigrams = [zh_str[i:i + 2] for i in range(0, max(0, len(zh_str) - 1))]
    tokens = en_tokens + zh_bigrams
    if not tokens:
        return True
    hit = sum(1 for t in tokens if t in target)
    return (hit / len(tokens)) >= 0.65


def _build_visual_similarity_reason(
    proj: OshwProject,
    matched_tag: str,
    seed: HardwareSeed,
) -> str:
    """面向零基础小白生成『为什么推荐这款外观/玩法近似项目』的直观说明。"""
    tag_trait_map = {
        "磁悬浮": "反重力空中悬浮旋转与隔空点亮奇观",
        "沙漏": "重力翻转触发流光粒子逐粒滑落动效",
        "辉光": "赛博复古暖橙色玻璃管层叠发光数字氛围",
        "透明": "晶莹透明立方体棱镜悬浮成像效果",
        "小电视": "迷你高清彩屏动态桌面主题画面",
        "律动": "随音乐节拍实时跳动的赛博炫彩光影",
        "小智": "灵动彩屏表情与桌面语音陪伴互动",
        "墨水屏": "极简纸感护眼常显书桌美学",
        "灯光": "高颜值桌面光影氛围点缀",
    }
    trait_hint = ""
    for k, desc in tag_trait_map.items():
        if k in matched_tag:
            trait_hint = desc
            break
    if not trait_hint:
        trait_hint = seed.visual_traits[0] if seed.visual_traits else "酷炫桌面光影与互动体验"

    completeness_badges: List[str] = []
    if proj.pcb_uuids:
        completeness_badges.append("含可直接打样PCB")
    if proj.bom_count > 0:
        completeness_badges.append(f"含{proj.bom_count}项BOM清单")
    if proj.firmware_attachments or proj.external_code_links:
        completeness_badges.append("附带固件/源码资料")
    badge_str = "、".join(completeness_badges) if completeness_badges else "开源图文说明齐全"

    return (
        f"外观/玩法近似点：命中视觉体验标签【{matched_tag}】（还原你想要的『{trait_hint}』桌面感官体验）；"
        f"新手友好度 {proj.completeness_score} 分（{badge_str}，累计 {proj.views} 次浏览 / {proj.stars} 收藏）。"
    )


def search_oshwhub(
    seed: HardwareSeed,
    limit: int = 5,
    client: Optional[OshwHubClient] = None,
) -> OshwSearchResult:
    """
    阶段二核心入口：
    1. 优先解析 `seed.direct_oshwhub_urls`（UP主简介/置顶评论直达开源链接）与 `seed.search_queries` 精确检索；
    2. 对命中的真实立创开源广场工程拉取详情，提取 PCB/原理图 UUID、编辑器链接、板外防漏买配件与固件附件；
    3. 当精确词无 100% 强匹配（如冷门/虚构跨界硬件描述）时，自动切换 `fallback_mode=True`，
       按 `seed.visual_tags`（外观视觉效果与互动玩法标签）检索并优选资料完整度最高的 Top 3 新手友好项目！
    """
    cli = client or OshwHubClient()
    tried_queries: List[str] = []
    exact_candidates: List[OshwProject] = []
    seen_uuids: set[str] = set()
    matched_query = ""

    # Step 1A: 若种草源（如UP主置顶评论/公众号正文）直接给出了立创开源广场工程 URL，优先直取！
    for d_url in seed.direct_oshwhub_urls[:2]:
        tried_queries.append(f"direct_url:{d_url}")
        uid = cli.resolve_uuid_from_url(d_url)
        if uid and uid not in seen_uuids:
            proj = cli.fetch_project_detail(uid)
            if proj:
                seen_uuids.add(uid)
                exact_candidates.append(proj)
                matched_query = matched_query or d_url

    # Step 1B: 按推断的标准项目候选词精确检索
    if len(exact_candidates) < limit:
        for q in seed.search_queries:
            q_s = q.strip()
            if not q_s:
                continue
            tried_queries.append(q_s)
            total, raw_items = cli.search_raw(q_s, page=1, page_size=min(8, max(5, limit * 2)), sort_type="")
            if total == 0 or not raw_items:
                continue

            # 若是复合冷门幻想词，必须严格通过强相关校验才算精确命中
            strong_raw = [
                it for it in raw_items
                if _is_strong_exact_match(q_s, str(it.get("name") or ""), str(it.get("introduction") or ""))
            ]
            if seed.is_compound_novel and not strong_raw:
                continue
            usable_raw = strong_raw if strong_raw else (raw_items if not seed.is_compound_novel else [])
            if not usable_raw:
                continue

            for it in usable_raw[: max(3, limit)]:
                uid = str(it.get("uuid") or "")
                if not uid or uid in seen_uuids:
                    continue
                proj = cli.fetch_project_detail(uid)
                if proj:
                    seen_uuids.add(uid)
                    exact_candidates.append(proj)
                    if not matched_query:
                        matched_query = q_s
                if len(exact_candidates) >= limit:
                    break

            if len(exact_candidates) >= min(3, limit):
                break

    # 若精确检索成功命中，按『新手完整度 + 社区热度』微调排序后返回
    if exact_candidates:
        # 保留直达链接在最前，其余按完整度排序
        direct_count = min(len(seed.direct_oshwhub_urls), len(exact_candidates))
        head = exact_candidates[:direct_count]
        tail = sorted(
            exact_candidates[direct_count:],
            key=lambda p: (p.completeness_score, p.stars, p.views),
            reverse=True,
        )
        final_projects = (head + tail)[:limit]
        return OshwSearchResult(
            projects=final_projects,
            fallback_mode=False,
            matched_query=matched_query,
            tried_queries=tried_queries,
            fallback_notice="",
        )

    # =========================================================================
    # Step 2: 搜不到 100% 同款 -> 启动「同视觉外观 / 同互动玩法近似项目 Top 3 推荐」
    # =========================================================================
    fallback_top_k = min(3, max(1, limit)) if limit < 3 else 3
    visual_tags = list(dict.fromkeys(seed.visual_tags or ["桌面摆件 灯光", "透明小电视", "RGB 律动"]))

    tag_buckets: List[Tuple[str, List[OshwProject]]] = []
    for v_tag in visual_tags[:5]:
        tried_queries.append(f"visual_tag:{v_tag}")
        _, raw_items = cli.search_raw(v_tag, page=1, page_size=5, sort_type="views")
        if not raw_items:
            _, raw_items = cli.search_raw(v_tag, page=1, page_size=5, sort_type="")
        bucket: List[OshwProject] = []
        # 过滤掉纯驱动小模块/转接板，优先保留完整桌面成品作品
        filtered_raw = [
            it for it in raw_items
            if not any(bad in str(it.get("name") or "") for bad in ("测试板", "转接板", "最小系统", "封装库"))
        ] or raw_items

        for it in filtered_raw[:2]:
            uid = str(it.get("uuid") or "")
            if not uid or uid in seen_uuids:
                continue
            proj = cli.fetch_project_detail(uid)
            if not proj:
                continue
            # 优先选择有 PCB 或完整工程附件的新手可做项目
            seen_uuids.add(uid)
            proj.fallback_mode = True
            proj.similarity_reason = _build_visual_similarity_reason(proj, v_tag, seed)
            bucket.append(proj)
        if bucket:
            bucket.sort(key=lambda p: (p.completeness_score, p.stars, p.views), reverse=True)
            tag_buckets.append((v_tag, bucket))

    # 跨视觉维度轮询挑选 Top 3（确保既有各视觉亮点代表作，又兼顾最高资料完整度）
    selected: List[OshwProject] = []
    round_idx = 0
    while len(selected) < fallback_top_k and tag_buckets:
        added_in_round = False
        for _, b_list in tag_buckets:
            if round_idx < len(b_list):
                selected.append(b_list[round_idx])
                added_in_round = True
                if len(selected) >= fallback_top_k:
                    break
        if not added_in_round:
            break
        round_idx += 1

    selected.sort(key=lambda p: p.completeness_score, reverse=True)
    matched_vtags = " / ".join(t for t, _ in tag_buckets[:3])
    notice = (
        f"立创开源广场暂未找到与『{seed.inferred_project_name}』100% 完全同款的现成工程；"
        f"已按小白可感知的视觉外观与互动玩法（{matched_vtags}）为你精选 Top {len(selected)} 款高完整度近似开源作品！"
    )
    return OshwSearchResult(
        projects=selected[:fallback_top_k],
        fallback_mode=True,
        matched_query=matched_vtags,
        tried_queries=tried_queries,
        fallback_notice=notice,
    )
