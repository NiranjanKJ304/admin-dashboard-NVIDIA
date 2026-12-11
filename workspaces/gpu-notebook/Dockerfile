ARG BASE_IMAGE=nvcr.io/nvidia/pytorch:25.11-py3
FROM ${BASE_IMAGE}

# Build a non-root JupyterLab + JupyterHub singleuser workspace preserving
# the base NGC PyTorch/CUDA/Blackwell (sm_121 / sm_100) libraries.
ARG NB_USER=jovyan
ARG NB_UID=1000
ARG NB_GID=100

RUN groupadd -g ${NB_GID} -o ${NB_USER} || true \
    && if id -u ${NB_UID} >/dev/null 2>&1; then \
        EXISTING_USER=$(getent passwd ${NB_UID} | cut -d: -f1); \
        if [ "$EXISTING_USER" != "${NB_USER}" ]; then \
            usermod -l ${NB_USER} -g ${NB_GID} -d /home/${NB_USER} -m "$EXISTING_USER" || useradd -o -m -s /bin/bash -N -u ${NB_UID} -g ${NB_GID} ${NB_USER}; \
        else \
            usermod -g ${NB_GID} ${NB_USER} || true; \
        fi; \
    else \
        useradd -m -s /bin/bash -N -u ${NB_UID} -g ${NB_GID} ${NB_USER}; \
    fi \
    && for grp in video render; do \
        if getent group "$grp" >/dev/null 2>&1; then \
            usermod -aG "$grp" ${NB_USER} || true; \
        fi; \
    done \
    && mkdir -p /home/${NB_USER}/work /home/${NB_USER}/.cache /home/${NB_USER}/.local/share/jupyter/runtime /home/${NB_USER}/.jupyter \
    && chown -R ${NB_UID}:${NB_GID} /home/${NB_USER}

# Install JupyterHub singleuser matching Hub 5.2.1 without overwriting NGC PyTorch.
# Bypass NGC pip config/constraints only for this step so /etc/pip/constraint.txt does not block jupyterhub.
RUN PIP_CONFIG_FILE=/dev/null PIP_CONSTRAINT="" pip install --no-cache-dir --upgrade-strategy only-if-needed "jupyterhub==5.2.1" \
    && if ! python3 -c "import jupyterlab" >/dev/null 2>&1; then \
        PIP_CONFIG_FILE=/dev/null PIP_CONSTRAINT="" pip install --no-cache-dir --upgrade-strategy only-if-needed "jupyterlab>=4.3,<4.4"; \
    fi \
    && python3 -c "import torch, jupyterlab, jupyterhub; print('Verified:', torch.__version__, jupyterlab.__version__, jupyterhub.__version__)"

USER ${NB_UID}:${NB_GID}
ENV HOME=/home/${NB_USER} \
    USER=${NB_USER} \
    NB_USER=${NB_USER} \
    NB_UID=${NB_UID} \
    NB_GID=${NB_GID} \
    JUPYTER_DATA_DIR=/home/${NB_USER}/.local/share/jupyter \
    JUPYTER_RUNTIME_DIR=/home/${NB_USER}/.local/share/jupyter/runtime \
    JUPYTER_CONFIG_DIR=/home/${NB_USER}/.jupyter
WORKDIR /home/${NB_USER}/work
ENTRYPOINT []
CMD ["jupyterhub-singleuser"]
