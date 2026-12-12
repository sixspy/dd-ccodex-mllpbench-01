"""MLLP 帧编解码（自研，不依赖第三方 HL7 库）。"""

from __future__ import annotations

from dataclasses import dataclass

from mllpbench.framing.constants import CR, EB, MAX_FRAME_BYTES, SB


class MllpFrameError(ValueError):
    """帧级错误。"""


@dataclass(frozen=True)
class MllpFrame:
    payload: bytes
    raw: bytes

    def text(self, encoding: str = "utf-8") -> str:
        return self.payload.decode(encoding, errors="replace")


def wrap_hl7_body(body: str, encoding: str = "utf-8") -> bytes:
    """把 HL7 文本包进 MLLP 帧。"""
    payload = body.encode(encoding)
    if len(payload) > MAX_FRAME_BYTES:
        raise MllpFrameError("载荷超过帧上限")
    return bytes([SB]) + payload + bytes([EB, CR])


def unwrap_single(buffer: bytes) -> tuple[MllpFrame, bytes]:
    """从缓冲区剥出一帧，返回剩余尾缀。"""
    if not buffer:
        raise MllpFrameError("空缓冲")
    try:
        start = buffer.index(SB)
    except ValueError as exc:
        raise MllpFrameError("缺少起始块") from exc
    if start > 0:
        buffer = buffer[start:]
        start = 0
    tail = buffer[1:]
    try:
        eb_idx = tail.index(EB)
    except ValueError as exc:
        raise MllpFrameError("缺少结束块") from exc
    payload = tail[:eb_idx]
    if len(payload) > MAX_FRAME_BYTES:
        raise MllpFrameError("帧载荷过长")
    frame_end = 1 + eb_idx + 1
    if frame_end < len(buffer) and buffer[frame_end] == CR:
        frame_end += 1
    raw = buffer[:frame_end]
    rest = buffer[frame_end:]
    return MllpFrame(payload=payload, raw=raw), rest


def unwrap_lenient(buffer: bytes) -> tuple[MllpFrame | None, bytes, list[str]]:
    """宽松扫描：无起始块时返回警告而不抛错（供诊断台展示）。

    注意：``missing_sb`` 属帧界硬伤而非可忽略提示，调用方必须让
    ``frame_complete`` 为 False，禁止在入站预览挂齐套绿标。
    """
    warnings: list[str] = []
    if not buffer:
        return None, b"", warnings
    if SB not in buffer:
        warnings.append("missing_sb")
        return None, buffer, warnings
    try:
        frame, rest = unwrap_single(buffer)
        return frame, rest, warnings
    except MllpFrameError as err:
        warnings.append(str(err))
        return None, buffer, warnings


def frame_is_complete(buffer: bytes) -> bool:
    """严格齐套判定：必须 SB 起、EB（可随 CR）止，且 SB 内载荷可界定。"""
    if not buffer or buffer[0] != SB:
        return False
    try:
        frame, rest = unwrap_single(buffer)
    except MllpFrameError:
        return False
    # SB 起、EB 止且解出整帧即齐套；允许尾部还有后续帧字节。
    return frame is not None and len(frame.raw) >= 3