"""Client-side integration helpers for the narrow Banner student email API."""

from app.banner.client import BannerEmailApiClient, BannerEmailApiConfig, BannerEmailApiError
from app.banner.models import BannerEmailUpdate, normalize_email_address, normalize_student_id, normalize_update

__all__ = [
    "BannerEmailApiClient",
    "BannerEmailApiConfig",
    "BannerEmailApiError",
    "BannerEmailUpdate",
    "normalize_email_address",
    "normalize_student_id",
    "normalize_update",
]
