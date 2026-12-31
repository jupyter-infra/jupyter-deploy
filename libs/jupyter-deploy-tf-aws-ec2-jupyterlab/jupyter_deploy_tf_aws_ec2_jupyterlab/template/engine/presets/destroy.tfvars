# This template has no required or sensitive variables, so `jd down` never prompts.
# Add mock values for sensitive variables here if any are introduced later.

# Destroying needs no Codex model: skip the plan-time Bedrock probe (bedrock.tf).
bedrock_codex_model_probe_enabled = false
