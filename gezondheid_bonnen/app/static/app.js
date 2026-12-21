(() => {
  const CATS = [
    "Zuivel", "Brood", "Vlees", "Vis", "Eieren", "Groente/fruit",
    "Droog", "Beleg", "Suiker/meel/olie", "Kruiden", "Kruidenmix",
    "Sauzen", "Snack", "Drinken", "Maaltijd"
  ];
  // 0.5.35: de dropdown toont altijd de echte categorie. Een spelling die niet in CATS staat ("Maaltijden") viel
  // eerst terug op de eerste optie (Zuivel) en werd zo bij Opslaan overschreven; nu staat hij er gewoon bij.
  const catOpties = (huidig) => {
    const opties = huidig && !CATS.includes(huidig) ? [...CATS, huidig] : CATS;
    return opties.map((c) => `<option${c === huidig ? " selected" : ""}>${esc(c)}</option>`).join("");
  };
  const KL = { ok: "var(--gr-dot)", gok: "var(--or-dot)", hand: "var(--acc)" };
  const $ = (id) => document.getElementById(id);
  const esc = (t) => String(t ?? "").replace(/[&<>"']/g, (m) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[m]));
  const nf = (x, d = 0) => Number(x || 0).toLocaleString("nl-NL", { minimumFractionDigits: d, maximumFractionDigits: d });

  let state = {
    bonnen: [],
    week: null,
    status: { bezig: false, wachtrij_aantal: 0 },
    win: "Alle",
    onzeker: false,
    nakijken: false,
    q: "",
    selRegelId: null,
    openBonnen: new Set(),
    bonBeeld: new Set(),
    standaardDeel: 50,
    weekVan: null,
    dag: null,
    dagData: null,
  };
  let mFotos = [];
  let mPortie = 100;
  let mOnd = null; // gesplitste onderdelen van een getypte maaltijd, nog niet opgeslagen
  let mDag = "vandaag"; // 0.5.36: vandaag of gisteren
  let avond = null; // 0.5.36: { datum, lijst, keuze: {regel_id: keuze} } zolang de pop-up open is
  let bSoort = "foto_bon";
  let pollTimer = null;

  function toast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.add("on");
    clearTimeout(toast.t);
    toast.t = setTimeout(() => el.classList.remove("on"), 2200);
  }

  async function api(url, opts = {}) {
    const res = await fetch(url, opts);
    if (!res.ok) {
      let msg = `Fout (${res.status})`;
      try { const j = await res.json(); msg = j.detail || msg; } catch {}
      throw new Error(msg);
    }
    return res.json();
  }

  // ---- thema: volgt de nachtmodus van het dashboard, anders het apparaat ----
  async function thema() {
    let nacht = null;
    try { nacht = (await api("api/thema")).nacht; } catch {}
    if (nacht === null || nacht === undefined) nacht = matchMedia("(prefers-color-scheme: dark)").matches;
    document.documentElement.dataset.thema = nacht ? "nacht" : "licht";
    try { localStorage.setItem("thema", nacht ? "nacht" : "licht"); } catch {}
  }
  thema();
  setInterval(thema, 60000);

  // ---- tabbladen ----
  function toonTab(naam) {
    const p = naam === "producten";
    $("tabB").setAttribute("aria-selected", String(!p));
    $("tabP").setAttribute("aria-selected", String(p));
    $("paneB").hidden = p;
    $("paneP").hidden = !p;
    if (p && window.BV.laadProducten) window.BV.laadProducten();
    if (!p) laadAlles().catch((e) => toast(e.message));
  }

  window.BV = { api, toast, esc, nf, CATS, toonTab };

  const isoDag = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  const vandaagIso = () => isoDag(new Date());
  function maandag(iso) {
    const d = iso ? new Date(iso + "T12:00:00") : new Date();
    d.setDate(d.getDate() - ((d.getDay() + 6) % 7));
    return isoDag(d);
  }
  function plusDagen(iso, n) {
    const d = new Date(iso + "T12:00:00");
    d.setDate(d.getDate() + n);
    return isoDag(d);
  }
  const DAGNAAM = ["zo", "ma", "di", "wo", "do", "vr", "za"];

  async function laadAlles() {
    const params = new URLSearchParams();
    if (state.win && state.win !== "Alle") params.set("winkel", state.win);
    if (state.onzeker) params.set("onzeker", "true");
    if (state.nakijken) params.set("nakijken", "true");
    if (state.q) params.set("q", state.q);

    if (!state.weekVan) state.weekVan = maandag();
    const [weekData, bonnenData, statusData, dagData] = await Promise.all([
      api("api/week?van=" + state.weekVan),
      api("api/bonnen?" + params.toString()),
      api("api/status"),
      state.dag ? api("api/dag?datum=" + state.dag) : Promise.resolve(null),
    ]);
    state.dagData = dagData;
    state.week = weekData;
    state.bonnen = bonnenData.bonnen || [];
    if (dagData) {
      const ids = new Set(dagData.posten.map((p) => p.bon_id));
      state.bonnen = state.bonnen.filter((b) => ids.has(b.id));
      state.bonnen.forEach((b) => state.openBonnen.add(b.id));
    }
    state.standaardDeel = bonnenData.standaard_deel_pct ?? 50;
    state.status = statusData;

    if (state.bonnen.length && state.openBonnen.size === 0) {
      state.openBonnen.add(state.bonnen[0].id);
    }
    const selBestaat = state.bonnen.some((b) => (b.regels || []).some((r) => r.id === state.selRegelId));
    if (!selBestaat && state.bonnen.length) {
      const eersteMetRegels = state.bonnen.find((b) => b.regels && b.regels.length);
      state.selRegelId = eersteMetRegels ? eersteMetRegels.regels[0].id : null;
    }

    render();
    beheerPolling();
  }

  function beheerPolling() {
    const actief = state.status.bezig || state.status.wachtrij_aantal > 0 ||
      state.bonnen.some((b) => b.status === "wachtrij" || b.status === "bezig" || b.status === "wacht_geheugen");
    if (actief && !pollTimer) {
      pollTimer = setInterval(laadAlles, 10000);
    } else if (!actief && pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function render() {
    renderWeek();
    renderPlan();
    renderDagen();
    renderDag();
    renderFilters();
    renderLijst();
    renderEditor();
    renderStatusBalk();
  }

  function renderWeek() {
    const w = state.week;
    if (!w) return;
    const kort = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("nl-NL", { day: "numeric", month: "short" });
    $("weekLabel").textContent = `Week ${kort(w.van)} t/m ${kort(w.tot)} · mijn deel, verspreid over hoe lang producten meegaan`;
    const tot = w.totaal || {};
    const K = tot.kcal || 0;
    $("kcal").innerHTML = `${nf(K)}<small>kcal</small>`;
    $("perdag").textContent = `≈ ${nf(K / 7)} kcal per dag over 7 dagen`;
    $("deel").value = state.standaardDeel;
    $("deelv").textContent = `${nf(state.standaardDeel)} %`;

    const macros = [
      ["Eiwit", tot.eiwit || 0, "var(--e)", 4],
      ["Koolhydraten", tot.kh || 0, "var(--k)", 4],
      ["Vet", tot.vet || 0, "var(--v)", 9],
      ["waarvan suiker", tot.suiker || 0, "color-mix(in srgb,var(--k) 55%,var(--vlak))", 0],
      ["waarvan verzadigd", tot.verzadigd || 0, "color-mix(in srgb,var(--v) 55%,var(--vlak))", 0],
      ["Vezels", tot.vezel || 0, "var(--gr-dot)", 0],
    ];
    const mx = Math.max(...macros.map((m) => m[1]), 1);
    $("macros").innerHTML = macros.map(([n, x, c, kc]) => {
      const pct = kc && K > 0 ? ` · ${nf((x * kc / K) * 100)} %` : "";
      return `<div class="mrow"><span>${n}</span><div class="bar"><i style="width:${(x / mx) * 100}%;background:${c}"></i></div><span class="num">${nf(x)} g${pct}</span></div>`;
    }).join("");
  }

  const kortDag = (iso) => {
    const dt = new Date(iso + "T12:00:00");
    return `${DAGNAAM[dt.getDay()]} ${dt.getDate()}-${dt.getMonth() + 1}`;
  };

  // 0.5.36: avondeten op pauze ("nog te plannen"), met een melding vlak voor de houdbaarheid
  function renderPlan() {
    const el = $("plan");
    if (!el) return;
    const lijst = (state.week && state.week.nog_te_plannen) || [];
    el.hidden = !lijst.length;
    if (!lijst.length) { el.innerHTML = ""; return; }
    el.innerHTML = `<h3>Nog te plannen (${lijst.length})</h3>` + lijst.map((p) => {
      const goed = p.ingevroren ? "ingevroren" : (p.houdbaar_tot ? `goed t/m ${kortDag(p.houdbaar_tot)}` : "");
      return `<div class="pl"><div class="naam"><b>${esc(p.naam)}</b>
          <span class="sub">${esc(p.winkel)} · nog ${p.dagen_over} dag${p.dagen_over === 1 ? "" : "en"} · ±${nf(p.kcal)} kcal${goed ? " · " + goed : ""}</span>
          ${p.melding ? `<span class="tag w">${esc(p.melding)}</span>` : ""}</div>
        <button class="chip" data-pl="${p.regel_id}" data-pld="${vandaagIso()}">Vandaag</button>
        <button class="chip" data-pl="${p.regel_id}" data-pld="${plusDagen(vandaagIso(), 1)}">Morgen</button>
        <button class="chip" data-pl="${p.regel_id}" data-pld="">Lege dag (${kortDag(p.lege_dag)})</button></div>`;
    }).join("");
  }

  const AV_KEUZES = [["door", "Schuif 1 dag door"], ["lege_dag", "Eerstvolgende lege dag"], ["pauze", "Nog te plannen"], ["laat", "Laat staan"]];

  // 0.5.36: na een nieuwe maaltijd: wat doen we met het avondeten dat die dag al verdeeld stond?
  function toonAvond(datum, lijst) {
    if (!$("dlgAvond") || !lijst || !lijst.length) return;
    avond = { datum, lijst, keuze: {} };
    const veel = lijst.length > 1;
    $("avSub").textContent = `Op ${kortDag(datum)} at je iets anders. ` +
      (veel ? `Kies voor elk van deze ${lijst.length} wat ermee gebeurt, of één keuze voor allemaal.` : "Wat doen we hiermee?");
    const knoppen = (o) => AV_KEUZES.map(([k, label]) =>
      `<button class="chip" data-ak="${k}" data-ar="${o.regel_id}" aria-pressed="false">${label}${k === "lege_dag" ? ` (${kortDag(o.lege_dag)})` : ""}</button>`).join("");
    $("avLijst").innerHTML = (veel ? `<div class="av-alle"><span class="sub">Voor alle ${lijst.length}:</span><div class="rij">${AV_KEUZES.map(([k, label]) =>
      `<button class="chip" data-akall="${k}">${label}</button>`).join("")}</div></div>` : "") +
      lijst.map((o) => `<div class="av"><b>${esc(o.naam)}</b>
        <span class="sub">${esc(o.winkel)} · ${esc(o.categorie)} · dag ${o.dag_nr} van ${o.dagen} · ±${nf(o.kcal_dag)} kcal die dag</span>
        <div class="rij">${knoppen(o)}</div></div>`).join("");
    $("avOk").hidden = !veel;
    $("avOk").disabled = true;
    $("dlgAvond").classList.add("on");
  }

  async function pasAvondToe(keuzes) {
    const datum = avond.datum;
    $("dlgAvond").classList.remove("on");
    avond = null;
    try {
      const r = await api("api/avondeten/verplaats", {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ datum, keuzes }),
      });
      const naam = (id) => ((r.resultaat || []).find((x) => x.regel_id === id) || {}).tekst || "";
      toast(keuzes.length === 1 ? `Avondeten: ${naam(keuzes[0].regel_id)}` : "Avondeten bijgewerkt");
      await laadAlles();
    } catch (e) { toast(e.message); }
  }

  function renderDagen() {
    const w = state.week;
    if (!w) return;
    const vandaag = vandaagIso();
    $("dagen").innerHTML = `<button class="pijl" data-wk="-7" aria-label="Vorige week">‹</button>
      <button class="dagknop week-alles" data-dag="" aria-pressed="${!state.dag}"><b>Hele week</b><span>${nf((w.totaal || {}).kcal || 0)}</span></button>
      ${w.per_dag.map((d) => {
        const dt = new Date(d.datum + "T12:00:00");
        return `<button class="dagknop${d.datum === vandaag ? " vandaag" : ""}" data-dag="${d.datum}" aria-pressed="${state.dag === d.datum}">
          <b>${DAGNAAM[dt.getDay()]} ${dt.getDate()}</b><span>${nf(d.kcal)} kcal</span></button>`;
      }).join("")}
      <button class="pijl" data-wk="7" aria-label="Volgende week">›</button>`;
  }

  function renderDag() {
    const el = $("dag");
    const d = state.dagData;
    if (!state.dag || !d) { el.hidden = true; return; }
    el.hidden = false;
    const dt = new Date(d.datum + "T12:00:00").toLocaleDateString("nl-NL", { weekday: "long", day: "numeric", month: "long" });
    const t = d.totaal;
    el.innerHTML = `<div class="sub">Wat telt mee op</div><h2>${esc(dt)}</h2>
      <div class="big">${nf(t.kcal)}<small>kcal</small></div>
      <div class="sub">eiwit ${nf(t.eiwit)} g · koolhydraten ${nf(t.kh)} g · vet ${nf(t.vet)} g (verzadigd ${nf(t.verzadigd)} g) · vezels ${nf(t.vezel)} g · zout ${nf(t.zout, 1)} g</div>
      <div style="margin-top:10px">${d.posten.length ? d.posten.map((p) => `
        <div class="post" data-post="${p.regel_id}" data-pb="${p.bon_id}" tabindex="0">
          <span class="pn"><i class="st-dot" style="background:${KL[p.status] || "var(--or-dot)"}"></i>${esc(p.naam)}</span>
          <span class="num">${nf(p.kcal)} kcal</span>
          <span class="sub">${p.maaltijd ? "zelf gegeten" : `${esc(p.winkel)} · dag ${p.dag_nr} van ${p.dagen} · jouw deel ${p.deel_pct} %`}</span>
        </div>`).join("") : `<div class="sub">Niets voor deze dag.</div>`}</div>`;
  }

  function renderFilters() {
    const winkels = ["Alle", ...new Set(state.bonnen.map((b) => b.winkel).filter(Boolean))];
    $("winkels").innerHTML = winkels.map((w) =>
      `<button class="chip" data-w="${esc(w)}" aria-pressed="${w === state.win}">${esc(w)}</button>`
    ).join(" ");
    $("onzeker").setAttribute("aria-pressed", String(state.onzeker));
    $("nakijken").setAttribute("aria-pressed", String(state.nakijken));
  }

  function totMacro(r, k) {
    return ((r.gewicht_g || 0) * (r[k] || 0)) / 100;
  }

  function renderLijst() {
    if (!state.bonnen.length) {
      $("lijst").innerHTML = `<div class="bon" style="padding:20px">${state.dag ? "Op deze dag telt niets mee. " : ""}Geen bonnen gevonden. Klik op <b>+ Bon toevoegen</b> of <b>+ Maaltijd / snack</b>.</div>`;
      return;
    }
    $("lijst").innerHTML = state.bonnen.map((b) => {
      if (b.status === "wachtrij" || b.status === "bezig" || b.status === "wacht_geheugen") {
        const lbl = b.status === "wacht_geheugen" ? "wacht op geheugen…" : "wordt verwerkt…";
        return `<article class="bon"><div class="bh"><b>${esc(b.winkel || "Nieuwe invoer")}</b><span class="tag">${esc(b.bron)}</span><span class="tag w">${lbl}</span></div></article>`;
      }
      if (b.status === "fout") {
        return `<article class="bon"><div class="bh"><b>${esc(b.winkel || "Fout bij verwerken")}</b><span class="tag w" style="white-space:normal">${esc(b.fout)}</span>${b.heeft_upload ? `<button class="btn sec2 klein" data-hv="${b.id}" style="margin-left:auto">Opnieuw verwerken</button>` : ""}<button class="btn sec2 klein" data-bw="${b.id}" style="color:var(--or)${b.heeft_upload ? "" : ";margin-left:auto"}">Verwijderen</button></div></article>`;
      }
      const rs = b.regels || [];
      const isO = state.openBonnen.has(b.id) || !!state.q || state.onzeker || state.nakijken;
      const gokAantal = rs.filter((r) => r.status === "gok").length;
      const totKcal = rs.reduce((a, r) => a + (r.uit ? 0 : totMacro(r, "kcal") * ((r.effectief_deel_pct ?? 50) / 100)), 0);
      const totPrijs = b.totaal != null ? b.totaal : rs.reduce((a, r) => a + (r.prijs || 0), 0);
      const mistMeta = !b.winkel || !b.datum;
      return `<article class="bon">
        <div class="bh" data-b="${b.id}">
          <b>${esc(b.winkel || "Onbekende winkel")}</b>
          <span class="sub">${esc(b.datum || "datum onbekend")}</span>
          <span class="tag">${esc(b.bron)}</span>
          ${gokAantal ? `<span class="tag w">${gokAantal} gok</span>` : ""}
          ${b.nakijken ? `<span class="tag w">nakijken</span>` : ""}
          ${b.verschil > 0 ? `<span class="tag w">mist € ${nf(b.verschil, 2)}</span>` : ""}
          <span class="r">
            <span class="num">${nf(totKcal)} kcal</span>
            ${b.soort !== "maaltijd" ? `<span class="num hide-s">€ ${nf(totPrijs, 2)}</span>` : ""}
            <span aria-hidden="true">${isO ? "▴" : "▾"}</span>
          </span>
        </div>
        ${isO && mistMeta ? `<div class="bon-meta"><span>Vul ontbrekende gegevens aan:</span>
          <input placeholder="Winkel" data-mw="${b.id}" value="${esc(b.winkel)}">
          <input type="date" data-md="${b.id}" value="${esc(b.datum)}">
          <button class="btn" data-ms="${b.id}" style="min-height:36px;padding:6px 12px">Bewaar</button></div>` : ""}
        ${isO && b.verschil > 0 ? `<div class="jouw-tekst">De producten tellen op tot € ${nf(b.totaal - b.verschil, 2)}, de bon is € ${nf(b.totaal, 2)}: er mist waarschijnlijk een product van ongeveer € ${nf(b.verschil, 2)}. Antigravity zoekt het op bij de wekelijkse controle.</div>` : ""}
        ${isO && b.jouw_tekst ? `<div class="jouw-tekst">Jij schreef: “${esc(b.jouw_tekst)}”</div>` : ""}
        ${isO && b.heeft_upload ? `<div class="bon-top">${b.upload_pdf ? `<a class="btn sec2 klein" href="api/bon/${b.id}/upload" target="_blank" rel="noopener">Bon bekijken (pdf)</a>`
          : `<button class="btn sec2 klein" data-bb="${b.id}">${state.bonBeeld.has(b.id) ? "Bon verbergen" : "Bon bekijken"}</button>`}</div>` : ""}
        ${isO && state.bonBeeld.has(b.id) && b.heeft_upload && !b.upload_pdf ? `<div class="bon-beeld"><img src="api/bon/${b.id}/upload" alt="Foto van de bon"></div>` : ""}
        ${isO ? `<table><thead><tr><th>Product</th><th class="n hide-s">Gewicht</th><th class="n">kcal</th><th class="n hide-s">E / K / V</th><th class="n">Deel</th></tr></thead>
          <tbody>${rs.map((r) => `<tr class="l${state.selRegelId === r.id ? " sel" : ""}${r.uit ? " uit" : ""}" data-r="${r.id}" tabindex="0">
            <td><i class="st-dot" style="background:${KL[r.status] || "var(--k)"}"></i>${r.keer > 1 ? `<b>${r.keer}×</b> ` : ""}${esc(r.naam)}${r.foto_pad ? " 📷" : ""}${watHetIs(r)}</td>
            <td class="n hide-s">${r.gewicht_g ? nf(r.gewicht_g) + " g" : "–"}</td>
            <td class="n">${nf(totMacro(r, "kcal"))}</td>
            <td class="n hide-s">${nf(totMacro(r, "eiwit"))} / ${nf(totMacro(r, "kh"))} / ${nf(totMacro(r, "vet"))}</td>
            <td class="n"><button class="deelknop" data-dl="${r.id}" data-dlp="${r.effectief_deel_pct ?? 50}" aria-haspopup="menu" title="Deel snel aanpassen">${r.hand_toegevoegd ? "portie " : ""}${nf(r.effectief_deel_pct)} %</button></td>
          </tr>`).join("")}</tbody></table>` : ""}
        ${isO && (b.niet_meegeteld || []).length ? `<details class="nmt"><summary>Niet meegeteld (${b.niet_meegeteld.length})</summary>
          ${b.niet_meegeteld.map((x, i) => `<div class="nmt-rij"><span>${esc(x.naam)}</span><span class="num">€ ${nf(x.bedrag, 2)}</span>
            <span class="sub">${esc(x.reden)}</span>
            ${x.kan_meetellen ? `<button class="btn sec2 klein" data-mt="${b.id}" data-mti="${i}">Telt wel mee</button>` : "<span></span>"}</div>`).join("")}
        </details>` : ""}
        ${isO ? `<div class="bon-act">
          ${b.soort === "maaltijd" && rs.length ? `<button class="btn sec2 klein" data-sj="${b.id}">Opslaan als vaste maaltijd</button>` : ""}
          ${b.heeft_upload ? `<button class="btn sec2 klein" data-hv="${b.id}">Opnieuw verwerken</button>` : ""}
          <button class="btn sec2 klein" data-bw="${b.id}" style="color:var(--or)">${b.soort === "maaltijd" ? "Maaltijd" : "Bon"} verwijderen</button></div>` : ""}
      </article>`;
    }).join("");
  }

  function vindRegel(id) {
    for (const b of state.bonnen) {
      for (const r of (b.regels || [])) {
        if (r.id === id) return { bon: b, regel: r };
      }
    }
    return null;
  }

  function renderEditor() {
    const hit = vindRegel(state.selRegelId);
    if (!hit) {
      $("ed").classList.remove("blad", "open");
      $("ed").innerHTML = `<h2>Kies een regel</h2><p class="sub">Klik op een productregel om te bekijken of aan te passen.</p>`;
      return;
    }
    const { bon, regel: r } = hit;
    const velden = [
      ["kcal", "kcal"], ["eiwit", "Eiwit (g)"], ["kh", "Koolhydraten (g)"],
      ["suiker", "waarvan suikers (g)"], ["vet", "Vet (g)"], ["verzadigd", "waarvan verzadigd (g)"],
      ["vezel", "Vezels (g)"], ["zout", "Zout (g)"]
    ];
    const HERK = { geheugen: "uit je productgeheugen", geheugen_fuzzy: "bijna gelijke bonnaam", nieuw: "nieuw, door de AI ingeschat",
      sjabloon: "vaste maaltijd", barcode: "barcode", etiket: "etiketfoto", hand: "door jou ingevuld", ai: "door de AI ingeschat",
      antigravity: "nagekeken door Antigravity" };
    $("ed").classList.add("blad");
    $("ed").innerHTML = `
      <div class="edk"><div>
      <div class="sub">${esc(bon.winkel)} · ${esc(bon.datum)} · bron: ${esc(r.voedingsbron)}${r.herkomst ? " · " + esc(HERK[r.herkomst] || r.herkomst) : ""}</div>
      <h2>${esc(r.naam)}</h2></div><button class="x" id="edX" aria-label="Sluiten">×</button></div>
      ${r.bonnaam && r.bonnaam !== r.naam ? `<div class="sub">Op de bon: <code>${esc(r.bonnaam)}</code></div>` : ""}
      ${r.herkomst === "geheugen_fuzzy" && r.status === "gok" ? `<div class="vraag">${esc(r.reden)}
          <div class="acts"><button class="btn klein" id="fzJa">Ja, klopt</button><button class="btn sec2 klein" id="fzNee">Nee, ander product</button></div></div>`
        : (r.status === "gok" && r.reden ? `<div class="reden">Gok: ${esc(r.reden)}</div>`
          : (r.herkomst === "antigravity" && r.reden ? `<div class="sub">Antigravity: ${esc(r.reden)}</div>` : ""))}
      ${r.product_id ? `<div style="margin-top:6px"><button class="link" id="naarProduct" data-pid="${r.product_id}">Product bekijken in je productgeheugen</button></div>` : ""}
      <div class="foto">
        <div class="ph" id="ph">${r.foto_pad ? `<img alt="" src="api/regel/${r.id}/foto?t=${Date.now()}">` : "+"}</div>
        <div>
          <label class="btn sec2" for="fi" style="display:inline-block">${r.foto_pad ? "Andere foto" : "Foto toevoegen"}</label>
          <input id="fi" type="file" accept="image/*" hidden>
          <div class="sub" style="margin-top:4px">Etiket of voedingswaarde</div>
        </div>
      </div>
      <div class="fg">
        <label class="full">Naam<input id="f_n" value="${esc(r.naam)}"></label>
        <label>Barcode (EAN)<input id="f_ean" inputmode="numeric" value="${esc(r.ean)}" placeholder="scan of typ"></label>
        <label>Artikelcode<input id="f_a" value="${esc(r.artikelcode)}"></label>
        <label>Gewicht (g)<input id="f_g" type="number" step="1" inputmode="decimal" value="${r.gewicht_g}"></label>
        <label>Categorie<select id="f_c">${catOpties(r.categorie)}</select></label>
        <label>${r.hand_toegevoegd ? "Portie gegeten (%)" : "Mijn deel (%)"}<input id="f_d" type="number" min="0" max="100" step="5" value="${r.effectief_deel_pct}"></label>
        <label>Gaat mee (dagen)<input id="f_dur" type="number" min="1" value="${r.effectieve_dagen}"></label>
        ${r.dagen_uitleg ? `<div class="sub full">Gaat mee: ${esc(r.dagen_uitleg)}</div>` : ""}
      </div>
      <div class="sec">Voedingswaarde per 100 g</div>
      <div class="fg">${velden.map(([k, lbl]) => `<label>${lbl}<input data-k="${k}" type="number" step="0.1" inputmode="decimal" value="${r[k]}"></label>`).join("")}</div>
      <label class="check"><input type="checkbox" id="f_leer" checked>Onthoud dit voor de volgende keer (ook het gewicht)</label>
      <div class="res" id="res"></div>
      <div class="acts plak">
        <button class="btn" id="opsl">Opslaan</button>
        <button class="btn sec2" id="off">Zoek in OFF</button>
        <button class="btn sec2" id="uit">${r.uit ? "Toch meetellen" : "Niet voor mij"}</button>
        ${r.hand_toegevoegd ? "" : `<button class="btn sec2" id="vries">${r.ingevroren_op ? "Uit de vriezer" : "Ingevroren"}</button>`}
        <button class="btn sec2" id="weg" style="color:var(--or)">Verwijderen</button>
      </div>`;
    updateEditorResultaat(r);
  }

  // 0.5.35: paneel openen. Breed: lijst en paneel samen in beeld, paneel bovenaan. Smal: bottom-sheet.
  function openEditor() {
    const ed = $("ed");
    ed.scrollTop = 0;
    ed.classList.add("open");
    if (matchMedia("(min-width: 861px)").matches) {
      const boven = ed.parentElement.getBoundingClientRect().top;
      if (boven > 12) window.scrollBy(0, boven - 12);
    }
  }

  // ---- 0.5.35: Deel snel schakelen vanuit de bonregel ----
  function sluitDeelPop() { const p = $("deelPop"); if (p) p.remove(); }
  function openDeelPop(knop) {
    sluitDeelPop();
    const pop = document.createElement("div");
    pop.id = "deelPop";
    pop.className = "deelpop";
    pop.setAttribute("role", "menu");
    const nu = Math.round(Number(knop.dataset.dlp || 0) / 5) * 5;
    pop.innerHTML = `<div class="deelschuif"><input type="range" id="deelSchuif" min="0" max="100" step="5" value="${nu}"
        data-dlr="${knop.dataset.dl}" aria-label="Deel in procenten"><output id="deelSchuifV" for="deelSchuif">${nu} %</output></div>
      <div class="deelknoppen">${[0, 50, 100].map((v) => `<button role="menuitem" data-dlv="${v}" data-dlr="${knop.dataset.dl}">${v} %</button>`).join("")}</div>`;
    document.body.appendChild(pop);
    const r = knop.getBoundingClientRect();
    pop.style.top = `${window.scrollY + r.bottom + 4}px`;
    pop.style.left = `${Math.max(8, window.scrollX + r.right - pop.offsetWidth)}px`;
    $("deelSchuif").focus();
  }

  // opslaan vanuit knop of slider; het rechterpaneel blijft bij de geselecteerde regel
  async function zetDeel(regelId, pct) {
    sluitDeelPop();
    try {
      await api(`api/regel/${regelId}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ deel_pct: pct }),
      });
      toast(`Deel ${pct} % opgeslagen`);
      await laadAlles();
    } catch (e) { toast(e.message); }
  }

  function updateEditorResultaat(r) {
    const hele = totMacro(r, "kcal");
    const deel = r.uit ? 0 : (r.effectief_deel_pct ?? 50) / 100;
    const dagen = r.effectieve_dagen || 7;
    $("res").innerHTML = `Hele product: <b class="num">${nf(hele)} kcal</b> · ${r.hand_toegevoegd ? "gegeten" : "jouw deel"} (${nf(deel * 100)} %): <b class="num">${nf(hele * deel)} kcal</b><br>Verspreid over ${dagen} dag${dagen > 1 ? "en" : ""}: <b class="num">≈ ${nf((hele * deel) / dagen)} kcal per dag</b>`;
  }

  function renderStatusBalk() {
    const gok = state.bonnen.reduce((a, b) => a + (b.regels || []).filter((r) => r.status === "gok").length, 0);
    const bezig = state.status.bezig || state.status.wachtrij_aantal > 0;
    $("kop").innerHTML = `
      <span class="k${gok ? " f" : ""}"><i>${gok ? "!" : "✓"}</i> Twijfelregels: ${gok}</span>
      <span class="k${bezig ? " f" : ""}"><i>${bezig ? "…" : "✓"}</i> Wachtrij: ${bezig ? `${esc(state.status.bestand || "bezig")} (+${state.status.wachtrij_aantal})` : "leeg"}</span>
    `;
  }

  function openMaaltijd() {
    mFotos = [];
    mPortie = 100;
    mDag = "vandaag";
    document.querySelectorAll("[data-mdag]").forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.mdag === mDag)));
    $("mt").value = "";
    $("th").innerHTML = "";
    toonSplits(null);
    document.querySelectorAll("[data-por]").forEach((c) => c.setAttribute("aria-pressed", String(Number(c.dataset.por) === 100)));
    $("dlg").classList.add("on");
    if ($("mklaar")) $("mklaar").hidden = true;
    $("mx").textContent = "Annuleren";
    laadVaak();
    // op de telefoon niet meteen het toetsenbord openen: dan blijven de "vaak gegeten"-knoppen in beeld
    if (!window.matchMedia("(max-width: 600px)").matches) setTimeout(() => $("mt").focus(), 50);
  }

  async function laadVaak() {
    if (!$("mvaak")) return;
    try {
      const r = await api("api/vaak_gegeten");
      const items = r.items || [];
      $("mvaak").hidden = !items.length;
      $("mvaakL").innerHTML = items.map((v) => `<button class="chip" data-vg="${v.bon_id}">${esc(v.naam)}<span class="sub">${nf(v.kcal)} kcal</span></button>`).join("");
    } catch (e) { $("mvaak").hidden = true; }
  }

  function toonToegevoegd(naam, r) {
    const el = $("mklaar");
    el.dataset.id = r.id;
    el.dataset.naam = naam;
    el.innerHTML = `<b>Toegevoegd: ${esc(naam)}</b><div>${nf(r.gram)} g · ±${nf(r.kcal)} kcal · eiwit ${nf(r.eiwit)} g</div>
      <div class="rij"><button class="btn sec2 klein" data-vhalf="${r.id}">Half gegeten</button><button class="btn sec2 klein" data-vweg="${r.id}">Ongedaan maken</button></div>`;
    el.hidden = false;
    $("mok").textContent = "Verwerken";
    $("mx").textContent = "Klaar";
  }

  // stap 2 van een getypte maaltijd: losse onderdelen nakijken voordat er iets wordt opgeslagen
  function toonSplits(lijst) {
    mOnd = lijst;
    const aan = Array.isArray(lijst);
    if (!$("msp")) { mOnd = null; return; } // oude pagina in de cache: gewoon zonder splitsen verder
    $("msp").hidden = !aan;
    $("mt").hidden = aan; $("th").hidden = aan;
    if ($("msoort")) $("msoort").hidden = aan;
    $("mok").textContent = aan ? "Opslaan" : "Verwerken";
    if (!aan) { $("msp").innerHTML = ""; return; }
    $("msp").innerHTML = `<div class="sub">Jij schreef: “${esc($("mt").value.trim())}”. Klopt dit? Pas aan wat niet goed is.</div>
      <div class="splits">${lijst.map((o, i) => `<div class="sp-rij">
        <input data-spn="${i}" value="${esc(o.naam)}" aria-label="Product">
        <input data-spg="${i}" inputmode="decimal" value="${o.gram}" aria-label="Gram"><span class="sub">g</span>
        <span class="tag ${o.geschat ? "w" : ""}">${o.geschat ? "geschat" : esc(o.hoeveelheid ? "jij: " + o.hoeveelheid : "jouw hoeveelheid")}</span>
        <button class="x" data-spx="${i}" aria-label="Weghalen">×</button></div>`).join("")}</div>
      <div class="acts" style="margin-top:8px"><button class="btn sec2 klein" id="spPlus">+ Regel</button><button class="btn sec2 klein" id="spTerug">Tekst aanpassen</button></div>`;
  }

  function openBon() {
    $("dlgBon").classList.add("on");
  }

  // onder de naam: wat het is en de categorie, bijv. "Kaas jong belegen · Zuivel"
  function watHetIs(r) {
    const wat = (r.wat_het_is || "").trim();
    const delen = [];
    if (wat && wat.toLowerCase() !== String(r.naam || "").trim().toLowerCase()) delen.push(esc(wat));
    if (r.categorie) delen.push(esc(r.categorie));
    return delen.length ? `<div class="wat">${delen.join(" · ")}</div>` : "";
  }

  function checkOpenActie() {
    const qp = new URLSearchParams(location.search).get("actie");
    const hp = new URLSearchParams(location.hash.replace(/^#/, "")).get("actie");
    const pp = /\/maaltijd\/?$/.test(location.pathname) ? "maaltijd" : (/\/bon\/?$/.test(location.pathname) ? "bon" : "");
    // HA-ingress geeft ?actie= niet door aan het iframe: lees dan de adresbalk van HA zelf (zelfde origin)
    let ouder = "";
    try {
      if (window.parent && window.parent !== window) {
        const pl = window.parent.location;
        ouder = new URLSearchParams(pl.search).get("actie") || new URLSearchParams(pl.hash.replace(/^#/, "")).get("actie") || "";
        if (ouder) {
          // haal de actie uit de adresbalk, zodat herladen de pop-up niet opnieuw opent
          const u = new URL(pl.href);
          u.searchParams.delete("actie");
          window.parent.history.replaceState(window.parent.history.state, "", u.pathname + u.search);
        }
      }
    } catch (e) { /* ander domein: negeren */ }
    const actie = qp || hp || pp || ouder;
    window.__ACTIE = actie || null;
    if (actie === "maaltijd") openMaaltijd();
    if (actie === "bon") openBon();
  }

  document.addEventListener("click", async (ev) => {
    const t = ev.target;
    // 0.5.35: Deel snel schakelen; klikken op Deel opent niet ook de regel
    const dlv = t.closest("[data-dlv]");
    if (dlv) { ev.stopPropagation(); await zetDeel(Number(dlv.dataset.dlr), Number(dlv.dataset.dlv)); return; }
    const dl = t.closest("[data-dl]");
    if (dl) {
      ev.stopPropagation();
      const open = $("deelPop");
      if (open && open.dataset.van === dl.dataset.dl) sluitDeelPop();
      else { openDeelPop(dl); $("deelPop").dataset.van = dl.dataset.dl; }
      return;
    }
    if (!t.closest("#deelPop")) sluitDeelPop();
    if (t.id === "edX") { $("ed").classList.remove("open"); return; }
    if (t.id === "weekKlap") { zetWeekDicht(!document.querySelector(".week").classList.contains("dicht")); return; }
    if (t.id === "deelToon" || t.id === "deelNieuw") {
      if (t.id === "deelNieuw" && t.dataset.zeker !== "1") { t.dataset.zeker = "1"; t.textContent = "Oude sleutel werkt dan niet meer. Tik nogmaals"; return; }
      try {
        const d = await api(t.id === "deelNieuw" ? "api/deel_info/nieuw" : "api/deel_info", t.id === "deelNieuw" ? { method: "POST" } : {});
        $("deelSleutel").value = d.sleutel;
        $("deelSleutel").select();
        if (t.id === "deelNieuw") { t.dataset.zeker = ""; t.textContent = "Nieuwe sleutel maken"; toast("Nieuwe sleutel gemaakt; pas hem aan in HTTP Shortcuts"); }
      } catch (e) { toast(e.message); }
      return;
    }
    if (t.id === "tabB") { toonTab("bonnen"); return; }
    if (t.id === "tabP") { toonTab("producten"); return; }
    if (t.id === "nieuwM" || t.id === "snM") { openMaaltijd(); return; }
    const wk = t.closest("[data-wk]");
    if (wk) { state.weekVan = plusDagen(state.weekVan, Number(wk.dataset.wk)); state.dag = null; await laadAlles(); return; }
    const dk = t.closest("[data-dag]");
    if (dk) { state.dag = dk.dataset.dag || null; await laadAlles(); return; }
    const post = t.closest("[data-post]");
    if (post) {
      state.selRegelId = Number(post.dataset.post);
      state.openBonnen.add(Number(post.dataset.pb));
      renderLijst(); renderEditor();
      openEditor();
      return;
    }
    if (t.id === "naarProduct") { toonTab("producten"); window.BV.openProduct(Number(t.dataset.pid)); return; }
    if (t.dataset.sj) { state.sjBon = Number(t.dataset.sj); $("sjNaam").value = ""; $("dlgSj").classList.add("on"); setTimeout(() => $("sjNaam").focus(), 50); return; }
    if (t.id === "sjX" || t.id === "dlgSj") { $("dlgSj").classList.remove("on"); return; }
    if (t.id === "sjOk") {
      const naam = $("sjNaam").value.trim();
      if (!naam) { toast("Geef de maaltijd een naam"); return; }
      try {
        await api(`api/bon/${state.sjBon}/sjabloon`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ naam }) });
        $("dlgSj").classList.remove("on");
        toast("Vaste maaltijd opgeslagen");
      } catch (e) { toast(e.message); }
      return;
    }
    if (t.id === "nieuwB" || t.id === "snB") { openBon(); return; }
    const vg = t.closest("[data-vg]");
    if (vg) {
      vg.disabled = true;
      try {
        const naam = vg.firstChild.textContent;
        const r = await api(`api/maaltijd/${Number(vg.dataset.vg)}/nog_eens?datum=${mDag}`, { method: "POST" });
        toonToegevoegd(naam, r);
        laadAlles();
        if (r.overlap && r.overlap.length) toonAvond(r.datum, r.overlap);
      } catch (e) { toast(e.message); }
      vg.disabled = false;
      return;
    }
    if (t.dataset.vhalf) {
      try {
        const r = await api(`api/maaltijd/${Number(t.dataset.vhalf)}/portie`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ portie: 50 }),
        });
        toonToegevoegd($("mklaar").dataset.naam + " (half)", r);
        $("mklaar").querySelector("[data-vhalf]").remove();
        laadAlles();
      } catch (e) { toast(e.message); }
      return;
    }
    if (t.dataset.vweg) {
      try {
        await api(`api/bon/${Number(t.dataset.vweg)}`, { method: "DELETE" });
        $("mklaar").hidden = true;
        $("mx").textContent = "Annuleren";
        toast("Ongedaan gemaakt");
        laadAlles();
      } catch (e) { toast(e.message); }
      return;
    }
    if (t.id === "mx" || t.id === "dlg") { $("dlg").classList.remove("on"); return; }
    if (t.id === "bx" || t.id === "dlgBon") { $("dlgBon").classList.remove("on"); return; }
    if (t.id === "bKies") { $("bonUpload").click(); return; }
    if (t.dataset.bsoort) {
      bSoort = t.dataset.bsoort;
      document.querySelectorAll("[data-bsoort]").forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.bsoort === bSoort)));
      return;
    }
    if (t.dataset.mdag) {
      mDag = t.dataset.mdag;
      document.querySelectorAll("[data-mdag]").forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.mdag === mDag)));
      return;
    }
    if (t.dataset.ak && avond) {
      const rid = Number(t.dataset.ar);
      if (avond.lijst.length === 1) { await pasAvondToe([{ regel_id: rid, keuze: t.dataset.ak }]); return; }
      avond.keuze[rid] = t.dataset.ak;
      document.querySelectorAll(`[data-ar="${rid}"]`).forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.ak === t.dataset.ak)));
      $("avOk").disabled = avond.lijst.some((o) => !avond.keuze[o.regel_id]);
      return;
    }
    if (t.dataset.akall && avond) {
      await pasAvondToe(avond.lijst.map((o) => ({ regel_id: o.regel_id, keuze: t.dataset.akall })));
      return;
    }
    if (t.id === "avOk" && avond) {
      await pasAvondToe(avond.lijst.map((o) => ({ regel_id: o.regel_id, keuze: avond.keuze[o.regel_id] })));
      return;
    }
    if (t.id === "avX" || t.id === "dlgAvond") { $("dlgAvond").classList.remove("on"); avond = null; return; }
    if (t.dataset.pl) {
      t.disabled = true;
      try {
        const r = await api(`api/avondeten/${Number(t.dataset.pl)}/inplannen`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ datum: t.dataset.pld }),
        });
        toast(r.tekst);
        await laadAlles();
      } catch (e) { toast(e.message); t.disabled = false; }
      return;
    }
    if (t.dataset.por) {
      mPortie = Number(t.dataset.por);
      document.querySelectorAll("[data-por]").forEach((c) => c.setAttribute("aria-pressed", String(Number(c.dataset.por) === mPortie)));
      return;
    }
    if (t.dataset.spx) { mOnd.splice(Number(t.dataset.spx), 1); toonSplits(mOnd); return; }
    if (t.id === "spPlus") { mOnd.push({ naam: "", gram: 100, geschat: false, hoeveelheid: "" }); toonSplits(mOnd); return; }
    if (t.id === "spTerug") { toonSplits(null); $("mt").focus(); return; }
    if (t.id === "mok") {
      const txt = $("mt").value.trim();
      if (!txt && !mFotos.length) { toast("Typ iets of voeg een foto toe"); return; }
      if (txt && !mFotos.length && !mOnd) {
        // eerst splitsen en laten zien
        const fs = new FormData(); fs.append("tekst", txt);
        try {
          const r = await api("api/maaltijd/splits", { method: "POST", body: fs });
          if (r.onderdelen && r.onderdelen.length) { toonSplits(r.onderdelen); if (r.vaste_maaltijd) toast(`Vaste maaltijd herkend: ${r.vaste_maaltijd}`); return; }
        } catch (e) { toast(e.message); return; }
      }
      const fd = new FormData();
      if (mOnd) {
        const ond = mOnd.filter((o) => (o.naam || "").trim() && Number(o.gram) > 0);
        if (!ond.length) { toast("Geen onderdelen over"); return; }
        fd.append("onderdelen", JSON.stringify(ond));
      }
      fd.append("tekst", txt);
      fd.append("portie", String(mPortie));
      fd.append("datum", mDag);
      fd.append("soorten", JSON.stringify(mFotos.map((f) => f.soort)));
      for (const f of mFotos) fd.append("fotos", f.file);
      $("dlg").classList.remove("on");
      try {
        const r = await api("api/maaltijd", { method: "POST", body: fd });
        toast(mDag === "gisteren" ? "Maaltijd van gisteren in wachtrij gezet" : "Maaltijd in wachtrij gezet");
        await laadAlles();
        if (r.overlap && r.overlap.length) toonAvond(r.datum, r.overlap);
      } catch (e) { toast(e.message); }
      return;
    }
    if (t.dataset.mt) {
      t.disabled = true;
      t.textContent = "Bezig…";
      try {
        await api(`api/bon/${Number(t.dataset.mt)}/meetellen`, {
          method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ index: Number(t.dataset.mti) }),
        });
        toast("Toegevoegd, telt nu mee");
        await laadAlles();
      } catch (e) { toast(e.message); t.disabled = false; t.textContent = "Telt wel mee"; }
      return;
    }
    if (t.dataset.bw) {
      // twee keer tikken in plaats van een browserdialoog
      if (t.dataset.zeker !== "1") { t.dataset.zeker = "1"; t.textContent = "Zeker? Tik nogmaals"; setTimeout(() => { if (t.isConnected) { t.dataset.zeker = ""; renderLijst(); } }, 4000); return; }
      try {
        await api(`api/bon/${Number(t.dataset.bw)}`, { method: "DELETE" });
        toast("Verwijderd, telt niet meer mee");
        await laadAlles();
      } catch (e) { toast(e.message); }
      return;
    }
    if (t.dataset.bb) {
      const id = Number(t.dataset.bb);
      state.bonBeeld.has(id) ? state.bonBeeld.delete(id) : state.bonBeeld.add(id);
      renderLijst();
      return;
    }
    if (t.dataset.hv) {
      try {
        await api(`api/bon/${Number(t.dataset.hv)}/herverwerk`, { method: "POST" });
        toast("Bon opnieuw in wachtrij gezet");
        await laadAlles();
      } catch (e) { toast(e.message); }
      return;
    }
    const ch = t.closest("[data-w]");
    if (ch) { state.win = ch.dataset.w; await laadAlles(); return; }
    if (t.id === "onzeker") { state.onzeker = !state.onzeker; await laadAlles(); return; }
    if (t.id === "nakijken") { state.nakijken = !state.nakijken; await laadAlles(); return; }
    const bh = t.closest(".bh");
    if (bh && bh.dataset.b) {
      const id = Number(bh.dataset.b);
      state.openBonnen.has(id) ? state.openBonnen.delete(id) : state.openBonnen.add(id);
      renderLijst();
      return;
    }
    const tr = t.closest("tr.l");
    if (tr) {
      state.selRegelId = Number(tr.dataset.r);
      renderLijst();
      renderEditor();
      openEditor();
      return;
    }
    if (t.dataset.ms) {
      const bid = Number(t.dataset.ms);
      const w = document.querySelector(`[data-mw="${bid}"]`).value;
      const d = document.querySelector(`[data-md="${bid}"]`).value;
      await api(`api/bon/${bid}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ winkel: w, datum: d, nakijken: false }),
      });
      toast("Bon bijgewerkt");
      await laadAlles();
      return;
    }

    const hit = vindRegel(state.selRegelId);
    if (!hit) return;
    const r = hit.regel;

    if (t.id === "opsl") {
      const body = {
        naam: $("f_n").value,
        ean: $("f_ean").value,
        artikelcode: $("f_a").value,
        gewicht_g: Number($("f_g").value) || 0,
        categorie: $("f_c").value,
        deel_pct: Number($("f_d").value),
        // alleen als je de duur echt verandert, anders blijft het een standaard of geleerde waarde
        dagen: Number($("f_dur").value) && Number($("f_dur").value) !== r.effectieve_dagen ? Number($("f_dur").value) : (r.dagen ?? null),
        dagen_vast: !!Number($("f_dur").value) && Number($("f_dur").value) !== r.effectieve_dagen,
        voor_volgende_keer: $("f_leer").checked,
      };
      document.querySelectorAll("[data-k]").forEach((i) => { body[i.dataset.k] = Number(i.value) || 0; });
      await api(`api/regel/${r.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      toast($("f_leer").checked ? "Opgeslagen en onthouden" : "Opgeslagen");
      await laadAlles();
    } else if (t.id === "vries") {
      await api(`api/regel/${r.id}/ingevroren`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ingevroren: !r.ingevroren_op }),
      });
      toast(r.ingevroren_op ? "Uit de vriezer: de duur loopt weer gewoon" : "Ingevroren: de klok staat stil (hoogstens 90 dagen)");
      await laadAlles();
    } else if (t.id === "weg") {
      if (t.dataset.zeker !== "1") { t.dataset.zeker = "1"; t.textContent = "Zeker? Tik nogmaals"; setTimeout(() => { if (t.isConnected) { t.dataset.zeker = ""; t.textContent = "Verwijderen"; } }, 4000); return; }
      await api(`api/regel/${r.id}`, { method: "DELETE" });
      state.selRegelId = null;
      toast("Verwijderd, telt niet meer mee");
      await laadAlles();
    } else if (t.id === "fzJa" || t.id === "fzNee") {
      await api(`api/regel/${r.id}/bevestig_product`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ klopt: t.id === "fzJa" }),
      });
      toast(t.id === "fzJa" ? "Bevestigd, deze bonnaam wordt onthouden" : "Pas de regel aan en sla op, dan leert de app het juiste product");
      await laadAlles();
    } else if (t.id === "uit") {
      await api(`api/regel/${r.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ uit: !r.uit }),
      });
      toast(r.uit ? "Telt weer mee" : "Telt niet mee voor jou");
      await laadAlles();
    } else if (t.id === "off") {
      try {
        await api(`api/regel/${r.id}/off`, { method: "POST" });
        toast("Bijgewerkt via Open Food Facts");
        await laadAlles();
      } catch (e) { toast(e.message); }
    }
  });

  document.addEventListener("change", async (ev) => {
    const t = ev.target;
    if (t.id === "deelSchuif") { await zetDeel(Number(t.dataset.dlr), Number(t.value)); return; }  // slider losgelaten
    if (t.dataset.s && t.files.length) {
      for (const fl of t.files) {
        const url = URL.createObjectURL(fl);
        mFotos.push({ soort: t.dataset.s, file: fl, url });
      }
      t.value = "";
      $("th").innerHTML = mFotos.map((f) => `<div><img alt="" src="${f.url}"><b>${esc(f.soort)}</b></div>`).join("");
      return;
    }
    if (t.id === "bonUpload" && t.files.length) {
      const fd = new FormData();
      fd.append("soort", bSoort);
      for (const f of t.files) fd.append("bestanden", f);
      t.value = "";
      $("dlgBon").classList.remove("on");
      try {
        const res = await api("api/bon", { method: "POST", body: fd });
        toast(`${res.toegevoegd.length} bon(nen) in wachtrij`);
        await laadAlles();
      } catch (e) { toast(e.message); }
    } else if (t.id === "deel") {
      const val = Number(t.value);
      $("deelv").textContent = `${nf(val)} %`;
      await api("api/instellingen", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ standaard_deel_pct: val }),
      });
      await laadAlles();
    } else if (t.id === "fi" && t.files.length && state.selRegelId) {
      const fd = new FormData();
      fd.append("foto", t.files[0]);
      t.value = "";
      await api(`api/regel/${state.selRegelId}/foto`, { method: "POST", body: fd });
      toast("Foto opgeslagen");
      await laadAlles();
    }
  });

  document.addEventListener("input", (ev) => {
    const el = ev.target;
    if (el.id === "deelSchuif") { $("deelSchuifV").textContent = `${el.value} %`; return; }
    if (mOnd && el.dataset && el.dataset.spn !== undefined) { mOnd[Number(el.dataset.spn)].naam = el.value; mOnd[Number(el.dataset.spn)].product_id = null; }
    if (mOnd && el.dataset && el.dataset.spg !== undefined) {
      const o = mOnd[Number(el.dataset.spg)];
      o.gram = Number(String(el.value).replace(",", ".")) || 0; o.geschat = false; o.hoeveelheid = "";
    }
    if (ev.target.id === "zoek") {
      state.q = ev.target.value;
      clearTimeout(state._qt);
      state._qt = setTimeout(laadAlles, 250);
    } else if (ev.target.id === "deel") {
      $("deelv").textContent = `${nf(ev.target.value)} %`;
    }
  });

  document.addEventListener("keydown", (ev) => {
    if (ev.key === "Escape") {
      $("dlg").classList.remove("on");
      $("dlgBon").classList.remove("on");
      $("dlgSj").classList.remove("on");
      $("ed").classList.remove("open");
      sluitDeelPop();
    }
  });

  // 0.5.35: week-samenvatting in- en uitklappen (onthouden op dit apparaat)
  function zetWeekDicht(dicht) {
    const w = document.querySelector(".week");
    w.classList.toggle("dicht", dicht);
    $("weekKlap").setAttribute("aria-expanded", String(!dicht));
    $("weekKlap").textContent = dicht ? "Uitklappen ▾" : "Inklappen ▴";
    try { localStorage.setItem("bv_week_dicht", dicht ? "1" : "0"); } catch (e) { /* privémodus */ }
  }
  try { zetWeekDicht(localStorage.getItem("bv_week_dicht") === "1"); } catch (e) { zetWeekDicht(false); }

  checkOpenActie();
  if (/\/producten\/?$/.test(location.pathname) || location.hash === "#producten") toonTab("producten");
  else laadAlles().catch((e) => toast(e.message));
})();
