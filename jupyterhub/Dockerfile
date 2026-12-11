FROM quay.io/jupyterhub/jupyterhub:5.2.1

ENV PYTHONPATH=/srv/jupyterhub
WORKDIR /srv/jupyterhub

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY campus_spawner.py /srv/jupyterhub/campus_spawner.py
COPY jupyterhub_config.py /srv/jupyterhub/jupyterhub_config.py

EXPOSE 8000
CMD ["jupyterhub", "-f", "/srv/jupyterhub/jupyterhub_config.py"]
