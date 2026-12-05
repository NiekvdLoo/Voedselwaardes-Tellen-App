(() => {
  const CATS = [
    "Zuivel", "Brood", "Vlees", "Vis", "Eieren", "Groente/fruit",
    "Droog", "Beleg", "Suiker/meel/olie", "Kruiden", "Kruidenmix",
    "Sauzen", "Snack", "Drinken", "Maaltijd"
  ];
  const KL = { ok: "var(--g)", gok: "var(--k)", hand: "var(--v)" };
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
    standaardDeel: 50,
  };
  let mFotos = [];
  let mPortie = 100;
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

  async function laadAlles() {
    const params = new URLSearchParams();
    if (state.win && state.win !== "Alle") params.set("winkel", state.win);
    if (state.onzeker) params.set("onzeker", "true");
    if (state.nakijken) params.set("nakijken", "true");
    if (state.q) params.set("q", state.q);

    const [weekData, bonnenData, statusData] = await Promise.all([
      api("api/week"),
      api("api/bonnen?" + params.toString()),
      api("api/status"),
    ]);
    state.week = weekData;
    state.bonnen = bonnenData.bonnen || [];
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
    renderFilters();
    renderLijst();
    renderEditor();
    renderStatusBalk();
  }

  function renderWeek() {
    const w = state.week;
    if (!w) return;
    $("weekLabel").textContent = `Week (${w.van} t/m ${w.tot}) · mijn deel, verspreid over hoe lang producten meegaan`;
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
      ["waarvan suiker", tot.suiker || 0, "color-mix(in srgb,var(--k) 55%,var(--rule))", 0],
      ["Vezels", tot.vezel || 0, "var(--g)", 0],
    ];
    const mx = Math.max(...macros.map((m) => m[1]), 1);
    $("macros").innerHTML = macros.map(([n, x, c, kc]) => {
      const pct = kc && K > 0 ? ` · ${nf((x * kc / K) * 100)} %` : "";
      return `<div class="mrow"><span>${n}</span><div class="bar"><i style="width:${(x / mx) * 100}%;background:${c}"></i></div><span class="num">${nf(x)} g${pct}</span></div>`;
    }).join("");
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
      $("lijst").innerHTML = `<div class="bon" style="padding:16px">Geen bonnen gevonden. Klik op <b>+ Bon toevoegen</b> of <b>+ Maaltijd / snack</b>.</div>`;
      return;
    }
    $("lijst").innerHTML = state.bonnen.map((b) => {
      if (b.status === "wachtrij" || b.status === "bezig" || b.status === "wacht_geheugen") {
        const lbl = b.status === "wacht_geheugen" ? "wacht op geheugen…" : "wordt verwerkt…";
        return `<article class="bon"><div class="bh"><b>${esc(b.winkel || "Nieuwe invoer")}</b><span class="tag">${esc(b.bron)}</span><span class="tag w">${lbl}</span></div></article>`;
      }
      if (b.status === "fout") {
        return `<article class="bon"><div class="bh"><b>${esc(b.winkel || "Fout bij verwerken")}</b><span class="tag w">fout: ${esc(b.fout)}</span>${b.heeft_upload ? `<button class="btn sec2" data-hv="${b.id}" style="margin-left:auto;min-height:36px;padding:6px 12px">Opnieuw verwerken</button>` : ""}</div></article>`;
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
        ${isO ? `<table><thead><tr><th>Product</th><th class="n hide-s">Gewicht</th><th class="n">kcal</th><th class="n hide-s">E / K / V</th><th class="n">Deel</th></tr></thead>
          <tbody>${rs.map((r) => `<tr class="l${state.selRegelId === r.id ? " sel" : ""}${r.uit ? " uit" : ""}" data-r="${r.id}" tabindex="0">
            <td><i class="st" style="background:${KL[r.status] || "var(--k)"}"></i>${esc(r.naam)}${r.foto_pad ? " 📷" : ""}</td>
            <td class="n hide-s">${r.gewicht_g ? nf(r.gewicht_g) + " g" : "–"}</td>
            <td class="n">${nf(totMacro(r, "kcal"))}</td>
            <td class="n hide-s">${nf(totMacro(r, "eiwit"))} / ${nf(totMacro(r, "kh"))} / ${nf(totMacro(r, "vet"))}</td>
            <td class="n">${r.hand_toegevoegd ? "portie " : ""}${nf(r.effectief_deel_pct)} %</td>
          </tr>`).join("")}</tbody></table>` : ""}
        ${isO && b.heeft_upload ? `<div class="bon-act"><button class="btn sec2" data-hv="${b.id}" style="min-height:36px;padding:6px 12px;font-size:13px">Opnieuw verwerken</button></div>` : ""}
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
      $("ed").innerHTML = `<h2>Kies een regel</h2><p class="sub">Klik op een productregel om te bekijken of aan te passen.</p>`;
      return;
    }
    const { bon, regel: r } = hit;
    const velden = [
      ["kcal", "kcal"], ["eiwit", "Eiwit (g)"], ["kh", "Koolhydraten (g)"],
      ["suiker", "waarvan suikers (g)"], ["vet", "Vet (g)"], ["vezel", "Vezels (g)"], ["zout", "Zout (g)"]
    ];
    $("ed").innerHTML = `
      <div class="sub">${esc(bon.winkel)} · ${esc(bon.datum)} · bron: ${esc(r.voedingsbron)}</div>
      <h2>${esc(r.naam)}</h2>
      ${r.status === "gok" && r.reden ? `<div class="reden">Reden gok: ${esc(r.reden)}</div>` : ""}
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
        <label>Categorie<select id="f_c">${CATS.map((c) => `<option${c === r.categorie ? " selected" : ""}>${c}</option>`).join("")}</select></label>
        <label>${r.hand_toegevoegd ? "Portie gegeten (%)" : "Mijn deel (%)"}<input id="f_d" type="number" min="0" max="100" step="5" value="${r.effectief_deel_pct}"></label>
        <label>Gaat mee (dagen)<input id="f_dur" type="number" min="1" value="${r.effectieve_dagen}"></label>
      </div>
      <div class="sec">Voedingswaarde per 100 g</div>
      <div class="fg">${velden.map(([k, lbl]) => `<label>${lbl}<input data-k="${k}" type="number" step="0.1" inputmode="decimal" value="${r[k]}"></label>`).join("")}</div>
      <div class="res" id="res"></div>
      <div class="acts">
        <button class="btn" id="opsl">Opslaan</button>
        <button class="btn sec2" id="off">Zoek in OFF</button>
        <button class="btn sec2" id="uit">${r.uit ? "Toch meetellen" : "Niet voor mij"}</button>
      </div>`;
    updateEditorResultaat(r);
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
    $("mt").value = "";
    $("th").innerHTML = "";
    document.querySelectorAll("[data-por]").forEach((c) => c.setAttribute("aria-pressed", String(Number(c.dataset.por) === 100)));
    $("dlg").classList.add("on");
    setTimeout(() => $("mt").focus(), 50);
  }

  function openBon() {
    $("dlgBon").classList.add("on");
  }

  function checkOpenActie() {
    const qp = new URLSearchParams(location.search).get("actie");
    const hp = new URLSearchParams(location.hash.replace(/^#/, "")).get("actie");
    const pp = /\/maaltijd\/?$/.test(location.pathname) ? "maaltijd" : (/\/bon\/?$/.test(location.pathname) ? "bon" : "");
    const actie = qp || hp || pp;
    window.__ACTIE = actie || null;
    if (actie === "maaltijd") openMaaltijd();
    if (actie === "bon") openBon();
  }

  document.addEventListener("click", async (ev) => {
    const t = ev.target;
    if (t.id === "nieuwM" || t.id === "snM") { openMaaltijd(); return; }
    if (t.id === "nieuwB" || t.id === "snB") { openBon(); return; }
    if (t.id === "mx" || t.id === "dlg") { $("dlg").classList.remove("on"); return; }
    if (t.id === "bx" || t.id === "dlgBon") { $("dlgBon").classList.remove("on"); return; }
    if (t.id === "bKies") { $("bonUpload").click(); return; }
    if (t.dataset.bsoort) {
      bSoort = t.dataset.bsoort;
      document.querySelectorAll("[data-bsoort]").forEach((c) => c.setAttribute("aria-pressed", String(c.dataset.bsoort === bSoort)));
      return;
    }
    if (t.dataset.por) {
      mPortie = Number(t.dataset.por);
      document.querySelectorAll("[data-por]").forEach((c) => c.setAttribute("aria-pressed", String(Number(c.dataset.por) === mPortie)));
      return;
    }
    if (t.id === "mok") {
      const txt = $("mt").value.trim();
      if (!txt && !mFotos.length) { toast("Typ iets of voeg een foto toe"); return; }
      const fd = new FormData();
      fd.append("tekst", txt);
      fd.append("portie", String(mPortie));
      fd.append("soorten", JSON.stringify(mFotos.map((f) => f.soort)));
      for (const f of mFotos) fd.append("fotos", f.file);
      $("dlg").classList.remove("on");
      try {
        await api("api/maaltijd", { method: "POST", body: fd });
        toast("Maaltijd in wachtrij gezet");
        await laadAlles();
      } catch (e) { toast(e.message); }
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
      if (window.innerWidth < 860) $("ed").scrollIntoView({ behavior: "smooth" });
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
        dagen: Number($("f_dur").value) || null,
      };
      document.querySelectorAll("[data-k]").forEach((i) => { body[i.dataset.k] = Number(i.value) || 0; });
      await api(`api/regel/${r.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      toast("Opgeslagen (status: hand)");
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
    }
  });

  checkOpenActie();
  laadAlles().catch((e) => toast(e.message));
})();
