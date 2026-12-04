"""Optional cloud brain package for explicit /deep queries."""

from app.cloud.context import CLOUD_SYSTEM_PROMPT, CloudPreview, build_cloud_messages
from app.cloud.log import CloudLog, default_cloud_log_path
from app.cloud.pending import PendingCloudRequest, PendingCloudRequests
from app.cloud.service import (
    CLOUD_ENABLE_INSTRUCTIONS,
    CloudConfig,
    CloudService,
    create_cloud_service,
    record_cloud_turn,
)

__all__ = [
    "CLOUD_ENABLE_INSTRUCTIONS",
    "CLOUD_SYSTEM_PROMPT",
    "CloudConfig",
    "CloudLog",
    "CloudPreview",
    "CloudService",
    "PendingCloudRequest",
    "PendingCloudRequests",
    "build_cloud_messages",
    "create_cloud_service",
    "default_cloud_log_path",
    "record_cloud_turn",
]
