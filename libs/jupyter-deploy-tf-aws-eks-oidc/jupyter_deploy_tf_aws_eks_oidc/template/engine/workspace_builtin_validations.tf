# Built-in aliases: a workspace_templates card or a workspace_nodepools entry names the
# built-in role it plays with its alias key, and the flags (enable_shared_workspaces,
# enable_default_vscode_app, enable_default_kirocrew_app, enable_default_gpu_pool) offer the
# cards and pick the pools by alias, not by name. The deployer picks the aliases; the
# template checks that each alias is known, used once, set on an entry of the kind it
# names, and present whenever the flags need it. A card without an alias is a custom card,
# offered only where a pool lists it by name; a pool without an alias is always deployed
# and gets no flag cards.
#
# Reads the variables only, so the checks plan without a provider (tests/unit).
locals {
  # alias => the kind of card it names.
  workspace_builtin_aliases = {
    "jupyterlab"            = { app = "jupyterlab", access = "private", gpus = false }
    "jupyterlab-shared"     = { app = "jupyterlab", access = "shared", gpus = false }
    "jupyterlab-gpu"        = { app = "jupyterlab", access = "private", gpus = true }
    "jupyterlab-gpu-shared" = { app = "jupyterlab", access = "shared", gpus = true }
    "vscode"                = { app = "vscode", access = "private", gpus = false }
    "vscode-gpu"            = { app = "vscode", access = "private", gpus = true }
    "kirocrew"              = { app = "kirocrew", access = "private", gpus = false }
  }

  # alias => the names of the cards that set it; grouped so a duplicate reaches its
  # precondition instead of crashing the comprehension.
  workspace_alias_names = {
    for t in var.workspace_templates : t["alias"] => t["name"]... if contains(keys(t), "alias")
  }
  # alias => the card that plays it, for every alias the cards set.
  workspace_builtin_cards = { for alias, names in local.workspace_alias_names : alias => names[0] }

  workspace_aliases_unknown = [
    for alias in keys(local.workspace_alias_names) : alias if !contains(keys(local.workspace_builtin_aliases), alias)
  ]
  workspace_aliases_duplicated = [
    for alias, names in local.workspace_alias_names : "${alias} (${join(", ", names)})" if length(names) > 1
  ]
  # The cards with a known alias, each with the kind its alias names.
  workspace_aliased_cards = [
    for t in var.workspace_templates : merge(t, { kind = local.workspace_builtin_aliases[t["alias"]] })
    if contains(keys(local.workspace_builtin_aliases), lookup(t, "alias", ""))
  ]
  workspace_aliases_mismatched = [
    for t in local.workspace_aliased_cards :
    format(
      "%s has alias %s, which needs app = \"%s\", access = \"%s\" and %s",
      t["name"], t["alias"], t.kind.app, t.kind.access, t.kind.gpus ? "gpus set" : "no gpus",
    )
    if lookup(t, "app", "jupyterlab") != t.kind.app || lookup(t, "access", "private") != t.kind.access || contains(keys(t), "gpus") != t.kind.gpus
  ]

  # The card aliases the flags add to the cpu pool and to the gpu pool (platform_karpenter.tf).
  workspace_cpu_flag_aliases = concat(
    var.enable_shared_workspaces ? ["jupyterlab-shared"] : [],
    var.enable_default_vscode_app ? ["vscode"] : [],
    var.enable_default_kirocrew_app ? ["kirocrew"] : [],
  )
  workspace_gpu_flag_aliases = var.enable_default_gpu_pool ? concat(
    ["jupyterlab-gpu"],
    var.enable_shared_workspaces ? ["jupyterlab-gpu-shared"] : [],
    var.enable_default_vscode_app ? ["vscode-gpu"] : [],
  ) : []
  # Every deployment needs the default card; each flag combination its cards.
  workspace_aliases_required = concat(["jupyterlab"], local.workspace_cpu_flag_aliases, local.workspace_gpu_flag_aliases)
  workspace_aliases_missing = [
    for alias in local.workspace_aliases_required : alias if !contains(keys(local.workspace_alias_names), alias)
  ]

  # Pools: alias => the accelerator it needs ("" for none). The cpu pool takes the CPU
  # flag cards; the gpu pool is deployed with enable_default_gpu_pool only and takes
  # the GPU flag cards (platform_karpenter.tf).
  workspace_builtin_pool_aliases = {
    "cpu" = ""
    "gpu" = "nvidia"
  }
  workspace_pool_alias_names = {
    for p in var.workspace_nodepools : p["alias"] => lookup(p, "name", "")... if contains(keys(p), "alias")
  }
  workspace_pool_aliases_unknown = [
    for alias in keys(local.workspace_pool_alias_names) : alias if !contains(keys(local.workspace_builtin_pool_aliases), alias)
  ]
  workspace_pool_aliases_duplicated = [
    for alias, names in local.workspace_pool_alias_names : "${alias} (${join(", ", names)})" if length(names) > 1
  ]
  workspace_pool_aliases_mismatched = [
    for p in var.workspace_nodepools :
    format(
      "%s has alias %s, which needs %s", lookup(p, "name", ""), p["alias"],
      local.workspace_builtin_pool_aliases[p["alias"]] == "" ? "no accelerator" : "accelerator = \"${local.workspace_builtin_pool_aliases[p["alias"]]}\"",
    )
    if contains(keys(local.workspace_builtin_pool_aliases), lookup(p, "alias", "")) && lookup(p, "accelerator", "") != lookup(local.workspace_builtin_pool_aliases, lookup(p, "alias", ""), "")
  ]
  # Every deployment needs the cpu pool; the GPU flag its pool.
  workspace_pool_aliases_required = concat(["cpu"], var.enable_default_gpu_pool ? ["gpu"] : [])
  workspace_pool_aliases_missing = [
    for alias in local.workspace_pool_aliases_required : alias if !contains(keys(local.workspace_pool_alias_names), alias)
  ]
}

resource "terraform_data" "workspace_builtin_validations" {
  lifecycle {
    precondition {
      condition     = length(local.workspace_aliases_unknown) == 0
      error_message = "workspace_templates alias must be one of ${join(", ", keys(local.workspace_builtin_aliases))}; unknown: ${join(", ", local.workspace_aliases_unknown)}. Remove the alias from a custom card: a pool offers it by name."
    }
    precondition {
      condition     = length(local.workspace_aliases_duplicated) == 0
      error_message = "each workspace_templates alias may be set on one card only: ${join("; ", local.workspace_aliases_duplicated)}."
    }
    precondition {
      condition     = length(local.workspace_aliases_mismatched) == 0
      error_message = "a workspace_templates alias names a kind of card: ${join("; ", local.workspace_aliases_mismatched)}."
    }
    precondition {
      condition     = length(local.workspace_aliases_missing) == 0
      error_message = "the flags need workspace_templates cards with the aliases ${join(", ", local.workspace_aliases_missing)} (the jupyterlab alias always; jupyterlab-shared with enable_shared_workspaces, vscode with enable_default_vscode_app, kirocrew with enable_default_kirocrew_app, jupyterlab-gpu with enable_default_gpu_pool, plus jupyterlab-gpu-shared with it and enable_shared_workspaces, and vscode-gpu with it and enable_default_vscode_app). Set the alias on a card, or turn the flag off."
    }
    precondition {
      # The manifest's jupyterlab-template component reads the default card by this name (jd component, jd health).
      condition     = lookup(local.workspace_builtin_cards, "jupyterlab", "jupyterlab") == "jupyterlab"
      error_message = "the card with alias jupyterlab is the default card of every namespace and must be named \"jupyterlab\": jd component and jd health read it by that name."
    }
    precondition {
      condition     = length(local.workspace_pool_aliases_unknown) == 0
      error_message = "workspace_nodepools alias must be one of ${join(", ", keys(local.workspace_builtin_pool_aliases))}; unknown: ${join(", ", local.workspace_pool_aliases_unknown)}. Remove the alias from a custom pool: it is always deployed."
    }
    precondition {
      condition     = length(local.workspace_pool_aliases_duplicated) == 0
      error_message = "each workspace_nodepools alias may be set on one entry only: ${join("; ", local.workspace_pool_aliases_duplicated)}."
    }
    precondition {
      condition     = length(local.workspace_pool_aliases_mismatched) == 0
      error_message = "a workspace_nodepools alias names a kind of pool: ${join("; ", local.workspace_pool_aliases_mismatched)}."
    }
    precondition {
      condition     = length(local.workspace_pool_aliases_missing) == 0
      error_message = "workspace_nodepools needs entries with the aliases ${join(", ", local.workspace_pool_aliases_missing)} (the cpu alias always, it takes the enable_shared_workspaces, enable_default_vscode_app and enable_default_kirocrew_app cards; gpu with enable_default_gpu_pool, it takes the GPU cards). Set the alias on an entry, or turn the flag off."
    }
  }
}
