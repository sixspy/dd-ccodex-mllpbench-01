"""切口 01 · 段型 FRAME · mllp_short_sb。

处置口径（mllpbench-01，一经选定不得调头）：**乙路径 · 廊道暂存**。
缺起始块 ``0x0B`` 的无头残帧由帧界识别面（``stream_scanner``）精准剥离，
经接收管线持久化进拒收廊（reason=``mllp_missing_sb``）单独计数；
同批起止定界完备且 HL7 校验通过的消息照常写正式落地册，两册独立核算。
入站预览对残帧一律 ``frame_complete=False``，不挂齐套绿标。
"""
from __future__ import annotations

CUT_ID = 1
SEG_TYPE = "FRAME"
SLUG = "mllp_short_sb"
TITLE = "起始块缺失仍解包"
SYMPTOM = "VT 前缺字节仍被当成整帧"
H3_AXIS = "拒收整流 vs 廊道暂存"
POLICY = "corridor_quarantine"  # 乙路径：残帧单独进拒收廊，不连坐同批好帧


def wired() -> bool:
    return True


def fault_card() -> dict:
    return {
        "cut_id": CUT_ID,
        "seg_type": SEG_TYPE,
        "slug": SLUG,
        "title": TITLE,
        "symptom": SYMPTOM,
        "h3_axis": H3_AXIS,
        "policy": POLICY,
        "wired": wired(),
    }
