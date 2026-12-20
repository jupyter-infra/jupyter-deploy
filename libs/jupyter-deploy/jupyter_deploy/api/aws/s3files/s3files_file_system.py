from __future__ import annotations

from mypy_boto3_s3files.client import S3FilesClient
from mypy_boto3_s3files.type_defs import GetFileSystemResponseTypeDef


def describe_file_systems_allow_missing(
    s3files_client: S3FilesClient, file_system_ids: list[str]
) -> list[GetFileSystemResponseTypeDef]:
    """Describe specific S3 Files file systems, skipping any that no longer exist."""
    described: list[GetFileSystemResponseTypeDef] = []
    for file_system_id in file_system_ids:
        if not file_system_id:
            continue
        try:
            described.append(s3files_client.get_file_system(fileSystemId=file_system_id))
        except s3files_client.exceptions.ResourceNotFoundException:
            continue
    return described
