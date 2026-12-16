"""Génère un portefeuille de crédits synthétique (SQLite) pour la démo.

Pièges volontairement présents dans les données (pour tester la rigueur de l'agent) :
  - deux dates d'arrêté (30/06/2026 et 30/09/2026) : sommer sans filtrer double l'encours ;
  - "immobilier" recouvre 3 produits (habitat, locatif, immobilier commercial) ;
  - deux notions d'encours : bilan (capital restant dû) et hors-bilan (engagements non tirés) ;
  - quelques contrats sans région renseignée (qualité de données).
"""
import random
import sqlite3
from pathlib import Path

DB_PATH = Path(__file__).parent / "portefeuille.db"
SEED = 42
N_CONTRATS = 3000
DATES = ["2026-06-30", "2026-09-30"]

REGIONS = [  # code, libellé, poids dans le portefeuille, surcroît de risque
    ("IDF", "Île-de-France", 0.22, 1.0),
    ("ARA", "Auvergne-Rhône-Alpes", 0.13, 0.9),
    ("NAQ", "Nouvelle-Aquitaine", 0.09, 1.0),
    ("OCC", "Occitanie", 0.09, 1.2),
    ("HDF", "Hauts-de-France", 0.08, 1.5),
    ("PAC", "Provence-Alpes-Côte d'Azur", 0.08, 1.3),
    ("GES", "Grand Est", 0.08, 1.3),
    ("PDL", "Pays de la Loire", 0.06, 0.8),
    ("BRE", "Bretagne", 0.05, 0.7),
    ("NOR", "Normandie", 0.05, 1.1),
    ("BFC", "Bourgogne-Franche-Comté", 0.04, 1.1),
    ("CVL", "Centre-Val de Loire", 0.03, 1.0),
]

PRODUITS = [  # code, libellé, famille, segment, poids, encours moyen (EUR), part avec hors-bilan
    ("HAB_RP", "Crédit habitat résidence principale", "IMMOBILIER", "PARTICULIERS", 0.40, 180_000, 0.05),
    ("HAB_LOC", "Crédit immobilier locatif", "IMMOBILIER", "PARTICULIERS", 0.12, 140_000, 0.05),
    ("IMMO_COM", "Financement immobilier commercial", "IMMOBILIER", "ENTREPRISES", 0.06, 1_500_000, 0.30),
    ("CONSO", "Crédit à la consommation", "CONSOMMATION", "PARTICULIERS", 0.27, 12_000, 0.40),
    ("EQUIP", "Crédit d'équipement professionnel", "ENTREPRISE", "PROFESSIONNELS", 0.15, 120_000, 0.20),
]


def tirer_stage(rng: random.Random, risque: float) -> int:
    u = rng.random()
    p3, p2 = 0.025 * risque, 0.08 * risque
    return 3 if u < p3 else 2 if u < p3 + p2 else 1


def migrer_stage(rng: random.Random, stage: int) -> int:
    """Migration simple d'un trimestre à l'autre."""
    u = rng.random()
    if stage == 1:
        return 2 if u < 0.03 else 1
    if stage == 2:
        return 1 if u < 0.20 else 3 if u < 0.27 else 2
    return 3


def main() -> None:
    rng = random.Random(SEED)
    DB_PATH.unlink(missing_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.executescript(
        """
        CREATE TABLE ref_region (
            code_region     TEXT PRIMARY KEY,
            libelle_region  TEXT NOT NULL
        );
        CREATE TABLE ref_produit (
            code_produit       TEXT PRIMARY KEY,
            libelle_produit    TEXT NOT NULL,
            famille_produit    TEXT NOT NULL,   -- IMMOBILIER / CONSOMMATION / ENTREPRISE
            segment_clientele  TEXT NOT NULL
        );
        CREATE TABLE contrats (
            id_contrat                TEXT    NOT NULL,
            date_arrete               TEXT    NOT NULL,  -- format AAAA-MM-JJ
            code_produit              TEXT    NOT NULL REFERENCES ref_produit(code_produit),
            code_region               TEXT             REFERENCES ref_region(code_region),  -- peut être NULL
            stage_ifrs9               INTEGER NOT NULL CHECK (stage_ifrs9 IN (1, 2, 3)),
            encours_bilan_eur         REAL    NOT NULL,  -- capital restant dû
            engagement_hors_bilan_eur REAL    NOT NULL,  -- montant autorisé non tiré
            PRIMARY KEY (id_contrat, date_arrete)
        );
        """
    )
    con.executemany("INSERT INTO ref_region VALUES (?, ?)", [(c, l) for c, l, _, _ in REGIONS])
    con.executemany("INSERT INTO ref_produit VALUES (?, ?, ?, ?)", [p[:4] for p in PRODUITS])

    lignes = []
    for i in range(1, N_CONTRATS + 1):
        code_region, _, _, risque = rng.choices(REGIONS, weights=[r[2] for r in REGIONS])[0]
        if rng.random() < 0.005:
            code_region = None  # défaut de qualité de données
        code_produit, _, _, _, _, moyenne, p_hb = rng.choices(PRODUITS, weights=[p[4] for p in PRODUITS])[0]
        encours = round(moyenne * rng.lognormvariate(0, 0.5) / 1.13, 2)  # 1.13 ≈ E[lognormale(0, 0.5)]
        hors_bilan = round(encours * rng.uniform(0.05, 0.3), 2) if rng.random() < p_hb else 0.0
        stage = tirer_stage(rng, risque)
        for date in DATES:
            lignes.append((f"C{i:05d}", date, code_produit, code_region, stage, encours, hors_bilan))
            # trimestre suivant : amortissement + migration de stage
            encours = round(encours * rng.uniform(0.96, 0.995), 2)
            stage = migrer_stage(rng, stage)

    con.executemany("INSERT INTO contrats VALUES (?, ?, ?, ?, ?, ?, ?)", lignes)
    con.commit()
    con.close()
    print(f"{len(lignes)} lignes écrites dans {DB_PATH}")


if __name__ == "__main__":
    main()
