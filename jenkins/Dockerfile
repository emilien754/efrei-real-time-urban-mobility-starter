# Image Jenkins du projet : Jenkins LTS (Java 21, Debian 13) + les outils du pipeline.
# - podman-remote : construit et pousse les images via le Podman rootless du serveur
#   (socket monté dans le conteneur), sans aucun droit root ;
# - kubectl : déploie dans k3s avec un compte limité au namespace urban-mobility ;
# - uv : crée l'environnement Python 3.12 des tests (même version que les images) ;
# - plugins installés à la construction (plugins.txt), configuration en code (casc.yaml).
FROM docker.io/jenkins/jenkins:lts-jdk21

USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends podman-remote curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*

# kubectl de la même version que k3s, vérifié par son empreinte officielle
ARG KUBECTL_VERSION=v1.37.2
# --proto =https : curl refuse toute redirection vers une adresse non chiffrée
RUN curl --proto "=https" --tlsv1.2 -fsSLo /usr/local/bin/kubectl "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl" \
    && echo "$(curl --proto "=https" --tlsv1.2 -fsSL "https://dl.k8s.io/release/${KUBECTL_VERSION}/bin/linux/amd64/kubectl.sha256")  /usr/local/bin/kubectl" | sha256sum -c - \
    && chmod 755 /usr/local/bin/kubectl

COPY --from=ghcr.io/astral-sh/uv:0.13.8 /uv /usr/local/bin/uv

# Retour à l'utilisateur jenkins (UID 1000 = emilien sur le serveur : accès au Podman rootless)
USER jenkins
# Fichier copié en propriété de root : lisible mais non modifiable par l'utilisateur jenkins
COPY plugins.txt /usr/share/jenkins/ref/plugins.txt
RUN jenkins-plugin-cli --plugin-file /usr/share/jenkins/ref/plugins.txt
