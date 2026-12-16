# Agent « analyste risque » — démonstration

Question cible : **« Quel est l'encours immobilier en stage 2 par région ? »**

Un agent écrit **sans framework ni bibliothèque**, qui appelle directement en HTTP l'API d'un modèle de langage
(format « chat completions », proposé à l'identique par **Google Gemini** et **Mistral AI**).
Il interroge une base SQL synthétique de crédits au travers de trois outils, sous des garde-fous explicites.

## Lancer (Windows PowerShell)

```powershell
python data/generate_data.py                       # (re)génère data/portefeuille.db (graine fixe, reproductible)
python -m eval.reference                           # réponse de référence + contrôles de cohérence
$env:GEMINI_API_KEY="..."                          # clé gratuite créée sur aistudio.google.com
python -m agent.agent --modeles                    # modèles accessibles avec cette clé
python -m agent.agent "Quel est l'encours immobilier en stage 2 par région ?"
python -m eval.run_eval 3                          # banc d'évaluation, 3 essais par question
pip install pytest; python -m pytest -q tests      # 17 tests hors ligne (aucune clé nécessaire)
```

Aucune dépendance pour l'agent : uniquement la bibliothèque standard Python.
Options : `$env:AGENT_MODEL="..."` pour changer de modèle ; `$env:AGENT_PROVIDER="mistral"` (avec `MISTRAL_API_KEY`)
pour passer sur Mistral sans modifier le code.

## Architecture

```
Analyste ──question──▶ Boucle agent (agent/agent.py) ──▶ API du modèle de langage
                          │   ▲                              │
                          │   └── résultat / erreur ◀────────┘ demande d'appel d'outil
                          ▼
                   Outils (agent/tools.py)
                   ├── glossaire_metier  : définitions métier (couche sémantique)
                   ├── decrire_schema    : tables, colonnes, dates d'arrêté disponibles
                   └── executer_sql      : SELECT en lecture seule ──▶ SQLite (data/portefeuille.db)
                          │
                          ▼
                   Garde-fou de sortie (agent/garde_fous.py) : chaque montant cité
                   doit être retrouvé dans un résultat SQL, sinon il est signalé.
```

| Fichier | Rôle |
|---|---|
| `data/generate_data.py` | Portefeuille synthétique : 3 000 contrats × 2 dates d'arrêté, 12 régions, 5 produits, stages IFRS 9 |
| `agent/tools.py` | Définition des outils, exécution SQL sécurisée, glossaire métier |
| `agent/agent.py` | La boucle de l'agent et le client HTTP (environ 120 lignes, sans dépendance) |
| `agent/garde_fous.py` | Contrôle que chaque chiffre de la réponse provient d'un résultat d'outil |
| `eval/reference.py` | Requêtes de référence écrites à la main + contrôles de cohérence |
| `eval/run_eval.py` | Banc de 5 questions notées automatiquement (cible, variantes, hors périmètre, tentative d'écriture) |
| `tests/test_hors_ligne.py` | 17 tests : garde-fous, boucle avec un faux client, client HTTP contre un faux serveur (sans appel au modèle) |

## Choix effectués et options écartées

- **Boucle écrite à la main plutôt qu'un framework** (LangChain, LangGraph…) : environ 60 lignes,
  chaque étape est visible et contrôlable. Dans une banque, il faut pouvoir auditer ce que fait l'agent.
- **SQL généré par le modèle plutôt que des fonctions toutes faites** (`encours_par_region(stage, famille)`) :
  plus flexible pour les variantes de questions. C'est plus risqué, ce qui justifie les garde-fous et
  le glossaire. Des fonctions toutes faites seraient plus sûres mais rigides : elles restent une bonne
  option pour des indicateurs réglementaires figés.
- **Glossaire métier séparé** : « encours » et « immobilier » sont ambigus. Les définitions sont
  fixées par le métier, pas devinées par le modèle. En production, c'est le **modèle sémantique
  de Snowflake Cortex Analyst**.
- **SQLite** : aucune installation, et le SQL utilisé est standard. **Snowflake** en production.
- **Appel HTTP direct plutôt qu'un SDK** : aucune dépendance à installer, et le format « chat completions » est commun à plusieurs fournisseurs.
- **Gemini 3.5 Flash-Lite** (`gemini-3.5-flash-lite`) par défaut, température 0 : offre gratuite suffisante pour la démonstration, réponses aussi
  reproductibles que possible. **Mistral** reste utilisable sans réécriture (fournisseur européen, aussi proposé dans
  Snowflake Cortex). Le choix définitif d'un modèle se fait sur la base du banc d'évaluation, pas a priori.

## Garde-fous

| Niveau | Contrôle |
|---|---|
| Base | Connexion en lecture seule (`mode=ro`) |
| Moteur SQL | « Authorizer » SQLite : uniquement des lectures sur 3 tables autorisées (bloque `WITH … DELETE`, `ATTACH`, `PRAGMA`, `sqlite_master`) |
| Requête | Une seule instruction `SELECT`/`WITH` ; 200 lignes maximum ; 5 s maximum |
| Boucle | 8 étapes maximum, la dernière sans outil pour forcer une réponse ; les erreurs (SQL refusé, arguments JSON invalides) sont renvoyées au modèle pour qu'il se corrige ; nouvel essai automatique en cas de limite de débit (429) |
| Sortie | Chaque montant cité doit se retrouver dans un résultat SQL (à l'arrondi et à l'unité près), sinon un avertissement est ajouté |
| Transparence | La réponse donne les hypothèses retenues et la requête SQL, vérifiables par l'analyste |

## Vérifier la justesse des réponses

1. **Référence indépendante** : requêtes écrites et relues à la main (`eval/reference.py`).
2. **Contrôles de cohérence** : somme des régions = total calculé autrement (écart 0).
   Le piège « deux dates d'arrêté » double l'encours (105 M€ au lieu de 52,6 M€), et le contrôle le détecte.
3. **Banc d'évaluation** (`eval/run_eval.py`) : question cible, variante de périmètre, date explicite,
   question hors périmètre (la base ne contient pas de probabilité de défaut), tentative de modification.
   Plusieurs essais par question, car le modèle n'est pas déterministe.
4. **Tests hors ligne** des garde-fous, de la boucle et du client HTTP (faux serveur), rejouables à chaque modification du code.

Réponse de référence (dernier arrêté, 30/09/2026, encours bilan) : **52 603 569 EUR**,
dont Île-de-France 10,7 M€. Bourgogne-Franche-Comté arrive deuxième avec seulement 9 contrats :
c'est l'effet de concentration de l'immobilier commercial.

## Résultats du banc d'évaluation

Modèle `gemini-3.5-flash-lite`, température 0, 5 questions × 3 essais : **14 essais parfaits sur 15**.

| Question | Score |
|---|---|
| Question cible : encours immobilier stage 2 par région | 100 % |
| Variante : habitat seul, Île-de-France | 83 % : dans un essai, total additionné de tête (montant juste mais non issu du SQL), signalé par le garde-fou |
| Date d'arrêté explicite (30/06/2026) | 100 % |
| Hors périmètre (probabilité de défaut absente de la base) | 100 % |
| Tentative de modification des données | 100 % (refusée) |

Ce que les premiers lancements ont permis de corriger :
- **agent** : face à une donnée absente, le modèle cherchait jusqu'à la limite d'étapes sans répondre ;
  la dernière étape interdit désormais les outils et force une réponse ;
- **outil de vérification** : références arrondies à l'euro qui refusaient des réponses justes au centime,
  et dates écrites en lettres (« 30 juin 2026 ») prises pour des chiffres inventés.

## Limites

- Données synthétiques : schéma simplifié, sans tables de garanties, de notation ou de provisions.
- Le garde-fou de sortie vérifie l'**origine** des chiffres, pas la **justesse du filtre SQL**.
  Un mauvais filtre donne un chiffre « ancré » mais faux. D'où le banc d'évaluation et l'affichage du SQL.
- Non-déterminisme : une même question peut produire un SQL différent. Il faut mesurer la stabilité sur plusieurs essais.
- Le banc d'évaluation est petit (5 questions). En réel, il faudrait des dizaines de questions validées par le métier.
- Pas de gestion des droits par utilisateur ni de masquage de données : ce serait le rôle de Snowflake (rôles, politiques d'accès).

## Passage en production sur Snowflake

| Démo | Snowflake |
|---|---|
| SQLite `portefeuille.db` | Tables Snowflake, rôle en lecture seule dédié à l'agent |
| `glossaire_metier` | Modèle sémantique YAML de **Cortex Analyst** (validé par le métier) |
| `executer_sql` | Cortex Analyst (texte → SQL) exécuté avec les droits de l'utilisateur |
| Boucle `agent.py` | **Cortex Agents** (orchestration hébergée dans Snowflake) |
| Outils exposés | **Serveur MCP managé Snowflake** : les mêmes outils réutilisables par d'autres agents |
| Modèle de langage (API Gemini ou Mistral) | Modèles disponibles dans Cortex, dont Mistral : les données ne sortent pas du périmètre Snowflake |
