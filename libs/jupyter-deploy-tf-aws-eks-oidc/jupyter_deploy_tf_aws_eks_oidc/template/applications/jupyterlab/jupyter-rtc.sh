#!/bin/bash
# Sourced by jupyter-start.sh and jupyter-reset.sh. The card pins JUPYTER_RTC_ENABLED (true on
# shared cards, false on private ones, engine/workspaces.tf); unset means off.
#
# Sets JUPYTER_SEED_DIR, the seed environment a home without one starts from: shared cards
# install real-time collaboration (jupyter-server-documents), private cards do not. Off, it
# also turns collaboration off in a home seeded with it before (or by its owner): the server
# extensions on the command line, which beats every config file (a jupyter_server_config.d
# entry would lose to a ~/.jupyter config enabling one), and the frontend through the
# highest-priority config dir, whose page config disables the packages by name.
if [ "${JUPYTER_RTC_ENABLED:-false}" = "true" ]; then
    JUPYTER_SEED_DIR=/opt/uv/jupyter
    JUPYTER_RTC_ARGS=()
else
    JUPYTER_SEED_DIR=/opt/uv/jupyter-private
    JUPYTER_RTC_ARGS=(
        --ServerApp.jpserver_extensions jupyter_server_documents=False
        --ServerApp.jpserver_extensions jupyter_server_ydoc=False
    )
    export JUPYTER_CONFIG_PATH="/opt/jupyter/rtc-off${JUPYTER_CONFIG_PATH:+:$JUPYTER_CONFIG_PATH}"
fi
