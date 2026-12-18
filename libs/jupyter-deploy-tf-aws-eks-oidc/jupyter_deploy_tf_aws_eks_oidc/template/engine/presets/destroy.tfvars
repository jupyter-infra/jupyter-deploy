oauth_app_client_secret = "unused"
# Destroying needs no external bucket: skip the reads that would fail on a deleted or
# revoked one (workspace_storage_s3.tf).
workspace_volumes_s3_external = []
