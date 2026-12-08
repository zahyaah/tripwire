"""passk-metrics: pass^k, agent tokens and agent latency from recorded τ²-bench traces.

Reads traces only. Never imports `tau2`, `agents`, or `tripwire.bench` (SPEC-passk-metrics.md).
"""

from __future__ import annotations

from tripwire.metrics.passk import (
    GroupMetrics,
    MetricsInputError,
    MetricsReport,
    TaskMetrics,
    build_report,
    pass_hat_k,
    render_table,
)

__all__ = [
    "GroupMetrics",
    "MetricsInputError",
    "MetricsReport",
    "TaskMetrics",
    "build_report",
    "pass_hat_k",
    "render_table",
]
