# Changelog

## 0.5.44
- **Parallel vanaf de bondatum (`parallel_vanaf`, standaard `2026-12-14`).** Aankopen vanaf die datum wachten binnen een productgroep niet meer op elkaar. Aankopen van daarvoor houden de oude wachtrij, zodat de weken vóór 14 december en oudere snapshots niet verschuiven. De instelling staat in de tabel `instellingen` en is in `analyse.json` te zien als `meta.parallel_vanaf`.
  - **Eigen (vastgezette) en standaardduren** lopen volledig parallel vanaf de bondatum en schuiven geen andere aankopen op, ook geen geleerde. Twee potten eiwitpoeder van 30 dagen lopen dus naast elkaar in plaats van achter elkaar.
  - **Geleerde duren (hybride):** de aankoop begint op de bondatum. Loopt er in de groep nog geleerde voorraad, dan rekt de duur uit tot het einde dat de wachtrij zou geven (hooguit één eigen duur en `MAX_DOORSCHUIVEN` = 60 dagen extra). De einddatums blijven dus gelijk aan die van de wachtrij, en `op_datum` en de voorraad blijven realistisch. Na drie aankopen op drie dagen is de piek ongeveer 2x een gewone dag in plaats van 3x. De uitleg noemt "telt meteen mee en loopt samen met de vorige aankoop door tot DD-MM". Het leren zelf (verbruik, metingen, spreiding, de vloeren van 0.5.43) is ongewijzigd.
- **Samenvoegen per `product_id` op één bondatum (eigen en standaard).** Meerdere regels van hetzelfde product op dezelfde bon (bijv. 2+1 gratis) zijn één aankoop: elke regel krijgt de som van hun duren. Bij alleen standaardduren geldt daarbij hoogstens de grens van de categorie (14 dagen vers, 180 dagen houdbaar). Zo geeft het geen 3x-piek. Verschillende producten van dezelfde productgroep (augurken en zilveruitjes, twee groentes) worden niet samengevoegd. Geleerde regels voegen zoals voorheen per productgroep en dag samen. Alleen vanaf `parallel_vanaf`.
- **`groep_dagen_over` per product** in `voorraad()`, dus ook in `sensor.voeding_voorraad_kcal` en in `analyse.json`: de dagen tot de verste einddatum van alle open aankopen van dezelfde productgroep (zonder groep: hetzelfde product, anders de regel zelf). "Bijna op" in de dag-analyse kijkt daarnaar, zodat een bijna lege oude pot geen melding geeft als er al een nieuwe loopt (dat speelde ook al met de wachtrij). `dagen_over` en de andere velden blijven; klaar voor `gezondheid-card.js` v1.35.
- **Stapel-signaal in `analyse.json`:** `productgroepen[]` heeft `actief_tegelijk` (het aantal verschillende aankoopdagen met een regel die vandaag openstaat) en `stapel_hint` (`true` bij 3 of meer). Het telt aankoopdagen en geen regels, zodat een 2+1-aanbieding geen hint geeft.
- **Voorraadvragen:** een "op"-antwoord rekent bij een parallelle aankoop vanaf de bondatum (tenzij jij de start verplaatste). **Avondeten verplaatsen:** `_bevries` slaat parallelle aankopen over, omdat ze niet op de verplaatste regel wachten.
- Tests (`test_0544.py`): twee potten eiwitpoeder, eigen duur duwt geleerd niet op, de grens van `parallel_vanaf`, hamsteren met geleerde duur (zelfde einddatums als de wachtrij, geen 3x-piek), geleerd zonder lopende voorraad, 2+1 standaard en eigen, verschillende producten van één groep niet samenvoegen, samenvoegen alleen vanaf de grens, "bijna op" met een nieuwe pot ernaast, `groep_dagen_over` in de wachtrij, HA-payload onder 16 KB, stapel-hint (3 aankoopdagen tegen 2+1 op één bon), "op"-antwoord vanaf de bondatum en `_bevries`. De bestaande tests zetten `parallel_vanaf` in `conftest.py` ver vooruit, zodat ze de wachtrij blijven testen.

## 0.5.43
- **Bewijslast voor korte geleerde duren.** Eén kort aankoopinterval of een kleine bijkoop naast een grote verpakking liet `geleerd` soms naar 2 dagen schieten (Komkommer, Trostomaten, gerookte kipfilet). Nu geldt een onderbouwde ondergrens (`ondergrens_geleerd`):
  - houdbare categorieën (`Droog`, `Beleg`, `Sauzen`, `Suiker/meel/olie`, `Kruiden`, `Kruidenmix`, `Snack`, `Drinken`, `Eieren`): nooit korter dan 5 dagen, of de eigen standaard van de categorie als die korter is (`Snack` 3, `Kruidenmix` 1);
  - verse categorieën (`Groente/fruit`, `Vlees`, `Vis`, `Brood`, `Zuivel`): zachte vloer 4 dagen; korter (tot 2 dagen) alleen bij minstens 3 gemeten duren (van de laatste 6) met een mediaan van hoogstens 3 dagen, en als de aankoop zelf geen afwijkend kleine bijkoop is (minder dan de helft van de mediane hoeveelheid);
  - `Maaltijd` zonder grens; een vastgezette duur gaat altijd voor. Het verbruik zelf wordt gemeten zoals voorheen; de uitleg noemt "minstens N dagen (te weinig bewijs voor korter)" als de grens meetelt.
- **`dagen_vast` geldt per regel.** Stond op een aankoopdag één regel van een productgroep vast, dan kregen alle andere regels van die groep op die dag dezelfde duur (bron "eigen"); bij twee vaste regels de grootste. Nu houdt elke vaste regel zijn eigen duur en worden de andere regels gewoon geleerd. Een aankoopdag telt alleen als meetpunt "van jou" als alle regels van die dag vast staan; anders wordt hij gemeten zoals elke dag. Een "op"-antwoord vanuit Home-Hub zet zoals altijd alleen die ene regel vast; bij twee regels op dezelfde dag blijft de andere geleerd en kan apart worden gevraagd.
- **`regels_aanpassen`: `dagen` staat vast.** Een `dagen` via de brievenbus zet nu ook `dagen_vast`, zodat hij niet stil wordt overschreven door `geleerd`. Loslaten met `"dagen_vast": false` (de waarde blijft als schatting) of wissen met `"dagen": null`; `"dagen": .., "dagen_vast": false` zet alleen een schatting. Het resultaat noemt `oude_dagen`/`nieuwe_dagen` en `oud_dagen_vast`/`nieuw_dagen_vast`. Bestaande regels worden niet vanzelf omgezet.
- **Voorraad: `startdatum`, `dagen_in_voorraad` en `duur_dagen` per product** in `sensor.voeding_voorraad_kcal` (en in `analyse.json` → `voorraad`). `startdatum` is de eerste dag die meetelt (na doorschuiven of een verplaatsing), `dagen_in_voorraad` de dagen sinds de bondatum, `duur_dagen` de effectieve duur. Compact (`JJJJ-MM-DD` en gehele getallen); de bestaande velden blijven.
- Tests: ondergrens per soort, eenmalige dubbele aankoop (blijft minstens 4 dagen), herhaald 2-3-daags verspatroon (2-3 dagen), houdbaar en Maaltijd, vaste duur per regel op dezelfde dag, "op"-antwoord bij twee regels op één dag, `regels_aanpassen` met vastzetten, loslaten en wissen, de nieuwe voorraadvelden en de omvang van de HA-attributen.

## 0.5.42
- **Standaardduur `Maaltijd` voor bonregels van 1 naar 7 dagen.** Kant-en-klaar- en diepvriesmaaltijden van een boodschappenbon zonder eigen of geleerde duur tellen nu over 7 dagen (meegeschaald met het gewicht t.o.v. 450 g), zodat ze geen piek op de boodschappendag geven. Een voorzichtige schatting; een eigen duur of een geleerde duur per productgroep gaat altijd voor.
- **Zelf ingevoerde maaltijden blijven 1 dag.** Die (`hand_toegevoegd`) stonden al los van de categorie; dat is nu vastgelegd in `MAALTIJD_HAND_DAGEN = 1`. Niek kan de duur per regel zelf aanpassen.
- **`regels_aanpassen`: `deel_pct` en `prijs`.** `deel_pct` 0 t/m 100 (null = terug naar de standaard), `prijs` vanaf 0. Het resultaat noemt `oud_deel_pct`/`nieuw_deel_pct` en `oude_prijs`/`nieuwe_prijs`; een ongeldige waarde staat in `meldingen` en de rest gaat door. De `naam_bevat`-controle blijft.
- **Brievenbus: `regels_verwijderen`.** `{"regels_verwijderen": [{"regel_id": .., "bon_id": .., "naam_bevat": "..", "proefrun": true}]}`; zonder `"proefrun": false` alleen een proef. Geweigerd bij een verkeerde `bon_id` of `naam_bevat`, en bij maaltijdregels en regels van Niek. Het resultaat bevat de hele regel. Gebruikt dezelfde functie als de verwijderknop in de app (`db.verwijder_regel`).
- Tests: duur Maaltijd voor bon- en handmatige regels, deel_pct en prijs (ook ongeldig en verkeerde naam_bevat), regels_verwijderen (proef, echt, weigeren) en de verwijderknop. In `test_0536` is de maaltijdregel van de test nu `hand_toegevoegd`, zoals in de app.

## 0.5.41
- **Categorie van bonregels gelijktrekken (`regels_categorie_gelijk`).** Brievenbus: `{"regels_categorie_gelijk": {"product_ids": [..], "proefrun": true}}`. Zet alleen `regels.categorie` gelijk aan de categorie van het product; gewicht, voedingswaarden, productgroep en duren blijven staan (de standaardduur van de categorie kan wel meeschuiven). Maaltijdregels en regels van Niek zelf (eigen waarden of status hand) worden overgeslagen en geteld. Het resultaat noemt per regel `regel_id`, `product_id`, `naam`, `oude_categorie` en `nieuwe_categorie`, ook in een proefrun. Zonder `"proefrun": false` is het altijd een proefrun. Een product op `Droog` (mogelijk de oude standaardwaarde) wordt overgeslagen met een melding, tenzij het id ook in `droog_toegestaan` staat.
- **Categorie bij `nieuw_product` niet meer stil `Droog`.** In `regels_aanpassen` gaat een geldige categorie naar de nieuwe variant én naar die bonregel; een onbekende categorie wordt gemeld en de regel houdt de zijne. Een nieuwe variant krijgt voortaan de opgegeven categorie of anders die van het basisproduct (ook bij varianten die bij het verwerken van een bon ontstaan). `maaltijd_aanpassen` had dit probleem niet (daar ontstaat een basisproduct met de opgegeven categorie). Bestaande varianten op `Droog` worden niet vanzelf omgezet.
- **`meta_bron: "definitie"`** naast `winkel` en `off` (bijv. onbewerkt vers, NOVA 1 per definitie), bij `bijwerken` en beide `nieuw_product`-paden. Net als bij `winkel` vult Open Food Facts dan alleen lege velden aan.
- **`basis_producten` (alleen lezen).** `{"basis_producten": {"zoek": ".."}}` geeft de gecontroleerde basisproducten met `id`, `naam`, `categorie`, `subcategorie`, `soort`, `bron`, `kcal` en `keer_gegeten` (hoogstens 400; `"alle": true` voor ook de ongecontroleerde), zodat maaltijden op `product_id` kunnen hergebruiken.
- Tests: proefrun en echt, overslaan van maaltijd- en Niek-regels, Droog-melding, categorie op variant en regel, onbekende categorie, erven van het basisproduct, maaltijdpad, meta_bron definitie met OFF-bescherming en basis_producten met zoek en alle.

## 0.5.40
- **Gerichte vragen van de wekelijkse analyse (`analyse_vragen`).** Antigravity kan via de brievenbus vragen aan Niek stellen; Home-Hub toont ze en stuurt het antwoord terug. De app bewaart alleen vraag en antwoord en doet er zelf niets mee.
  - Nieuwe tabel `analyse_vragen` (`id`, `vraag`, `reden`, `onderwerp_json`, `opties_json`, `gesteld`, `geldig_tot`, `antwoord`, `antwoord_op`, `bron`, en `verwerkt_op`). Hij wordt bij het opstarten aangemaakt; verder verandert er niets.
  - Brievenbus: `{"analyse_vragen": [{"id", "vraag", "reden", "onderwerp", "opties": [{"waarde", "label"}], "geldig_tot"}]}`. 2 tot 4 unieke opties, `geldig_tot` vandaag tot 60 dagen vooruit, hoogstens 4 open vragen tegelijk. Een bestaand `id` wordt niet opnieuw gesteld. Ongeldige vragen en vragen boven de limiet staan onder `genegeerd`; de rest gaat door.
  - `GET /deel/dag_analyse` heeft een veld `analyse_vragen` met de open, niet verlopen vragen (altijd actueel, ook als de dag-analyse al bewaard was).
  - `POST /deel/analyse_antwoord?id=..&waarde=..` (deel-sleutel, `X-Verzoek-Id`). Het eerste antwoord telt; daarna geeft elk verzoek 200 met `al_beantwoord: true`. 400 bij een waarde die niet in de opties staat, 404 bij een onbekend id, 410 bij een verlopen vraag, 401 zonder geldige deel-sleutel.
  - `te_controleren.json`: `analyse_vragen_open` en `analyse_antwoorden` (beantwoord, nog niet verwerkt, hoogstens 28 dagen oud). Met `{"analyse_antwoorden_verwerkt": {"ids": [..]}}` meldt Antigravity dat een antwoord verwerkt is; tot dan blijft het staan, ook als een ronde halverwege stopt.
- Tests: migratie, brievenbus (dubbel id, ongeldige opties, limiet van 4), dag-analyse (open, verlopen, beantwoord), antwoord (geldig, tweede keer, verzoek-id, ongeldige waarde, onbekend, verlopen, zonder sleutel) en de terugkoppeling met het 28-dagenbehoud.

## 0.5.39
- **Productmetadata uitgebreid** (alleen informatie, telt nergens mee): bij producten staan nu ook de **NOVA-groep** (`nova_groep`, 1 tot 4) en in `off_meta` de **allergenen**, **additieven** (E-nummers), **keurmerken**, de **Green-Score** (`a-plus`, `a` t/m `f`; voorheen Eco-Score) en waar die gegevens vandaan komen (`meta_bron`: `winkel` of `off`, met `meta_url` en `meta_datum`). Bestaande databases krijgen de twee kolommen er bij het opstarten bij; er verandert verder niets.
- **Open Food Facts** levert die velden mee bij een EAN-zoekactie, de zoekfunctie en "Zoek in OFF". De Green-Score heet bij OFF sinds API 3.1 `environmental_score_grade`; de app gebruikt API v2 en krijgt daar nog `ecoscore_grade`. Beide worden gevraagd, de nieuwe naam gaat voor.
- **Winkel gaat voor.** Staat de metadata er al van de winkelsite (`meta_bron: winkel`), dan vult een nieuwe OFF-zoekactie alleen lege velden aan en overschrijft niets (ook Nutri-Score en ingrediënten niet). Voedingswaarden en gewicht van de winkel blijven leidend, zoals altijd.
- **Brievenbus:** `bijwerken` en `nieuw_product` (in `regels_aanpassen` en `maaltijd_aanpassen`) kennen `nova_groep`, `allergenen`, `additieven`, `keurmerken`, `green_score`, `meta_bron` en `meta_bron_url`. Een ongeldige waarde (bijv. NOVA 5) wordt overgeslagen en gemeld (`genegeerd` bij bijwerken, `meldingen` bij nieuw_product); de rest gaat gewoon door. Leeg (`""`, `[]`, `null`) wist een veld. `te_controleren.json` toont per product `nova_groep` en `off_meta`.
- **Dubbele EAN tegengehouden bij `regels_aanpassen` → `nieuw_product`.** Hoort de EAN al bij een ander product, dan krijgt het nieuwe product hem niet en staat in het resultaat welk product hem heeft ("koppel dan met product_id ..."). `maaltijd_aanpassen` meldt dat nu ook.
- **analyse.json:** per week en over 8 weken (`kwaliteit`) het kcal-aandeel per NOVA-groep (`nova_aandeel_kcal`: 1-4 en onbekend) en per Nutri-Score (`nutriscore_aandeel_kcal`: a-e en onbekend). Een variant zonder eigen waarde neemt die van het basisproduct.
- In de app zelf zijn deze velden (nog) niet te wijzigen.
- Tests: migratie, validatie van NOVA en Green-Score, lijsten en meta_bron, OFF-velden, winkelgegevens niet overschreven, dubbele EAN in beide nieuw_product-paden, export en de NOVA- en Nutri-Score-cijfers in analyse.json.

## 0.5.38
- **`analyse.json` in de brievenbus** (`/share/gezondheid/controle/`): een read-only overzicht van de laatste 8 ISO-weken voor de wekelijkse analyse door Antigravity. Dezelfde berekening als de app zelf, geen nieuwe API.
  - `meta`: wanneer gemaakt, versie, standaard deel en `leren_vanaf`;
  - `per_dag`: alle 8 macro's van jouw deel, plus `kcal_gok` (uit oranje regels), `kcal_maaltijd` en `kcal_bon`;
  - `per_week`: totaal en gemiddelde per dag, macro's per categorie en per productgroep, gekochte grammen per categorie en het aantal boodschappenbonnen en maaltijden (een lege week valt meteen op);
  - `productgroepen`: geleerd verbruik in g per dag, aantal metingen, spreiding, de laatste aankoop met zijn duur en de houdbaarheid;
  - `regels`: de 50 grootste kcal-dragers per week, met duur en waar die vandaan komt, verplaatsingen (`start_vast`, `overslaan`, `pauze_op`), vriezer, status, reden en deel. Lege velden worden weggelaten;
  - `nog_te_plannen`: de gepauzeerde regels, met houdbaarheid;
  - `kwaliteit`: kcal-aandeel per status, twijfel per soort reden, bonnen met een verschil of zonder foto (ook ouder dan 21 dagen), uitschieters (kcal/gewicht ongewoon, prijs wijkt af, meer dan 3.000 kcal) en oranje maaltijden ouder dan 14 dagen;
  - `voorraad`: wat er nog in huis is.
- De app schrijft het bestand bij het opstarten (eerste ronde van de brievenbus) en daarna één keer per dag. Met `{"analyse": {}}` in een antwoordbestand schrijft hij hem meteen opnieuw. Een fout in de analyse legt de brievenbus niet stil.
- Bij een volle maand of twee (2 bonnen van 25 regels per week, 2 maaltijden per dag) is het bestand ongeveer 250 KB.
- Tests: secties, `per_dag` gelijk aan de app, gok/maaltijd/bon apart, per week, productgroepen, de top 50, nog te plannen, bonnen en maaltijden buiten de 21- en 14-dagengrens, uitschieters, schrijven bij opstarten en per dag, en de omvang.

## 0.5.37
- **Brievenbus: productgroep bij een nieuw product uit `regels_aanpassen`.** `nieuw_product.subcategorie` werd genegeerd. Nu krijgt de variant de productgroep (ook als het basisproduct al een andere groep heeft), en een nieuw basisproduct zonder groep krijgt hem ook.
- **`nieuw_product` werkt in beide paden gelijk.** `regels_aanpassen` en `maaltijd_aanpassen` nemen optioneel `ean`, `houdbaar_dagen`, `nutriscore` en `ingredienten` mee. Een EAN die al bij een ander product hoort, wordt bij een maaltijd niet nog eens gebruikt.
- **`bijwerken` kent `nutriscore` en `ingredienten`.** Nutri-Score alleen `a` tot `e` (kleine letter, leeg = wissen); een ongeldige waarde wordt overgeslagen en staat onder `genegeerd` in het resultaat. Ingrediënten worden ingekort tot 500 tekens, net als bij Open Food Facts. In de app zelf blijven ze alleen-lezen.
- **`te_controleren.json` → `producten`** bevat nu ook `houdbaar_dagen`, `nutriscore` en `ingredienten`, zodat Antigravity ziet wat er al staat.
- Tests: productgroep bij `nieuw_product` (ook bij een basisproduct met een andere groep), de optionele velden in beide paden, Nutri-Score-validatie, de limiet op ingrediënten en de nieuwe exportvelden.

## 0.5.36
- **Avondeten verplaatsen als je iets anders at.** Geen weekmenu: de boodschappen blijven verdeeld over hun duur.
  - Bij een nieuwe maaltijd kies je **Vandaag** of **Gisteren** (standaard Vandaag), ook bij "Vaak gegeten".
  - Staat er op die dag al een `Vlees`-, `Vis`- of `Maaltijd`-regel van een bon verdeeld (jouw deel meer dan 0 %), dan krijg je per regel één tik-keuze: **Schuif 1 dag door**, **Eerstvolgende lege dag** (ook over de weekgrens), **Nog te plannen** of **Laat staan**. Bij meerdere regels kies je per regel (Toepassen kan pas als elke regel een keuze heeft) of één keuze voor allemaal.
  - Een al begonnen meerdaagse regel slaat alleen die dag over: eerdere dagen blijven precies gelijk, de rest schuift door.
  - **Nog te plannen**: telt in geen enkele week mee (wel in de voorraad) tot je hem op de week-kaart weer een dag geeft (Vandaag, Morgen of de eerstvolgende lege dag). Vlak voor de houdbaarheid (of erna) staat er een melding bij.
  - Doorschuivende voorraad: een latere aankoop van dezelfde productgroep wacht tot de verplaatste regel op is (geen overlap) en schuift niet in het gat van de dag waarop je iets anders at. Een aankoop die al begonnen was, blijft staan.
  - Database: drie nieuwe kolommen op `regels` (`start_vast`, `overslaan`, `pauze_op`), automatisch toegevoegd bij de start; bestaande regels veranderen niet.
- Tests: doorschuiven bij duur 1, al begonnen meerdaagse regel, lege dag over zondag heen, nog te plannen en weer inplannen, de doorschuivende voorraad met een tweede aankoop, laat staan, de migratie, en een Playwright-check van de tik-keuze.

## 0.5.35
- **Categorie springt niet meer op Zuivel.**
  - Oorzaak: de lokale AI (maaltijden) en Antigravity schreven soms een eigen spelling, zoals "Maaltijden" in plaats van "Maaltijd". Die stond niet in de keuzelijst, dus de dropdown viel terug op de eerste optie (Zuivel) en Opslaan schreef dat ook weg.
  - De dropdown toont nu altijd de echte categorie. Nieuwe invoer krijgt de vaste spelling ("Maaltijden" wordt "Maaltijd", "snacks" wordt "Snack", "Groente" wordt "Groente/fruit").
  - Bestaande regels en producten worden bij de update rechtgezet. Een onbekende waarde wordt nooit meer stil overschreven.
- **Bonnen: lijst en detailpaneel los van elkaar**, net als Producten in 0.5.34.
  - Breed scherm: twee kolommen die elk binnen de schermhoogte scrollen. Klik je een regel aan, dan schuift de pagina naar beide kolommen en begint het paneel bovenaan.
  - Opslaan, Zoek in OFF, Niet voor mij, Ingevroren en Verwijderen staan vast onderin het paneel.
  - Smal scherm: het paneel opent als bottom-sheet met dezelfde vaste balk onderin, met × of Esc om te sluiten.
- **Week-samenvatting inklapbaar.** Met "Inklappen" bovenin de kaart blijven alleen de week en het totaal kcal staan, zodat de kolommen meer ruimte krijgen. De keuze wordt op dit apparaat onthouden.
- **Deel snel schakelen.** Klik op de Deel-waarde in een bonregel ("50 %", "portie 100 %") voor een kleine keuzelijst:
  - een slider van 0 tot 100 % in stappen van 5 %, met het percentage live ernaast; loslaten slaat op;
  - daaronder de knoppen 0, 50 en 100 % voor snel tikken.
  - Je keuze wordt meteen opgeslagen en de dag- en weektotalen worden bijgewerkt. Het detailpaneel blijft waar het was.
- Tests:
  - nieuw: categorie-normalisatie, de migratie, PATCH met een onbekende categorie, Deel-wijziging zonder bijwerkingen;
  - nieuw: een Playwright-check op breed (1280×800) en smal (390×844) scherm: dropdown, vaste Opslaan, Deel-knoppen en -slider, en inklappen;
  - CI installeert daarvoor Chromium.

## 0.5.34
- **Producten: lijst en detailpaneel los van elkaar.** Je hoeft niet meer langs de hele productenlijst naar beneden te scrollen om bij de details en Opslaan te komen.
  - Breed scherm: de lijst en het detailpaneel zijn twee kolommen die elk binnen de schermhoogte scrollen. De kolomkoppen van de lijst blijven staan.
  - Klik je een product aan, dan schuift de pagina zo dat beide kolommen helemaal in beeld zijn, en begint het paneel bovenaan.
  - Smal scherm: het paneel opent als bottom-sheet over de lijst. Het lege "Kies een product"-blok onder de lijst is daar weg.
  - Opslaan (met "Product verwijderen") staat altijd onderin het paneel, ook als het paneel lang is.
- Verder werkt alles zoals in 0.5.33: houdbaarheid, Nutri-Score en ingrediënten, EAN en Mijn deel (ook 0 %).

## 0.5.33
- **Jouw deel 0 % wordt nooit meer gevraagd.** Producten of bonregels met "Mijn deel" 0 % vallen nu expliciet buiten alle vragen: zowel "Is X op?" als de bontwijfel ("Klopt / Anders").
- **Voorraad alleen over jouw deel.** Regels met 0 % tellen niet meer mee in de voorraad. Ze staan dus ook niet meer bij "bijna op" in de dag-analyse, en voorraad-kcal en `dagen_genoeg` gaan alleen over wat jij eet.
- **Oudere voorraad die nog loopt.** JARVIS mag nu ook vragen naar een aankoop die minstens 7 dagen oud is en meer dan de helft van zijn verwachte duur achter zich heeft, als het ritme nog onzeker is. Ze worden gerangschikt op onzekerheid × de resterende kcal van jouw deel, met de reden erbij (aanleiding `actief`). Ze komen na de einddatum- en trendvragen. Het blijft bij hoogstens 2 vragen per dag.
- **Houdbaarheid (optioneel).** Bij een product kun je "Houdbaar (dagen)" invullen. Een aankoop gaat dan nooit langer mee dan dat. Een variant zonder eigen houdbaarheid neemt die van het basisproduct over.
- **Ingevroren.** Bij een bonregel staat de knop "Ingevroren". Vanaf die dag geldt de houdbaarheid niet meer en staat de klok stil: elke dag in de vriezer schuift de einddatum een dag op, hoogstens 90 dagen. Een ingevroren aankoop wordt niet gevraagd en niet als "bijna op" gemeld. Met "Uit de vriezer" draai je het terug. Een door jou vastgezette duur blijft altijd staan.
- **Bonnamen koppelen beter en voorzichtiger.**
  - Elke bonnaam krijgt een genormaliseerde sleutel: zonder prijs, aantal ("2 x") en leestekens, met de inhoud gelijk geschreven ("1,5 L" wordt "1.5l"). Bestaande bonnamen krijgen hem bij de update.
  - Dezelfde regel na normalisatie is een gewone treffer uit het geheugen. Die gaat dus ook niet meer naar de lokale AI.
  - Bijna gelijke regels (alleen binnen dezelfde winkel, rapidfuzz `token_sort_ratio`):
    - vanaf 92 en minstens 5 punten beter dan het op één na beste product: zeker. De bonnaam wordt meteen onthouden;
    - van 85 tot 92: twijfel ("lijkt op …, klopt dat?");
    - daaronder: geen koppeling.
  - Verschilt een getal (inhoud, vet %, 48+), dan wordt het nooit een fuzzy-koppeling.
- **Open Food Facts.**
  - Bij een duidelijke match of een controle ("Zoek in OFF") wordt de barcode bij de variant bewaard, als die nog leeg is en geen ander product hem al heeft.
  - De Nutri-Score en de ingrediënten (ingekort tot 500 tekens) komen mee als metadata, voor latere variatie-inzichten. Ze tellen nergens mee en staan bij het product.
- Tests voor alle punten hierboven (24 nieuwe).

## 0.5.32
- **Mijn deel per product werkt nu echt.** "Mijn deel standaard (%)" bij een product werd wel opgeslagen, maar telde nergens mee: elke bonregel viel terug op 50 %. Nu geldt: deel van de regel zelf, dan 100 % voor maaltijden, dan het deel van het product (variant, anders basisproduct), dan de algemene standaard. 0 % blijft 0 % (voor producten die alleen iemand anders eet).
- **Snellere bonnen.** Regels die al in het productgeheugen staan (bonnaam bij deze winkel), kortingen en onthouden non-food gaan niet meer naar de lokale AI; alleen de onbekende regels. Een bekende regel direct naast een aantalregel ("2 x 3,19") blijft bij de lokale AI, zodat aantal en bedrag goed gekoppeld blijven. De totaalcheck loopt altijd over de hele bon. Staat alles al in het geheugen (en is de datum bekend), dan is er helemaal geen AI nodig. Geldt voor digitale bonnen; bonfoto's lopen nog via het beeldmodel.
- **Voorraadvragen alleen bij echte twijfel.** JARVIS vraagt "Is X op?" alleen als het ritme van de productgroep onzeker is (minder dan 3 gemeten duren, of een spreiding van meer dan 40 %) én jouw deel van de aankoop minstens 1.000 kcal is. Een stabiel ritme (3+ metingen, spreiding hoogstens 25 %) wordt nooit gevraagd. Is er geen echte twijfel, dan blijft de lijst leeg.
- **Kcal-trend als extra aanleiding.** Met minstens 14 dagen historie en een 7-daags gemiddelde dat meer dan 15 % hoger ligt dan de 7 dagen ervoor, mag JARVIS ook vragen naar een onzekere grote kcal-drager die nog niet bij zijn einddatum is, met de reden erbij. Vragen hebben nu de velden `aanleiding` (`einddatum` of `kcal_trend`) en `kcal`.
- **Bontwijfel ("Klopt / Anders") alleen bij echte twijfel.** `/deel/status` geeft bij `twijfel` alleen nog regels met een echte twijfel (bijv. "lijkt op ...", "prijs wijkt af", "gelijkwaardig product", "kcal/gewicht ongewoon") en hoge impact: 1.000 kcal voor jouw deel bij een bonregel, 250 kcal bij een maaltijdonderdeel. Routine (voorlopig, gewicht of portie geschat, som klopt niet) zet de wekelijkse controle toch recht.
- **Lange pauzes tellen niet mee bij het leren.** Een pauze langer dan 3x de verwachte duur (bijv. chips of aardbeien na 40 dagen) is geen meetpunt meer, zodat het geleerde verbruik niet ten onrechte daalt.
- **Eerste duur naar gewicht.** De standaardduur van een categorie schaalt mee met het gewicht ten opzichte van een gewone verpakking (bijv. Beleg 21 dagen bij 300 g), tussen 0,25x en 4x. 150 g kaas gaat dus korter mee dan 1 kg. Geldt voor de eerste aankoop van een productgroep en voor regels zonder productgroep.
- Tests uitgebreid (deel 0 en 100 %, bekende en onbekende regels op één bon, lege vragenlijst, kcal-trend, lange pauze, duur naar gewicht). Bestaande voorraadvraag-tests gebruiken nu een product met genoeg kcal, omdat lage impact niet meer gevraagd wordt.

## 0.5.31
- Voor de Home-Hub-app: `POST /deel` en `POST /deel/maaltijd` ondersteunen de header `X-Verzoek-Id`. Komt hetzelfde verzoek binnen 24 uur nog eens binnen (bijv. omdat de telefoon het antwoord niet kreeg), dan krijg je hetzelfde bon- of maaltijdnummer terug en komt er geen dubbele bon. Zonder header (HTTP Shortcuts) werkt alles zoals altijd.
- Nieuw op poort 8100: `GET /deel/dag_analyse` (met deel-sleutel). Eén kleine analyse per dag: een korte samenvatting (kcal en eiwit van vandaag en gisteren tegenover je weekgemiddelde, wat bijna op is) en hoogstens 2 voorraadvragen met de reden erbij. Dezelfde dag opnieuw opvragen geeft dezelfde analyse; beantwoorde vragen vallen weg. Analyses ouder dan 7 dagen worden opgeruimd.
- `POST /deel/antwoord` kent nu `status=op|nog_niet|overslaan` (de oude `op=true|false` werkt nog):
  - **op**: alleen deze aankoop krijgt zijn werkelijke duur;
  - **nog niet**: deze aankoop wordt 4 dagen niet gevraagd. De duur wordt niet meer vastgezet (dat was een fout: één keer "nog niet" maakte de volgende aankoop te lang);
  - **sla over**: deze aankoop wordt nooit meer gevraagd.
- Voorraadvragen gaan nu over producten waarvan de verwachte einddatum tussen 3 dagen geleden en morgen ligt: eerst wat het dichtst bij de einddatum zit, dan wat je vaker koopt, dan verse producten.
- Leren van verbruik: een vastgezette duur die meer dan 2x afwijkt telt nog maar voor 15 % mee (was 30 %), net als andere uitschieters. Eén snelle of trage verpakking bepaalt zo niet meer de volgende aankoop.
- Tests (pytest) en een GitHub-workflow die ze bij elke PR draait.

## 0.5.30
- Eten vanuit de Home-Hub-app: `POST /deel/maaltijd` op poort 8100 (met deel-sleutel). Tekst, foto's (soort Eten, Etiket of Barcode), in de app gescande barcodes (`eans`) en de portie in procenten (100 = alles), net als "Wat heb je gegeten?".
- Gescande barcodes gaan door dezelfde Open Food Facts-route als een foto van een barcode.
- `/deel/status` en `/deel/bevestig` werken ook voor deze maaltijden, zodat JARVIS kan navragen wat onduidelijk is.

## 0.5.29
- Voor de Home-Hub-app op de telefoon: `/deel` geeft nu in de header `X-Bon-Ids` de nummers van de ontvangen bonnen terug. De tekst van het antwoord blijft hetzelfde, dus HTTP Shortcuts blijft werken.
- Nieuw op poort 8100: `GET /deel/status?ids=12,13` (met dezelfde deel-sleutel). Geeft per gedeelde bon de status (wachtrij, bezig, klaar, fout), winkel, datum, totaal kcal en eiwit, twijfelachtige regels (regelnummer, naam op de bon, herkend product) en de 3 grootste producten. Alleen bonnen die via `/deel` binnenkwamen; geen prijzen.
- Nieuw op poort 8100: `GET /deel/vragen` geeft voorraadvragen voor JARVIS ("Is X op?") voor producten waarvan de duur net is afgelopen. Hoogstens 2 per dag, per product hoogstens één keer per 3 dagen, grootste producten eerst. `POST /deel/antwoord?regel_id=…&op=true|false` zet de duur vast: op = tot vandaag, nog niet = 3 dagen extra. Zo leert de app het verbruik beter.
- Nieuw op poort 8100: `POST /deel/bevestig?regel_id=…` bevestigt een twijfelregel ("Klopt") vanuit de app. Alleen voor regels van gedeelde bonnen.

## 0.5.28
- Snel toevoegen op de telefoon: in "Wat heb je gegeten?" staat bovenaan **Vaak gegeten**, wat je de laatste 60 dagen het vaakst zelf toevoegde. Eén tik voegt het meteen toe voor vandaag, met dezelfde onderdelen en grammen als de vorige keer. Geen AI en geen wachten.
- Daarna kun je kiezen voor "Half gegeten" of "Ongedaan maken".
- Op de telefoon gaat het toetsenbord niet meer vanzelf open, zodat de knoppen in beeld blijven.
- Nieuwe API: `GET api/vaak_gegeten`, `POST api/maaltijd/{id}/nog_eens`, `POST api/maaltijd/{id}/portie`.
- Versienummer achter app.js/app.css bijgewerkt (stond nog op 0.5.26), zodat de telefoon de nieuwe versie laadt.

## 0.5.27
- Nieuwe sensor `sensor.voeding_voorraad_kcal`: hoeveel kcal van jouw deel van de aankopen nog in huis is (na vandaag). Zelfde rekenwijze als de inname: wat over de duur is uitgesmeerd en nog niet "gegeten", plus doorgeschoven voorraad die nog moet beginnen.
- Attributen: resterend per macro (kcal, eiwit, kh, vet, vezel), `dagen_genoeg` (voorraad gedeeld door je gemiddelde inname van 14 dagen), `op_datum`, en de 15 grootste producten met dagen over en kcal. Geen prijzen of bonnummers.
- `state_class: measurement`, zodat Home Assistant er een trend van bijhoudt: blijft de voorraad stijgen, dan staan de duren te lang.

## 0.5.26
- Lange bonnen lopen niet meer vast op "timed out". Vanaf 24 artikelregels vraagt de app de lokale AI in delen van ongeveer 18 regels, in plaats van alles in één keer (dat duurde op de NUC langer dan de time-out van 15 minuten). Er wordt nooit geknipt naast een regel als "2 x 3,19".
- Lukt één deel toch niet, dan worden de andere delen gewoon opgeslagen; de bon krijgt "nakijken" en "mist € X", zodat de wekelijkse controle de ontbrekende regels kan aanvullen. Alleen als geen enkel deel lukt, blijft de foutmelding staan.
- Korte bonnen gaan zoals voorheen in één keer.

## 0.5.25
- Hoe lang iets meegaat is nu een lopend gemiddelde van je verbruik per productgroep, in plaats van "precies tot de volgende aankoop". Startwaarde is jouw duur of de standaard; elke nieuwe aankoop telt voor 30 % mee, een uitschieter (meer dan 2x anders, bijv. alvast gekocht) voor 15 %.
- Voorraad schuift vanzelf door: koop je iets terwijl de vorige nog niet op is (volgens het gemiddelde), dan begint de nieuwe pas als de vorige op is (hooguit één eigen duur later).
- Een door jou vastgezette duur gaat nog steeds voor.

## 0.5.24
- "Gaat mee (dagen)" aanpassen werkt weer: wat jij invult wordt vastgezet en gaat voor op de gemeten duur (bijv. als je alvast nieuwe eieren kocht terwijl de oude nog niet op waren).
- Voorraad: begint een nieuwe aankoop terwijl de vorige (door jou vastgezette) nog niet op is, dan telt de nieuwe pas mee vanaf de dag dat de vorige op is. Het verbruik per dag wordt dan met jouw duur berekend.

## 0.5.23
- Brievenbus: `regels_aanpassen` kan `dagen` zetten, en `bon_gecontroleerd` kan `winkel` en `datum` rechtzetten. Zo kan een cadeau zonder kassabon (bijv. xanthaangom van Sinterklaas) als aankoop langzaam meetellen.

## 0.5.22
- `regels_aanpassen`: zet Antigravity het gewicht van een regel recht, dan verdwijnt ook de twijfel "kcal/gewicht ongewoon" of "prijs wijkt af" (de regel wordt groen).

## 0.5.21
- Open Food Facts: een huismerk van een andere winkel (bijv. Albert Heijn of Vomar op een Jumbo-bon) wordt nooit meer gekozen; het huismerk van de eigen winkel krijgt voorrang.
- Getallencheck: past een vetpercentage of inhoud op de bon ("0,1%", "255g", "1L") niet bij het gevonden product, dan wordt de regel oranje met de reden erbij, en krijgt een product met het juiste vetpercentage voorrang.
- "Scharrel M/L 12st": 12 is de inhoud van één doos, niet het aantal dozen. Een eerder geleerde prijs per ei wordt omgerekend naar de doos.

## 0.5.20
- Het totaal van de bon is nu het bedrag dat je betaalde (Totaal incl. btw / Te betalen), niet meer het btw-totaal of de korting.
- Controle bij het verwerken: tellen de regels (ook korting, statiegeld en non-food) niet op tot het totaal, dan krijgt de bon "nakijken" en "mist € X".
- "2 X 3,19" onder een productnaam zonder bedrag hoort nu bij dat product (Jumbo: Drink Almond werd overgeslagen).
- In de lijst staat "2×" bij producten die je vaker kocht.
- Brievenbus: `bonnen_controleren` (boodschappenbonnen van de laatste 21 dagen die nog niet tegen de foto zijn gelegd) en actie `bon_gecontroleerd` (juist totaal, bon van de lijst). Ontbrekende producten voegt Antigravity toe met `bonregel_toevoegen`.

## 0.5.19
- Hoe lang een product meegaat wordt geleerd per productgroep uit je aankoopritme (vanaf 6 december 2026, instelling `leren_vanaf`). Koop je dezelfde productgroep opnieuw, dan gaat de vorige aankoop precies mee tot die nieuwe aankoop (gemeten). De laatste aankoop krijgt gram gedeeld door je gemiddelde verbruik per dag (geleerd). Meerdere producten van één groep op één dag (smaken, voorraad) tellen samen als één voorraad. Maximaal 14 dagen voor vers en 180 dagen voor houdbaar.
- Een gemeten of geleerde duur gaat voor op een eigen schatting; in de editor staat eronder waar de duur vandaan komt.
- Opslaan in de editor legt de duur alleen nog vast als je hem echt verandert.

## 0.5.18
- `maaltijd_aanpassen` met `"niek_akkoord": true`: een regel die je zelf invulde mag dan toch vervangen worden, maar alleen als hij in `vervang_regel_ids` staat. Alleen gebruiken als je daar zelf om vraagt.

## 0.5.17
- Maaltijdcontrole werkt per regel: een maaltijd waarin je zelf een regel invulde, komt nu ook op de lijst. Jouw regels (`door_niek`) blijven altijd staan; Antigravity vervangt alleen de geschatte regels (of de regels in `vervang_regel_ids`).

## 0.5.16
- Maaltijden en snacks (getypt of met foto) gaan mee in de wekelijkse controle: `te_controleren.json` heeft een lijst `maaltijden` met de tekst, de foto's en de geschatte onderdelen van elke oranje (of niet herkende) maaltijd.
- Brievenbus `maaltijdfoto`: kopie van de foto's van een maaltijd in `bonfotos/`.
- Brievenbus `maaltijd_aanpassen`: Antigravity vervangt de onderdelen door de juiste producten met gram (bestaand product of nieuw product met voedingswaarden). Zeker = groen, anders oranje met "Antigravity twijfelt: ...". Maaltijden die je zelf aanpaste blijven onaangeroerd. De oude schatting blijft bewaard, en dezelfde omschrijving krijgt voortaan deze onderdelen.
- In de app staat bij zo'n regel "nagekeken door Antigravity" met wat hij aanhield (bijv. "2 x 60 g").

## 0.5.15
- Slimmere terugval voor onbekende producten op een bon. Volgorde: eigen productenlijst -> echt product (Open Food Facts) -> **productgroep** (gemiddelde van gecontroleerde producten met hetzelfde basisproduct of dezelfde productgroep) -> NEVO -> **gelijkwaardig NEVO-product** (de lokale AI kiest uit een lijstje van 12) -> categoriegemiddelde als laatste redmiddel.
- Zulke regels blijven oranje met de reden erbij ("gelijkwaardig: productgroep Instant noedels" of "gelijkwaardig product: ... (NEVO)") en komen bij de twijfelregels van de wekelijkse controle.
- De lokale AI geeft bij elke bonregel een productgroep (veld `subcategorie`, bijv. Wortels, Hartige taart, Instant noedels, Eiwitpoeder).
- `te_controleren.json`: productgroep per product en een nieuwe lijst `productgroep_leeg` (gecontroleerde producten zonder productgroep) die Antigravity eenmalig kan invullen.

## 0.5.14
- `regels_aanpassen` met `nieuw_product`: hing een bonregel aan het verkeerde product en bestaat het juiste nog niet, dan maakt de controle het juiste product aan (met gewicht per stuk en voedingswaarden) en koppelt de regel eraan.
- Bij een andere koppeling gaat de bonnaam voortaan naar het juiste product, zodat volgende bonnen meteen goed zijn.

## 0.5.13
- Controle corrigeert ook gewichten: zet Antigravity het gewicht per stuk/verpakking van een product goed, dan krijgen de bonregels die aantal × het oude gewicht hadden het nieuwe gewicht.
- Brievenbus `regels_aanpassen`: gewicht, aantal of gekoppeld product van een losse bonregel corrigeren (met naamcontrole). `bon_regels`: alle regels van een bon bekijken.
- `te_controleren.json`: recente bonregels met regel_id, aantal, gewicht en prijs.
- `bonregel_toevoegen`: een meegestuurd gewicht per stuk gaat altijd voor.

## 0.5.12
- Onder elke bon: **Niet meegeteld**, met wat de app oversloeg en waarom (korting, statiegeld/tas/drogisterij, geen voeding volgens de lokale AI, al zelf toegevoegd). Knop **Telt wel mee** zet de regel erbij en laat de app hem vergeten als "geen voeding".
- "Geen voeding" wordt alleen nog onthouden als het zeker is (statiegeld, tas, drogisterij, korting). Een oordeel van alleen de lokale AI wordt niet meer onthouden.
- Brievenbus: `geen_voeding` (lijst bekijken en namen vergeten) en `bonregel_toevoegen` (vergeten regel toevoegen, alleen als winkel en datum kloppen en de regel er nog niet staat).

## 0.5.11
- Blauw ("door jou aangepast") alleen nog als je zelf de voedingswaarden invult. Naam, gewicht, categorie of deel aanpassen laat de kleur staan (een zelf ingevuld gewicht maakt "gewicht geschat" wel groen).
- Producten die je alleen met "klopt" bevestigde (waarden nog van een schatting) gaan mee in de controleronde en mogen door de controle verbeterd worden.
- Eenmalige omzetting van alle huidige blauwe regels via de brievenbus, met eerst een proefrun (`blauwe_regels_0511`): gecontroleerd product = groen met die waarden, anders oranje tot de controle.

## 0.5.10
- Zelfde als 0.5.9, maar met de eenmalige omzetting van blauwe regels uit een controle naar groen (die kwam na de eerste 0.5.9-installatie).

## 0.5.9
- Eenmalig: blauwe regels waarvan de voedingswaarden gelijk zijn aan een gecontroleerd product (niet door jou vastgelegd) worden groen. Die werden tot 0.5.4 ten onrechte blauw door alleen het percentage aan te passen. Daarna geldt: jij past aan = blauw, uit een controle = groen.
- Bonregels op "gewicht geschat" krijgen automatisch de echte inhoud van de verpakking zodra de variant gecontroleerd is (aantal × inhoud), en worden dan groen.

## 0.5.8
- Elke regel (behalve die je zelf aanpaste) neemt de voedingswaarden over van zijn product zodra dat gecontroleerd is, ook als de twijfel over iets anders ging (bijv. het gewicht). Die twijfel blijft dan wel staan.
- `te_controleren.json` bevat nu ook `twijfelregels`: alle oranje regels met reden en product, zodat je ziet waarom ze nog oranje zijn.
- Informatieregels van de app (brievenbus, geheugen) staan nu ook in de app-log.

## 0.5.7
- Regels op "gok" waarbij alleen de voedingswaarden twijfelachtig waren (bijv. "maaltijd geschat", "portie geschat", "voorlopig", of geen reden bij oudere maaltijden) worden automatisch groen zodra het product gecontroleerd is (Antigravity, NEVO, barcode, etiket of door jou). Ze krijgen dan de waarden van het product; gewicht, deel en dagen blijven. Twijfel over prijs, gewicht of de som van de bon blijft staan.

## 0.5.6
- Fix: vragen over producten die je verwijderd hebt, verdwijnen nu ook uit `wacht_op_niek` in de brievenbus.

## 0.5.5
- Eenmalig herstel via de brievenbus (`{"herstel_blauwe_regels": {"uitvoeren": false|true}}`): regels die alleen door een percentage-aanpassing op "door jou aangepast" kwamen, krijgen de gecontroleerde waarden van hun product. Producten die je zelf vastlegde (bron "hand") blijven altijd staan; deel, gewicht en dagen blijven ongemoeid. Met `false` krijg je eerst alleen de lijst.

## 0.5.4
- Fix: alleen je deel (%) of het aantal dagen aanpassen maakte de hele regel "door jou aangepast", waardoor controles de voedingswaarden niet meer bijwerkten. Nu telt alleen wat echt veranderd is.
- Een bon gaat automatisch van "nakijken" af zodra er geen twijfelregels meer zijn (en winkel en datum bekend zijn).

## 0.5.3
- Brievenbus voor de controleronde in `/share/gezondheid/controle/` (de app heeft nu schrijfrecht op `/share`). Antigravity heeft geen browser meer nodig:
  - de app zet elke minuut `te_controleren.json` klaar: voorlopige producten, producten waarvoor je controle vroeg, en twijfelregels van de afgelopen 7 dagen;
  - Antigravity legt per product een `antwoord_*.json` neer (`bijwerken`, `vraag` voor Niek, of `bonfoto`); de app verwerkt het binnen een minuut en zet het met een resultaat in `verwerkt/` (of in `fout/` als het bestand niet klopt);
  - een product met een open vraag voor Niek gaat 30 dagen van de lijst.
- Een door Antigravity bijgewerkt product geldt in zijn geheel als gecontroleerd (ook categorie en merk).

## 0.5.2
- Fix: na een update kon de browser een oude pagina met nieuwe code mengen, waardoor "+ Maaltijd / snack" niets deed. De pagina laadt css/js nu met het versienummer erachter en wordt niet meer uit de cache gehaald.

## 0.5.1
- "Bon bekijken": open bij een bon de originele foto of pdf (wordt 30 dagen bewaard), om de regels ernaast te controleren.
- Bij een getypte maaltijd staat je eigen tekst bovenaan ("Jij schreef: …").
- Getypte maaltijd wordt eerst gesplitst en getoond: per onderdeel de naam en het gewicht, met "jij: 2 eetlepels" als je zelf een hoeveelheid noemde en "geschat" als niet. Je kunt namen en grammen aanpassen, regels weghalen of toevoegen, en pas daarna wordt het opgeslagen. Geen taalmodel nodig, dus ook sneller.

## 0.5.0
- Betere productherkenning op bonnen: eerst je eigen productenlijst, dan zoekt de NUC het echte product op Open Food Facts (Nederland, op naam en winkel). Bij een duidelijke match komen de officiële naam, de inhoud van de verpakking, de EAN en een link naar het product mee.
- Pas als het daar niet staat: NEVO, en anders een schatting op categorie, nu gelabeld als "voorlopig (lokale AI)". Voorlopige producten gaan mee in de wekelijkse controleronde van Antigravity.
- Prijscheck: wijkt de stukprijs van een bekend product meer dan 20 % af van de vorige keer, dan komt de regel op "nakijken" (andere verpakking?).

## 0.4.7
- Bon- en maaltijdregels tonen onder de naam wat het is en de categorie, bijv. "Kaas jong belegen · Zuivel".
- Aantalregels als "2xX2,19 P" worden ook herkend (dubbele x, losse letter erachter) en nooit meer een product.
- Controleronde: `controle_import` kan met `"regels_bijwerken": true` ook de bestaande regels van een product bijwerken (handmatige regels blijven).

## 0.4.6
- Na een herstart of update midden in de verwerking worden bonnen die op "wachtrij" of "bezig" bleven staan automatisch opnieuw verwerkt (voorheen bleven ze leeg hangen).

## 0.4.5
- Getypte maaltijden: mixen worden per onderdeel opgeslagen, ook bij "met" ("havermout met rozijnen en noten" → Havermout, Rozijnen, Noten; "gebakken rijst met satésaus en boontjes" → drie regels). Vaste combinaties sla je op als vaste maaltijd.
- Hoeveelheden als "eetlepels", "theelepel", "handje" en "schep" gaan niet meer in de productnaam; de lokale AI rekent ze om naar gram.

## 0.4.4
- Bonregels met alleen een aantal en prijs (zoals "2x3,19" of "2x415" op een Jumbo-bon) worden niet meer als product opgeslagen. Ze worden gekoppeld aan het artikel ernaast (aantal, en bedrag als dat alleen de stukprijs was). Een regel zonder letters wordt nooit een product.
- Instructies voor de lokale AI (tekst en foto) zeggen dit ook expliciet.

## 0.4.3
- Naam in de zijbalk en de app: **Voeding** (was Bonnen en voeding), icoon bestek (`mdi:silverware-fork-knife`). Het paneelpad `/f7f53160_gezondheid_bonnen` blijft hetzelfde.

## 0.4.2
- Getypte maaltijden worden in losse producten gesplitst: de instructie voor de lokale AI vraagt nu expliciet één regel per product (met voorbeeld "zak wortels en een komkommer" → Wortels + Komkommer).
- Vangnet: noemt de AI toch twee producten in één naam (met "en", komma, "+" of "&"), dan splitst de app die zelf en zoekt elk deel apart op. Een naam die al als product in het geheugen staat blijft heel.
- Tabblad Producten: knop **Product verwijderen** (twee keer tikken). Regels die het product gebruikten blijven meetellen, alleen de koppeling vervalt; vaste maaltijden met dit product worden verwijderd. Een basisproduct met merkvarianten kan pas weg als de varianten weg of verplaatst zijn.

## 0.4.1
- Link `?actie=maaltijd` werkt nu ook via het HA-paneel: de app leest de actie uit de adresbalk van Home Assistant, omdat ingress de parameter niet doorgeeft aan het iframe. Daarna wordt de actie uit de adresbalk gehaald, zodat herladen de pop-up niet opnieuw opent.

## 0.4.0
- **Productgeheugen**: basisproducten (zonder merk, NEVO) met merkvarianten (merk, of huismerk van één winkel), bonnamen per winkel, prijzen en bron per product.
- Bonregels eerst uit het geheugen (exacte bonnaam, daarna bijna gelijk of dezelfde barcode); alleen onbekende regels gaan via NEVO/OFF en worden daarna onthouden.
- Bon helemaal bekend en som klopt: verwerking zonder taalmodel.
- Bron-rangorde: jij > etiket/barcode > Antigravity > NEVO > lokale AI. Een lagere bron overschrijft nooit een hogere.
- Correcties in de bon-editor worden onthouden ("Onthoud dit voor de volgende keer").
- Maaltijden: eerst het geheugen, merk genoemd = die variant; dezelfde omschrijving 2x met dezelfde onderdelen wordt een vaste maaltijd. Knop "Opslaan als vaste maaltijd".
- Maaltijdfoto: kleiner beeld (768 px), maximale antwoordlengte en 5 minuten per foto. Lukt het niet, dan rekent de app met je tekst of zet de maaltijd op nakijken met een duidelijke melding (geen "Timed out" meer).
- Verzadigd vet toegevoegd (NEVO, Open Food Facts, etiket), ook als attribuut `verzadigd` op `sensor.voeding_kcal_vandaag`.
- Nieuw tabblad **Producten** met filters (categorie, lokale AI, Antigravity, mogelijk dubbel, alleen ik), productkaart, samenvoegen, CSV-export en controleronde-API voor Antigravity.
- **Filter per dag**: weekstrook met kcal per dag, en per dag wat er meetelt.
- Hele app in de stijl van het dashboard; nachtmodus volgt `input_boolean.dashboard_nachtmodus`.
- Foto's en bonnen blijven altijd 30 dagen bewaard (ook na verwerking), daarna worden ze verwijderd.
- Verwijderen: losse regels (knop in de editor) en hele bonnen of maaltijden (knop onder de bon), met twee keer tikken ter bevestiging. Het productgeheugen blijft bewaard.
- **Bon delen vanaf je telefoon**: nieuwe ingang `/deel` op poort 8100 (bijv. via HTTP Shortcuts in het deelmenu), alleen met de deel-sleutel. De rest van de app is alleen via Home Assistant bereikbaar; via de poort geeft alles behalve `/deel` een 403.
- Database-migratie naar schema 2 gebeurt automatisch bij de eerste start, met vooraf een kopie `bonnen_voor_schema2.db` in `/data`.

## 0.3.3
- Eerste versie in de GitHub-repository (code gelijk aan lokale 0.3.2).
- NEVO-bestand niet meer in het image: wordt gelezen uit `/share/gezondheid/nevo/NEVO2025_v9.0.csv`.
- `share:ro` gekoppeld; `startup`/`boot` expliciet.
- Eenmalige overstap: neemt `bonnen.db` en `uploads` over uit `/share/gezondheid/migratie/` als `/data` nog leeg is.
