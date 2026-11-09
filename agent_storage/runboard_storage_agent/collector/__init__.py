"""수집기 팩토리."""

from __future__ import annotations

from runboard_storage_agent.collector.base import Collector
from runboard_storage_agent.config import AgentConfig


def make_collector(cfg: AgentConfig) -> Collector:
    if cfg.collector == "fake":
        from runboard_storage_agent.collector.fake import FakeCollector

        return FakeCollector(
            node_name=cfg.node_name,
            node_id=cfg.node_id,
            degraded=cfg.fake.degraded,
            interval=cfg.interval,
        )
    if cfg.collector == "system":
        from runboard_storage_agent.collector.system import SystemCollector

        return SystemCollector(cfg)
    raise ValueError(f"알 수 없는 collector: {cfg.collector}")


__all__ = ["Collector", "make_collector"]
