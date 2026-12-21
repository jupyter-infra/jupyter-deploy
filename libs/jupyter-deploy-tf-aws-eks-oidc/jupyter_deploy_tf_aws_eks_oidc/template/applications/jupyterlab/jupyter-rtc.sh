#!/bin/bash
# Decides whether JupyterLab runs with real-time collaboration (RTC), where several people
# edit the same notebook live. Sourced by jupyter-start.sh and jupyter-reset.sh.
#
# The card sets JUPYTER_RTC_ENABLED (engine/workspaces.tf): true on shared cards, where
# several members open the same workspace, false on private ones, which have one user.
#
# A new home starts from a copy of a "seed" Python environment, chosen here through
# JUPYTER_SEED_DIR: the shared seed includes the RTC package (jupyter-server-documents),
# the private seed doesn't. A home keeps the packages it was seeded with, so when RTC is
# off this also disables it in a home that already has it (seeded earlier, or installed by
# its owner):
# - the server extensions, through command-line flags, which win over every config file
#   (a ~/.jupyter config enabling them would beat any file the image adds);
# - the frontend, through a config dir searched first (/opt/jupyter/rtc-off), whose page
#   config disables the RTC packages by name.
case "${JUPYTER_RTC_ENABLED:-}" in
    true)
        JUPYTER_SEED_DIR=/opt/uv/jupyter
        JUPYTER_RTC_ARGS=()
        ;;
    false)
        JUPYTER_SEED_DIR=/opt/uv/jupyter-private
        JUPYTER_RTC_ARGS=(
            --ServerApp.jpserver_extensions jupyter_server_documents=False
            --ServerApp.jpserver_extensions jupyter_server_ydoc=False
        )
        export JUPYTER_CONFIG_PATH="/opt/jupyter/rtc-off${JUPYTER_CONFIG_PATH:+:$JUPYTER_CONFIG_PATH}"
        ;;
    *)
        # Not set: the workspace has no card, or was created before the cards set this
        # variable (the operator copies a card's env into a workspace only when the
        # workspace is next updated). We can't tell whether it's shared, so:
        # - a new home gets the private seed, without RTC;
        # - a home that already has RTC keeps it on. If this is a shared workspace, turning
        #   RTC off would let members editing the same notebook overwrite each other's work.
        JUPYTER_SEED_DIR=/opt/uv/jupyter-private
        JUPYTER_RTC_ARGS=()
        ;;
esac
