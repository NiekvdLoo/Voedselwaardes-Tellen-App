// Tabblad Producten: het productgeheugen (basisproducten met merkvarianten, bonnamen en bronnen).
(() => {
  const { api, toast, esc, CATS } = window.BV;
  const $ = (id) => document.getElementById(id);
  const f0 = (v) => Math.round(Number(v || 0)).toLocaleString("nl-NL");
  const f1 = (v) => (Math.round(Number(v || 0) * 10) / 10).toLocaleString("nl-NL");
  const DUUR = {
    Zuivel: "tot volgende zuivel, max 7 d", Brood: "tot volgend brood, max 4 d", Vlees: "tot volgend vlees, max 7 d",
    Vis: "tot volgende vis, max 7 d", "Groente/fruit": "tot volgende groente/fruit, max 7 d", Eieren: "10 d",
    Beleg: "21 d", Droog: "30 d", "Suiker/meel/olie": "120 d", Kruiden: "90 d", Kruidenmix: "1 keer",
    Sauzen: "21 d", Snack: "3 d", Drinken: "7 d", Maaltijd: "7 d (zelf ingevoerde maaltijd: 1 d)",
  };
  const BRON = {
    hand: ["door jou bevestigd", "var(--acc)"], etiket: ["etiketfoto", "var(--gr-dot)"],
    barcode: ["barcode (Open Food Facts)", "var(--gr-dot)"], nevo: ["NEVO", "var(--gr-dot)"],
    ai_nuc: ["voorlopig (lokale AI)", "var(--ai)"], antigravity: ["Antigravity (internet)", "var(--ai)"],
  };
  const NV = [["kcal", "Energie (kcal)"], ["vet", "Vetten (g)"], ["verzadigd", "waarvan verzadigd", 1], ["onv", "waarvan onverzadigd", 1, 1],
    ["kh", "Koolhydraten (g)"], ["suiker", "waarvan suikers", 1], ["vezel", "Vezels (g)"], ["eiwit", "Eiwitten (g)"], ["zout", "Zout (g)"]];

  const st = { data: null, sel: null, flt: { cat: "", nuc: false, ag: false, dub: false, ik: false, q: "" }, sam: null };

  const aiDoor = (x) => {
    const w = Object.values(x.ai_velden || {});
    return w.includes("nuc") ? "nuc" : (w.includes("antigravity") ? "antigravity" : "");
  };
  const aiTag = (door) => door ? `<span class="tag ai${door === "antigravity" ? " ag" : ""}">${door === "antigravity" ? "Antigravity" : "NUC"}</span>` : "";
  const veldTag = (x, k) => aiTag((x.ai_velden || {})[k]);
  const herk = (v) => v.winkel ? `${v.merk === "Huismerk" ? "huismerk" : esc(v.merk || "merkloos")} · alleen ${esc(v.winkel)}`
    : `${esc(v.merk || "merkloos")} · alle winkels`;
  const bronInfo = (x) => BRON[x.bron] || [x.bron || "onbekend", "var(--mut)"];

  function alle() {
    const b = st.data ? st.data.basis : [];
    const uit = [];
    for (const x of b) { uit.push(x); for (const v of x.varianten || []) uit.push({ ...v, _basis: x }); }
    return uit;
  }
  const vind = (id) => alle().find((x) => x.id === id);

  async function laadProducten() {
    const p = new URLSearchParams();
    if (st.flt.cat) p.set("categorie", st.flt.cat);
    if (st.flt.nuc) p.set("ai", "nuc");
    if (st.flt.ag) p.set("ai", "antigravity");
    if (st.flt.dub) p.set("dubbel", "true");
    if (st.flt.ik) p.set("alleen_ik", "true");
    if (st.flt.q) p.set("q", st.flt.q);
    try {
      const [data, stats] = await Promise.all([api("api/producten?" + p), api("api/producten/stats")]);
      st.data = data;
      renderStats(stats);
      renderLijst();
      renderKaart();
    } catch (e) { toast(e.message); }
  }

  function renderStats(s) {
    const tot = s.bonregels_totaal || 0, uit = s.uit_geheugen || 0;
    const pct = tot ? Math.round((uit / tot) * 100) : 0;
    const n = s.nuc_nauwkeurigheid;
    $("pstats").innerHTML = `
      <div class="st"><div class="sub">Deze maand herkend uit je productgeheugen, zonder AI</div>
        <div class="big">${pct} %<small>${uit} van ${tot} regels</small></div>
        <div class="stbar" aria-hidden="true"><i style="width:${tot ? (uit / tot) * 100 : 0}%;background:var(--gr-dot)"></i><i style="width:${tot ? ((tot - uit) / tot) * 100 : 0}%;background:var(--ai)"></i></div>
        <div class="leg" style="margin:8px 0 0"><span><i class="st-dot" style="background:var(--gr-dot)"></i>uit geheugen</span><span><i class="st-dot" style="background:var(--ai)"></i>nieuw, door de AI ingeschat</span></div></div>
      <div class="st"><div class="sub">Producten</div><div class="big">${s.basisproducten}<small>basis</small></div><div class="sub">${s.varianten} merkvarianten · ${s.bonnamen} bonnamen</div></div>
      <div class="st"><div class="sub">Door AI ingevuld, nog niet door jou bekeken</div><div class="big" style="color:var(--ai)">${s.ai_totaal}</div>
        <div class="sub">${s.ai_nuc} lokale AI · ${s.ai_antigravity} Antigravity${n && n.kcal_gem_afwijking_pct != null ? ` · NUC zat gemiddeld ${f1(n.kcal_gem_afwijking_pct)} % naast` : ""}</div></div>
      <div class="st"><div class="sub">Mogelijk dubbel</div><div class="big" style="color:var(--or)">${s.mogelijk_dubbel}</div></div>`;
  }

  function rij(x, isB) {
    const sel = st.sel === x.id ? " sel" : "";
    const ai = aiDoor(x);
    if (isB) {
      const k = x.aantal_varianten || 0, gerecht = x.soort === "gerecht";
      return `<tr class="l bas${sel}" data-pid="${x.id}" tabindex="0">
        <td><i class="st-dot" style="background:${ai ? "var(--ai)" : bronInfo(x)[1]}"></i>${esc(x.naam)} <span class="tag">${gerecht ? "gerecht" : "basis"}</span>${x.dubbel_met ? ' <span class="tag w">dubbel?</span>' : ""}
          <div class="pm">${gerecht ? "geen merk · onderweg of restaurant" : `${k} merkvariant${k === 1 ? "" : "en"} · ${esc(bronInfo(x)[0])}`}</div></td>
        <td class="hide-s">${esc(x.categorie)}<div class="pm">${esc(x.subcategorie || "")} ${veldTag(x, "subcategorie") || veldTag(x, "categorie")}</div></td>
        <td class="n">${f0(x.kcal)}</td><td class="n hide-s">${f0(x.eiwit)} / ${f0(x.kh)} / ${f0(x.vet)}</td>
        <td class="n">${f0(x.effectief_deel_pct)} %</td><td class="n hide-s">${gerecht ? `${x.keer_gegeten}× gegeten` : `${x.keer_gekocht_totaal}×`}</td></tr>`;
    }
    const b = x._basis, d = (x.kcal || 0) - (b.kcal || 0);
    return `<tr class="l var${sel}" data-pid="${x.id}" tabindex="0">
      <td><i class="st-dot" style="background:${ai ? "var(--ai)" : bronInfo(x)[1]}"></i>${esc(x.naam)}
        <div class="pm">${herk(x)}${x.dubbel_met ? ' · <span class="tag w">dubbel?</span>' : ""}${ai ? " " + aiTag(ai) : ""}</div></td>
      <td class="hide-s pm">${x.ean ? "EAN " + esc(x.ean) : ""}</td>
      <td class="n">${f0(x.kcal)}${Math.abs(d) >= 2 ? `<div class="pm">${d > 0 ? "+" : "−"}${f0(Math.abs(d))}</div>` : ""}</td>
      <td class="n hide-s">${f0(x.eiwit)} / ${f0(x.kh)} / ${f0(x.vet)}</td>
      <td class="n pm">↳</td><td class="n hide-s">${x.keer_gekocht}×<div class="pm">${esc(x.laatst_gezien || "")}</div></td></tr>`;
  }

  function renderLijst() {
    const b = st.data.basis;
    $("pcat").innerHTML = `<option value="">Alle categorieën</option>` + CATS.map((c) => `<option${c === st.flt.cat ? " selected" : ""}>${esc(c)}</option>`).join("");
    if (!b.length) {
      $("plijst").innerHTML = `<div style="padding:22px 20px" class="sub">${st.data && !Object.values(st.flt).some(Boolean)
        ? "Nog geen producten. Na je eerste bon of maaltijd vult het productgeheugen zich vanzelf." : "Geen producten met deze filters."}</div>`;
      return;
    }
    $("plijst").innerHTML = `<table><thead><tr><th>Product</th><th class="hide-s">Categorie</th><th class="n">kcal</th><th class="n hide-s">E / K / V</th><th class="n">Deel</th><th class="n hide-s">Gekocht</th></tr></thead>
      <tbody>${b.map((x) => rij(x, true) + (x.varianten || []).map((v) => rij({ ...v, _basis: x }, false)).join("")).join("")}</tbody></table>
      <div class="sub" style="padding:10px 20px 16px">Waarden per 100 g.</div>`;
  }

  function aiBlok(x) {
    const door = aiDoor(x);
    if (!door) return "";
    const ag = door === "antigravity";
    return `<div class="res" style="background:var(--ai-vlak)"><b style="color:var(--ai)">${ag ? "Nagekeken door Antigravity" : "Ingevuld door de lokale AI op de NUC"}</b>
      <div class="sub">${ag ? "Bron: " + esc(x.bron_url || "internet") : "Snel, maar minder nauwkeurig: de NUC kan geen websites raadplegen."}</div></div>
      <div class="acts" style="margin-top:10px"><button class="btn ai" id="pOkAi">AI-invulling klopt</button>
      ${ag ? "" : `<button class="btn sec2" id="pCtrl"${x.controle_gevraagd ? " disabled" : ""}>${x.controle_gevraagd ? "Staat klaar voor controleronde ✓" : "Laat Antigravity controleren"}</button>`}</div>`;
  }

  function nvTabel(x) {
    const a = (x.ai_velden || {}).n;
    const onv = Math.max(0, (x.vet || 0) - (x.verzadigd || 0));
    return `<div class="sec">Voedingswaarde per 100 g ${aiTag(a)}</div><div class="nv${a ? " isai" : ""}">
      <div><span>Voedingswaarde</span><span style="text-align:right">per 100 g</span></div>
      ${NV.map(([k, l, inspring, ro]) => `<div class="${inspring ? "in" : ""}"><label for="n_${k}">${l}</label><input id="n_${k}" data-nv="${k}" inputmode="decimal" value="${f1(k === "onv" ? onv : x[k])}"${ro ? ' readonly title="berekend: vet min verzadigd"' : ""}></div>`).join("")}
    </div>`;
  }

  const veld = (x, k, label, inner, cls = "") => {
    const door = (x.ai_velden || {})[k];
    return `<label class="${cls}${door ? " isai" : ""}"><span class="lb">${label}${door ? " " + aiTag(door) : ""}</span>${inner}</label>`;
  };

  function renderKaart() {
    const ed = $("ped");
    const x = vind(st.sel);
    if (!x) {
      ed.classList.remove("open");
      ed.innerHTML = `<h2>Kies een product</h2><p class="sub">Klik op een product om het te bekijken of aan te passen. Wat je hier verandert, gebruikt de app meteen bij volgende bonnen en maaltijden.</p>`;
      return;
    }
    ed.classList.add("blad");
    const winkels = [...new Set(["AH", "Jumbo", "Lidl", "Aldi", "Dirk", ...alle().map((p) => p.winkel).filter(Boolean)])];
    if (x.niveau === "basis") {
      const gerecht = x.soort === "gerecht";
      const k = x.varianten || [];
      ed.innerHTML = `<div class="edk"><div><h2>${esc(x.naam)}</h2><div class="sub">${gerecht ? "gerecht, zonder merk" : "basisproduct, zonder merk"} · <i class="st-dot" style="background:${bronInfo(x)[1]}"></i>${esc(bronInfo(x)[0])}</div></div><button class="x" id="pX" aria-label="Sluiten">×</button></div>
        <div class="res">${gerecht ? "Gebruikt als je dit onderweg of in een restaurant eet." : "Gebruikt als je zelf eten invoert zonder merk, bijvoorbeeld “kwark met banaan”. Noem je een merk, dan pakt de app die variant."}</div>
        ${aiBlok(x)}
        <div class="fg">
          <label class="full">Naam<input id="pNaam" value="${esc(x.naam)}"></label>
          ${veld(x, "categorie", "Categorie", `<select id="pCat">${CATS.map((c) => `<option${c === x.categorie ? " selected" : ""}>${esc(c)}</option>`).join("")}</select>`)}
          ${veld(x, "subcategorie", "Subcategorie", `<input id="pSub" value="${esc(x.subcategorie || "")}">`)}
          <label>Mijn portie (g)<input id="pPor" inputmode="decimal" value="${x.portie_g ?? ""}" placeholder="leert de app vanzelf"></label>
          <label>Gaat mee (uit categorie)<input value="${esc(DUUR[x.categorie] || "")}" readonly></label>
          <label>Soort<select id="pSoort"><option value="product"${gerecht ? "" : " selected"}>product</option><option value="gerecht"${gerecht ? " selected" : ""}>gerecht</option></select></label>
          ${gerecht ? "" : `<label>Houdbaar (dagen)<input id="pHoud" type="number" min="1" step="1" value="${x.houdbaar_dagen ?? ""}" placeholder="optioneel; ingevroren telt niet"></label>`}
          ${gerecht ? "" : `<label>Mijn deel standaard (%)<input id="pDeel" type="number" min="0" max="100" step="5" value="${x.deel_pct ?? ""}" placeholder="${f0(x.effectief_deel_pct)} (algemeen)"></label>`}
        </div>
        ${nvTabel(x)}
        ${k.length > 1 ? `<div class="acts"><button class="btn sec2" id="pGem">Neem gemiddelde van mijn varianten</button></div>` : ""}
        ${k.length ? `<div class="sec">Merkvarianten (${k.length})</div><div class="bn">${k.map((v) => `<span data-pid="${v.id}" style="cursor:pointer" tabindex="0"><b style="width:auto">${esc(v.naam)}</b><code style="font-family:inherit">${herk(v)}</code><code style="flex:none">${f0(v.kcal)} kcal</code></span>`).join("")}</div>` : ""}
        ${(x.gebruikt_in || []).length ? `<div class="hist">Herkend in jouw vaste maaltijden: <b>${x.gebruikt_in.map(esc).join(", ")}</b></div>` : ""}
        ${x.keer_gegeten ? `<div class="hist">${x.keer_gegeten}× gegeten (zelf ingevoerd)</div>` : ""}
        <div class="acts plak"><button class="btn" id="pSave">Opslaan</button>${x.dubbel_met ? `<button class="btn sec2" id="pMerge">Samenvoegen met dubbel…</button>` : ""}<button class="btn sec2 gevaar" id="pDel">Product verwijderen</button></div>`;
    } else {
      const b = x._basis;
      const basissen = st.data.basis.filter((y) => y.soort !== "gerecht");
      ed.innerHTML = `<div class="edk"><div><h2>${esc(x.naam)}</h2><div class="sub">${herk(x)} · <i class="st-dot" style="background:${bronInfo(x)[1]}"></i>${esc(bronInfo(x)[0])} · ${x.keer_gekocht}× gekocht</div></div><button class="x" id="pX" aria-label="Sluiten">×</button></div>
        ${aiBlok(x)}
        ${x.bron === "barcode" && /^https:\/\/[a-z]+\.openfoodfacts\.org\//.test(x.bron_url || "") ? `<div class="hist">Gevonden op <a href="${esc(x.bron_url)}" target="_blank" rel="noopener">Open Food Facts</a></div>` : ""}
        <div class="fg">
          <label class="full">Productnaam<input id="pNaam" value="${esc(x.naam)}"></label>
          ${veld(x, "merk", "Merk", `<input id="pMerk" value="${esc(x.merk || "")}" placeholder="merkloos">`)}
          <label>Winkel<select id="pWink"><option value="">alle winkels (A-merk / merkloos)</option>${winkels.map((w) => `<option${w === x.winkel ? " selected" : ""}>${esc(w)}</option>`).join("")}</select></label>
          <label>Barcode (EAN)<input id="pEan" inputmode="numeric" value="${esc(x.ean || "")}" placeholder="geen"></label>
          ${x.nutriscore ? `<label>Nutri-Score (OFF)<input value="${esc(x.nutriscore.toUpperCase())}" readonly></label>` : ""}
          ${x.ingredienten ? `<div class="sub full">Ingrediënten (OFF): ${esc(x.ingredienten)}</div>` : ""}
          <label>Verpakking / stuk (g)<input id="pGram" inputmode="decimal" value="${x.gewicht_g || ""}"></label>
          ${veld(x, "basis", "Valt onder basisproduct", `<select id="pBas">${basissen.map((y) => `<option value="${y.id}"${y.id === b.id ? " selected" : ""}>${esc(y.naam)} · ${esc(y.categorie)}</option>`).join("")}</select>`, "full")}
        </div>
        <div class="sub" style="margin-top:6px">Categorie, gaat-mee, portie en mijn deel komen van <button class="link" data-pid="${b.id}">${esc(b.naam)}</button>.</div>
        ${nvTabel(x)}
        <div class="hist">t.o.v. basis ${esc(b.naam)}: ${(x.kcal || 0) - (b.kcal || 0) >= 0 ? "+" : "−"}${f0(Math.abs((x.kcal || 0) - (b.kcal || 0)))} kcal per 100 g</div>
        <div class="sec">Bonnamen</div>
        <div class="bn">${(x.bonnamen || []).map((n) => `<span><b>${esc(n.winkel || "?")}</b><code>${esc(n.naam)}</code><button data-delbn="${n.id}" aria-label="Bonnaam verwijderen">×</button></span>`).join("") || `<div class="sub">Nog geen bonnamen.</div>`}</div>
        <div class="fg" style="grid-template-columns:minmax(0,.8fr) minmax(0,1.6fr) auto;align-items:end">
          <label>Winkel<select id="bnW">${(x.winkel ? [x.winkel] : winkels).map((w) => `<option>${esc(w)}</option>`).join("")}</select></label>
          <label>Bonnaam<input id="bnN" placeholder="zoals op de bon"></label>
          <button class="btn sec2" id="bnAdd" style="min-height:44px">+</button>
        </div>
        ${x.winkel ? `<div class="hist">Huismerk: alleen bonnamen van ${esc(x.winkel)}.</div>` : ""}
        ${(x.prijzen || []).length ? `<div class="hist">Laatste prijs: ${x.prijzen.map((r) => `${esc(r.winkel)} <span class="num">€ ${Number(r.prijs).toFixed(2).replace(".", ",")}</span> (${esc(r.datum)})`).join(" · ")}</div>` : ""}
        <div class="acts plak"><button class="btn" id="pSave">Opslaan</button>${x.dubbel_met ? `<button class="btn sec2" id="pMerge">Samenvoegen met dubbel…</button>` : ""}<button class="btn sec2 gevaar" id="pDel">Product verwijderen</button></div>`;
    }
  }

  function verzamel(x) {
    const num = (id) => { const e = $(id); if (!e || e.value.trim() === "") return null; const v = parseFloat(e.value.replace(",", ".")); return isNaN(v) ? null : v; };
    const v = { naam: $("pNaam").value.trim() || x.naam };
    document.querySelectorAll("[data-nv]").forEach((i) => {
      if (i.readOnly) return;
      const k = i.dataset.nv, n = parseFloat(i.value.replace(",", "."));
      if (!isNaN(n) && Math.abs(n - Number(x[k] || 0)) > 0.04) v[k] = n;
    });
    if (x.niveau === "basis") {
      if ($("pCat").value !== x.categorie) v.categorie = $("pCat").value;
      if ($("pSub").value.trim() !== (x.subcategorie || "")) v.subcategorie = $("pSub").value.trim();
      if ($("pSoort").value !== x.soort) v.soort = $("pSoort").value;
      const por = num("pPor");
      if (por !== null && por !== x.portie_g) { v.portie_g = por; v.portie_tekst = `${Math.round(por)} g`; }
      if ($("pDeel")) { const d = num("pDeel"); if (d !== x.deel_pct) v.deel_pct = d; }
      if ($("pHoud")) { const h = num("pHoud"); if (h !== (x.houdbaar_dagen ?? null)) v.houdbaar_dagen = h && h > 0 ? Math.round(h) : null; }
    } else {
      if ($("pMerk").value.trim() !== (x.merk || "")) v.merk = $("pMerk").value.trim();
      if ($("pWink").value !== (x.winkel || "")) v.winkel = $("pWink").value;
      if ($("pEan").value.replace(/\D/g, "") !== (x.ean || "")) v.ean = $("pEan").value.replace(/\D/g, "");
      const g = num("pGram"); if (g !== null && g !== x.gewicht_g) v.gewicht_g = g;
      const bid = Number($("pBas").value); if (bid && bid !== x._basis.id) v.basis_id = bid;
    }
    if (v.naam === x.naam) delete v.naam;
    if (v.verzadigd != null && v.vet == null && v.verzadigd > (x.vet || 0)) v.verzadigd = x.vet;
    for (const k of ["kcal", "vet", "verzadigd", "kh", "suiker", "vezel", "eiwit", "zout"]) {
      if (v[k] != null && (v[k] < 0 || (k !== "kcal" && v[k] > 100))) throw new Error("Per 100 g kan dit niet hoger zijn dan 100.");
    }
    return v;
  }

  function openSam(x) {
    const ander = vind(x.dubbel_met);
    if (!ander) { toast("Het andere product is niet meer zichtbaar met deze filters"); return; }
    st.sam = { a: x, b: ander, houd: x.keer_gekocht + x.keer_gegeten >= ander.keer_gekocht + ander.keer_gegeten ? x.id : ander.id };
    const kaart = (p) => `<div data-houd="${p.id}" class="${st.sam.houd === p.id ? "on" : ""}" tabindex="0"><b>${esc(p.naam)}</b>
      <div class="sub">${p.niveau === "variant" ? herk(p) : esc(p.categorie)} · ${esc(bronInfo(p)[0])}</div>
      <div class="sub">${f0(p.kcal)} kcal · ${(p.bonnamen || []).length} bonnamen · ${p.keer_gekocht || 0}× gekocht</div></div>`;
    $("cmp").innerHTML = kaart(x) + kaart(ander);
    $("dlgSam").classList.add("on");
  }

  window.BV.laadProducten = laadProducten;
  window.BV.openProduct = (id) => { st.sel = id; st.flt = { cat: "", nuc: false, ag: false, dub: false, ik: false, q: "" }; $("pzoek").value = ""; laadProducten().then(() => $("ped").classList.add("open")); };

  // 0.5.34: op een breed scherm lijst en paneel samen in beeld schuiven, zodat Opslaan direct zichtbaar is
  function naarPaneel() {
    if (!matchMedia("(min-width: 861px)").matches) return;
    const boven = $("ped").parentElement.getBoundingClientRect().top;
    if (boven > 12) window.scrollBy(0, boven - 12);
  }

  document.addEventListener("click", async (ev) => {
    const t = ev.target;
    if ($("paneP").hidden && !t.closest("#dlgSam")) return;
    const sel = t.closest("[data-pid]");
    if (sel && (t.closest("#plijst") || t.closest("#ped"))) { st.sel = Number(sel.dataset.pid); renderLijst(); renderKaart(); $("ped").scrollTop = 0; $("ped").classList.add("open"); naarPaneel(); return; }
    const flt = { pnuc: "nuc", pag: "ag", pdub: "dub", pik: "ik" }[t.id];
    if (flt) {
      st.flt[flt] = !st.flt[flt];
      if (flt === "nuc" && st.flt.nuc) st.flt.ag = false;
      if (flt === "ag" && st.flt.ag) st.flt.nuc = false;
      for (const [id, k] of Object.entries({ pnuc: "nuc", pag: "ag", pdub: "dub", pik: "ik" })) $(id).setAttribute("aria-pressed", String(st.flt[k]));
      await laadProducten();
      return;
    }
    const houd = t.closest("[data-houd]");
    if (houd && st.sam) { st.sam.houd = Number(houd.dataset.houd); document.querySelectorAll("[data-houd]").forEach((d) => d.classList.toggle("on", Number(d.dataset.houd) === st.sam.houd)); return; }
    if (t.id === "samX" || t.id === "dlgSam") { $("dlgSam").classList.remove("on"); return; }
    if (t.id === "samOk" && st.sam) {
      const weg = st.sam.houd === st.sam.a.id ? st.sam.b.id : st.sam.a.id;
      try {
        await api("api/producten/samenvoegen", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ houd: st.sam.houd, weg }) });
        st.sel = st.sam.houd; $("dlgSam").classList.remove("on"); toast("Samengevoegd"); await laadProducten();
      } catch (e) { toast(e.message); }
      return;
    }
    if (t.id === "samGeen" && st.sam) {
      await api(`api/product/${st.sam.a.id}/geen_dubbel`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ander: st.sam.b.id }) });
      $("dlgSam").classList.remove("on"); toast("Onthouden: geen dubbel"); await laadProducten();
      return;
    }

    const x = vind(st.sel);
    if (!x) return;
    if (t.id === "pX") { $("ped").classList.remove("open"); return; }
    try {
      if (t.id === "pSave") {
        const velden = verzamel(x);
        if (!Object.keys(velden).length) { toast("Niets gewijzigd"); return; }
        await api(`api/product/${x.id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ velden }) });
        toast("Opgeslagen. Volgende bonnen en maaltijden gebruiken dit meteen.");
        await laadProducten();
      } else if (t.id === "pOkAi") {
        await api(`api/product/${x.id}/bevestig_ai`, { method: "POST" });
        toast("Bevestigd. De AI past dit niet meer aan.");
        await laadProducten();
      } else if (t.id === "pCtrl") {
        await api(`api/product/${x.id}/controle`, { method: "POST" });
        toast("Gaat mee in de volgende controleronde van Antigravity.");
        await laadProducten();
      } else if (t.id === "pGem") {
        await api(`api/product/${x.id}/gemiddelde`, { method: "POST" });
        toast("Basis = gemiddelde van je varianten");
        await laadProducten();
      } else if (t.id === "pDel") {
        if (t.dataset.zeker !== "1") { t.dataset.zeker = "1"; t.textContent = "Zeker? Tik nogmaals"; return; }
        const r = await api(`api/product/${x.id}`, { method: "DELETE" });
        toast(`"${r.naam}" verwijderd` + (r.regels_ontkoppeld ? `. ${r.regels_ontkoppeld} regel(s) tellen gewoon mee, zonder koppeling.` : ""));
        st.sel = null; $("ped").classList.remove("open");
        await laadProducten();
      } else if (t.id === "pMerge") {
        openSam(x);
      } else if (t.id === "bnAdd") {
        const naam = $("bnN").value.trim();
        if (!naam) { toast("Typ de bonnaam"); return; }
        await api(`api/product/${x.id}/bonnaam`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ winkel: $("bnW").value, naam }) });
        toast("Bonnaam toegevoegd");
        await laadProducten();
      } else if (t.dataset.delbn) {
        await api(`api/bonnaam/${Number(t.dataset.delbn)}`, { method: "DELETE" });
        toast("Bonnaam verwijderd");
        await laadProducten();
      }
    } catch (e) { toast(e.message); }
  });

  document.addEventListener("change", async (ev) => {
    if (ev.target.id === "pcat") { st.flt.cat = ev.target.value; await laadProducten(); }
  });
  document.addEventListener("input", (ev) => {
    if (ev.target.id === "pzoek") { st.flt.q = ev.target.value; clearTimeout(st.qt); st.qt = setTimeout(laadProducten, 250); }
    if (ev.target.dataset && (ev.target.dataset.nv === "vet" || ev.target.dataset.nv === "verzadigd")) {
      const vet = parseFloat(($("n_vet").value || "0").replace(",", ".")) || 0;
      const vz = parseFloat(($("n_verzadigd").value || "0").replace(",", ".")) || 0;
      $("n_onv").value = f1(Math.max(0, vet - vz));
    }
  });
  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") { $("dlgSam").classList.remove("on"); $("ped").classList.remove("open"); }
    if (ev.key === "Enter" && ev.target.closest && ev.target.closest("#plijst [data-pid]")) ev.target.click();
  });
})();
