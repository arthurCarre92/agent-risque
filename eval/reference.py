"""Réponses de référence calculées par des requêtes SQL écrites et relues à la main.

Elles servent de "vérité terrain" pour vérifier les réponses de l'agent.
"""
import sqlite3

from agent.tools import DB_PATH

DERNIERE_DATE = "(SELECT MAX(date_arrete) FROM contrats)"

REF_ENCOURS_IMMO_S2_PAR_REGION = f"""
SELECT COALESCE(r.libelle_region, 'Non renseignée') AS region,
       ROUND(SUM(c.encours_bilan_eur), 2)            AS encours_eur,
       COUNT(*)                                       AS nb_contrats
FROM contrats c
JOIN ref_produit p      ON p.code_produit = c.code_produit
LEFT JOIN ref_region r  ON r.code_region  = c.code_region
WHERE p.famille_produit = 'IMMOBILIER'
  AND c.stage_ifrs9 = 2
  AND c.date_arrete = {DERNIERE_DATE}
GROUP BY 1
ORDER BY encours_eur DESC
"""


def requete(sql: str):
    con = sqlite3.connect(f"file:{DB_PATH}?mode=ro", uri=True)
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def controles_coherence() -> list[str]:
    """Contrôles indépendants : la somme par région doit égaler le total calculé autrement."""
    lignes = requete(REF_ENCOURS_IMMO_S2_PAR_REGION)
    somme_regions = sum(l[1] for l in lignes)
    (total,) = requete(f"""
        SELECT ROUND(SUM(encours_bilan_eur), 2) FROM contrats
        WHERE code_produit IN ('HAB_RP', 'HAB_LOC', 'IMMO_COM')
          AND stage_ifrs9 = 2 AND date_arrete = {DERNIERE_DATE}""")[0]
    (double,) = requete("""
        SELECT ROUND(SUM(c.encours_bilan_eur), 0) FROM contrats c
        JOIN ref_produit p USING (code_produit)
        WHERE p.famille_produit = 'IMMOBILIER' AND c.stage_ifrs9 = 2""")[0]
    return [
        f"Somme des régions            : {somme_regions:,.0f} EUR",
        f"Total par codes produits     : {total:,.0f} EUR  -> écart {abs(somme_regions - total):,.0f}",
        f"Piège : sans filtre de date  : {double:,.0f} EUR (deux trimestres sommés, faux)",
    ]


if __name__ == "__main__":
    print("Encours immobilier en stage 2 par région (dernier arrêté) :")
    for region, encours, n in requete(REF_ENCOURS_IMMO_S2_PAR_REGION):
        print(f"  {region:<30} {encours:>15,.0f} EUR  ({n} contrats)")
    print()
    print("\n".join(controles_coherence()))
