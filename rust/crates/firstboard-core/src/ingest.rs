use crate::models::{Discovery, HardwareSeed};
use crate::oshwhub::{discover_with_client, OshwHubClient};
use anyhow::{anyhow, Context, Result};
use regex::Regex;
use reqwest::blocking::Client;
use reqwest::header::{
    HeaderMap, HeaderValue, ACCEPT, ACCEPT_LANGUAGE, CONTENT_TYPE, REFERER, USER_AGENT,
};
use scraper::{Html, Selector};
use serde_json::{json, Value};
use std::env;
use std::path::Path;
use std::time::Duration;

const BROWSER_UA: &str = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36";

#[derive(Debug, Clone)]
struct HardwareArchetype {
    canonical_name: &'static str,
    trigger_groups: &'static [&'static [&'static str]],
    strong_aliases: &'static [&'static str],
    search_queries: &'static [&'static str],
    visual_tags: &'static [&'static str],
    visual_traits: &'static [&'static str],
    core_modules: &'static [&'static str],
}

const HOLOCUBIC_GROUPS: &[&[&str]] = &[
    &["透明", "水晶", "亚克力方块", "玻璃方块"],
    &[
        "棱镜",
        "分光",
        "立方体",
        "小方块",
        "小电视",
        "悬浮画面",
        "全息",
    ],
    &["太空人", "宇航员", "转圈", "天气", "时钟", "相册", "伪全息"],
];
const XIAOZHI_GROUPS: &[&[&str]] = &[
    &[
        "小智",
        "语音助手",
        "ai对话",
        "语音聊天",
        "大模型对话",
        "豆包语音",
    ],
    &[
        "小方块",
        "小板砖",
        "桌面机器人",
        "电子宠物",
        "眼神",
        "表情",
        "屏幕",
    ],
];
const NIXIE_GROUPS: &[&[&str]] = &[
    &[
        "辉光",
        "玻璃管",
        "世界线",
        "命运石之门",
        "暖橙色数字",
        "真空管",
    ],
    &[
        "时钟", "桌面", "摆件", "发光", "in-14", "in-8", "in8-2", "in-12", "qs30",
    ],
];
const HOURGLASS_GROUPS: &[&[&str]] = &[
    &["沙漏", "粒子流落", "光点掉落"],
    &["翻转", "倒过来", "重力", "点阵", "发光", "计时", "摆件"],
];
const MAGLEV_GROUPS: &[&[&str]] = &[
    &["磁悬浮", "悬浮", "浮在空中", "隔空旋转"],
    &["发光", "月球", "灯泡", "飞碟", "摆件", "无线供电"],
];
const PICKUP_GROUPS: &[&[&str]] = &[
    &["拾音", "音乐", "声音", "节奏", "频谱", "律动"],
    &["灯条", "灯柱", "rgb", "彩灯", "跳动", "桌面氛围"],
];
const WEATHER_GROUPS: &[&[&str]] = &[
    &["天气", "时钟", "粉丝数", "温湿度", "时间"],
    &[
        "点阵",
        "像素",
        "桌面",
        "数码管",
        "max7219",
        "esp8266",
        "awtrix",
    ],
];
const EINK_GROUPS: &[&[&str]] = &[
    &["墨水屏", "电子纸", "水墨屏", "e-ink"],
    &["日历", "台历", "天气", "单词", "阅读", "桌面"],
];
const WOODEN_FISH_GROUPS: &[&[&str]] = &[
    &["木鱼", "功德", "敲击解压"],
    &["电子", "赛博", "+1", "按键", "屏幕"],
];
const MACRO_GROUPS: &[&[&str]] = &[
    &["旋钮", "小键盘", "宏键盘", "快捷键", "音量调节"],
    &["机械轴", "rgb", "剪辑", "摸鱼", "客制化"],
];
const PCB_PAINTING_GROUPS: &[&[&str]] = &[
    &["灯光画", "透光画", "pcb画", "nfc名片", "碰一碰发光"],
    &["发光", "小夜灯", "彩色丝印", "卡片", "摆件"],
];

const ARCHETYPES: &[HardwareArchetype] = &[
    HardwareArchetype {
        canonical_name: "HoloCubic 透明小电视（分光棱镜桌面天气摆件）",
        trigger_groups: HOLOCUBIC_GROUPS,
        strong_aliases: &[
            "holocubic",
            "透明小电视",
            "分光棱镜",
            "棱镜小电视",
            "aio固件",
        ],
        search_queries: &["HoloCubic", "透明小电视", "桌面小电视 ESP32"],
        visual_tags: &[
            "透明小电视",
            "桌面小电视",
            "太空人 天气时钟",
            "桌面摆件 屏幕",
        ],
        visual_traits: &[
            "晶莹透明立方体棱镜悬浮成像",
            "迷你彩屏动态太空人/天气动画",
            "高颜值桌面迷你数字摆件",
        ],
        core_modules: &[
            "ESP32-PICO-D4 / ESP32-S3 Wi-Fi主控",
            "1.3寸 240x240 IPS高清彩屏 (ST7789)",
            "25.4mm 半透半反光学分光棱镜",
            "MPU6050 六轴陀螺仪（倾斜切换画面交互）",
        ],
    },
    HardwareArchetype {
        canonical_name: "小智AI 桌面语音互动机器人",
        trigger_groups: XIAOZHI_GROUPS,
        strong_aliases: &["小智ai", "小方块小智", "moji", "虾哥小智", "ai桌面机器人"],
        search_queries: &["小方块小智AI", "小智AI", "小智AI桌面机器人"],
        visual_tags: &["小智AI", "桌面机器人 屏幕", "电子宠物", "桌面互动 屏幕"],
        visual_traits: &[
            "灵动大眼睛彩屏表情互动",
            "掌心迷你方块潮玩外观",
            "随时开口聊天的桌面陪伴宠物",
        ],
        core_modules: &[
            "ESP32-S3 神经网络语音主控",
            "1.54寸/1.3寸 240x240 IPS彩屏或圆形屏",
            "数字硅麦 (INMP441/MSM261) + I2S功放与腔体喇叭",
            "3.7V锂电池充放电管理与音量拨轮/按键",
        ],
    },
    HardwareArchetype {
        canonical_name: "复古辉光管时钟 / 拟辉光桌面钟",
        trigger_groups: NIXIE_GROUPS,
        strong_aliases: &[
            "辉光钟",
            "辉光管时钟",
            "拟辉光",
            "in8-2",
            "in-14",
            "in-12",
            "qs30-1",
            "nixie",
        ],
        search_queries: &["辉光钟", "辉光管时钟", "RGB拟辉光时钟"],
        visual_tags: &["辉光钟", "RGB辉光", "桌面时钟 灯光", "桌面摆件 灯光"],
        visual_traits: &[
            "赛博复古暖橙色层叠发光数字",
            "通透玻璃管罩光影氛围",
            "极客胡桃木/金属桌面时钟摆件",
        ],
        core_modules: &[
            "170V高压升压电路 + HV57708/K155ID1辉光驱动（或WS2812+雕刻导光片拟辉光）",
            "苏联IN-8-2 / IN-14 / 国产QS30辉光管",
            "DS3231 高精度RTC实时时钟 / ESP8266联网授时",
            "CNC胡桃木/阳极氧化铝定制外壳",
        ],
    },
    HardwareArchetype {
        canonical_name: "LED重力感应电子沙漏摆件",
        trigger_groups: HOURGLASS_GROUPS,
        strong_aliases: &["电子沙漏", "led沙漏", "赛博沙漏", "点阵沙漏"],
        search_queries: &["电子沙漏", "赛博电子沙漏", "LED电子沙漏"],
        visual_tags: &["电子沙漏", "LED点阵 摆件", "桌面摆件 灯光"],
        visual_traits: &[
            "翻转即触发流光颗粒逐粒滑落动效",
            "双联点阵几何发光视觉",
            "治愈系重力感应桌面互动玩具",
        ],
        core_modules: &[
            "双8x8 LED点阵屏 + MAX7219/74HC595驱动",
            "MPU6050陀螺仪或滚珠倾斜重力传感器",
            "STC8/STM32/ESP32 微控制器与锂电池供电",
        ],
    },
    HardwareArchetype {
        canonical_name: "磁悬浮无线发光桌面摆件",
        trigger_groups: MAGLEV_GROUPS,
        strong_aliases: &["磁悬浮灯", "磁悬浮摆件", "无线供电磁悬浮", "磁悬浮月球"],
        search_queries: &["磁悬浮灯", "磁悬浮", "无线供电磁悬浮"],
        visual_tags: &["磁悬浮灯", "无线供电 灯光", "桌面摆件 灯光"],
        visual_traits: &[
            "反重力空中悬浮自转奇观",
            "隔空无线点亮暖光/炫彩灯效",
            "科幻感拉满的桌面视觉焦点",
        ],
        core_modules: &[
            "四角电磁推拉线圈 + 线性霍尔传感器双环PID控制",
            "XKT-510/高频无线供电发射与接收谐振线圈",
            "钕铁硼强磁浮子与无线LED灯珠",
        ],
    },
    HardwareArchetype {
        canonical_name: "RGB音乐频谱拾音律动灯",
        trigger_groups: PICKUP_GROUPS,
        strong_aliases: &["拾音灯", "音乐频谱灯", "律动灯", "音频频谱"],
        search_queries: &["RGB拾音灯", "音乐频谱灯", "律动灯条"],
        visual_tags: &["RGB 律动", "音乐频谱灯", "拾音灯", "桌面摆件 灯光"],
        visual_traits: &[
            "随音乐节拍实时跳动的炫彩光柱",
            "赛博朋克流光溢彩桌面氛围",
            "高灵敏声控光影互动体验",
        ],
        core_modules: &[
            "WS2812B 幻彩可寻址RGB灯珠阵列",
            "硅麦/驻极体麦克风前端放大电路",
            "ESP32/STM32 FFT音频频谱解算主控",
        ],
    },
    HardwareArchetype {
        canonical_name: "联网桌面天气时钟 / 像素信息屏",
        trigger_groups: WEATHER_GROUPS,
        strong_aliases: &[
            "esp8266天气时钟",
            "awtrix",
            "像素时钟",
            "点阵天气时钟",
            "桌面天气时钟",
        ],
        search_queries: &["esp8266天气时钟", "桌面天气时钟", "Awtrix像素时钟"],
        visual_tags: &["天气时钟", "像素时钟", "桌面时钟 屏幕", "RGB 律动"],
        visual_traits: &[
            "复古游戏风像素动态图标与时间同屏",
            "柔和匀光格栅灯效",
            "实用又吸睛的桌搭信息看板",
        ],
        core_modules: &[
            "ESP8266 / ESP32 Wi-Fi联网模组",
            "MAX7219点阵 / WS2812 8x32像素屏 / IPS彩屏",
            "3D打印遮光格栅 + 半透黑亚克力柔光面板",
        ],
    },
    HardwareArchetype {
        canonical_name: "墨水屏桌面天气台历 / 单词卡",
        trigger_groups: EINK_GROUPS,
        strong_aliases: &["墨水屏日历", "墨水屏台历", "墨水屏天气", "电子纸日历"],
        search_queries: &["墨水屏日历", "墨水屏桌面时钟", "电子纸台历"],
        visual_tags: &["墨水屏 桌面", "墨水屏桌面时钟", "桌面时钟 屏幕"],
        visual_traits: &[
            "如同真实印刷纸张般的无频闪质感",
            "断电常显极简黑白红美学",
            "安静不刺眼的书桌文创摆件",
        ],
        core_modules: &[
            "ESP32 超低功耗深度睡眠主控",
            "2.13寸/2.9寸/4.2寸 SPI三色电子墨水屏",
            "FPC升压驱动电路与超薄聚合物锂电池",
        ],
    },
    HardwareArchetype {
        canonical_name: "赛博电子木鱼（功德+1解压摆件）",
        trigger_groups: WOODEN_FISH_GROUPS,
        strong_aliases: &["电子木鱼", "赛博木鱼", "功德木鱼"],
        search_queries: &["电子木鱼", "赛博电子木鱼"],
        visual_tags: &["电子木鱼", "桌面解压 按键", "迷你OLED摆件"],
        visual_traits: &[
            "清脆机械按压手感配『功德+1』浮动动画",
            "掌心迷你发光潮玩挂件",
            "工位摸鱼解压互动神器",
        ],
        core_modules: &[
            "段落感青轴机械开关 + RGB轴灯",
            "0.96寸 SSD1306 OLED显示屏",
            "蜂鸣器/语音芯片 + 迷你单片机",
        ],
    },
    HardwareArchetype {
        canonical_name: "多媒体旋钮宏键盘 / 客制化小键盘",
        trigger_groups: MACRO_GROUPS,
        strong_aliases: &[
            "旋钮小键盘",
            "宏键盘",
            "单手键盘",
            "多媒体旋钮",
            "smartknob",
            "力反馈旋钮",
        ],
        search_queries: &["旋钮小键盘", "客制化小键盘", "FOC力反馈旋钮"],
        visual_tags: &["旋钮 键盘 RGB", "音量旋钮 桌面", "RGB 律动"],
        visual_traits: &[
            "金属滚花旋钮搭配炫彩RGB键轴底光",
            "咔哒解压手感与无极旋转交互",
            "实用效率桌搭外设",
        ],
        core_modules: &[
            "CH552G / RP2040 / STM32 USB-HID主控",
            "EC11旋转编码器（或无刷电机FOC力反馈+圆形屏）",
            "凯华热插拔机械轴座 + WS2812底灯",
        ],
    },
    HardwareArchetype {
        canonical_name: "PCB透光画 / NFC发光名片摆件",
        trigger_groups: PCB_PAINTING_GROUPS,
        strong_aliases: &["pcb灯光画", "nfc发光名片", "pcb透光画"],
        search_queries: &["PCB灯光画", "NFC发光名片", "彩色丝印摆件"],
        visual_tags: &["PCB灯光画", "桌面摆件 灯光", "小夜灯 创意"],
        visual_traits: &[
            "不开灯是精致插画、开灯秒变层叠剪影夜景",
            "电路板铜箔透光艺术美学",
            "零门槛超薄发光桌面装饰",
        ],
        core_modules: &[
            "嘉立创双面沉金/彩色丝印镂空透光基材",
            "背部匀光LED灯带 + 触摸调光芯片 (SGL8022W)",
            "Type-C供电或NFC无源能量采集电路",
        ],
    },
];

const VISUAL_DIMENSIONS: &[(&str, &str, &str)] = &[
    ("透明", "透明小电视", "晶莹透明亚克力/棱镜通透外观"),
    ("棱镜", "透明小电视", "光学棱镜悬浮成像视觉"),
    ("辉光", "辉光钟", "赛博复古暖橙发光数字管光效"),
    ("沙漏", "电子沙漏", "重力翻转流光粒子滑落动效"),
    ("磁悬浮", "磁悬浮灯", "反重力隔空悬浮发光奇观"),
    ("悬浮", "磁悬浮灯", "科幻悬浮视觉造型"),
    ("赛博", "RGB 律动", "赛博朋克炫彩霓虹桌面氛围"),
    ("霓虹", "RGB 律动", "高饱和霓虹光效氛围"),
    ("律动", "RGB 律动", "随声音/节拍动态跳动光影"),
    ("音乐", "音乐频谱灯", "声光同步律动交互"),
    ("屏幕", "桌面小电视", "迷你高清彩屏动态画面"),
    ("太空人", "桌面小电视", "太空人旋转动态桌面主题"),
    ("机器人", "小智AI", "拟人化桌面萌宠互动形态"),
    ("宠物", "电子宠物", "桌面陪伴表情互动玩法"),
    ("墨水屏", "墨水屏桌面时钟", "极简纸质护眼常显外观"),
    ("时钟", "桌面天气时钟", "高颜值桌面时间光影摆件"),
    ("旋钮", "旋钮 键盘 RGB", "指尖旋转阻尼操控交互"),
    ("灯光", "桌面摆件 灯光", "桌面氛围光影点缀"),
    ("摆件", "桌面摆件 灯光", "精致小巧工位/书桌潮玩摆件"),
];

#[derive(Debug, Clone, Default)]
struct RuleInference {
    inferred_project_name: String,
    search_queries: Vec<String>,
    visual_tags: Vec<String>,
    visual_traits: Vec<String>,
    core_modules: Vec<String>,
    is_compound_novel: bool,
    confidence: f32,
}

#[derive(Debug, Clone)]
struct LlmConfig {
    base_url: String,
    api_key: String,
    model: String,
    timeout: Duration,
}

impl LlmConfig {
    fn from_env() -> Self {
        let base_url = env::var("FIRSTBOARD_LLM_BASE_URL")
            .unwrap_or_default()
            .trim()
            .trim_end_matches('/')
            .to_owned();
        let base_url = if !base_url.is_empty()
            && !base_url.ends_with("/v1")
            && !base_url.contains("/compatible-mode/")
            && !base_url.contains("/paas/")
            && Regex::new(r"^https?://[^/]+$")
                .expect("constant base URL regex")
                .is_match(&base_url)
        {
            format!("{base_url}/v1")
        } else {
            base_url
        };
        let timeout = env::var("FIRSTBOARD_LLM_TIMEOUT")
            .ok()
            .and_then(|value| value.parse::<f64>().ok())
            .filter(|seconds| seconds.is_finite() && *seconds > 0.0)
            .unwrap_or(25.0);
        Self {
            base_url,
            api_key: env::var("FIRSTBOARD_LLM_API_KEY")
                .unwrap_or_default()
                .trim()
                .to_owned(),
            model: env::var("FIRSTBOARD_LLM_MODEL")
                .unwrap_or_default()
                .trim()
                .to_owned(),
            timeout: Duration::from_secs_f64(timeout),
        }
    }

    fn enabled(&self) -> bool {
        !self.base_url.is_empty()
    }

    fn backend_name(&self) -> String {
        let model = if self.model.is_empty() {
            "gpt-4o-mini"
        } else {
            &self.model
        };
        format!("openai_compat:{model}@{}", self.base_url)
    }
}

#[derive(Debug, Default)]
struct SourceContext {
    source_type: String,
    title: String,
    author: String,
    description: String,
    tags: Vec<String>,
    comments: Vec<String>,
    covers: Vec<String>,
}

/// Ingest a Bilibili URL, WeChat article, Douyin share caption, existing local
/// video path, or plain visual description. Network and LLM failures are
/// represented in the returned text/backend marker rather than hidden.
pub fn ingest_hardware_seed(user_input: &str) -> Result<HardwareSeed> {
    ingest_internal(user_input, true)
}

/// Pure offline text inference entry point. It performs no source fetching and
/// never reads LLM environment variables, making rule tests deterministic.
pub fn infer_text_with_builtin_rules(user_input: &str) -> Result<HardwareSeed> {
    let raw = user_input.trim();
    if raw.is_empty() {
        return Err(anyhow!("user_input 不能为空"));
    }
    let context = SourceContext {
        source_type: "text".into(),
        description: raw.to_owned(),
        ..SourceContext::default()
    };
    Ok(finalize_seed(
        raw,
        context,
        &LlmConfig {
            base_url: String::new(),
            api_key: String::new(),
            model: String::new(),
            timeout: Duration::from_secs(1),
        },
    ))
}

/// Run stage one and stage two with the default result limit (five exact
/// candidates, or up to three visual fallback candidates).
pub fn discover_firstboard_candidates(user_input: &str) -> Result<Discovery> {
    discover_firstboard_candidates_with_limit(user_input, 5)
}

pub fn discover_firstboard_candidates_with_limit(
    user_input: &str,
    limit: usize,
) -> Result<Discovery> {
    let seed = ingest_hardware_seed(user_input)?;
    let client = OshwHubClient::new();
    discover_with_client(seed, limit, &client)
}

fn ingest_internal(user_input: &str, allow_llm: bool) -> Result<HardwareSeed> {
    let raw = user_input.trim();
    if raw.is_empty() {
        return Err(anyhow!("user_input 不能为空"));
    }
    let client = browser_client(Duration::from_secs(15))?;
    let mut context = detect_and_fetch_source(raw, &client);
    if context.description.is_empty() {
        context.description = raw.to_owned();
    }
    let llm = if allow_llm {
        LlmConfig::from_env()
    } else {
        LlmConfig {
            base_url: String::new(),
            api_key: String::new(),
            model: String::new(),
            timeout: Duration::from_secs(1),
        }
    };
    let mut seed = finalize_seed(raw, context, &llm);
    if seed.source_type == "local_video" {
        seed.llm_backend
            .push_str(";text_only_local_video_no_visual_claim");
    }
    Ok(seed)
}

fn finalize_seed(raw: &str, context: SourceContext, llm: &LlmConfig) -> HardwareSeed {
    let direct_oshwhub_urls = extract_oshwhub_urls(&format!(
        "{}\n{}\n{}\n{}",
        raw,
        context.title,
        context.description,
        context.comments.join("\n")
    ));
    let rules = infer_with_rules(
        &context.description,
        &context.title,
        &context.tags,
        &context.comments,
    );
    let mut llm_backend = "builtin_hardware_lexicon".to_owned();
    let mut inferred = rules.clone();

    if llm.enabled() {
        match call_openai_compatible(llm, &context) {
            Some((llm_json, used_images)) => {
                inferred = merge_llm_inference(&rules, &llm_json);
                llm_backend = format!(
                    "{};input={}",
                    llm.backend_name(),
                    if used_images {
                        "text+images"
                    } else {
                        "text_only"
                    }
                );
            }
            None => {
                llm_backend = format!(
                    "{}->fallback:builtin_hardware_lexicon;text_only",
                    llm.backend_name()
                );
            }
        }
    } else if !context.covers.is_empty() {
        llm_backend.push_str(";text_only_no_visual_inference");
    }

    HardwareSeed {
        source_type: context.source_type,
        raw_input: raw.to_owned(),
        inferred_project_name: inferred.inferred_project_name,
        search_queries: inferred.search_queries,
        visual_tags: inferred.visual_tags,
        visual_traits: inferred.visual_traits,
        core_modules: inferred.core_modules,
        extracted_title: context.title,
        author_name: context.author,
        extracted_description: truncate_chars(&context.description, 800),
        extracted_tags: context.tags,
        top_comments: context.comments.into_iter().take(6).collect(),
        cover_or_frames: context.covers,
        direct_oshwhub_urls,
        is_compound_novel: inferred.is_compound_novel,
        confidence: inferred.confidence,
        llm_backend,
    }
}

fn detect_and_fetch_source(raw: &str, client: &Client) -> SourceContext {
    let path = Path::new(raw);
    if path.is_file()
        && path
            .extension()
            .and_then(|extension| extension.to_str())
            .map(|extension| {
                matches!(
                    extension.to_ascii_lowercase().as_str(),
                    "mp4" | "mov" | "mkv" | "avi" | "webm"
                )
            })
            .unwrap_or(false)
    {
        let file_name = path
            .file_name()
            .and_then(|name| name.to_str())
            .unwrap_or(raw);
        return SourceContext {
            source_type: "local_video".into(),
            title: path.file_stem().and_then(|name| name.to_str()).unwrap_or(file_name).to_owned(),
            description: format!(
                "本地视频文件：{file_name}。已诚实登记本地路径；当前 Rust 核心不执行视频画面理解，仅依据文件名和文本线索识别。"
            ),
            ..SourceContext::default()
        };
    }

    let source_re = Regex::new(r"(?i)(bilibili\.com/video/|b23\.tv/|^BV[0-9A-Za-z]{10}$)")
        .expect("constant Bilibili source regex");
    if source_re.is_match(raw) {
        let info = ingest_bilibili(raw, client);
        return SourceContext {
            source_type: "bilibili".into(),
            title: info.title,
            author: info.author,
            description: if info.description.is_empty() {
                raw.to_owned()
            } else {
                info.description
            },
            tags: info.tags,
            comments: info.comments,
            covers: info.covers,
        };
    }
    if raw.to_ascii_lowercase().contains("mp.weixin.qq.com/s") {
        let url_re = Regex::new(r#"https?://mp\.weixin\.qq\.com/s[^\s\"'<>]*"#)
            .expect("constant WeChat URL regex");
        let url = url_re.find(raw).map_or(raw, |matched| matched.as_str());
        let info = ingest_wechat(url, client);
        return SourceContext {
            source_type: "wechat".into(),
            title: info.title,
            author: info.author,
            description: if info.description.is_empty() {
                raw.to_owned()
            } else {
                info.description
            },
            covers: info.covers,
            ..SourceContext::default()
        };
    }
    if raw.to_ascii_lowercase().contains("douyin.com") || raw.contains("复制打开抖音") {
        let (description, tags) = clean_douyin_share_text(raw);
        return SourceContext {
            source_type: "douyin".into(),
            description,
            tags,
            ..SourceContext::default()
        };
    }
    SourceContext {
        source_type: "text".into(),
        description: raw.to_owned(),
        ..SourceContext::default()
    }
}

#[derive(Debug, Default)]
struct ExtractedInfo {
    title: String,
    description: String,
    author: String,
    tags: Vec<String>,
    comments: Vec<String>,
    covers: Vec<String>,
}

fn ingest_bilibili(raw: &str, client: &Client) -> ExtractedInfo {
    let mut info = ExtractedInfo::default();
    let mut target = raw.to_owned();
    if target.to_ascii_lowercase().contains("b23.tv/") {
        let short_re = Regex::new(r"https?://b23\.tv/[A-Za-z0-9_-]+").expect("constant b23 regex");
        if let Some(short) = short_re.find(&target) {
            match client
                .get(short.as_str())
                .header(REFERER, "https://www.bilibili.com/")
                .send()
            {
                Ok(response) => target = response.url().to_string(),
                Err(_) => target = raw.to_owned(),
            }
        }
    }
    let bvid_re = Regex::new(r"BV[0-9A-Za-z]{10}").expect("constant BV regex");
    let aid_re = Regex::new(r"(?i)(?:av|/video/av)(\d+)").expect("constant AV regex");
    let mut bvid = bvid_re.find(&target).map(|value| value.as_str().to_owned());
    let mut aid = aid_re
        .captures(&target)
        .and_then(|captures| captures.get(1))
        .and_then(|value| value.as_str().parse::<u64>().ok());
    if bvid.is_none() && aid.is_none() {
        info.description = raw.to_owned();
        return info;
    }

    let mut query = Vec::new();
    if let Some(value) = &bvid {
        query.push(("bvid", value.clone()));
    } else if let Some(value) = aid {
        query.push(("aid", value.to_string()));
    }
    let mut view_failed = None;
    match get_json(
        client,
        "https://api.bilibili.com/x/web-interface/view",
        &query,
        "https://www.bilibili.com/",
    ) {
        Ok(body) if body.get("code").and_then(Value::as_i64) == Some(0) => {
            if let Some(data) = body.get("data") {
                info.title = value_string(data.get("title")).trim().to_owned();
                let mut description = value_string(data.get("desc")).trim().to_owned();
                let dynamic = value_string(data.get("dynamic")).trim().to_owned();
                if !dynamic.is_empty() && !description.contains(&dynamic) {
                    if !description.is_empty() {
                        description.push('\n');
                    }
                    description.push_str(&dynamic);
                }
                info.description = description;
                aid = data.get("aid").and_then(value_u64_option).or(aid);
                if let Some(value) = data.get("bvid").and_then(Value::as_str) {
                    if !value.is_empty() {
                        bvid = Some(value.to_owned());
                    }
                }
                info.author = data
                    .get("owner")
                    .and_then(|owner| owner.get("name"))
                    .map(|value| value_string(Some(value)))
                    .unwrap_or_default()
                    .trim()
                    .to_owned();
                let mut picture = value_string(data.get("pic")).trim().to_owned();
                if picture.starts_with("//") {
                    picture = format!("https:{picture}");
                } else if picture.starts_with("http://") {
                    picture = format!("https://{}", &picture[7..]);
                }
                if !picture.is_empty() {
                    info.covers.push(picture);
                }
            }
        }
        Ok(body) => {
            view_failed = Some(format!(
                "API code={}",
                body.get("code")
                    .map(|value| value_string(Some(value)))
                    .unwrap_or_else(|| "unknown".into())
            ))
        }
        Err(error) => view_failed = Some(error.to_string()),
    }

    let mut tag_query = Vec::new();
    if let Some(value) = &bvid {
        tag_query.push(("bvid", value.clone()));
    } else if let Some(value) = aid {
        tag_query.push(("aid", value.to_string()));
    }
    if !tag_query.is_empty() {
        if let Ok(body) = get_json(
            client,
            "https://api.bilibili.com/x/web-interface/view/detail/tag",
            &tag_query,
            "https://www.bilibili.com/",
        ) {
            if body.get("code").and_then(Value::as_i64) == Some(0) {
                for tag in body
                    .get("data")
                    .and_then(Value::as_array)
                    .into_iter()
                    .flatten()
                    .take(12)
                {
                    let name = value_string(tag.get("tag_name")).trim().to_owned();
                    if !name.is_empty() {
                        info.tags.push(name);
                    }
                }
            }
        }
    }

    if let Some(aid) = aid {
        let query = [
            ("type", "1".to_owned()),
            ("oid", aid.to_string()),
            ("mode", "3".to_owned()),
        ];
        if let Ok(body) = get_json(
            client,
            "https://api.bilibili.com/x/v2/reply/main",
            &query,
            "https://www.bilibili.com/",
        ) {
            if body.get("code").and_then(Value::as_i64) == Some(0) {
                if let Some(data) = body.get("data") {
                    if let Some(message) = data
                        .get("top")
                        .and_then(|top| top.get("upper"))
                        .and_then(reply_message)
                    {
                        info.comments.push(format!("[UP主置顶] {message}"));
                    }
                    for reply in data
                        .get("top_replies")
                        .and_then(Value::as_array)
                        .into_iter()
                        .flatten()
                        .take(2)
                    {
                        if let Some(message) = reply_message(reply) {
                            let formatted = format!("[置顶] {message}");
                            if !info.comments.contains(&formatted) {
                                info.comments.push(formatted);
                            }
                        }
                    }
                    for reply in data
                        .get("replies")
                        .and_then(Value::as_array)
                        .into_iter()
                        .flatten()
                        .take(6)
                    {
                        if let Some(message) = reply_message(reply) {
                            info.comments.push(message);
                        }
                    }
                }
            }
        }
    }
    if let Some(error) = view_failed {
        info.description = format!("{raw}\nB站公开 API 解析降级：{error}");
    }
    info
}

fn reply_message(reply: &Value) -> Option<String> {
    let message = reply
        .get("content")
        .and_then(|content| content.get("message"))
        .map(|value| value_string(Some(value)))
        .unwrap_or_default()
        .trim()
        .to_owned();
    if message.is_empty() {
        None
    } else {
        Some(message)
    }
}

fn ingest_wechat(url: &str, client: &Client) -> ExtractedInfo {
    let mut info = ExtractedInfo::default();
    let response = match client
        .get(url)
        .header(REFERER, "https://mp.weixin.qq.com/")
        .send()
    {
        Ok(response) => match response.error_for_status() {
            Ok(response) => response,
            Err(error) => {
                info.description = format!("微信公众号链接解析降级：{url}（{error}）");
                return info;
            }
        },
        Err(error) => {
            info.description = format!("微信公众号链接解析降级：{url}（{error}）");
            return info;
        }
    };
    let body = match response.text() {
        Ok(body) => body,
        Err(error) => {
            info.description = format!("微信公众号正文读取降级：{url}（{error}）");
            return info;
        }
    };
    let document = Html::parse_document(&body);
    let meta_title = meta_content(&document, "meta[property=\"og:title\"]");
    let h1 = element_text(&document, "#activity-name");
    info.title = if !meta_title.is_empty() {
        meta_title
    } else {
        h1
    };
    info.author = element_text(&document, "#js_name");
    let image = meta_content(&document, "meta[property=\"og:image\"]");
    if !image.is_empty() {
        info.covers.push(image);
    }
    let meta_description = meta_content(&document, "meta[property=\"og:description\"]");
    let content_selector =
        Selector::parse("#js_content").expect("constant WeChat content selector");
    let mut body_text = String::new();
    if let Some(content) = document.select(&content_selector).next() {
        body_text = content
            .text()
            .map(str::trim)
            .filter(|part| !part.is_empty())
            .collect::<Vec<_>>()
            .join("\n");
        let anchor_selector = Selector::parse("a[href]").expect("constant anchor selector");
        let hrefs = content
            .select(&anchor_selector)
            .filter_map(|anchor| anchor.value().attr("href"))
            .collect::<Vec<_>>();
        if !hrefs.is_empty() {
            body_text.push('\n');
            body_text.push_str(&hrefs.join("\n"));
        }
    }
    let combined = [meta_description, body_text]
        .into_iter()
        .filter(|part| !part.is_empty())
        .collect::<Vec<_>>()
        .join("\n");
    let hardware_keywords = [
        "oshwhub",
        "立创",
        "开源",
        "pcb",
        "esp32",
        "stm32",
        "屏幕",
        "电池",
        "外壳",
        "3d打印",
        "bom",
        "固件",
        "原理图",
        "主控",
        "传感器",
        "棱镜",
        "辉光",
    ];
    let hardware_lines = combined
        .lines()
        .map(str::trim)
        .filter(|line| {
            let lower = line.to_ascii_lowercase();
            hardware_keywords
                .iter()
                .any(|keyword| lower.contains(keyword))
        })
        .take(15)
        .collect::<Vec<_>>()
        .join("\n");
    info.description = format!("{}\n{}", truncate_chars(&combined, 1600), hardware_lines)
        .trim()
        .to_owned();
    info
}

fn meta_content(document: &Html, selector: &str) -> String {
    Selector::parse(selector)
        .ok()
        .and_then(|selector| {
            document
                .select(&selector)
                .next()
                .and_then(|node| node.value().attr("content").map(str::to_owned))
        })
        .unwrap_or_default()
        .trim()
        .to_owned()
}

fn element_text(document: &Html, selector: &str) -> String {
    Selector::parse(selector)
        .ok()
        .and_then(|selector| {
            document
                .select(&selector)
                .next()
                .map(|node| node.text().collect::<Vec<_>>().join(" "))
        })
        .unwrap_or_default()
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

fn clean_douyin_share_text(raw: &str) -> (String, Vec<String>) {
    let text = raw.trim();
    let hashtag_re = Regex::new(r"#([一-龥A-Za-z0-9_-]{2,20})").expect("constant hashtag regex");
    let hashtags = hashtag_re
        .captures_iter(text)
        .filter_map(|captures| captures.get(1))
        .map(|value| value.as_str().trim_matches(['#', ' ']).to_owned())
        .collect::<Vec<_>>();
    let patterns = [
        r"^\d+\.\d+\s*[A-Za-z]{2,4}:/\s*(\d{2}/\d{2}\s*[A-Za-z@]+:/\s*)?",
        r"复制打开抖音，?看看【[^】]*】",
        r"长按复制此条消息，?打开抖音搜索，?查看TA的更多作品。?",
        r"https?://v\.douyin\.com/[A-Za-z0-9_-]+/?",
        r"https?://www\.douyin\.com/\S+",
    ];
    let mut cleaned = text.to_owned();
    for pattern in patterns {
        cleaned = Regex::new(pattern)
            .expect("constant Douyin cleanup regex")
            .replace_all(&cleaned, " ")
            .into_owned();
    }
    cleaned = Regex::new(r"\s+")
        .expect("constant whitespace regex")
        .replace_all(&cleaned, " ")
        .trim()
        .to_owned();
    if cleaned.is_empty() {
        (text.to_owned(), hashtags)
    } else {
        (cleaned, hashtags)
    }
}

pub fn extract_oshwhub_urls(text: &str) -> Vec<String> {
    if text.is_empty() {
        return Vec::new();
    }
    let regex = Regex::new(r"https?://(?:www\.)?oshwhub\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)")
        .expect("constant OSHWHub URL regex");
    let reserved = [
        "explore/",
        "search/",
        "activities/",
        "article/",
        "page/",
        "fantasy/",
        "project/",
    ];
    let mut urls = Vec::new();
    for captures in regex.captures_iter(text) {
        let path = captures[1]
            .trim_matches('/')
            .trim_end_matches(|character| {
                matches!(
                    character,
                    '.' | ',' | ';' | '，' | '。' | '；' | ')' | '）' | ']'
                )
            })
            .to_owned();
        if reserved
            .iter()
            .any(|prefix| path.to_ascii_lowercase().starts_with(prefix))
        {
            continue;
        }
        let url = format!("https://oshwhub.com/{path}");
        if !urls.contains(&url) {
            urls.push(url);
        }
    }
    urls
}

fn infer_with_rules(
    raw_text: &str,
    title: &str,
    tags: &[String],
    comments: &[String],
) -> RuleInference {
    let combined = format!(
        "{} \n {} \n {} \n {}",
        title,
        raw_text,
        tags.join(" "),
        comments.join(" ")
    );
    let lowered = combined.to_lowercase();
    let mut scored = Vec::new();
    for archetype in ARCHETYPES {
        let mut score = 0.0f64;
        for alias in archetype.strong_aliases {
            if lowered.contains(&alias.to_lowercase()) {
                score += 6.0;
                if !title.is_empty() && title.to_lowercase().contains(&alias.to_lowercase()) {
                    score += 3.0;
                }
            }
        }
        let mut matched_groups = 0;
        for group in archetype.trigger_groups {
            if group
                .iter()
                .any(|word| lowered.contains(&word.to_lowercase()))
            {
                matched_groups += 1;
                score += 2.5;
            }
        }
        if matched_groups >= 2 {
            score += 3.0;
        }
        if score >= 4.5 {
            scored.push((score, archetype));
        }
    }
    scored.sort_by(|left, right| right.0.total_cmp(&left.0));
    let distinct = scored
        .iter()
        .filter(|(score, _)| *score >= 5.0)
        .map(|(_, archetype)| *archetype)
        .collect::<Vec<_>>();
    let clean_raw = clean_title_phrase(raw_text);
    let clean_title = clean_title_phrase(title);
    let is_compound_novel = (title.is_empty() && distinct.len() >= 3)
        || (title.is_empty()
            && distinct.len() >= 2
            && ["赛博朋克", "全息科幻", "量子", "反重力", "蒸汽朋克"]
                .iter()
                .any(|word| lowered.contains(word))
            && clean_raw.chars().count() <= 30);

    let mut result = RuleInference {
        confidence: 0.72,
        ..RuleInference::default()
    };
    if is_compound_novel {
        result.inferred_project_name = clean_raw.clone();
        result.search_queries.push(clean_raw.clone());
        let core_phrase = Regex::new(r"(赛博朋克|炫酷|酷炫|自制|桌面|摆件|创意|手工)")
            .expect("constant compound cleanup regex")
            .replace_all(&clean_raw, "")
            .trim()
            .to_owned();
        if core_phrase.chars().count() >= 4 && !result.search_queries.contains(&core_phrase) {
            result.search_queries.push(core_phrase);
        }
        for round in 0..2 {
            for archetype in &distinct {
                if let Some(tag) = archetype.visual_tags.get(round) {
                    push_unique(&mut result.visual_tags, (*tag).to_owned());
                }
            }
        }
        for archetype in &distinct {
            if let Some(trait_) = archetype.visual_traits.first() {
                push_unique(&mut result.visual_traits, (*trait_).to_owned());
            }
            for module in archetype.core_modules.iter().take(2) {
                push_unique(&mut result.core_modules, (*module).to_owned());
            }
        }
        result.is_compound_novel = true;
        result.confidence = 0.65;
    } else if let Some((top_score, top_archetype)) = scored.first().copied() {
        result.inferred_project_name = top_archetype.canonical_name.to_owned();
        result.confidence = (0.70 + top_score * 0.025).min(0.96) as f32;
        for phrase in extract_specific_hardware_phrases(&clean_title, tags) {
            push_unique(&mut result.search_queries, phrase);
        }
        for query in top_archetype.search_queries {
            push_unique(&mut result.search_queries, (*query).to_owned());
        }
        for (_, archetype) in scored.iter().take(2) {
            for tag in archetype.visual_tags {
                push_unique(&mut result.visual_tags, (*tag).to_owned());
            }
            for trait_ in archetype.visual_traits {
                push_unique(&mut result.visual_traits, (*trait_).to_owned());
            }
            for module in archetype.core_modules {
                push_unique(&mut result.core_modules, (*module).to_owned());
            }
        }
    } else {
        let source = if clean_title.is_empty() {
            &clean_raw
        } else {
            &clean_title
        };
        result.search_queries = extract_specific_hardware_phrases(source, tags)
            .into_iter()
            .take(4)
            .collect();
        if result.search_queries.is_empty() && !clean_raw.is_empty() {
            result.search_queries.push(truncate_chars(&clean_raw, 24));
        }
        result.inferred_project_name = result
            .search_queries
            .first()
            .cloned()
            .unwrap_or_else(|| "创意开源硬件桌面作品".into());
        result.confidence = 0.58;
    }

    for (keyword, tag, trait_) in VISUAL_DIMENSIONS {
        if lowered.contains(keyword) {
            push_unique(&mut result.visual_tags, (*tag).to_owned());
            push_unique(&mut result.visual_traits, (*trait_).to_owned());
        }
    }
    if result.visual_tags.is_empty() {
        result.visual_tags = vec![
            "桌面摆件 灯光".into(),
            "桌面小电视".into(),
            "RGB 律动".into(),
        ];
    }
    if result.visual_traits.is_empty() {
        result.visual_traits = vec![
            "高颜值桌面光影/屏幕动态视觉效果".into(),
            "适合新手复刻的趣味桌面互动硬件".into(),
        ];
    }
    if result.core_modules.is_empty() {
        result.core_modules = vec![
            "ESP32/STM32微控制器主控".into(),
            "Type-C供电与板载交互外设".into(),
            "定制亚克力/3D打印结构外壳".into(),
        ];
    }
    result.search_queries.truncate(5);
    result.visual_tags.truncate(6);
    result.visual_traits.truncate(5);
    result.core_modules.truncate(6);
    result.confidence = (result.confidence * 100.0).round() / 100.0;
    result
}

fn clean_title_phrase(text: &str) -> String {
    let mut cleaned = Regex::new(r"https?://\S+")
        .expect("constant URL cleanup regex")
        .replace_all(text, " ")
        .into_owned();
    for pattern in [r"【[^】]{1,12}】", r"\[[^\]]{1,12}\]"] {
        cleaned = Regex::new(pattern)
            .expect("constant title cleanup regex")
            .replace_all(&cleaned, " ")
            .into_owned();
    }
    Regex::new(r"\s+")
        .expect("constant whitespace regex")
        .replace_all(&cleaned, " ")
        .trim()
        .to_owned()
}

fn extract_specific_hardware_phrases(title: &str, tags: &[String]) -> Vec<String> {
    let mut phrases = Vec::new();
    if title.is_empty() {
        return phrases;
    }
    if title.contains("小方块") && title.contains("小智") {
        phrases.push("小方块小智AI".into());
    }
    if title.contains("小板砖") && title.contains("小智") {
        phrases.push("小板砖小智AI".into());
    }
    let model_re = Regex::new(r"[A-Za-z]{2,10}[-_]?\d{1,5}[A-Za-z0-9-]*\s*[一-龥]{2,8}")
        .expect("constant model hardware regex");
    for matched in model_re.find_iter(title) {
        let phrase = matched.as_str().trim().to_owned();
        if phrase.chars().count() >= 4 {
            push_unique(&mut phrases, phrase);
        }
    }
    let stripped = Regex::new(r"(?i)^(?:自制|开源|DIY|手搓|高颜值|超酷|百元|低成本)+[:：\s-]*")
        .expect("constant title prefix regex")
        .replace(title, "")
        .trim_matches(|character| {
            matches!(character, ' ' | '！' | '!' | '。' | '，' | ',' | '~' | '～')
        })
        .to_owned();
    let title_len = stripped.chars().count();
    if (2..=18).contains(&title_len) {
        push_unique(&mut phrases, stripped);
    }
    let generic = [
        "科技",
        "科技猎手",
        "原创",
        "diy",
        "手工",
        "手工diy",
        "技术宅",
        "单片机",
        "制作",
        "创意",
        "智能家居",
        "电子",
        "硬件",
        "嵌入式",
        "开源",
        "100件手工",
        "清华大学",
        "苏联",
        "人工智能",
    ];
    for tag in tags {
        let tag = tag.trim();
        if tag.chars().count() >= 2 && !generic.contains(&tag.to_lowercase().as_str()) {
            push_unique(&mut phrases, tag.to_owned());
        }
    }
    phrases
}

fn call_openai_compatible(config: &LlmConfig, context: &SourceContext) -> Option<(Value, bool)> {
    let client = browser_client(config.timeout).ok()?;
    let model = if config.model.is_empty() {
        "gpt-4o-mini"
    } else {
        &config.model
    };
    let system_prompt = "你是『一板成真 FirstBoard』硬件种草识别专家。请严格输出 JSON 对象，字段为 inferred_project_name、search_queries、visual_tags、visual_traits、core_modules、confidence。search_queries 用于精确检索，复合冷门描述必须保留完整复合词；visual_tags 必须描述视觉外观、灯光、屏幕动效或互动玩法，不按电路拓扑分类。confidence 为 0~1 浮点数。没有图像证据时不要声称看见画面。";
    let user_prompt = format!(
        "标题：{}\n标签：{}\n置顶/高赞评论摘要：{}\n描述文本：{}\n请直接返回 JSON，不要输出多余解释。",
        if context.title.is_empty() { "（无标题）" } else { &context.title },
        if context.tags.is_empty() { "（无）".to_owned() } else { context.tags.join(", ") },
        if context.comments.is_empty() { "（无）".to_owned() } else { context.comments.iter().take(4).cloned().collect::<Vec<_>>().join(" | ") },
        context.description
    );
    let image_urls = context
        .covers
        .iter()
        .filter(|image| {
            image.starts_with("http://")
                || image.starts_with("https://")
                || image.starts_with("data:")
        })
        .take(2)
        .cloned()
        .collect::<Vec<_>>();
    let mut attempts = Vec::new();
    if !image_urls.is_empty() {
        let mut blocks = vec![json!({"type": "text", "text": user_prompt.clone()})];
        for image in image_urls {
            blocks.push(json!({"type": "image_url", "image_url": {"url": image}}));
        }
        attempts.push((Value::Array(blocks), true));
    }
    attempts.push((Value::String(user_prompt), false));

    for (user_content, used_images) in attempts {
        let payload = json!({
            "model": model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_content},
            ],
            "temperature": 0.2,
            "max_tokens": 900,
        });
        let mut request = client
            .post(format!(
                "{}/chat/completions",
                config.base_url.trim_end_matches('/')
            ))
            .header(CONTENT_TYPE, "application/json")
            .header(ACCEPT, "application/json")
            .json(&payload);
        if !config.api_key.is_empty() {
            request = request.bearer_auth(&config.api_key);
        }
        let Ok(response) = request.send() else {
            continue;
        };
        if !response.status().is_success() {
            continue;
        }
        let Ok(body) = response.json::<Value>() else {
            continue;
        };
        let content = body
            .get("choices")
            .and_then(Value::as_array)
            .and_then(|choices| choices.first())
            .and_then(|choice| choice.get("message"))
            .and_then(|message| message.get("content"))
            .and_then(Value::as_str)
            .unwrap_or_default();
        if let Some(parsed) = extract_json_object(content) {
            return Some((parsed, used_images));
        }
    }
    None
}

fn extract_json_object(text: &str) -> Option<Value> {
    if text.trim().is_empty() {
        return None;
    }
    let cleaned = Regex::new(r"(?s)<think>.*?</think>")
        .expect("constant think cleanup regex")
        .replace_all(text, "")
        .trim()
        .to_owned();
    let cleaned = Regex::new(r"(?i)^```(?:json)?\s*|\s*```$")
        .expect("constant code fence regex")
        .replace_all(&cleaned, "")
        .trim()
        .to_owned();
    if let Ok(value) = serde_json::from_str::<Value>(&cleaned) {
        if value.is_object() {
            return Some(value);
        }
    }
    let start = cleaned.find('{')?;
    let end = cleaned.rfind('}')?;
    if end < start {
        return None;
    }
    serde_json::from_str::<Value>(&cleaned[start..=end])
        .ok()
        .filter(Value::is_object)
}

fn merge_llm_inference(rules: &RuleInference, llm: &Value) -> RuleInference {
    let llm_queries = string_array(llm.get("search_queries"));
    let search_queries = if rules.is_compound_novel {
        merge_string_lists(&rules.search_queries, &llm_queries, 4)
    } else {
        merge_string_lists(&llm_queries, &rules.search_queries, 5)
    };
    let inferred_project_name = llm
        .get("inferred_project_name")
        .and_then(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .unwrap_or(&rules.inferred_project_name)
        .to_owned();
    let confidence = llm
        .get("confidence")
        .and_then(value_f32_option)
        .filter(|value| (0.0..=1.0).contains(value))
        .unwrap_or(rules.confidence);
    RuleInference {
        inferred_project_name,
        search_queries,
        visual_tags: merge_string_lists(
            &string_array(llm.get("visual_tags")),
            &rules.visual_tags,
            6,
        ),
        visual_traits: merge_string_lists(
            &string_array(llm.get("visual_traits")),
            &rules.visual_traits,
            5,
        ),
        core_modules: merge_string_lists(
            &string_array(llm.get("core_modules")),
            &rules.core_modules,
            6,
        ),
        is_compound_novel: rules.is_compound_novel,
        confidence,
    }
}

fn merge_string_lists(primary: &[String], secondary: &[String], max_items: usize) -> Vec<String> {
    let mut output = Vec::new();
    for value in primary.iter().chain(secondary) {
        push_unique(&mut output, value.trim().to_owned());
    }
    output.truncate(max_items);
    output
}

fn string_array(value: Option<&Value>) -> Vec<String> {
    value
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(Value::as_str)
        .map(str::trim)
        .filter(|value| !value.is_empty())
        .map(str::to_owned)
        .collect()
}

fn browser_client(timeout: Duration) -> Result<Client> {
    let mut headers = HeaderMap::new();
    headers.insert(USER_AGENT, HeaderValue::from_static(BROWSER_UA));
    headers.insert(
        ACCEPT_LANGUAGE,
        HeaderValue::from_static("zh-CN,zh;q=0.9,en;q=0.8"),
    );
    Client::builder()
        .default_headers(headers)
        .timeout(timeout)
        .redirect(reqwest::redirect::Policy::limited(10))
        .build()
        .context("构建 FirstBoard reqwest rustls 客户端")
}

fn get_json(client: &Client, url: &str, query: &[(&str, String)], referer: &str) -> Result<Value> {
    client
        .get(url)
        .header(REFERER, referer)
        .query(query)
        .send()
        .with_context(|| format!("请求 {url}"))?
        .error_for_status()
        .with_context(|| format!("接口返回错误 {url}"))?
        .json::<Value>()
        .with_context(|| format!("解析 JSON {url}"))
}

fn push_unique(values: &mut Vec<String>, value: String) {
    if !value.is_empty() && !values.contains(&value) {
        values.push(value);
    }
}

fn truncate_chars(value: &str, max_chars: usize) -> String {
    value.chars().take(max_chars).collect()
}

fn value_string(value: Option<&Value>) -> String {
    match value.unwrap_or(&Value::Null) {
        Value::String(text) => text.clone(),
        Value::Number(number) => number.to_string(),
        _ => String::new(),
    }
}

fn value_u64_option(value: &Value) -> Option<u64> {
    match value {
        Value::Number(number) => number.as_u64(),
        Value::String(text) => text.parse().ok(),
        _ => None,
    }
}

fn value_f32_option(value: &Value) -> Option<f32> {
    match value {
        Value::Number(number) => number.as_f64().map(|value| value as f32),
        Value::String(text) => text.parse().ok(),
        _ => None,
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn json_extraction_handles_reasoning_and_code_fences() {
        let value = extract_json_object("<think>x</think>```json\n{\"confidence\":0.8}\n```")
            .expect("JSON object");
        assert_eq!(value["confidence"], 0.8);
    }

    #[test]
    fn douyin_cleanup_keeps_caption_and_topics() {
        let (caption, tags) = clean_douyin_share_text(
            "7.43 abc:/ 复制打开抖音，看看【某人的作品】透明棱镜太空人 #电子DIY https://v.douyin.com/abc/",
        );
        assert!(caption.contains("透明棱镜太空人"));
        assert_eq!(tags, vec!["电子DIY"]);
        assert!(!caption.contains("v.douyin.com"));
    }

    #[test]
    fn direct_project_urls_are_deduped_and_reserved_pages_excluded() {
        let urls = extract_oshwhub_urls(
            "https://oshwhub.com/user/demo, https://www.oshwhub.com/user/demo https://oshwhub.com/search/demo",
        );
        assert_eq!(urls, vec!["https://oshwhub.com/user/demo"]);
    }

    #[test]
    fn douyin_share_text_is_ingested_without_fetching_the_platform() {
        let seed = ingest_internal(
            "复制打开抖音，看看【作者的作品】透明棱镜太空人天气时钟 #电子DIY https://v.douyin.com/abc/",
            false,
        )
        .expect("offline Douyin text ingestion");
        assert_eq!(seed.source_type, "douyin");
        assert_eq!(seed.extracted_tags, vec!["电子DIY"]);
        assert!(seed.inferred_project_name.contains("HoloCubic"));
    }

    #[test]
    fn local_video_is_marked_as_text_only_without_visual_claims() {
        let path = std::env::temp_dir().join(format!(
            "firstboard_core_{}_HoloCubic.mp4",
            std::process::id()
        ));
        std::fs::write(&path, b"offline fixture").expect("write local video fixture");
        let result = ingest_internal(path.to_str().expect("UTF-8 fixture path"), false);
        let _ = std::fs::remove_file(&path);
        let seed = result.expect("local video ingestion");
        assert_eq!(seed.source_type, "local_video");
        assert!(seed.cover_or_frames.is_empty());
        assert!(seed.extracted_description.contains("不执行视频画面理解"));
        assert!(seed.llm_backend.contains("no_visual_claim"));
    }
}
