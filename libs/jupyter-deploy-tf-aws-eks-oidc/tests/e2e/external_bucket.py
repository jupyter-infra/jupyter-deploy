"""A bucket the deployment does not own, for the workspace_volumes_s3_external cases."""

import secrets
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

import boto3

# Seeded under the prefix the external volume mounts, and outside it.
EXTERNAL_PREFIX = "curated/"
EXTERNAL_SEEDED = {"curated/data.txt": "curated", "raw/skipped.txt": "raw"}


@contextmanager
def external_bucket(region: str) -> Generator[str, None, None]:
    """Create a KMS-encrypted bucket in this account and region, seeded; empty and delete it after."""
    # Untyped, as in test_workspace_s3_mounts: the region is a str, not the stubs' literal.
    s3: Any = boto3.client("s3", region_name=region)
    name = f"jd-e2e-ext-{secrets.token_hex(8)}"
    if region == "us-east-1":
        s3.create_bucket(Bucket=name)
    else:
        s3.create_bucket(Bucket=name, CreateBucketConfiguration={"LocationConstraint": region})
    try:
        s3.put_bucket_encryption(
            Bucket=name,
            ServerSideEncryptionConfiguration={
                "Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "aws:kms"}, "BucketKeyEnabled": True}]
            },
        )
        for key, text in EXTERNAL_SEEDED.items():
            s3.put_object(Bucket=name, Key=key, Body=f"{text}\n".encode())
        yield name
    finally:
        # A page holds at most 1000 keys, the most one delete_objects call takes.
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=name):
            listed = page.get("Contents", [])
            if listed:
                s3.delete_objects(Bucket=name, Delete={"Objects": [{"Key": o["Key"]} for o in listed]})
        s3.delete_bucket(Bucket=name)
