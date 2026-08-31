"""Client-side helpers for writing a student's institutional email into Banner.

Two backends: `oracle` writes GOREMAL directly with the account the DBA issued,
`client` posts to the ORDS endpoint. `BannerEmailService` picks between them.
"""

from app.banner.client import BannerEmailApiClient, BannerEmailApiConfig, BannerEmailApiError
from app.banner.oracle import BannerOracleClient, BannerOracleConfig, BannerOracleError
from app.banner.models import BannerEmailUpdate, normalize_email_address, normalize_student_id, normalize_update

__all__ = [
    "BannerEmailApiClient",
    "BannerEmailApiConfig",
    "BannerEmailApiError",
    "BannerEmailUpdate",
    "BannerOracleClient",
    "BannerOracleConfig",
    "BannerOracleError",
    "normalize_email_address",
    "normalize_student_id",
    "normalize_update",
]
