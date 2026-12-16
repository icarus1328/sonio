"""Measurement of memory, and estimates of whether a model fits."""

import subprocess
from dataclasses import dataclass

import psutil

from aep.database.models import ModelConfiguration

MB = 2**20
_RUNTIME_OVERHEAD_MB = 700  # allowance for compute buffers


@dataclass(frozen=True)
class GpuStatus:
    name: str
    total_mb: int
    used_mb: int


@dataclass(frozen=True)
class ResourceSnapshot:
    ram_total_mb: int
    ram_available_mb: int
    gpus: list[GpuStatus]


def gpu_status() -> list[GpuStatus]:
    """NVIDIA GPUs, or an empty list on machines without one."""
    query = ["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"]
    try:
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        done = subprocess.run(query, capture_output=True, text=True, timeout=10, creationflags=flags)
    except (OSError, subprocess.TimeoutExpired):
        return []
    gpus = []
    for line in done.stdout.splitlines() if done.returncode == 0 else []:
        name, total, used = (part.strip() for part in line.rsplit(",", 2))
        if total.isdigit() and used.isdigit():
            gpus.append(GpuStatus(name, int(total), int(used)))
    return gpus


def snapshot() -> ResourceSnapshot:
    memory = psutil.virtual_memory()
    return ResourceSnapshot(memory.total // MB, memory.available // MB, gpu_status())


@dataclass(frozen=True)
class FitEstimate:
    placement: str  # gpu | partial | cpu | too_large | unknown
    required_mb: int | None
    message: str


def estimate_fit(
    model: ModelConfiguration, context_length: int, resources: ResourceSnapshot, ram_reserve_mb: int
) -> FitEstimate:
    """Judges against total GPU memory, since other loaded models can be evicted, and available system memory."""
    if not model.weights_bytes:
        return FitEstimate("unknown", None, "The provider does not report this model's size.")
    cache = (model.kv_bytes_per_token or 0) * context_length
    return judge_fit(model.weights_bytes + cache, context_length, resources, ram_reserve_mb)


def judge_fit(size: int, context_length: int, resources: ResourceSnapshot, ram_reserve_mb: int) -> FitEstimate:
    """Where `size` bytes of weights and conversation would go on this computer."""
    required = size // MB + _RUNTIME_OVERHEAD_MB
    detail = f"about {required / 1024:.1f} GB at a context of {context_length:,} tokens"
    gpu = max((g.total_mb for g in resources.gpus), default=0)
    usable_gpu = max(gpu - 600, 0)  # the desktop and drivers hold some
    if required <= usable_gpu:
        return FitEstimate("gpu", required, f"Needs {detail}; fits in GPU memory.")
    if required - usable_gpu > resources.ram_available_mb - ram_reserve_mb:
        return FitEstimate("too_large", required, f"Needs {detail}; more than the GPU and free memory can hold.")
    if not gpu:
        return FitEstimate("cpu", required, f"Needs {detail}; will run on the CPU, which is much slower.")
    share = round(100 * (required - usable_gpu) / required)
    message = f"Needs {detail}; about {share}% will run on the CPU, which is much slower."
    return FitEstimate("partial", required, message)
