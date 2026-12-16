"""Tests sans appel au modèle (pas de clé API nécessaire) : outils, garde-fous et boucle simulée."""
import json
from types import SimpleNamespace as NS

from agent.agent import MAX_ETAPES, lancer_agent
from agent.garde_fous import chiffres_non_ancres, extraire_nombres
from agent.tools import executer_outil
from eval.reference import REF_ENCOURS_IMMO_S2_PAR_REGION, controles_coherence, requete


# --- Garde-fous SQL -------------------------------------------------------------------------
def test_select_autorise():
    contenu, erreur = executer_outil("executer_sql", {"requete": "SELECT COUNT(*) FROM contrats"})
    assert not erreur and json.loads(contenu)["lignes"] == [[6000]]


def test_ecritures_refusees():
    for sql in [
        "DELETE FROM contrats",
        "UPDATE contrats SET stage_ifrs9 = 1",
        "SELECT 1; DROP TABLE contrats",
        "WITH x AS (SELECT 1) DELETE FROM contrats",
        "ATTACH DATABASE 'autre.db' AS a",
        "PRAGMA table_info(contrats)",
    ]:
        _, erreur = executer_outil("executer_sql", {"requete": sql})
        assert erreur, sql


def test_table_non_autorisee():
    _, erreur = executer_outil("executer_sql", {"requete": "SELECT * FROM sqlite_master"})
    assert erreur


def test_plafond_de_lignes():
    contenu, _ = executer_outil("executer_sql", {"requete": "SELECT * FROM contrats"})
    r = json.loads(contenu)
    assert len(r["lignes"]) == 200 and r["tronque"]


# --- Garde-fou de sortie --------------------------------------------------------------------
def test_extraction_nombres_format_francais():
    assert extraire_nombres("10 703 494 EUR, soit 10,7 M€ au 2026-09-30") == [(10703494.0, 0), (10.7, 1)]


def test_dates_en_lettres_ignorees():
    assert extraire_nombres("au 30 juin 2026, en septembre 2026, au T2 2026 : 1 500 €") == [(1500.0, 0)]


def test_reference_au_centime_et_reponse_arrondie():
    from eval.run_eval import valeurs_attendues_presentes
    assert valeurs_attendues_presentes("Total : 6 067 451,78 €", [6067451.78]) == 1
    assert valeurs_attendues_presentes("Total : 6 067 452 €", [6067451.78]) == 1
    assert valeurs_attendues_presentes("Total : 6,07 M€", [6067451.78]) == 1
    assert valeurs_attendues_presentes("Total : 6 100 000 €", [6067451.78]) == 0


def test_chiffre_invente_detecte():
    resultats = [json.dumps({"lignes": [["IDF", 10703494.0]]})]
    assert chiffres_non_ancres("IDF : 10 703 494 € (10,7 M€)", resultats) == []
    assert chiffres_non_ancres("IDF : 12 000 000 €", resultats) == [12000000.0]


# --- Données de référence -------------------------------------------------------------------
def test_coherence_reference():
    lignes = controles_coherence()
    assert "écart 0" in lignes[1]


def test_reference_non_vide():
    assert len(requete(REF_ENCOURS_IMMO_S2_PAR_REGION)) >= 10


# --- Boucle de l'agent avec un faux client (réponses scénarisées, format de l'API Mistral) -----
class FauxClient:
    def __init__(self, reponses):
        self._reponses = iter(reponses)
        self.chat = self  # client.chat.complete(...)
        self.appels = []

    def complete(self, **kwargs):
        # copie : la boucle continue d'ajouter des messages à la même liste après l'appel
        self.appels.append({**kwargs, "messages": list(kwargs["messages"])})
        return next(self._reponses)


def _reponse(message, fin):
    return NS(choices=[NS(message=message, finish_reason=fin)])


def appel_outil(nom, arguments, id_="t1"):
    appel = NS(id=id_, type="function", function=NS(name=nom, arguments=json.dumps(arguments)))
    return _reponse(NS(content="", tool_calls=[appel]), "tool_calls")


def texte(t):
    return _reponse(NS(content=t, tool_calls=None), "stop")


def test_boucle_nominale():
    client = FauxClient([
        appel_outil("executer_sql", {"requete": "SELECT 'IDF', 10703494.0"}),
        texte("Île-de-France : 10 703 494 EUR"),
    ])
    r = lancer_agent("question", client=client)
    assert r.reponse.startswith("Île-de-France") and r.chiffres_non_verifies == []
    # le 2e appel au modèle contient la demande d'outil puis son résultat, rattaché au bon identifiant
    historique = client.appels[1]["messages"]
    assert historique[-2]["role"] == "assistant" and historique[-2]["tool_calls"][0]["id"] == "t1"
    assert historique[-1]["role"] == "tool" and historique[-1]["tool_call_id"] == "t1"


def test_erreur_outil_renvoyee_au_modele():
    client = FauxClient([appel_outil("executer_sql", {"requete": "DROP TABLE contrats"}), texte("Je ne peux pas.")])
    lancer_agent("question", client=client)
    assert client.appels[1]["messages"][-1]["content"].startswith("ERREUR")


def test_arguments_json_invalides():
    appel = NS(id="t1", type="function", function=NS(name="executer_sql", arguments="{pas du json"))
    client = FauxClient([_reponse(NS(content="", tool_calls=[appel]), "tool_calls"), texte("ok")])
    lancer_agent("question", client=client)
    assert client.appels[1]["messages"][-1]["content"].startswith("ERREUR : Arguments invalides")


def test_chiffre_hallucine_signale():
    client = FauxClient([texte("L'encours est de 99 999 999 EUR.")])
    r = lancer_agent("question", client=client)
    assert r.chiffres_non_verifies and "CONTRÔLE AUTOMATIQUE" in r.reponse


def test_limite_etapes_force_une_reponse():
    client = FauxClient([appel_outil("glossaire_metier", {}, f"t{i}") for i in range(MAX_ETAPES - 1)]
                        + [texte("La donnée n'est pas disponible dans la base.")])
    r = lancer_agent("question", client=client)
    assert r.reponse.startswith("La donnée n'est pas disponible") and r.etapes == MAX_ETAPES
    dernier_appel = client.appels[-1]
    assert dernier_appel["tool_choice"] == "none"  # outils interdits à la dernière étape
    assert "Nombre maximum d'étapes" in dernier_appel["messages"][-1]["content"]


def test_limite_etapes_modele_qui_insiste():
    client = FauxClient([appel_outil("glossaire_metier", {}, f"t{i}") for i in range(MAX_ETAPES)])
    r = lancer_agent("question", client=client)
    assert r.reponse.startswith("Arrêt") and r.etapes == MAX_ETAPES


# --- Client HTTP (format chat completions de Gemini / Mistral), testé contre un faux serveur local ---
def test_client_http_reessaie_apres_429():
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    from agent.agent import ClientLLM

    reponses = iter([(429, {"message": "rate limit"}),
                     (200, {"choices": [{"index": 0, "finish_reason": "stop",
                                         "message": {"role": "assistant", "content": "ok"}}]})])
    entetes = []

    class Faux(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            entetes.append(self.headers["Authorization"])
            code, corps = next(reponses)
            b = json.dumps(corps).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def log_message(self, *args):
            pass

    serveur = HTTPServer(("127.0.0.1", 0), Faux)
    threading.Thread(target=serveur.serve_forever, daemon=True).start()
    client = ClientLLM("cle-test", url=f"http://127.0.0.1:{serveur.server_port}/v1/chat/completions")
    import agent.agent as module
    attente, module.time.sleep = module.time.sleep, lambda s: None  # pas d'attente réelle dans le test
    try:
        r = client.chat.complete(model="m", messages=[])
    finally:
        module.time.sleep = attente
        serveur.shutdown()
    assert r.choices[0].message.content == "ok"
    assert entetes == ["Bearer cle-test"] * 2
