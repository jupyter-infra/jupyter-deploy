oauth_app_client_secret = "unused"
# Destroying needs no external bucket: skip the reads that would fail on a deleted or
# revoked one (workspace_storage_s3.tf).
workspace_volumes_s3_external = []
# Destroying needs no Codex model: skip the plan-time Bedrock probe (workspace_bedrock.tf).
workspace_bedrock_codex_model_probe_enabled = false
