# -*- coding: utf-8 -*-
"""FirstBoard 多轮对话 Agent：显式状态、可复用工具与可审计执行记录。"""

from __future__ import annotations

import copy
import os
import re
import threading
import uuid
from concurrent.futures import Executor
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from firstboard import discover_firstboard_candidates, run_firstboard_pipeline
from src.ingest import HardwareSeed
from src.oshwhub import OshwProject, OshwSearchResult

Discovery = Tuple[HardwareSeed, OshwSearchResult]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class AgentConfig:
    signature_text: str = "FirstBoard @小林"
    preferred_side: str = "top"
    keep_decorative: bool = True
    pick_index: int = 0

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["selected_number"] = self.pick_index + 1
        return data


class FirstBoardAgent:
    """一个独立会话；依赖注入让状态机可完全离线测试。"""

    def __init__(
        self,
        session_id: Optional[str] = None,
        output_root: Optional[str] = None,
        discover_fn: Optional[Callable[[str], Discovery]] = None,
        pipeline_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        executor: Optional[Executor] = None,
    ) -> None:
        self.session_id = session_id or uuid.uuid4().hex
        self.output_root = os.path.abspath(
            output_root
            or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "output", "web_sessions", self.session_id)
        )
        self._discover_fn = discover_fn or discover_firstboard_candidates
        self._pipeline_fn = pipeline_fn or run_firstboard_pipeline
        self._executor = executor
        self._lock = threading.RLock()
        self._discovery: Optional[Discovery] = None
        self._selection_confirmed = False
        self._config = AgentConfig()
        self._busy = False
        self._run_counter = 0
        self.state = "idle"
        self.error: Optional[str] = None
        self.report: Optional[Dict[str, Any]] = None
        self.candidates: List[Dict[str, Any]] = []
        self.messages: List[Dict[str, Any]] = []
        self.created_at = _utc_now()
        self.updated_at = self.created_at
        self._add_message(
            "assistant",
            "你好，我是 FirstBoard。把种草视频链接或你记得的外观、灯效、玩法发给我，我会先找出可复刻的开源方案；你选定后，我再生成安全签名、7 层 3D 剖视和 BOM。\n\n也可以直接输入「帮助」查看多轮指令。",
        )

    def _add_message(self, role: str, content: str, kind: str = "text") -> None:
        self.messages.append(
            {
                "id": uuid.uuid4().hex[:12],
                "role": role,
                "content": content,
                "kind": kind,
                "created_at": _utc_now(),
            }
        )
        self.updated_at = _utc_now()

    @staticmethod
    def _public_report(report: Optional[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """会话 DTO 不泄露本机路径；内部完整报告仍用于白名单产物读取。"""
        if not report:
            return None
        public = copy.deepcopy(report)
        deliverables = public.get("stage4_deliverables") or {}
        for key in ("run_dir", "workbench_3d_html", "lcsc_bom_csv", "signed_project_path", "report_json"):
            deliverables.pop(key, None)
        return public

    @staticmethod
    def _project_card(project: OshwProject, index: int) -> Dict[str, Any]:
        return {
            "index": index,
            "project_uuid": project.project_uuid,
            "name": project.name,
            "author": project.author,
            "license": project.license,
            "url": project.url,
            "editor_url": project.editor_url,
            "cover_url": project.cover_url,
            "completeness_score": project.completeness_score,
            "bom_count": project.bom_count,
            "is_pro": project.is_pro,
            "eda_origin": project.eda_origin,
            "similarity_reason": project.similarity_reason,
            "extra_parts": [p.to_dict() for p in project.extra_parts[:4]],
            "firmware_count": len(project.firmware_attachments),
            "qq_groups": [g.to_dict() for g in project.qq_groups],
            "qq_group_links": [g.url for g in project.qq_groups if g.url],
            "qq_group_numbers": [g.number for g in project.qq_groups if g.number],
        }

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            seed = self._discovery[0].to_dict() if self._discovery else None
            search = self._discovery[1] if self._discovery else None
            artifacts = None
            if self.report:
                base = f"/api/sessions/{self.session_id}"
                artifacts = {
                    "workbench_url": f"{base}/workbench",
                    "bom_url": f"{base}/bom",
                    "report_url": f"{base}/report",
                }
            return copy.deepcopy(
                {
                    "session_id": self.session_id,
                    "state": self.state,
                    "busy": self._busy,
                    "selection_confirmed": self._selection_confirmed,
                    "messages": self.messages,
                    "candidates": self.candidates,
                    "config": self._config.to_dict(),
                    "seed": seed,
                    "search": {
                        "fallback_mode": search.fallback_mode,
                        "fallback_notice": search.fallback_notice,
                        "matched_query": search.matched_query,
                    }
                    if search
                    else None,
                    "report": self._public_report(self.report),
                    "artifacts": artifacts,
                    "error": self.error,
                    "created_at": self.created_at,
                    "updated_at": self.updated_at,
                }
            )

    def handle_message(self, message: str, background: bool = True) -> Dict[str, Any]:
        text = (message or "").strip()
        if not text:
            raise ValueError("消息不能为空。")
        if len(text) > 8000:
            raise ValueError("单条消息不能超过 8000 个字符。")

        with self._lock:
            self._add_message("user", text)
            if self._busy:
                self._add_message("assistant", "当前步骤仍在执行。我会保留这条消息，但请先等任务结束，再发送新的调整，避免并发修改同一工程。")
                return self.snapshot()

            normalized = re.sub(r"\s+", " ", text).strip()
            lower = normalized.lower()
            if lower in {"重新开始", "重置", "reset", "/reset", "新会话"}:
                self._reset()
                return self.snapshot()
            if lower in {"状态", "进度", "status", "/status"}:
                self._add_message("assistant", self._status_text())
                return self.snapshot()
            if lower in {"帮助", "help", "/help", "怎么用"}:
                self._add_message("assistant", self._help_text())
                return self.snapshot()

            selected = self._parse_selection(normalized)
            if selected is not None:
                self._select_candidate(selected)
                return self.snapshot()

            signature = self._parse_signature(normalized)
            if signature is not None:
                self._set_signature(signature)
                return self.snapshot()

            if self._is_side_command(normalized):
                self._set_side("bottom" if re.search(r"背面|反面|bottom|back", lower) else "top")
                return self.snapshot()

            if re.search(r"隐藏装饰|关闭装饰|不要装饰|hide\s+decorative", lower):
                self._config.keep_decorative = False
                self._add_message("assistant", "已设为隐藏纯装饰丝印；功能防呆丝印和原作者署名仍会强制保留。选定候选后回复「开始生成」即可执行。")
                return self.snapshot()
            if re.search(r"保留装饰|恢复装饰|显示装饰|keep\s+decorative", lower):
                self._config.keep_decorative = True
                self._add_message("assistant", "已设为保留原装饰丝印。功能防呆丝印和原作者署名始终受保护。")
                return self.snapshot()

            if lower in {"开始", "开始生成", "执行", "生成", "确认生成", "重新生成", "重新执行", "run", "/run"}:
                self._start_execute(background=background)
                return self.snapshot()

            self._start_discovery(text, background=background)
            return self.snapshot()

    @staticmethod
    def _parse_selection(text: str) -> Optional[int]:
        match = re.fullmatch(r"(?:选|选择|用|就用|我要)?\s*第?\s*([1-9]\d*|[一二三])\s*(?:个|项|号|方案)?", text)
        if not match:
            return None
        value = {"一": 1, "二": 2, "三": 3}.get(match.group(1), match.group(1))
        return int(value) - 1

    @staticmethod
    def _parse_signature(text: str) -> Optional[str]:
        match = re.fullmatch(
            r"(?:签名(?:文字)?(?:改成|改为|设为|设置为|是)|落签(?:改成|设为)|signature)\s*[:：]?\s*(.+)",
            text,
            flags=re.I,
        )
        return match.group(1).strip() if match else None

    @staticmethod
    def _is_side_command(text: str) -> bool:
        if len(text) > 30 or re.search(r"签名(?:改成|改为|设为|是)", text):
            return False
        return bool(re.search(r"背面|反面|正面|顶面|bottom|back|top", text, re.I)) and bool(
            re.search(r"印|放|改|切|落|面|top|bottom|back", text, re.I)
        )

    def _select_candidate(self, index: int) -> None:
        if not self.candidates:
            self._add_message("assistant", "还没有候选方案。请先发来视频链接或外观描述。")
            return
        if not 0 <= index < len(self.candidates):
            self._add_message("assistant", f"候选编号超出范围，请输入 1 到 {len(self.candidates)}。")
            return
        self._config.pick_index = index
        self._selection_confirmed = True
        self.state = "ready"
        self.error = None
        chosen = self.candidates[index]
        self._add_message(
            "assistant",
            f"已选择第 {index + 1} 个方案《{chosen['name']}》。当前签名是「{self._config.signature_text}」，优先{('背面' if self._config.preferred_side == 'bottom' else '正面')}落签，{('保留' if self._config.keep_decorative else '隐藏')}纯装饰丝印。\n\n可继续调整，或回复「开始生成」。",
        )

    def _set_signature(self, signature: str) -> None:
        signature = re.sub(r"[\x00-\x1f\x7f]", "", signature).strip()
        if not signature:
            self._add_message("assistant", "签名不能为空，请重新输入。")
            return
        if len(signature) > 48:
            self._add_message("assistant", "签名最长 48 个字符，请缩短后再试。")
            return
        self._config.signature_text = signature
        self._add_message("assistant", f"签名已更新为「{signature}」。{('回复「重新生成」即可按新签名再跑一版。' if self.report else '选定候选后回复「开始生成」即可执行。')}")

    def _set_side(self, side: str) -> None:
        self._config.preferred_side = side
        self._add_message("assistant", f"已设为优先在{('背面' if side == 'bottom' else '正面')}丝印层寻找安全空白区；若空间不足，引擎仍会按安全规则处理。")

    def _start_discovery(self, text: str, background: bool) -> None:
        self.state = "discovering"
        self.error = None
        self.report = None
        self.candidates = []
        self._discovery = None
        self._selection_confirmed = False
        self._config.pick_index = 0
        self._add_message("assistant", "我先识别硬件特征并检索立创开源广场。完成后会给你候选方案，不会直接替你打板或下单。")
        self._submit(lambda: self._discover(text), background)

    def _discover(self, text: str) -> None:
        try:
            seed, search = self._discover_fn(text)
            if not search.projects:
                raise RuntimeError("没有找到可复刻的开源候选，请补充外观、灯效或玩法细节。")
            cards = [self._project_card(project, idx) for idx, project in enumerate(search.projects[:3])]
            with self._lock:
                self._discovery = (seed, search)
                self.candidates = cards
                self.state = "awaiting_choice"
                mode = "同外观/互动玩法近似推荐" if search.fallback_mode else "开源方案匹配"
                lines = [
                    f"识别为「{seed.inferred_project_name}」，已完成{mode}，推理后端：{seed.llm_backend}。",
                ]
                if search.fallback_notice:
                    lines.append(search.fallback_notice)
                lines.extend(["", "请选择："])
                for card in cards:
                    lines.append(f"{card['index'] + 1}. {card['name']}｜完整度 {card['completeness_score']:.0f}/100｜板外提醒 {len(card['extra_parts'])} 项")
                lines.append("\n回复「选第 1 个」，也可以先说「签名改成 xxx」「印背面」或「隐藏装饰丝印」。")
                self._add_message("assistant", "\n".join(lines), kind="candidates")
        except Exception as exc:
            with self._lock:
                self.state = "error"
                self.error = str(exc)
                self._add_message("assistant", f"发现阶段没有完成：{exc}\n\n请检查网络或补充描述后重试；我不会把未联网、未验证的结果说成成功。", kind="error")
        finally:
            self._busy = False
            self.updated_at = _utc_now()

    def _start_execute(self, background: bool) -> None:
        if not self._discovery or not self.candidates:
            self._add_message("assistant", "请先完成候选发现并选择一个方案，再开始生成。")
            return
        if not self._selection_confirmed:
            self._add_message("assistant", f"候选已准备好，但尚未确认选择。请先回复「选第 1 个」到「选第 {len(self.candidates)} 个」，再开始生成。")
            return
        self.state = "running"
        self.error = None
        self.report = None
        chosen = self.candidates[self._config.pick_index]
        self._add_message("assistant", f"开始执行《{chosen['name']}》：获取真实 PCB 图元、检查板框与焊接难度、保护功能/署名丝印并安全落签，最后生成 3D 工作台和 BOM。")
        self._submit(self._execute, background)

    def _execute(self) -> None:
        try:
            assert self._discovery is not None
            seed, _search = self._discovery
            self._run_counter += 1
            run_output = os.path.join(self.output_root, f"run_{self._run_counter:03d}_{uuid.uuid4().hex[:8]}")
            report = self._pipeline_fn(
                user_input=seed.raw_input,
                signature_text=self._config.signature_text,
                preferred_side=self._config.preferred_side,
                keep_decorative=self._config.keep_decorative,
                pick_index=self._config.pick_index,
                output_dir=run_output,
                discovery=self._discovery,
                strict_pick=True,
                require_safe_signature=False,
            )
            with self._lock:
                self.report = report
                self.state = "completed"
                selected = (report.get("stage2_oshwhub") or {}).get("selected_project") or {}
                signature = (report.get("stage3_eda_audit") or {}).get("signature") or {}
                actual_side = "背面 / Bottom" if signature.get("side") == "bottom" else "正面 / Top"
                preferred_side = "背面" if self._config.preferred_side == "bottom" else "正面"
                qq_groups = selected.get("qq_groups") or []
                qq_links = [group.get("url") for group in qq_groups if group.get("url")]
                qq_numbers = [group.get("number") for group in qq_groups if group.get("number") and not group.get("url")]
                qq_notice = ""
                if qq_links or qq_numbers:
                    bits = qq_links + [f"群号 {number}" for number in qq_numbers]
                    qq_notice = "项目 QQ 交流群：" + "；".join(bits)
                self._add_message(
                    "assistant",
                    "本轮已生成，产物已保存；签名几何预检仅供参考，不阻断导出。\n"
                    f"项目：{selected.get('name') or '本地 EDA 工程'}\n"
                    f"签名：{signature.get('text', self._config.signature_text)}｜本地几何避障预检：{'通过' if signature.get('drc_passed') else '仅供参考，未通过也已导出'}\n"
                    f"实际落面：{actual_side}（首选{preferred_side}；密集板会按安全位置调整）\n"
                    f"{qq_notice}\n\n"
                    "右侧可打开 7 层 3D 工作台，并下载立创商城 BOM 与 JSON 报告。还可以继续输入「签名改成 xxx」「印背面」，再说「重新生成」。",
                    kind="result",
                )
        except Exception as exc:
            with self._lock:
                self.state = "error"
                self.error = str(exc)
                self._add_message("assistant", f"执行未完成：{exc}\n\n可调整候选或设置后回复「重新生成」。已有原始工程不会被 Web 会话直接覆盖。", kind="error")
        finally:
            self._busy = False
            self.updated_at = _utc_now()

    def _submit(self, fn: Callable[[], None], background: bool) -> None:
        self._busy = True
        self.updated_at = _utc_now()
        if not background:
            fn()
            return
        if self._executor is not None:
            self._executor.submit(fn)
            return
        thread = threading.Thread(target=fn, name=f"firstboard-{self.session_id[:8]}", daemon=True)
        thread.start()

    def _reset(self) -> None:
        self._discovery = None
        self._selection_confirmed = False
        self._config = AgentConfig()
        self.state = "idle"
        self.error = None
        self.report = None
        self.candidates = []
        self._add_message("assistant", "会话上下文已重置。请发来新的视频链接或硬件外观描述。")

    def _status_text(self) -> str:
        labels = {
            "idle": "等待输入种草线索",
            "discovering": "正在识别与检索",
            "awaiting_choice": "等待选择候选",
            "ready": "候选与参数已就绪",
            "running": "正在生成工程与交付物",
            "completed": "本轮已完成，可继续调整",
            "error": "上一步未完成，可按提示重试",
        }
        return f"当前状态：{labels.get(self.state, self.state)}｜候选 {len(self.candidates)} 个｜签名「{self._config.signature_text}」｜{self._config.preferred_side}｜{'保留' if self._config.keep_decorative else '隐藏'}装饰丝印。"

    @staticmethod
    def _help_text() -> str:
        return (
            "你可以这样说：\n"
            "•「刷到一个透明小方块，里面太空人会转」→ 发现候选\n"
            "•「选第 2 个」→ 确认开源方案\n"
            "•「签名改成 My First PCB」→ 调整纪念签名\n"
            "•「印背面」/「印正面」→ 调整优先丝印面\n"
            "•「隐藏装饰丝印」/「保留装饰丝印」→ 调整装饰保留策略\n"
            "•「开始生成」/「重新生成」→ 调用真实流水线\n"
            "•「状态」/「重新开始」→ 查询或重置会话"
        )

    def artifact_path(self, kind: str) -> Optional[Path]:
        """只返回当前会话输出目录内、由真实报告登记的三种产物。"""
        if not self.report:
            return None
        deliverables = self.report.get("stage4_deliverables") or {}
        key = {"workbench": "workbench_3d_html", "bom": "lcsc_bom_csv", "report": "report_json"}.get(kind)
        if not key or not deliverables.get(key):
            return None
        try:
            root = Path(self.output_root).resolve()
            path = Path(deliverables[key]).resolve()
            path.relative_to(root)
            if path.is_file():
                return path
        except (OSError, ValueError):
            return None
        return None
