# -*- coding: utf-8 -*-
"""
FirstBoard (一板成真) — 核心源码包统一导出入口
"""

import os
import sys

_SRC_DIR = os.path.dirname(os.path.abspath(__file__))
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

from .ingest import (
    HardwareSeed,
    extract_oshwhub_urls,
    extract_video_keyframes,
    ingest_hardware_seed,
)
from .llm_adapter import HARDWARE_ARCHETYPES, LLMAdapter, LLMConfig, RuleBasedHardwareReasoner
from .oshwhub import (
    ExtraPartHint,
    OshwAttachment,
    OshwDocumentRef,
    OshwHubClient,
    OshwProject,
    OshwSearchResult,
    QQGroupContact,
    fetch_oshwhub_project,
    fetch_std_document_primitives,
    search_oshwhub,
)
from eda_bridge import EasyEDABridgeClient, EasyEDABridgeGenerator
from eda_engine import (
    FirstBoardEDAEngine,
    ParsedBoard,
    export_lcsc_bom_csv,
    export_signed_project,
    find_safe_signature_spot,
)
from visualizer_3d import generate_interactive_3d_html

__all__ = [
    "LLMConfig",
    "LLMAdapter",
    "RuleBasedHardwareReasoner",
    "HARDWARE_ARCHETYPES",
    "HardwareSeed",
    "ingest_hardware_seed",
    "extract_video_keyframes",
    "extract_oshwhub_urls",
    "OshwDocumentRef",
    "OshwAttachment",
    "ExtraPartHint",
    "OshwProject",
    "OshwSearchResult",
    "QQGroupContact",
    "OshwHubClient",
    "search_oshwhub",
    "fetch_oshwhub_project",
    "fetch_std_document_primitives",
    "EasyEDABridgeClient",
    "EasyEDABridgeGenerator",
    "FirstBoardEDAEngine",
    "ParsedBoard",
    "find_safe_signature_spot",
    "export_signed_project",
    "export_lcsc_bom_csv",
    "generate_interactive_3d_html",
]
