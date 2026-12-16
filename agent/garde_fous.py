"""Garde-fou de sortie : chaque montant cité dans la réponse doit provenir d'un résultat d'outil.

Idée : le modèle de langage ne doit pas "inventer" ni calculer de tête un chiffre.
On extrait les nombres de la réponse finale et on vérifie qu'on les retrouve
(à l'arrondi et à l'unité près : EUR, k€, M€, Md€) dans les résultats SQL de la conversation.
"""
import json
import re

ECHELLES = (1, 1e3, 1e6, 1e9)
SEUIL_MONTANT = 100  # en-dessous on ignore (stage 2, numéros, petits entiers)

_MOIS = "janvier|février|fevrier|mars|avril|mai|juin|juillet|août|aout|septembre|octobre|novembre|décembre|decembre"
_DATE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b"                                   # 2026-09-30
    r"|\b\d{1,2}/\d{1,2}/\d{2,4}\b"                             # 30/09/2026
    rf"|\b(?:\d{{1,2}}(?:er)?\s+)?(?:{_MOIS})\s+\d{{4}}\b"         # 30 juin 2026, juin 2026
    r"|\b(?:T[1-4]|S[12])\s+\d{4}\b",                            # T2 2026
    re.IGNORECASE,
)
_NOMBRE = re.compile(r"\d{1,3}(?:[   ]\d{3})+(?:,\d+)?|\d+(?:[.,]\d+)?")


def extraire_nombres(texte: str) -> list[tuple[float, int]]:
    """Renvoie (valeur, nombre de décimales affichées) pour chaque nombre du texte, dates exclues."""
    texte = _DATE.sub(" ", texte)
    resultats = []
    for m in _NOMBRE.finditer(texte):
        brut = re.sub(r"[   ]", "", m.group()).replace(",", ".")
        decimales = len(brut.split(".")[1]) if "." in brut else 0
        resultats.append((float(brut), decimales))
    return resultats


def valeurs_numeriques(resultats_outils: list[str]) -> list[float]:
    """Toutes les valeurs numériques présentes dans les résultats JSON des outils."""
    valeurs = []

    def parcourir(x):
        if isinstance(x, bool):
            return
        if isinstance(x, (int, float)):
            valeurs.append(float(x))
        elif isinstance(x, dict):
            for v in x.values():
                parcourir(v)
        elif isinstance(x, list):
            for v in x:
                parcourir(v)

    for r in resultats_outils:
        try:
            parcourir(json.loads(r))
        except json.JSONDecodeError:
            pass
    return valeurs


def est_ancre(valeur: float, decimales: int, sources: list[float]) -> bool:
    tolerance = 0.5 * 10 ** (-decimales) * 1.0001  # demi-unité du dernier chiffre affiché
    return any(abs(valeur * e - s) <= tolerance * e for e in ECHELLES for s in sources)


def chiffres_non_ancres(reponse: str, resultats_outils: list[str]) -> list[float]:
    sources = valeurs_numeriques(resultats_outils)
    return [
        v for v, d in extraire_nombres(reponse)
        if v >= SEUIL_MONTANT and not est_ancre(v, d, sources)
    ]
