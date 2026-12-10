FROM quay.io/jupyter/minimal-notebook:python-3.11

# Keep JupyterHub singleuser version aligned with hub image (5.2.x)
USER root
RUN pip install --no-cache-dir "jupyterhub==5.2.1" "jupyterlab>=4.3,<4.4"

# Ensure non-root student workspace directory ownership
RUN mkdir -p /home/jovyan/work && chown -R ${NB_UID}:${NB_GID} /home/jovyan/work

USER ${NB_UID}
WORKDIR /home/jovyan/work
