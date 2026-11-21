"""수집기 팩토리."""

from __future__ import annotations

from runboard_agent.collector.base import Collector
from runboard_agent.config import AgentConfig


def make_collector(cfg: AgentConfig) -> Collector:
    if cfg.collector == "fake":
        from runboard_agent.collector.fake import FakeCollector

        return FakeCollector(
            node_name=cfg.node_name,
            node_id=cfg.node_id,
            gpu_count=cfg.fake.gpu_count,
            churn=cfg.fake.churn,
            boot_id=cfg.fake.boot_id,
        )
    if cfg.collector == "nvml":
        from runboard_agent.collector.nvml import NvmlCollector

        return NvmlCollector(node_name=cfg.node_name, node_id=cfg.node_id)
    raise ValueError(f"알 수 없는 collector: {cfg.collector}")


def make_ports(cfg: AgentConfig):
    """포트 현황 워커 (collector/ports.py). ports = false 면 None."""
    if not cfg.ports:
        return None
    from runboard_agent.collector.ports import PortWorker, SystemPortSource

    if cfg.collector == "fake":
        from runboard_agent.collector.fake import FakePortSource

        return PortWorker(FakePortSource(cfg.node_name), cfg.ports_interval)
    return PortWorker(SystemPortSource(), cfg.ports_interval)


__all__ = ["Collector", "make_collector", "make_ports"]
