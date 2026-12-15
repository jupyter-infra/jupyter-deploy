"""E2E tests for the S3 Files shared storage of the EKS OIDC template: the POSIX suite (shared_posix_storage)."""

from .constants import ORDER_SHARED_S3FILES
from .shared_posix_storage import S3FILES, PosixStorageSuite


class TestSharedS3Files(PosixStorageSuite):
    storage = S3FILES
    order = ORDER_SHARED_S3FILES
