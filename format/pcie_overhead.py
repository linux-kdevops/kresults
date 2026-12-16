# SPDX-License-Identifier: copyleft-next-0.3.1
"""PCIe and NVMe wire-protocol overhead and throughput ceiling calculations.

Formulas are verified against PCIe Base Spec 5.0, 6.4, and 7.0, NVMe Base Spec
2.1/2.3, and NVMe over PCIe Transport Spec 1.3. Bandwidth values (`bw_gbps` and
`bw_bound_gbps`) are decimal GB/s (10^9 B/s) matching PCIe GT/s link rates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

IoType = Literal["read", "write"]

# TLP mode (PCIe Gen1-Gen5, PCIe Base Spec 5.0)
ENCODING_EFF_8B_10B = 8.0 / 10.0
ENCODING_EFF_128B_130B = 128.0 / 130.0
TLP_OH_3DW = 20  # STP(4) + 3DW header(12) + LCRC(4)
TLP_OH_4DW = 24  # STP(4) + 4DW header(16) + LCRC(4)
NVME_CTRL_OH = 220  # SQ DB(24)+SQE MRd(24)+SQE CplD(84)+CQE(40)+MSI-X(24)+CQ DB(24)
NVME_CTRL_OH_H2D = 132  # SQ DB(24) + SQE CplD(84) + CQ DB(24)
NVME_CTRL_OH_D2H = 88  # SQE MRd(24) + CQE(40) + MSI-X(24)
SKP_FACTOR = 1.0 - 1.0 / 371.0
DLLP_FACTOR = 0.97

# FLIT mode (PCIe Gen6-Gen7, PCIe Base Spec 6.4/7.0)
ENCODING_EFF_1B_1B = 1.0
FLIT_SIZE = 256
FLIT_TLP_CAPACITY = 236
FLIT_TLP_OH_3DW = 12
FLIT_TLP_OH_4DW = 16
NVME_CTRL_OH_FLIT = 172  # Same 6 NVMe control TLPs without STP/LCRC wrappers
NVME_CTRL_OH_FLIT_H2D = 108
NVME_CTRL_OH_FLIT_D2H = 64
FLIT_SKP_INTERVALS: dict[int, int] = {16: 748, 8: 374, 4: 187, 2: 93, 1: 46}
FLIT_SKP_BYTES = 40

DEFAULT_MRRS = 4096
MPS_VALUES: tuple[int, ...] = (128, 256, 512)
PAYLOAD_SIZES: tuple[int, ...] = (
    512,
    4096,
    8192,
    16384,
    32768,
    65536,
    131072,
    262144,
    524288,
    1048576,
)
_SPEED_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*GT/s\b", re.IGNORECASE)
_BYTES_PER_GB = 1e9
_BITS_PER_BYTE = 8.0


@dataclass(frozen=True, slots=True)
class LinkGen:
    """PCIe generation link parameters."""

    gen_label: str
    gt_s: float
    enc_eff: float
    flit_mode: bool


@dataclass(frozen=True, slots=True)
class LinkConfig:
    """Negotiated PCIe link and DMA transfer parameters."""

    speed_str: str
    lanes: int
    mps: int
    mrrs: int = DEFAULT_MRRS


@dataclass(frozen=True, slots=True)
class IoOverhead:
    """Single-point PCIe/NVMe protocol overhead and throughput ceiling summary."""

    oh_pct: float
    bw_gbps: float
    bw_bound_gbps: float
    iops: float
    iops_bound: float


SPEED_TO_GEN: dict[float, LinkGen] = {
    2.5: LinkGen("Gen1", 2.5, ENCODING_EFF_8B_10B, flit_mode=False),
    5.0: LinkGen("Gen2", 5.0, ENCODING_EFF_8B_10B, flit_mode=False),
    8.0: LinkGen("Gen3", 8.0, ENCODING_EFF_128B_130B, flit_mode=False),
    16.0: LinkGen("Gen4", 16.0, ENCODING_EFF_128B_130B, flit_mode=False),
    32.0: LinkGen("Gen5", 32.0, ENCODING_EFF_128B_130B, flit_mode=False),
    64.0: LinkGen("Gen6", 64.0, ENCODING_EFF_1B_1B, flit_mode=True),
    128.0: LinkGen("Gen7", 128.0, ENCODING_EFF_1B_1B, flit_mode=True),
}


def _ceil_div(numerator: int, denominator: int) -> int:
    """Return exact integer ceiling division for positive integers."""
    return (numerator + denominator - 1) // denominator


def _require_positive(name: str, value: float) -> None:
    """Raise ValueError when value is not strictly positive."""
    if value <= 0:
        msg = f"{name} must be positive, got {value}"
        raise ValueError(msg)


def link_bandwidth(gt_s: float, enc_eff: float, lanes: int) -> float:
    """Return effective unidirectional link bandwidth in bytes per second."""
    _require_positive("gt_s", gt_s)
    _require_positive("enc_eff", enc_eff)
    _require_positive("lanes", lanes)
    return gt_s * _BYTES_PER_GB / _BITS_PER_BYTE * enc_eff * lanes


def flit_skp_factor(lanes: int) -> float:
    """Return the SKP ordered-set efficiency factor in FLIT mode."""
    if lanes not in FLIT_SKP_INTERVALS:
        msg = f"unsupported PCIe lane width for FLIT mode: {lanes}"
        raise ValueError(msg)
    interval = FLIT_SKP_INTERVALS[lanes]
    total = interval * FLIT_SIZE + FLIT_SKP_BYTES
    return (interval * FLIT_SIZE) / total


def read_wire_bytes(payload: int, mps: int) -> int:
    """Return total wire bytes for one NVMe Read IO in TLP mode (Gen1-Gen5)."""
    _require_positive("payload", payload)
    _require_positive("mps", mps)
    num_data_tlps = _ceil_div(payload, mps)
    return payload + num_data_tlps * TLP_OH_4DW + NVME_CTRL_OH


def write_wire_bytes(payload: int, mps: int, *, mrrs: int = DEFAULT_MRRS) -> int:
    """Return total wire bytes for one NVMe Write IO in TLP mode (Gen1-Gen5)."""
    _require_positive("payload", payload)
    _require_positive("mps", mps)
    _require_positive("mrrs", mrrs)
    num_data_tlps = _ceil_div(payload, min(mps, mrrs))
    num_mrds = _ceil_div(payload, mrrs)
    return payload + num_data_tlps * TLP_OH_3DW + num_mrds * TLP_OH_4DW + NVME_CTRL_OH


def read_direction_bytes(payload: int, mps: int) -> tuple[int, int]:
    """Return (host-to-device, device-to-host) wire bytes of one Read IO (TLP)."""
    _require_positive("payload", payload)
    _require_positive("mps", mps)
    num_data_tlps = _ceil_div(payload, mps)
    return (NVME_CTRL_OH_H2D, payload + num_data_tlps * TLP_OH_4DW + NVME_CTRL_OH_D2H)


def write_direction_bytes(
    payload: int, mps: int, *, mrrs: int = DEFAULT_MRRS
) -> tuple[int, int]:
    """Return (host-to-device, device-to-host) wire bytes of one Write IO (TLP)."""
    _require_positive("payload", payload)
    _require_positive("mps", mps)
    _require_positive("mrrs", mrrs)
    num_data_tlps = _ceil_div(payload, min(mps, mrrs))
    num_mrds = _ceil_div(payload, mrrs)
    return (
        payload + num_data_tlps * TLP_OH_3DW + NVME_CTRL_OH_H2D,
        num_mrds * TLP_OH_4DW + NVME_CTRL_OH_D2H,
    )


def flit_read_wire_bytes(payload: int, mps: int) -> int:
    """Return total wire bytes for one NVMe Read IO in FLIT mode (Gen6+)."""
    _require_positive("payload", payload)
    _require_positive("mps", mps)
    num_data_tlps = _ceil_div(payload, mps)
    tlp_bytes = payload + num_data_tlps * FLIT_TLP_OH_4DW + NVME_CTRL_OH_FLIT
    return _ceil_div(tlp_bytes, FLIT_TLP_CAPACITY) * FLIT_SIZE


def flit_write_wire_bytes(payload: int, mps: int, *, mrrs: int = DEFAULT_MRRS) -> int:
    """Return total wire bytes for one NVMe Write IO in FLIT mode (Gen6+)."""
    _require_positive("payload", payload)
    _require_positive("mps", mps)
    _require_positive("mrrs", mrrs)
    num_data_tlps = _ceil_div(payload, min(mps, mrrs))
    num_mrds = _ceil_div(payload, mrrs)
    tlp_bytes = (
        payload
        + num_data_tlps * FLIT_TLP_OH_3DW
        + num_mrds * FLIT_TLP_OH_4DW
        + NVME_CTRL_OH_FLIT
    )
    return _ceil_div(tlp_bytes, FLIT_TLP_CAPACITY) * FLIT_SIZE


def flit_read_direction_bytes(payload: int, mps: int) -> tuple[float, float]:
    """Return (host-to-device, device-to-host) wire bytes of one Read IO (FLIT)."""
    _require_positive("payload", payload)
    _require_positive("mps", mps)
    num_data_tlps = _ceil_div(payload, mps)
    scale = FLIT_SIZE / FLIT_TLP_CAPACITY
    return (
        NVME_CTRL_OH_FLIT_H2D * scale,
        (payload + num_data_tlps * FLIT_TLP_OH_4DW + NVME_CTRL_OH_FLIT_D2H) * scale,
    )


def flit_write_direction_bytes(
    payload: int, mps: int, *, mrrs: int = DEFAULT_MRRS
) -> tuple[float, float]:
    """Return (host-to-device, device-to-host) wire bytes of one Write IO (FLIT)."""
    _require_positive("payload", payload)
    _require_positive("mps", mps)
    _require_positive("mrrs", mrrs)
    num_data_tlps = _ceil_div(payload, min(mps, mrrs))
    num_mrds = _ceil_div(payload, mrrs)
    scale = FLIT_SIZE / FLIT_TLP_CAPACITY
    return (
        (payload + num_data_tlps * FLIT_TLP_OH_3DW + NVME_CTRL_OH_FLIT_H2D) * scale,
        (num_mrds * FLIT_TLP_OH_4DW + NVME_CTRL_OH_FLIT_D2H) * scale,
    )


def overhead_pct(payload: int, wire_bytes: float) -> float:
    """Return protocol overhead as a percentage of total wire bytes."""
    _require_positive("payload", payload)
    _require_positive("wire_bytes", wire_bytes)
    return (wire_bytes - payload) / wire_bytes * 100.0


def link_gen_from_speed(speed_str: str) -> LinkGen | None:
    """Map a sysfs PCIe link speed string (e.g. '16.0 GT/s PCIe') to LinkGen."""
    match = _SPEED_RE.match(speed_str)
    if match is None:
        return None
    return SPEED_TO_GEN.get(float(match.group(1)))


def _wire_and_busy(
    link: LinkGen,
    mps: int,
    mrrs: int,
    payload: int,
    io_type: IoType,
) -> tuple[int, float]:
    """Return (total_wire_bytes, busier_direction_bytes) for one NVMe IO."""
    if link.flit_mode:
        if io_type == "read":
            return (
                flit_read_wire_bytes(payload, mps),
                max(flit_read_direction_bytes(payload, mps)),
            )
        return (
            flit_write_wire_bytes(payload, mps, mrrs=mrrs),
            max(flit_write_direction_bytes(payload, mps, mrrs=mrrs)),
        )
    if io_type == "read":
        return (
            read_wire_bytes(payload, mps),
            float(max(read_direction_bytes(payload, mps))),
        )
    return (
        write_wire_bytes(payload, mps, mrrs=mrrs),
        float(max(write_direction_bytes(payload, mps, mrrs=mrrs))),
    )


def io_overhead_summary(
    cfg: LinkConfig,
    payload: int,
    io_type: IoType,
) -> IoOverhead | None:
    """Return single-point overhead and BW/IOPS bounds, or None if invalid."""
    link = link_gen_from_speed(cfg.speed_str)
    if (
        link is None
        or cfg.lanes not in FLIT_SKP_INTERVALS
        or cfg.mps <= 0
        or cfg.mrrs <= 0
        or payload <= 0
        or io_type not in ("read", "write")
    ):
        return None
    raw_lbw = link_bandwidth(link.gt_s, link.enc_eff, cfg.lanes)
    if link.flit_mode:
        lbw = raw_lbw * flit_skp_factor(cfg.lanes)
        lbw_bound = lbw
    else:
        lbw_bound = raw_lbw * SKP_FACTOR
        lbw = lbw_bound * DLLP_FACTOR
    wire, busy = _wire_and_busy(link, cfg.mps, cfg.mrrs, payload, io_type)
    iops_val = lbw / wire
    iops_bound = lbw_bound / busy
    return IoOverhead(
        oh_pct=overhead_pct(payload, wire),
        bw_gbps=iops_val * payload / _BYTES_PER_GB,
        bw_bound_gbps=iops_bound * payload / _BYTES_PER_GB,
        iops=iops_val,
        iops_bound=iops_bound,
    )
