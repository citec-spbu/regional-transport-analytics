from .schemas import (
    CommandType,
    EventType,
    TaskStatus,
    ErrorCode,
    SUPPORTED_TRANSPORTS,
    MapPoint,
    AreaPayload,
    StartCommandPayload,
    CancelCommandPayload,
    StatusEventPayload,
    NodePayload,
    EdgePayload,
    GraphPayload,
    MetricItem,
    ErrorPayload,
    ResultEventPayload,
    KafkaEnvelope,
)
from .consumer import CommandConsumer
from .producer import EventProducer
from .transport import KafkaTransportInterface, MockKafkaTransport, AioKafkaTransport
from .offset_tracker import PartitionOffsetTracker


def __getattr__(name):
    # DTO/repository imports must not eagerly import the worker back into themselves.
    if name in {"AnalysisWorker", "run_worker_async", "run_worker_cli"}:
        from . import worker
        return getattr(worker, name)
    raise AttributeError(name)

__all__ = [
    "CommandType",
    "EventType",
    "TaskStatus",
    "ErrorCode",
    "SUPPORTED_TRANSPORTS",
    "MapPoint",
    "AreaPayload",
    "StartCommandPayload",
    "CancelCommandPayload",
    "StatusEventPayload",
    "NodePayload",
    "EdgePayload",
    "GraphPayload",
    "MetricItem",
    "ErrorPayload",
    "ResultEventPayload",
    "KafkaEnvelope",
    "CommandConsumer",
    "EventProducer",
    "KafkaTransportInterface",
    "MockKafkaTransport",
    "AioKafkaTransport",
    "AnalysisWorker",
    "run_worker_async",
    "run_worker_cli",
    "PartitionOffsetTracker",
]
