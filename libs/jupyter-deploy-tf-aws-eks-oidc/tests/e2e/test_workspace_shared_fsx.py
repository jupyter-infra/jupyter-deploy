"""E2E tests for the FSx for Lustre shared storage of the EKS OIDC template: the POSIX suite (shared_posix_storage)."""

from .constants import ORDER_SHARED_FSX
from .shared_posix_storage import FSX, PosixStorageSuite


class TestSharedFsx(PosixStorageSuite):
    storage = FSX
    order = ORDER_SHARED_FSX
