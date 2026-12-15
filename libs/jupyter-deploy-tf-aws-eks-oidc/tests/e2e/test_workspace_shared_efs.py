"""E2E tests for the EFS shared storage of the EKS OIDC template: the POSIX suite (shared_posix_storage)."""

from .constants import ORDER_SHARED_EFS
from .shared_posix_storage import EFS, PosixStorageSuite


class TestSharedEfs(PosixStorageSuite):
    storage = EFS
    order = ORDER_SHARED_EFS
