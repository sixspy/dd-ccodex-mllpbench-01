"""接收管线：MLLP 解帧 → HL7 扫描 → 路由 → 落册。"""

from __future__ import annotations

import json
from dataclasses import dataclass, field

from mllpbench.framing.mllp_codec import (
    MllpFrameError,
    frame_is_complete,
    unwrap_lenient,
    wrap_hl7_body,
)
from mllpbench.framing.stream_scanner import MISSING_SB, HeadlessFragment, scan_stream
from mllpbench.hl7.scanner import Hl7ScanError, scan_message
from mllpbench.hl7.validators import (
    validate_ack_code,
    validate_obr_chain,
    validate_pid_registered,
    validate_structure,
    validate_version,
)
from mllpbench.ledger.book import LandingBook
from mllpbench.ledger.status_codes import IN_TRANSIT, LANDED, REJECTED
from mllpbench.router.engine import RouterEngine
from mllpbench.settings import QUEUE_HARD_LIMIT, QUEUE_SOFT_LIMIT
from mllpbench.store.repos import PatientRepo, QueueStatsRepo, RejectRepo, dumps_issues


@dataclass
class IngestReport:
    frames: int = 0
    message_id: int | None = None
    control_id: str = ""
    status: str = ""
    issues: list[str] = field(default_factory=list)
    route_profile: str = ""
    next_hop: str = ""


class IngestPipeline:
    def __init__(self, store) -> None:
        self.store = store
        self.book = LandingBook(store)
        self.patients = PatientRepo(store)
        self.rejects = RejectRepo(store)
        self.queue = QueueStatsRepo(store)
        self.router = RouterEngine()

    def ingest_bytes(self, blob: bytes, *, source_facility: str = "LAB") -> list[IngestReport]:
        scan = scan_stream(blob)
        reports: list[IngestReport] = []

        # 乙路径（锁定）：缺起始块 0x0B 的无头残帧精准剥离进拒收廊，
        # 单独持久化计数，绝不进入正式落地册；同批好帧不受牵连。
        for fragment in scan.headless:
            reports.append(self._reject_headless(fragment))

        for frame in scan.frames:
            reports.append(self.ingest_text(frame.text(), source_facility=source_facility))

        # 既无完备帧、也无可界定残帧时（如纯不完整流尾），保留诊断报告。
        if scan.issues and not reports:
            reports.append(IngestReport(issues=scan.issues))
        return reports

    def _reject_headless(self, fragment: HeadlessFragment) -> IngestReport:
        """把无头残帧落拒收廊：独立核算，不写落地册。"""
        report = IngestReport()
        report.issues.append(MISSING_SB)
        report.status = REJECTED
        # 残帧无 SB，HL7 控制号不可信；尽力提取，提取不到留空由拒收廊显示“无控制号”。
        control_id = self._best_effort_control_id(fragment.text())
        report.control_id = control_id
        detail = json.dumps(
            {
                "reason": MISSING_SB,
                "offset": fragment.offset,
                "byte_length": len(fragment.raw),
                "hex_head": fragment.raw[:16].hex(),
            },
            ensure_ascii=False,
        )
        self.rejects.add(control_id, MISSING_SB, detail)
        return report

    @staticmethod
    def _best_effort_control_id(text: str) -> str:
        """从残帧文本里尽力捞 MSH-10 控制号；捞不到返回空串。"""
        try:
            msg = scan_message(text)
        except Hl7ScanError:
            return ""
        return msg.control_id()

    def ingest_text(self, text: str, *, source_facility: str = "LAB") -> IngestReport:
        report = IngestReport()
        try:
            msg = scan_message(text)
        except Hl7ScanError as err:
            report.issues.append(str(err))
            self.rejects.add("", "hl7_scan", str(err))
            report.status = REJECTED
            return report
        control_id = msg.control_id()
        report.control_id = control_id
        report.issues.extend(msg.issues)
        report.issues.extend(validate_structure(msg))
        report.issues.extend(validate_version(msg))
        report.issues.extend(validate_pid_registered(msg, self.patients.all_ids()))
        report.issues.extend(validate_obr_chain(msg))
        decision = self.router.decide(msg, source_facility=source_facility)
        report.route_profile = decision.profile_code
        report.next_hop = decision.next_hop
        report.issues.extend(decision.issues)
        depth = self.book.messages.count_in_transit()
        self.queue.bump_depth(depth + 1)
        if depth >= QUEUE_SOFT_LIMIT:
            report.issues.append("quota_soft")
        if depth >= QUEUE_HARD_LIMIT:
            report.issues.append("quota_hard")
        status = IN_TRANSIT if decision.accepted else REJECTED
        if decision.accepted and not report.issues:
            status = LANDED
        message_id = self.book.record_inbound(
            control_id=control_id or f"anon-{len(text)}",
            message_type=msg.message_type(),
            payload_text=text,
            route_profile=decision.profile_code,
            status=status,
            issues_json=dumps_issues(report.issues),
        )
        report.message_id = message_id
        report.status = status
        if status == REJECTED:
            self.rejects.add(control_id, "route_or_validate", json.dumps(report.issues, ensure_ascii=False))
        return report

    def ingest_ack_only(self, text: str) -> IngestReport:
        report = IngestReport()
        try:
            msg = scan_message(text)
        except Hl7ScanError as err:
            report.issues.append(str(err))
            return report
        msa = msg.segment("MSA")
        if msa is None:
            report.issues.append("ack_without_msa")
        else:
            code = msa.fields[1] if len(msa.fields) > 1 else ""
            report.issues.extend(validate_ack_code(code))
        control_id = msg.control_id()
        report.control_id = control_id
        parent = self.book.by_control(control_id)
        if parent is None:
            report.issues.append("ack_without_msg")
        return report

    def wrap_preview(self, text: str) -> dict:
        try:
            raw = wrap_hl7_body(text)
        except MllpFrameError as err:
            return {"ok": False, "frame_complete": False, "error": str(err)}
        frame, rest, warnings = unwrap_lenient(raw)
        # 帧界齐套与否必须显式给出：缺 SB 等帧界硬伤不得挂齐套绿标。
        complete = frame_is_complete(raw) and not warnings
        return {
            "ok": complete,
            "frame_complete": complete,
            "byte_length": len(raw),
            "warnings": warnings,
            "rest_length": len(rest),
            "frame_bytes": len(frame.payload) if frame else 0,
        }

    def preview_bytes(self, blob: bytes) -> dict:
        """对任意原始字节做入站齐套预览（含缺起始块残流）。

        三张面之一：残帧一律 ``frame_complete=False``，与拒收廊/落地册口径一致。
        """
        scan = scan_stream(blob)
        headless = [
            {
                "reason": frag.reason,
                "offset": frag.offset,
                "byte_length": len(frag.raw),
                "hex_head": frag.raw[:16].hex(),
            }
            for frag in scan.headless
        ]
        complete = not scan.headless and bool(scan.frames) and not scan.leftover
        return {
            "ok": complete,
            "frame_complete": complete,
            "frames": len(scan.frames),
            "headless_fragments": len(scan.headless),
            "headless": headless,
            "leftover_bytes": len(scan.leftover),
            "issues": scan.issues,
        }
