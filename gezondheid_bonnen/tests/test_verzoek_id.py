"""a) X-Verzoek-Id voorkomt dubbele bonnen en maaltijden bij een retry."""
from app import db

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 200


def _aantal_bonnen() -> int:
    with db.get_conn() as conn:
        return conn.execute("SELECT COUNT(*) AS n FROM bonnen").fetchone()["n"]


def test_bon_met_zelfde_verzoek_id_wordt_niet_dubbel_aangemaakt(client, kop):
    h = {**kop, "X-Verzoek-Id": "abc-123"}
    eerste = client.post("/deel?soort=foto_bon", headers=h, files={"bestand": ("bon.jpg", JPEG, "image/jpeg")})
    tweede = client.post("/deel?soort=foto_bon", headers=h, files={"bestand": ("bon.jpg", JPEG, "image/jpeg")})
    assert eerste.status_code == tweede.status_code == 200
    assert eerste.headers["X-Bon-Ids"] == tweede.headers["X-Bon-Ids"]
    assert eerste.text == tweede.text
    assert _aantal_bonnen() == 1


def test_bon_zonder_verzoek_id_werkt_zoals_altijd(client, kop):
    for _ in range(2):
        r = client.post("/deel", headers=kop, files={"bestand": ("bon.jpg", JPEG, "image/jpeg")})
        assert r.status_code == 200
    assert _aantal_bonnen() == 2


def test_lege_verzoek_id_header_telt_als_geen_header(client, kop):
    h = {**kop, "X-Verzoek-Id": "  "}
    for _ in range(2):
        client.post("/deel", headers=h, files={"bestand": ("bon.jpg", JPEG, "image/jpeg")})
    assert _aantal_bonnen() == 2


def test_maaltijd_met_zelfde_verzoek_id_geeft_hetzelfde_id(client, kop):
    h = {**kop, "X-Verzoek-Id": "maaltijd-1"}
    eerste = client.post("/deel/maaltijd", headers=h, data={"tekst": "boterham met kaas", "portie": "100"})
    tweede = client.post("/deel/maaltijd", headers=h, data={"tekst": "boterham met kaas", "portie": "100"})
    assert eerste.status_code == tweede.status_code == 200
    assert eerste.json()["id"] == tweede.json()["id"]
    assert _aantal_bonnen() == 1


def test_verzoek_id_is_per_soort(client, kop):
    h = {**kop, "X-Verzoek-Id": "zelfde"}
    client.post("/deel", headers=h, files={"bestand": ("bon.jpg", JPEG, "image/jpeg")})
    client.post("/deel/maaltijd", headers=h, data={"tekst": "appel"})
    assert _aantal_bonnen() == 2


def test_oud_verzoek_verloopt_na_24_uur(client, kop):
    h = {**kop, "X-Verzoek-Id": "oud"}
    client.post("/deel", headers=h, files={"bestand": ("bon.jpg", JPEG, "image/jpeg")})
    with db.get_conn() as conn:
        conn.execute("UPDATE verzoeken SET tijd = datetime('now', '-25 hours')")
    client.post("/deel", headers=h, files={"bestand": ("bon.jpg", JPEG, "image/jpeg")})
    assert _aantal_bonnen() == 2
