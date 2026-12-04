# Image dashboard : Streamlit, qui ne parle qu'à l'API (variable API_URL).
# Construction depuis la racine du dépôt :
#   podman build -f frontend/Dockerfile -t urban-mobility-dashboard .
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore \
    PYTHONPATH=/app

WORKDIR /app

# Versions exactes verrouillées avec leurs empreintes (fichier .lock généré par
# « uv pip compile --generate-hashes ») : la même image à chaque construction,
# et un paquet modifié sur PyPI est refusé. --only-binary : uniquement des paquets
# précompilés (wheels), aucun script d'installation n'est exécuté.
COPY frontend/requirements.lock /tmp/requirements.lock
RUN pip install --only-binary :all: --require-hashes -r /tmp/requirements.lock \
    && rm /tmp/requirements.lock

# Le dashboard n'utilise que la lecture des variables d'environnement du pipeline
COPY data_pipeline/__init__.py data_pipeline/config.py data_pipeline/
COPY frontend/__init__.py frontend/api_client.py frontend/charts.py frontend/app.py frontend/

# Streamlit écrit quelques fichiers dans le dossier personnel : on lui en crée un
RUN useradd --uid 10001 --create-home --shell /usr/sbin/nologin app
USER 10001

ARG GIT_COMMIT=inconnu
LABEL org.opencontainers.image.title="urban-mobility-dashboard" \
      org.opencontainers.image.source="https://github.com/emilien754/efrei-real-time-urban-mobility-starter" \
      org.opencontainers.image.revision="${GIT_COMMIT}"

EXPOSE 8501
CMD ["streamlit", "run", "frontend/app.py", \
     "--server.address=0.0.0.0", "--server.port=8501", \
     "--server.headless=true", "--browser.gatherUsageStats=false"]
