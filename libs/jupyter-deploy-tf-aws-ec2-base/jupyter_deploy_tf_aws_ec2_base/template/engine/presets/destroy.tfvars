# add mock values for sensitive variables below
# to avoid prompting the users when running 'jd down'
oauth_app_client_secret = "unused"

# Destroying needs no Codex model: skip the plan-time Bedrock probe (bedrock.tf).
bedrock_codex_model_probe_enabled = false
