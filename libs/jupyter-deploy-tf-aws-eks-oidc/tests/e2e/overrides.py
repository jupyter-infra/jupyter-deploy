"""Helpers for the mutating modules that rewrite template variables for a window of cases."""

from pytest_jupyter_deploy.deployment import EndToEndDeployment

from .constants import REMOTE_ACCESS_FLAG, SHARED_WORKSPACES_FLAG

# The alias of the card each CPU flag lists.
FLAG_ALIASES = {REMOTE_ACCESS_FLAG: "vscode", SHARED_WORKSPACES_FLAG: "jupyterlab-shared"}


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
