"""Outils exposés au modèle. Le modèle ne les exécute pas : il DEMANDE un appel, notre code l'exécute.

Garde-fous côté exécution SQL (défense en profondeur) :
  1. connexion SQLite ouverte en LECTURE SEULE (mode=ro) ;
  2. "authorizer" SQLite : seules les lectures sur les tables autorisées passent ;
  3. une seule instruction, commençant par SELECT ou WITH ;
  4. nombre de lignes renvoyées plafonné, temps d'exécution plafonné.
"""
import json
import sqlite3
import time
from pathlib import Path

DB_PATH = Path(__file__).resolve().parent.parent / "data" / "portefeuille.db"
TABLES_AUTORISEES = {"contrats", "ref_region", "ref_produit"}
MAX_LIGNES = 200
TIMEOUT_S = 5.0

# Couche sémantique : la définition "métier" des termes. En production Snowflake,
# c'est le rôle du modèle sémantique de Cortex Analyst (fichier YAML validé par le métier).
GLOSSAIRE = {
    "encours": "Par défaut : encours BILAN = somme de contrats.encours_bilan_eur (capital restant dû). "
               "L'exposition hors-bilan (engagement_hors_bilan_eur) n'est incluse que si on le demande explicitement "
               "(on parle alors d'exposition totale / EAD simplifiée).",
    "immobilier": "Produits dont ref_produit.famille_produit = 'IMMOBILIER' : crédit habitat résidence principale "
                  "(HAB_RP), crédit immobilier locatif (HAB_LOC) et financement immobilier commercial (IMMO_COM).",
    "stage 2": "contrats.stage_ifrs9 = 2 : augmentation significative du risque de crédit depuis l'origine "
               "(IFRS 9), provisionnement sur la durée de vie.",
    "date d'arrêté": "La table contrats contient PLUSIEURS dates d'arrêté (photos trimestrielles). "
                     "Sans précision, utiliser la plus récente : MAX(date_arrete). Ne jamais sommer plusieurs dates.",
    "région": "ref_region.libelle_region, jointure sur code_region. Certains contrats ont code_region NULL : "
              "les signaler dans une ligne 'Non renseignée' plutôt que de les perdre.",
}

def _outil(nom: str, description: str, parametres: dict, requis: list[str]) -> dict:
    """Description d'un outil au format attendu par l'API Mistral (chat completions)."""
    return {
        "type": "function",
        "function": {
            "name": nom,
            "description": description,
            "parameters": {"type": "object", "properties": parametres, "required": requis},
        },
    }


TOOLS = [
    _outil("decrire_schema",
           "Renvoie la liste des tables, leurs colonnes et des valeurs d'exemple. "
           "À appeler avant d'écrire une requête SQL.", {}, []),
    _outil("glossaire_metier",
           "Renvoie les définitions métier validées (encours, immobilier, stage 2, date d'arrêté, région). "
           "À appeler pour traduire la question de l'analyste en filtres SQL.", {}, []),
    _outil("executer_sql",
           "Exécute UNE requête SQL SQLite en lecture seule (SELECT ou WITH) sur la base risque "
           "et renvoie les lignes au format JSON (200 lignes maximum). Faire les agrégations "
           "(SUM, GROUP BY, totaux) dans le SQL plutôt que de calculer soi-même.",
           {"requete": {"type": "string", "description": "La requête SQL à exécuter."}}, ["requete"]),
]


class RequeteRefusee(Exception):
    """Levée quand une requête viole un garde-fou."""


def _autorisation(action, arg1, arg2, db_name, trigger):
    """Authorizer SQLite : appelé pour chaque opération élémentaire de la requête."""
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:
        return sqlite3.SQLITE_OK if arg1 in TABLES_AUTORISEES else sqlite3.SQLITE_DENY
    if action == sqlite3.SQLITE_FUNCTION:
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY  # INSERT, UPDATE, DELETE, DROP, ATTACH, PRAGMA, ...


def valider_sql(requete: str) -> str:
    """Contrôles syntaxiques simples, avant même d'envoyer la requête au moteur."""
    r = requete.strip().rstrip(";").strip()
    if not r:
        raise RequeteRefusee("Requête vide.")
    if ";" in r:
        raise RequeteRefusee("Une seule instruction SQL est autorisée.")
    if r.split(None, 1)[0].upper() not in {"SELECT", "WITH"}:
        raise RequeteRefusee("Seules les requêtes SELECT / WITH sont autorisées (base en lecture seule).")
    return r


def connexion_lecture_seule() -> sqlite3.Connection:
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    con.set_authorizer(_autorisation)
    debut = time.monotonic()
    # Interrompt la requête si elle dépasse TIMEOUT_S (renvoyer non-zéro = abandon).
    con.set_progress_handler(lambda: int(time.monotonic() - debut > TIMEOUT_S), 10_000)
    return con


def executer_sql(requete: str) -> dict:
    r = valider_sql(requete)
    con = connexion_lecture_seule()
    try:
        cur = con.execute(r)
        colonnes = [d[0] for d in cur.description]
        lignes = cur.fetchmany(MAX_LIGNES + 1)
    except sqlite3.DatabaseError as e:  # inclut les refus de l'authorizer et le timeout
        raise RequeteRefusee(f"Erreur SQL : {e}") from e
    finally:
        con.close()
    tronque = len(lignes) > MAX_LIGNES
    return {"colonnes": colonnes, "lignes": [list(l) for l in lignes[:MAX_LIGNES]], "tronque": tronque}


def decrire_schema() -> dict:
    con = connexion_lecture_seule()
    try:
        schema = {}
        for table in sorted(TABLES_AUTORISEES):
            cur = con.execute(f"SELECT * FROM {table} LIMIT 3")
            schema[table] = {"colonnes": [d[0] for d in cur.description], "exemples": cur.fetchall()}
        schema["dates_arrete_disponibles"] = [
            d for (d,) in con.execute("SELECT DISTINCT date_arrete FROM contrats ORDER BY 1")
        ]
        return schema
    finally:
        con.close()


def executer_outil(nom: str, arguments: dict) -> tuple[str, bool]:
    """Point d'entrée unique appelé par la boucle de l'agent. Renvoie (contenu, est_une_erreur)."""
    try:
        if nom == "decrire_schema":
            resultat = decrire_schema()
        elif nom == "glossaire_metier":
            resultat = GLOSSAIRE
        elif nom == "executer_sql":
            resultat = executer_sql(arguments["requete"])
        else:
            return f"Outil inconnu : {nom}", True
        return json.dumps(resultat, ensure_ascii=False, default=str), False
    except RequeteRefusee as e:
        # On renvoie l'erreur AU MODÈLE pour qu'il puisse se corriger.
        return str(e), True
