"""Helpers for the mutating modules that rewrite template variables for a window of cases."""

from typing import Any

from pytest_jupyter_deploy.deployment import EndToEndDeployment

from .constants import (
    GPU_POOL_FLAG,
    KIROCREW_FLAG,
    REMOTE_ACCESS_APPS,
    SHARED_WORKSPACES_FLAG,
    VSCODE_FLAG,
    WORKSPACE_NAMESPACE,
)

# The alias of the card each CPU flag lists.
FLAG_ALIASES = {
    VSCODE_FLAG: "vscode",
    KIROCREW_FLAG: "kirocrew",
    SHARED_WORKSPACES_FLAG: "jupyterlab-shared",
}


def with_names(csv: str, names: list[str]) -> str:
    """The comma-separated list csv with names appended once each, order kept."""
    return ",".join(dict.fromkeys([*[name for name in csv.split(",") if name], *names]))


def without_names(csv: str, names: list[str]) -> str:
    """The comma-separated list csv without the given names, order kept."""
    return ",".join(name for name in csv.split(",") if name and name not in names)


def offered_cards(e2e_deployment: EndToEndDeployment) -> set[str]:
    """The cards the workspace_nodepools entries list, plus the ones the CPU flags add (by alias) to the cpu pool.

    Any other card is dormant, the cards the GPU flag adds to the gpu pool aside.
    """
    pools = e2e_deployment.get_list_of_maps_variable_value("workspace_nodepools")
    listed = {name.strip() for pool in pools for name in pool.get("templates", "").split(",") if name.strip()}
    by_alias = {
        card["alias"]: card["name"]
        for card in e2e_deployment.get_list_of_maps_variable_value("workspace_templates")
        if "alias" in card
    }
    flagged = {
        by_alias[alias]
        for flag, alias in FLAG_ALIASES.items()
        if e2e_deployment.get_bool_variable_value(flag) and alias in by_alias
    }
    return listed | flagged


def remote_access_on(e2e_deployment: EndToEndDeployment) -> bool:
    """Whether a pool or a flag lists a VS Code or Kiro Crew card, which turns remote access on."""
    listed = offered_cards(e2e_deployment)
    cards = e2e_deployment.get_list_of_maps_variable_value("workspace_templates")
    return any(card.get("app") in REMOTE_ACCESS_APPS and card["name"] in listed for card in cards)


def overrides_without_remote_access(
    e2e_deployment: EndToEndDeployment, *, keep_gpu_pool: bool = False
) -> dict[str, Any]:
    """The overrides that leave the deployment without remote access, and CPU-only unless the GPU pool is kept.

    The VS Code and Kiro Crew flags go off, and no pool or namespace lists a VS Code or Kiro Crew card.
    """
    cards = e2e_deployment.get_list_of_maps_variable_value("workspace_templates")
    names = [card["name"] for card in cards if card.get("app") in REMOTE_ACCESS_APPS]
    overrides: dict[str, Any] = {
        VSCODE_FLAG: False,
        KIROCREW_FLAG: False,
        "workspace_nodepools": [
            {**pool, "templates": without_names(pool["templates"], names)} if pool.get("templates") else pool
            for pool in e2e_deployment.get_list_of_maps_variable_value("workspace_nodepools")
        ],
    }
    if not keep_gpu_pool:
        overrides[GPU_POOL_FLAG] = False
    namespaces = e2e_deployment.get_list_of_maps_variable_value("workspace_namespaces")
    if namespaces:
        overrides["workspace_namespaces"] = [
            {**entry, "templates": without_names(entry.get("templates", ""), names)} for entry in namespaces
        ]
    return overrides


def write_overrides(e2e_deployment: EndToEndDeployment, values: dict[str, Any]) -> None:
    """Write a snapshot of overrides back without applying it."""
    for key, value in values.items():
        if value is None:
            e2e_deployment.delete_override_value(key)
        else:
            e2e_deployment.update_override_value(key, value)


def namespaces_offering(namespaces: list[dict[str, str]], names: list[str]) -> list[dict[str, str]]:
    """The workspace_namespaces entries with the default namespace's entry also listing the cards.

    With a mapping, a namespace offers only the cards its entry lists.
    """
    return [
        {**entry, "templates": with_names(entry.get("templates", ""), names)}
        if entry["name"] == WORKSPACE_NAMESPACE
        else entry
        for entry in namespaces
    ]


def with_cards(cards: list[dict[str, str]], extra: list[dict[str, str]]) -> list[dict[str, str]]:
    """The workspace_templates cards with the extra ones appended, unless a card of that name or alias exists."""
    taken = {card["name"] for card in cards} | {card["alias"] for card in cards if "alias" in card}
    return [*cards, *[card for card in extra if card["name"] not in taken and card.get("alias") not in taken]]


def without_cards(cards: list[dict[str, str]], names: list[str]) -> list[dict[str, str]]:
    """The workspace_templates cards without the named ones."""
    return [card for card in cards if card["name"] not in names]


def pools_offering(pools: list[dict[str, str]], config_name: str) -> list[dict[str, str]]:
    """The pool entries with the pool with alias cpu also offering config_name.

    A config renders a card only where a pool lists it in its templates key.
    """
    offering = [dict(pool) for pool in pools]
    cpu_pool = next(pool for pool in offering if pool.get("alias") == "cpu")
    cpu_pool["templates"] = with_names(cpu_pool.get("templates", ""), [config_name])
    return offering
