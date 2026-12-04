"""Lecture des réglages dans les variables d'environnement.

Aucune valeur sensible n'a de valeur par défaut ici : les mots de passe
viennent toujours de l'environnement (fichier .env en local, Secret Kubernetes
en production).
"""
from __future__ import annotations

import logging
import os

logger = logging.getLogger(__name__)


def env_str(name: str, default: str = "") -> str:
    """Texte, sans espaces autour ; ``default`` si absent ou vide."""
    value = os.getenv(name, "").strip()
    return value or default


def env_float(name: str, default: float) -> float:
    """Nombre décimal ; ``default`` si absent, vide ou invalide."""
    value = env_str(name)
    if not value:
        return default
    try:
        return float(value)
    except ValueError:
        logger.warning("%s=%r n'est pas un nombre, valeur par défaut %s", name, value, default)
        return default


def env_int(name: str, default: int) -> int:
    """Nombre entier ; ``default`` si absent, vide ou invalide."""
    value = env_str(name)
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        logger.warning("%s=%r n'est pas un entier, valeur par défaut %s", name, value, default)
        return default


def env_list(name: str, default: list[str]) -> list[str]:
    """Liste séparée par des virgules ; ``default`` si absente ou vide."""
    items = [item.strip() for item in env_str(name).split(",") if item.strip()]
    return items or list(default)
