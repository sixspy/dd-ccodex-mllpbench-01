"""字节流上连续切 MLLP 帧。

帧界口径（mllpbench-01 · 乙路径 · 锁定不调头）：
- 一帧必须以起始块 ``0x0B``（SB）开头、以结束块 ``0x1C``（EB，可随 ``0x0D``）收尾。
- 凡在 SB 之外出现、又自带 EB 收尾的字节段，属于**缺起始块的无头残帧**，
  既不允许跳过前导字节硬当整帧解包，也不允许静默吞掉，而是原样记录为
  :class:`HeadlessFragment`，交接收管线精准剥离进拒收廊。
- 只有以 SB 起、EB 止的完备帧才会进入 :attr:`StreamScanResult.frames`。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from mllpbench.framing.constants import EB, SB
from mllpbench.framing.mllp_codec import MllpFrame, MllpFrameError, unwrap_single

# 帧界识别面统一缺陷码：缺起始块 0x0B 的无头残帧
MISSING_SB = "mllp_missing_sb"

@dataclass(frozen=True)
class HeadlessFragment:
    """缺起始块的无头残帧：有结束块收尾，但开头没有 SB。"""

    raw: bytes
    offset: int

    @property
    def reason(self) -> str:
        return MISSING_SB

    def text(self, encoding: str = "utf-8") -> str:
        return self.raw.decode(encoding, errors="replace")


@dataclass
class ScanStats:
    frames: int = 0
    bytes_consumed: int = 0
    skipped_leading: int = 0
    double_eb_hits: int = 0
    headless_fragments: int = 0


@dataclass
class StreamScanResult:
    frames: list[MllpFrame] = field(default_factory=list)
    leftover: bytes = b""
    stats: ScanStats = field(default_factory=ScanStats)
    issues: list[str] = field(default_factory=list)
    headless: list[HeadlessFragment] = field(default_factory=list)


def scan_stream(blob: bytes, *, max_frames: int = 32) -> StreamScanResult:
    """严格扫描字节块：完备帧入 frames，无头残帧入 headless。

    与旧实现的关键差异：SB 之外的字节不再被 ``unwrap_single`` 跳过硬解，
    也不再被静默丢弃；凡能由 EB 界定出边界的无头段一律记为残帧。
    """
    result = StreamScanResult()
    cursor = 0
    total = len(blob)
    while cursor < total and len(result.frames) < max_frames:
        chunk = blob[cursor:]
        try:
            sb_idx = chunk.index(SB)
        except ValueError:
            sb_idx = -1

        if sb_idx < 0:
            # 剩余字节里再无 SB：若有 EB 能界定边界，仍是无头残帧；
            # 否则只是不完整的流尾（等下一批字节），保留为 leftover。
            try:
                eb_idx = chunk.index(EB)
            except ValueError:
                result.leftover = chunk
                break
            fragment = chunk[: eb_idx + 1]
            result.headless.append(HeadlessFragment(raw=fragment, offset=cursor))
            result.stats.headless_fragments += 1
            result.issues.append(MISSING_SB)
            cursor += len(fragment)
            if cursor < total:
                result.leftover = blob[cursor:]
            break

        if sb_idx > 0:
            # SB 之前有游离字节。看它们是否自带 EB 收尾：
            # 有 → 无头残帧；无 → 帧间噪声，计量后跳过，不进任何册。
            prefix = chunk[:sb_idx]
            try:
                eb_in_prefix = prefix.index(EB)
            except ValueError:
                eb_in_prefix = -1
            if eb_in_prefix >= 0:
                fragment = prefix[: eb_in_prefix + 1]
                result.headless.append(HeadlessFragment(raw=fragment, offset=cursor))
                result.stats.headless_fragments += 1
                result.issues.append(MISSING_SB)
                cursor += len(fragment)
                continue
            result.stats.skipped_leading += sb_idx
            result.issues.append(f"skipped_{sb_idx}_bytes_before_sb")
            cursor += sb_idx
            chunk = blob[cursor:]

        try:
            frame, rest = unwrap_single(chunk)
        except MllpFrameError as err:
            result.issues.append(str(err))
            result.leftover = chunk
            break
        result.frames.append(frame)
        result.stats.frames += 1
        consumed = len(chunk) - len(rest)
        result.stats.bytes_consumed += consumed
        cursor += consumed
        if rest.startswith(bytes([EB])):
            result.stats.double_eb_hits += 1
            result.issues.append("double_eb_hint")

    if cursor < total and not result.leftover:
        result.leftover = blob[cursor:]
    return result


def peek_frame_count(blob: bytes) -> int:
    return len(scan_stream(blob, max_frames=64).frames)
