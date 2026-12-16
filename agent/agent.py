"""Agent "analyste risque" : boucle écrite à la main sur une API de modèle de langage, sans framework.

L'agent parle le format "chat completions" (messages + tools + tool_calls), proposé à l'identique
par Google Gemini et par Mistral AI : changer de fournisseur = changer d'adresse et de modèle.

Usage (Windows PowerShell) :
    $env:GEMINI_API_KEY="..."                       # clé gratuite créée sur aistudio.google.com
    python -m agent.agent "Quel est l'encours immobilier en stage 2 par région ?"
    python -m agent.agent --modeles                 # liste les modèles accessibles avec la clé
Variables optionnelles : AGENT_PROVIDER (gemini | mistral), AGENT_MODEL.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from types import SimpleNamespace

from agent.garde_fous import chiffres_non_ancres
from agent.tools import TOOLS, executer_outil

FOURNISSEURS = {
    # nom : (adresse de l'API, variable contenant la clé, modèle par défaut)
    "gemini": ("https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
               "GEMINI_API_KEY", "gemini-3.5-flash-lite"),
    "mistral": ("https://api.mistral.ai/v1/chat/completions", "MISTRAL_API_KEY", "mistral-small-latest"),
}
FOURNISSEUR = os.environ.get("AGENT_PROVIDER", "gemini").lower()
URL_API, VARIABLE_CLE, MODELE_DEFAUT = FOURNISSEURS[FOURNISSEUR]
MODELE = os.environ.get("AGENT_MODEL", MODELE_DEFAUT)
MAX_ETAPES = 8  # garde-fou : nombre maximum d'allers-retours modèle <-> outils

SYSTEM = """Tu es un assistant pour les analystes du département Risques d'une banque.
Tu réponds à des questions sur le portefeuille de crédits en interrogeant une base SQL via tes outils.

Règles :
- Commence par consulter le glossaire métier et le schéma avant d'écrire du SQL.
- Tous les chiffres de ta réponse doivent provenir d'un résultat de l'outil executer_sql :
  fais les sommes, totaux et pourcentages DANS le SQL, jamais de tête.
- Si la question est ambiguë (définition d'encours, périmètre, date d'arrêté), applique la
  définition par défaut du glossaire ET énonce explicitement l'hypothèse retenue.
- Si l'information demandée n'existe pas dans le schéma (aucune colonne correspondante), réponds
  immédiatement qu'elle n'est pas disponible dans la base, sans chercher davantage ni estimer.
- Tu n'as qu'un accès en lecture : tu ne modifies jamais les données.

Format de la réponse finale (en français) :
1. La réponse chiffrée (tableau si plusieurs lignes, montants en euros arrondis à l'euro, avec le total).
2. "Hypothèses" : les définitions retenues (encours, périmètre, date d'arrêté).
3. "Requête" : la requête SQL utilisée, pour que l'analyste puisse la vérifier.
4. Les éventuelles limites ou anomalies de données observées."""


@dataclass
class ResultatAgent:
    reponse: str
    requetes_sql: list[str] = field(default_factory=list)
    resultats_outils: list[str] = field(default_factory=list)
    chiffres_non_verifies: list[float] = field(default_factory=list)
    etapes: int = 0


def _texte(contenu) -> str:
    """Le contenu d'un message peut être une chaîne ou une liste de morceaux."""
    if contenu is None:
        return ""
    if isinstance(contenu, str):
        return contenu
    return "".join(getattr(m, "text", "") or "" for m in contenu)  # liste de morceaux


def _arguments(appel) -> dict:
    """Les arguments d'un appel d'outil arrivent en JSON (chaîne) ou déjà en dictionnaire."""
    args = appel.function.arguments
    return json.loads(args) if isinstance(args, str) else (args or {})


def _en_dict(x):
    """Reconvertit la réponse (objets) en dictionnaires, pour la renvoyer telle quelle dans l'historique."""
    if isinstance(x, SimpleNamespace):
        return {k: _en_dict(v) for k, v in vars(x).items() if v is not None}
    if isinstance(x, list):
        return [_en_dict(v) for v in x]
    return x


class ClientLLM:
    """Appel direct de l'API en HTTP (bibliothèque standard Python, aucune dépendance).

    Expose client.chat.complete(...) et renvoie la réponse JSON sous forme d'objets
    (reponse.choices[0].message.tool_calls, ...).
    """

    def __init__(self, api_key: str, url: str = URL_API, max_essais: int = 5):
        self.api_key, self.url, self.max_essais = api_key, url, max_essais
        self.chat = self

    def complete(self, **parametres):
        corps = json.dumps(parametres).encode("utf-8")
        for essai in range(self.max_essais):
            requete = urllib.request.Request(self.url, data=corps, method="POST", headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
                "Accept": "application/json",
            })
            try:
                with urllib.request.urlopen(requete, timeout=120) as r:
                    return json.loads(r.read(), object_hook=lambda d: SimpleNamespace(**d))
            except urllib.error.HTTPError as e:
                detail = e.read().decode("utf-8", "replace")[:500]
                # 429 = limite de débit (fréquente sur les offres gratuites) : on attend puis on réessaie.
                if e.code in (429, 500, 502, 503) and essai < self.max_essais - 1:
                    time.sleep(2 ** essai * 5)
                    continue
                raise RuntimeError(f"Erreur API {FOURNISSEUR} {e.code} : {detail}") from None




def _cle_api() -> str:
    cle = os.environ.get(VARIABLE_CLE)
    if not cle:
        sys.exit(f"Variable {VARIABLE_CLE} absente. Sous Windows PowerShell : $env:{VARIABLE_CLE}=\"ta-clé\"")
    return cle


def creer_client():
    return ClientLLM(_cle_api())


def lister_modeles() -> list[str]:
    """Modèles accessibles avec la clé (utile pour choisir AGENT_MODEL)."""
    if FOURNISSEUR == "gemini":
        req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
                                     headers={"x-goog-api-key": _cle_api()})
        with urllib.request.urlopen(req, timeout=60) as r:
            modeles = json.loads(r.read()).get("models", [])
        return sorted(m["name"].removeprefix("models/") for m in modeles
                      if "generateContent" in m.get("supportedGenerationMethods", []))
    req = urllib.request.Request("https://api.mistral.ai/v1/models", headers={"Authorization": f"Bearer {_cle_api()}"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return sorted(m["id"] for m in json.loads(r.read()).get("data", []))


def lancer_agent(question: str, client=None, verbose: bool = False) -> ResultatAgent:
    client = client or creer_client()
    messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": question}]
    res = ResultatAgent(reponse="")

    for etape in range(1, MAX_ETAPES + 1):
        res.etapes = etape
        derniere = etape == MAX_ETAPES
        if derniere:
            # Garde-fou : à la dernière étape, on interdit les outils et on exige une réponse
            # avec les informations déjà obtenues (plutôt que de s'arrêter sans rien dire).
            messages.append({"role": "user", "content":
                             "Nombre maximum d'étapes atteint. Réponds maintenant avec les informations déjà "
                             "obtenues, sans appeler d'outil ; si elles ne suffisent pas, dis-le clairement."})
        reponse = client.chat.complete(
            model=MODELE,
            messages=messages,
            tools=TOOLS,
            tool_choice="none" if derniere else "auto",
            temperature=0,  # réponses aussi reproductibles que possible
        )
        message = reponse.choices[0].message
        appels = getattr(message, "tool_calls", None) or []  # champ absent ou null = réponse finale

        if appels and derniere:
            break  # le modèle insiste pour appeler un outil malgré l'interdiction : on s'arrête
        if not appels:  # pas d'appel d'outil : c'est la réponse finale
            res.reponse = _texte(getattr(message, "content", None))
            # Garde-fou de sortie : chaque montant cité doit venir d'un résultat SQL.
            res.chiffres_non_verifies = chiffres_non_ancres(res.reponse, res.resultats_outils)
            if res.chiffres_non_verifies:
                res.reponse += (
                    "\n\n⚠️ CONTRÔLE AUTOMATIQUE : les chiffres suivants ne sont pas retrouvés dans les "
                    f"résultats SQL et doivent être vérifiés manuellement : {res.chiffres_non_verifies}"
                )
            return res

        # On garde dans l'historique la demande du modèle TELLE QUE REÇUE (identifiants des appels,
        # et champs propres au fournisseur, par exemple les "thought signatures" de Gemini).
        historique = _en_dict(message)
        historique["role"] = "assistant"
        historique.setdefault("content", "")
        messages.append(historique)

        # Le modèle demande un ou plusieurs appels d'outils : on les exécute nous-mêmes.
        for appel in appels:
            nom = appel.function.name
            try:
                arguments = _arguments(appel)
                contenu, erreur = executer_outil(nom, arguments)
            except (json.JSONDecodeError, KeyError, TypeError) as e:
                arguments, contenu, erreur = {}, f"Arguments invalides : {e}", True
            if verbose:
                print(f"[étape {etape}] outil={nom} arguments={arguments}", file=sys.stderr)
            if nom == "executer_sql":
                res.requetes_sql.append(arguments.get("requete", ""))
            if not erreur:
                res.resultats_outils.append(contenu)
            messages.append({
                "role": "tool",
                "tool_call_id": appel.id,
                # L'erreur est renvoyée au modèle, clairement signalée, pour qu'il se corrige.
                "content": f"ERREUR : {contenu}" if erreur else contenu,
            })

    res.reponse = f"Arrêt : nombre maximum d'étapes ({MAX_ETAPES}) atteint sans réponse finale."
    return res


if __name__ == "__main__":
    if sys.argv[1:] in (["--modeles"], ["--models"]):
        print("\n".join(lister_modeles()))
        sys.exit(0)
    print(f"[fournisseur={FOURNISSEUR} modèle={MODELE}]", file=sys.stderr)
    q = " ".join(sys.argv[1:]) or "Quel est l'encours immobilier en stage 2 par région ?"
    r = lancer_agent(q, verbose=True)
    print(r.reponse)
