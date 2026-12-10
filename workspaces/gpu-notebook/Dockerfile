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
            usermod -l ${NB_USER} -d /home/${NB_USER} -m "$EXISTING_USER" || useradd -o -m -s /bin/bash -N -u ${NB_UID} -g ${NB_GID} ${NB_USER}; \
        fi; \
    else \
        useradd -m -s /bin/bash -N -u ${NB_UID} -g ${NB_GID} ${NB_USER}; \
    fi \
    && mkdir -p /home/${NB_USER}/work \
    && chown -R ${NB_UID}:${NB_GID} /home/${NB_USER}

# Install only JupyterHub + JupyterLab without reinstalling or upgrading torch
RUN pip install --no-cache-dir "jupyterhub==5.2.1" "jupyterlab>=4.3,<4.4" "notebook>=7.2,<7.4"

USER ${NB_UID}
ENV HOME=/home/${NB_USER} \
    USER=${NB_USER} \
    NB_USER=${NB_USER} \
    NB_UID=${NB_UID} \
    NB_GID=${NB_GID}
WORKDIR /home/${NB_USER}/work
CMD ["jupyterhub-singleuser"]
