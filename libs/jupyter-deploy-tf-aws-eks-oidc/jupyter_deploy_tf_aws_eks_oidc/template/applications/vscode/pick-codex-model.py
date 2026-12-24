"""Pin Codex's model in its system config to the best one this Codex release offers on Bedrock.

Usage: python3 pick-codex-model.py <prefix> <patterns> <available> <config_path> [variable_prefix]
<prefix> is the inference profile prefix (us, global, eu, ...); <patterns> a comma-separated list
of IAM wildcards on the unprefixed model ID (bedrock_model_patterns); <available> the
comma-separated inference profile IDs that answered when the plan probed them
(local-probe-codex-model.sh). Replaces @CODEX_MODEL@ in <config_path> with the allowed slug
`codex debug models` ranks best (lowest priority; entries without one last, in catalog order)
among the available ones, or among all allowed ones when none is. Where Codex has nothing to use, an
`unset: <reason>` placeholder makes its error name the fix: without a model line it would fall
back to a built-in default that IAM denies; [variable_prefix] (e.g. `workspace_`) names the
caller's variables in it.
Exits 1, failing the image build, when a usable prefix and allowed patterns match no catalog entry.
The codex binary comes from $CODEX_BIN (default: codex).
"""

import fnmatch
import json
import math
import os
import subprocess
import sys
from pathlib import Path

prefix, patterns_arg, available_arg, config_path = sys.argv[1:5]
variable_prefix = sys.argv[5] if len(sys.argv) > 5 else ""
patterns = [p for p in patterns_arg.split(",") if p]
available = {m for m in available_arg.split(",") if m}


def pick() -> str:
    if not patterns:
        return (
            f"unset: {variable_prefix}bedrock_enabled is false "
            f"or no openai model allowed by {variable_prefix}bedrock_model_patterns"
        )
    if prefix not in ("us", "global"):
        return (
            f"unset: no {prefix or 'geographic'} OpenAI inference profiles, "
            f"set {variable_prefix}bedrock_inference_scope to global"
        )
    catalog = subprocess.run(
        [os.environ.get("CODEX_BIN", "codex"), "debug", "models"], stdout=subprocess.PIPE, text=True, check=True
    )
    # Codex reaches OpenAI models only; the patterns also allow Claude Code's Anthropic ones.
    dotted = f"{prefix}.openai."
    allowed = [
        m
        for m in json.loads(catalog.stdout)["models"]
        if m["slug"].startswith(dotted)
        and any(fnmatch.fnmatchcase(m["slug"][len(f"{prefix}.") :], p) for p in patterns)
    ]
    ranked = sorted(allowed, key=lambda m: m["priority"] if isinstance(m.get("priority"), (int, float)) else math.inf)
    if not ranked:
        sys.exit(f"codex debug models lists no {prefix}. model allowed by {patterns_arg}")
    # Only an answer proves a model callable: one Codex lists but Bedrock retired, or has not
    # launched in this region, has no inference profile, so the plan never probed it. No answered
    # model (the probe is off, or nothing answered) leaves Codex broken either way: keep the best.
    usable = [m for m in ranked if m["slug"] in available] or ranked
    return str(usable[0]["slug"])


config = Path(config_path)
text = config.read_text()
if "@CODEX_MODEL@" not in text:
    sys.exit(f"{config} has no @CODEX_MODEL@ placeholder")
config.write_text(text.replace("@CODEX_MODEL@", pick()))
