# Image backend : la collecte (CronJob) et l'API FastAPI (Deployment).
# Construction depuis la racine du dépôt :
#   podman build -f backend/Dockerfile -t urban-mobility-backend .
# Par défaut l'image lance l'API ; le CronJob remplace la commande par
# « python -m data_pipeline.run ».
FROM python:3.12-slim

# Pas de fichiers .pyc, logs affichés immédiatement, pas de cache pip dans l'image
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_ROOT_USER_ACTION=ignore

WORKDIR /app

# Dépendances d'abord : cette couche est réutilisée tant que la liste ne change pas
# Versions exactes verrouillées avec leurs empreintes (fichier .lock généré par
# « uv pip compile --generate-hashes ») : la même image à chaque construction,
# et un paquet modifié sur PyPI est refusé. --only-binary : uniquement des paquets
# précompilés (wheels), aucun script d'installation n'est exécuté.
COPY backend/requirements.lock /tmp/requirements.lock
RUN pip install --only-binary :all: --require-hashes -r /tmp/requirements.lock \
    && rm /tmp/requirements.lock

# Seulement le code utile à l'exécution (ni tests, ni docs, ni .env)
COPY starter/__init__.py starter/__init__.py
COPY starter/api starter/api
COPY data_pipeline data_pipeline
COPY database database
COPY backend/__init__.py backend/__init__.py
COPY backend/app backend/app

# Utilisateur sans droits (jamais root dans le conteneur)
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001

# Commit d'origine de l'image (traçabilité), passé à la construction
ARG GIT_COMMIT=inconnu
LABEL org.opencontainers.image.title="urban-mobility-backend" \
      org.opencontainers.image.source="https://github.com/emilien754/efrei-real-time-urban-mobility-starter" \
      org.opencontainers.image.revision="${GIT_COMMIT}"

EXPOSE 8000
CMD ["uvicorn", "backend.app.main:app", "--host", "0.0.0.0", "--port", "8000"]
