"use strict";
/* Kochbuch – Frontend ohne Framework. Routen über den URL-Hash (#/rezepte, #/plan, ...). */

const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
const app = $("#app");
const state = { user: null, aiEnabled: false, aiModel: null, meta: null, draft: null };

const WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];
const UNITS = ["", "g", "kg", "ml", "l", "EL", "TL", "Prise", "Stück", "Bund", "Dose", "Packung", "Zehe", "Scheibe", "Becher", "Glas"];
const PROTEIN_ICON = { rind_schwein: "🥩", gefluegel: "🍗", fisch: "🐟", vegetarisch: "🥕", vegan: "🌱" };

// ------------------------------------------------------------------ Hilfen
function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}
function h(html) { const t = document.createElement("template"); t.innerHTML = html.trim(); return t.content.firstElementChild; }

async function api(path, opts = {}) {
  const init = { method: opts.method || "GET", headers: {}, credentials: "same-origin" };
  if (opts.body instanceof FormData) init.body = opts.body;
  else if (opts.body !== undefined) { init.body = JSON.stringify(opts.body); init.headers["Content-Type"] = "application/json"; }
  const res = await fetch(path, init);
  if (res.status === 401 && !path.startsWith("/api/login") && !path.startsWith("/api/status")) {
    state.user = null; renderLogin(false); throw new Error("Bitte neu anmelden");
  }
  let data = null;
  try { data = await res.json(); } catch { /* leer */ }
  if (!res.ok) {
    let msg = data && data.detail;
    if (Array.isArray(msg)) msg = msg.map(d => d.msg).join(", ");
    throw new Error(msg || `Fehler ${res.status}`);
  }
  return data;
}

let toastTimer;
function toast(msg, isError = false) {
  const t = $("#toast");
  t.textContent = msg; t.className = "toast" + (isError ? " error" : "");
  clearTimeout(toastTimer); toastTimer = setTimeout(() => t.classList.add("hidden"), isError ? 5000 : 2200);
}

function setTitle(title, { back = false, actions = "" } = {}) {
  $("#pageTitle").textContent = title;
  document.title = title === "Kochbuch" ? "Kochbuch" : `${title} – Kochbuch`;
  $("#backBtn").classList.toggle("hidden", !back);
  $("#topActions").innerHTML = actions;
}

// Handyfotos vor dem Hochladen verkleinern (max. 1600 px, JPEG): spart Platz und lädt schneller
async function prepareImage(file) {
  try {
    const bmp = await createImageBitmap(file, { imageOrientation: "from-image" });
    const scale = Math.min(1, 1600 / Math.max(bmp.width, bmp.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.round(bmp.width * scale); canvas.height = Math.round(bmp.height * scale);
    canvas.getContext("2d").drawImage(bmp, 0, 0, canvas.width, canvas.height);
    const blob = await new Promise(res => canvas.toBlob(res, "image/jpeg", 0.85));
    return blob ? new File([blob], "foto.jpg", { type: "image/jpeg" }) : file;
  } catch { return file; }
}
async function uploadImage(url, file) {
  const fd = new FormData(); fd.append("file", await prepareImage(file));
  return api(url, { method: "POST", body: fd });
}

function imgUrl(name) { return name ? `/images/${encodeURIComponent(name)}` : ""; }
function thumbHtml(cls, image, protein) {
  return image ? `<div class="${cls}" style="background-image:url('${imgUrl(image)}')"></div>`
    : `<div class="${cls}">${PROTEIN_ICON[protein] || "🍽️"}</div>`;
}
function starsText(avg) {
  if (avg == null) return `<span class="muted small">noch nicht bewertet</span>`;
  const full = Math.round(avg);
  return `<span class="stars-small">${"★".repeat(full)}${"☆".repeat(5 - full)}</span> <span class="small muted">${String(avg).replace(".", ",")}</span>`;
}
function fmtAmount(a) {
  if (a == null || a === "") return "";
  const r = Math.round(a * 100) / 100;
  if (Math.abs(r - Math.round(r)) < 0.05) return String(Math.round(r));
  const fr = { 0.25: "¼", 0.5: "½", 0.75: "¾", 0.33: "⅓", 0.67: "⅔" };
  const whole = Math.floor(r), rest = Math.round((r - whole) * 100) / 100;
  if (fr[rest]) return (whole ? whole : "") + fr[rest];
  return String(r).replace(".", ",");
}
function isoDate(d) { return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`; }
function parseIso(s) { const [y, m, d] = s.split("-").map(Number); return new Date(y, m - 1, d); }
function mondayOf(d) { const x = new Date(d); const wd = (x.getDay() + 6) % 7; x.setDate(x.getDate() - wd); return x; }
function addDays(d, n) { const x = new Date(d); x.setDate(x.getDate() + n); return x; }
function fmtDay(d) { return d.toLocaleDateString("de-DE", { day: "numeric", month: "numeric" }); }

function openModal(html, onMount) {
  const m = $("#modal"); $("#modalCard").innerHTML = html; m.classList.remove("hidden");
  m.onclick = e => { if (e.target === m) closeModal(); };
  if (onMount) onMount($("#modalCard"));
}
function closeModal() { $("#modal").classList.add("hidden"); $("#modalCard").innerHTML = ""; }

// ------------------------------------------------------------------ Router
const routes = [
  [/^#\/rezepte$/, viewRecipes, "rezepte"],
  [/^#\/rezept\/(\d+)$/, viewRecipe, "rezepte"],
  [/^#\/rezept\/(\d+)\/bearbeiten$/, id => viewEditor(id), "rezepte"],
  [/^#\/neu$/, viewImport, "rezepte"],
  [/^#\/neu\/editor$/, () => viewEditor(null), "rezepte"],
  [/^#\/plan(?:\/(\d{4}-\d{2}-\d{2}))?$/, viewPlan, "plan"],
  [/^#\/einkauf$/, viewShopping, "einkauf"],
  [/^#\/einstellungen$/, viewSettings, "einstellungen"],
];

let currentCleanup = null;
async function route() {
  if (!state.user) return;
  if (currentCleanup) { currentCleanup(); currentCleanup = null; }
  closeModal();
  const hash = location.hash || "#/rezepte";
  for (const [re, fn, tab] of routes) {
    const m = hash.match(re);
    if (m) {
      $$(".tabbar a").forEach(a => a.classList.toggle("active", a.dataset.tab === tab));
      window.scrollTo(0, 0);
      try { await fn(...m.slice(1)); } catch (e) { app.innerHTML = `<div class="empty">${esc(e.message)}</div>`; }
      return;
    }
  }
  location.hash = "#/rezepte";
}
window.addEventListener("hashchange", route);
$("#backBtn").onclick = () => history.length > 1 ? history.back() : (location.hash = "#/rezepte");

// ------------------------------------------------------------------ Login
function renderLogin(setup) {
  $("#tabbar").classList.add("hidden");
  setTitle("Kochbuch");
  app.innerHTML = `
    <div class="login card">
      <h1>🍳</h1>
      <p class="muted" style="text-align:center">${setup ? "Willkommen! Lege den ersten Benutzer (Admin) an." : "Bitte anmelden"}</p>
      <form id="loginForm">
        <label>Benutzername</label><input name="username" autocomplete="username" required autofocus>
        <label>Passwort</label><input name="password" type="password" autocomplete="${setup ? "new-password" : "current-password"}" required ${setup ? 'minlength="8"' : ""}>
        <div style="margin-top:16px"><button class="primary" style="width:100%">${setup ? "Konto anlegen" : "Anmelden"}</button></div>
      </form>
    </div>`;
  $("#loginForm").onsubmit = async e => {
    e.preventDefault();
    const f = new FormData(e.target);
    try {
      await api(setup ? "/api/setup" : "/api/login", { method: "POST", body: { username: f.get("username"), password: f.get("password") } });
      await boot();
    } catch (err) { toast(err.message, true); }
  };
}

async function boot() {
  const s = await api("/api/status");
  state.aiEnabled = s.ai_enabled; state.aiModel = s.ai_model;
  if (s.needs_setup) return renderLogin(true);
  if (!s.user) return renderLogin(false);
  state.user = s.user;
  state.meta = await api("/api/meta");
  $("#tabbar").classList.remove("hidden");
  // Über das Teilen-Menü geöffnet (Web Share Target): direkt zum Import
  const sp = new URLSearchParams(location.search);
  const shared = sp.get("url") || (sp.get("text") || "").match(/https?:\/\/\S+/)?.[0];
  if (shared) {
    state.sharedUrl = shared;
    history.replaceState(null, "", "/#/neu");
  }
  route();
}

// ------------------------------------------------------------------ Rezeptliste
const listState = { q: "", protein: "", sort: "title" };

async function viewRecipes() {
  setTitle("Rezepte");
  const proteins = state.meta.proteins;
  app.innerHTML = `
    <div class="toolbar">
      <input id="q" type="search" placeholder="Suchen: Titel, Zutat, Küche …" value="${esc(listState.q)}">
      <select id="sort">
        <option value="title">A–Z</option><option value="rating">Beste</option>
        <option value="new">Neueste</option><option value="quick">Schnellste</option>
        <option value="unrated">Von mir unbewertet</option>
      </select>
    </div>
    <div class="filters" id="filters">
      <button data-p="" class="${listState.protein ? "" : "on"}">Alle</button>
      ${Object.entries(proteins).map(([k, v]) => `<button data-p="${k}" class="${listState.protein === k ? "on" : ""}">${PROTEIN_ICON[k]} ${esc(v)}</button>`).join("")}
    </div>
    <div id="list"></div>
    <button class="fab" id="fab" aria-label="Rezept hinzufügen">+</button>`;
  $("#sort").value = listState.sort;
  let timer;
  $("#q").oninput = e => { listState.q = e.target.value; clearTimeout(timer); timer = setTimeout(load, 250); };
  $("#sort").onchange = e => { listState.sort = e.target.value; load(); };
  $$("#filters button").forEach(b => b.onclick = () => {
    listState.protein = b.dataset.p; $$("#filters button").forEach(x => x.classList.toggle("on", x === b)); load();
  });
  $("#fab").onclick = () => location.hash = "#/neu";
  async function load() {
    const p = new URLSearchParams(listState);
    const items = await api(`/api/recipes?${p}`);
    const list = $("#list");
    if (!list) return;
    if (!items.length) {
      list.innerHTML = `<div class="empty">${listState.q || listState.protein ? "Nichts gefunden." : "Noch keine Rezepte.<br><br><a class='btn primary' href='#/neu'>Erstes Rezept hinzufügen</a>"}</div>`;
      return;
    }
    list.innerHTML = `<div class="grid">${items.map(r => `
      <a class="tile" href="#/rezept/${r.id}">
        ${thumbHtml("thumb", r.image, r.protein)}
        <div class="body">
          <div class="title">${esc(r.title)}</div>
          <div>${starsText(r.avg_rating)}${r.my_rating == null ? ' <span class="chip" title="Du hast noch nicht bewertet">neu für dich</span>' : ""}</div>
          <div class="row small muted">${r.prep_minutes ? `⏱ ${r.prep_minutes} min` : ""} ${r.cuisine ? "· " + esc(r.cuisine) : ""}</div>
        </div>
      </a>`).join("")}</div>
      <p class="small muted" style="text-align:center">${items.length} Rezept${items.length === 1 ? "" : "e"}</p>`;
  }
  await load();
}

// ------------------------------------------------------------------ Rezept-Detail
async function viewRecipe(id) {
  const r = await api(`/api/recipes/${id}`);
  setTitle(r.title, { back: true, actions: `<a class="btn icon-btn" href="#/rezept/${id}/bearbeiten" title="Bearbeiten">✏️</a>` });
  let servings = r.servings;
  const steps = r.steps.split(/\n\s*\n|\n(?=\d+[.)]\s)/).map(s => s.replace(/^\d+[.)]\s*/, "").trim()).filter(Boolean);
  const others = r.ratings.filter(x => x.user_id !== state.user.id);
  app.innerHTML = `
    ${r.image
      ? `<div class="hero" style="background-image:url('${imgUrl(r.image)}')">
           <label class="hero-btn">📷 Foto ändern<input type="file" accept="image/*" class="photoInput" hidden></label></div>`
      : `<div class="hero hero-empty"><span class="hero-icon">${PROTEIN_ICON[r.protein] || "🍽️"}</span>
           <label class="hero-btn">📷 Foto hinzufügen<input type="file" accept="image/*" class="photoInput" hidden></label></div>`}
    <div class="row" style="gap:6px;margin-bottom:8px">
      <span class="chip ${r.protein}">${PROTEIN_ICON[r.protein]} ${esc(state.meta.proteins[r.protein] || r.protein)}</span>
      <span class="chip">${esc(state.meta.carbs[r.carb] || r.carb)}</span>
      ${r.cuisine ? `<span class="chip">${esc(r.cuisine)}</span>` : ""}
      ${r.prep_minutes ? `<span class="chip">⏱ ${r.prep_minutes} min</span>` : ""}
      ${r.tags.map(t => `<span class="chip">${esc(t)}</span>`).join("")}
    </div>
    ${r.description ? `<p>${esc(r.description)}</p>` : ""}
    <div class="card">
      <div class="row"><div class="grow"><b>Deine Bewertung</b></div><div class="stars" id="myStars"></div></div>
      <div class="ratings-others small muted" style="margin-top:6px">
        ${others.length ? others.map(o => `<span>${esc(o.username)}: <span class="stars-small">${"★".repeat(o.stars)}</span></span>`).join("") : "Noch keine anderen Bewertungen"}
        ${r.avg_rating != null ? `<span>Ø ${String(r.avg_rating).replace(".", ",")}</span>` : ""}
      </div>
    </div>
    <div class="card">
      <div class="row"><h2 class="grow" style="margin:0">Zutaten</h2>
        <div class="stepper"><button id="sMinus">−</button><span id="sVal"></span><button id="sPlus">+</button></div></div>
      <ul class="ing-list" id="ings"></ul>
    </div>
    <div class="card">
      <h2 style="margin-top:0">Zubereitung</h2>
      ${steps.length ? `<ol class="steps">${steps.map(s => `<li>${esc(s).replace(/\n/g, "<br>")}</li>`).join("")}</ol>` : '<p class="muted">Keine Schritte eingetragen.</p>'}
      ${r.notes ? `<h3>Notizen</h3><p>${esc(r.notes).replace(/\n/g, "<br>")}</p>` : ""}
    </div>
    <div class="row" style="margin-bottom:12px">
      <button class="primary" id="toPlan">🗓️ In den Wochenplan</button>
      ${/^https?:\/\//i.test(r.source_url) ? `<a class="btn" href="${esc(r.source_url)}" target="_blank" rel="noopener">🔗 Quelle</a>` : ""}
      <button class="danger" id="del">Löschen</button>
    </div>
    <p class="small muted">${r.last_planned ? `Zuletzt im Plan: ${parseIso(r.last_planned).toLocaleDateString("de-DE")}` : "Noch nie im Wochenplan"}${r.exclude_from_plan ? " · wird beim automatischen Planen übersprungen" : ""}</p>`;

  $(".photoInput").onchange = async e => {
    const f = e.target.files[0]; if (!f) return;
    const btn = e.target.closest(".hero-btn"); btn.innerHTML = '<span class="spinner"></span> Lädt hoch …';
    try { await uploadImage(`/api/recipes/${id}/image`, f); toast("Foto gespeichert"); }
    catch (err) { toast(err.message, true); }
    viewRecipe(id);
  };
  renderStars($("#myStars"), r.my_rating || 0, async stars => {
    await api(`/api/recipes/${id}/rating`, { method: "POST", body: { stars } });
    toast(stars ? `${stars} Stern${stars > 1 ? "e" : ""} gespeichert` : "Bewertung entfernt");
  });
  function renderIngs() {
    const f = servings / r.servings;
    $("#sVal").textContent = `${servings} Port.`;
    $("#ings").innerHTML = r.ingredients.map(i => {
      const amt = i.amount != null ? i.amount * f : null;
      const many = amt != null && amt > 1.05;
      const countable = ["", "Stück"].includes(i.unit);
      const name = countable && amt != null ? (many ? i.name_many : i.name_one) : i.name;
      return `
      <li><span class="amt">${amt != null ? fmtAmount(amt) : ""} ${esc(many ? i.unit_many : i.unit)}</span>
      <span>${esc(name)}${i.note ? ` <span class="muted small">(${esc(i.note)})</span>` : ""}</span></li>`;
    }).join("") || '<li class="muted">Keine Zutaten eingetragen.</li>';
  }
  renderIngs();
  $("#sMinus").onclick = () => { if (servings > 1) { servings--; renderIngs(); } };
  $("#sPlus").onclick = () => { servings++; renderIngs(); };
  $("#del").onclick = async () => {
    if (!confirm(`„${r.title}“ wirklich löschen?`)) return;
    await api(`/api/recipes/${id}`, { method: "DELETE" });
    toast("Rezept gelöscht"); location.hash = "#/rezepte";
  };
  $("#toPlan").onclick = () => pickDayModal(r.id, r.title);
}

function renderStars(el, value, onChange) {
  const draw = v => {
    el.innerHTML = [1, 2, 3, 4, 5].map(n => `<button data-n="${n}" class="${n <= v ? "on" : ""}" aria-label="${n} Sterne">★</button>`).join("");
    $$("button", el).forEach(b => b.onclick = () => {
      const n = Number(b.dataset.n); const nv = n === v ? 0 : n; // nochmal tippen = entfernen
      draw(nv); onChange(nv);
    });
  };
  draw(value);
}

function pickDayModal(recipeId, title) {
  const mon = mondayOf(new Date());
  const days = Array.from({ length: 14 }, (_, i) => addDays(mon, i)).filter(d => d >= addDays(new Date(), -1));
  openModal(`
    <h2 style="margin-top:0">„${esc(title)}“ einplanen</h2>
    <div class="grid" style="grid-template-columns:repeat(auto-fill,minmax(90px,1fr))">
      ${days.map(d => `<button data-d="${isoDate(d)}">${WEEKDAYS[(d.getDay() + 6) % 7]} ${fmtDay(d)}</button>`).join("")}
    </div>
    <div style="margin-top:12px"><button onclick="closeModal()">Abbrechen</button></div>`, card => {
    $$("button[data-d]", card).forEach(b => b.onclick = async () => {
      await api(`/api/plan/${b.dataset.d}`, { method: "PUT", body: { recipe_id: recipeId, locked: true } });
      closeModal(); toast("Eingeplant und festgesetzt 🔒");
    });
  });
}

// ------------------------------------------------------------------ Import
async function viewImport() {
  setTitle("Rezept hinzufügen", { back: true });
  app.innerHTML = `
    <div class="card">
      <h2 style="margin-top:0">📸 Aus einem Kochbuch fotografieren</h2>
      ${state.aiEnabled ? `
        <p class="small muted">Rezeptseite(n) fotografieren, gerne mehrere, z. B. Zutaten und Zubereitung auf zwei Seiten. Die KI liest das Rezept ab.</p>
        <div class="photo-strip" id="photoStrip"></div>
        <div class="row">
          <label class="btn grow" style="margin:0;color:var(--text)">📷 Fotografieren<input type="file" accept="image/*" capture="environment" id="camInput" hidden></label>
          <label class="btn grow" style="margin:0;color:var(--text)">🖼️ Aus Galerie<input type="file" accept="image/*" multiple id="galInput" hidden></label>
        </div>
        <div class="row" style="margin-top:10px"><button class="primary grow" id="goPhotos" disabled>Rezept aus Fotos erkennen</button></div>`
      : `<p class="small muted">Dafür wird der KI-Import benötigt (API-Key im Container eintragen).</p>`}
    </div>
    <div class="card">
      <h2 style="margin-top:0">📝 Rezepttext einfügen</h2>
      <p class="small muted">Rezept von irgendwoher kopieren und hier einfügen: Zutaten und Schritte werden automatisch erkannt.</p>
      <textarea id="text" placeholder="Rezepttext …"></textarea>
      <h2>🔗 oder Link zu einer Rezeptseite</h2>
      <p class="small muted">Optional, z. B. Chefkoch oder ein Kochblog.</p>
      <input id="url" type="url" inputmode="url" placeholder="https://www.chefkoch.de/rezepte/…">
      ${state.aiEnabled
        ? `<label class="row" style="color:var(--text)"><input type="checkbox" id="useAi" checked style="width:auto"> Mit KI aufbereiten (Zutaten, Schritte, Kategorien)</label>`
        : `<p class="small muted">KI ist nicht eingerichtet: Zutaten werden mit einfachen Regeln erkannt, bitte danach prüfen.</p>`}
      <div class="row" style="margin-top:12px"><button class="primary grow" id="go">Rezept erkennen</button></div>
    </div>
    <div class="card">
      <h2 style="margin-top:0">✍️ Von Hand eintragen</h2>
      <button id="manual" style="width:100%">Leeres Rezept anlegen</button>
    </div>`;
  // Über das Teilen-Menü des Handys (Web Share Target) geöffnet: Link vorbefüllen
  if (state.sharedUrl) { $("#url").value = state.sharedUrl; state.sharedUrl = null; }

  $("#manual").onclick = () => { state.draft = null; location.hash = "#/neu/editor"; };

  // Fotos aus dem Kochbuch
  const photos = []; // { file, url }
  const MAX_PHOTOS = 6;
  const drawPhotos = () => {
    const strip = $("#photoStrip"); if (!strip) return;
    strip.innerHTML = photos.map((p, i) => `
      <div class="photo-thumb" style="background-image:url('${p.url}')"><span>${i + 1}</span>
        <button type="button" data-i="${i}" aria-label="Foto entfernen">✕</button></div>`).join("");
    $$("button[data-i]", strip).forEach(b => b.onclick = () => {
      const [p] = photos.splice(Number(b.dataset.i), 1); URL.revokeObjectURL(p.url); drawPhotos();
    });
    $("#goPhotos").disabled = !photos.length;
    $("#goPhotos").textContent = photos.length ? `Rezept aus ${photos.length} Foto${photos.length > 1 ? "s" : ""} erkennen` : "Rezept aus Fotos erkennen";
  };
  const addPhotos = async fileList => {
    for (const f of [...fileList]) {
      if (photos.length >= MAX_PHOTOS) { toast(`Höchstens ${MAX_PHOTOS} Fotos`, true); break; }
      const small = await prepareImage(f);
      photos.push({ file: small, url: URL.createObjectURL(small) });
    }
    drawPhotos();
  };
  if (state.aiEnabled) {
    $("#camInput").onchange = e => { addPhotos(e.target.files); e.target.value = ""; };
    $("#galInput").onchange = e => { addPhotos(e.target.files); e.target.value = ""; };
    $("#goPhotos").onclick = async () => {
      const btn = $("#goPhotos"); btn.disabled = true;
      btn.innerHTML = '<span class="spinner"></span> KI liest das Rezept … (bis zu 30 Sek.)';
      const fd = new FormData();
      photos.forEach(p => fd.append("files", p.file, "seite.jpg"));
      try {
        state.draft = await api("/api/import-photos", { method: "POST", body: fd });
        location.hash = "#/neu/editor";
      } catch (e) { toast(e.message, true); drawPhotos(); }
    };
  }
  $("#go").onclick = async () => {
    const url = $("#url").value.trim(), text = $("#text").value.trim();
    if (!url && !text) return toast("Bitte Link oder Text angeben", true);
    const btn = $("#go"); btn.disabled = true; btn.innerHTML = `<span class="spinner"></span> Wird gelesen …`;
    try {
      state.draft = await api("/api/import", { method: "POST", body: { url, text, use_ai: $("#useAi") ? $("#useAi").checked : false } });
      location.hash = "#/neu/editor";
    } catch (e) { toast(e.message, true); }
    finally { btn.disabled = false; btn.textContent = "Rezept erkennen"; }
  };
}

// ------------------------------------------------------------------ Editor
async function viewEditor(id) {
  let r;
  if (id) {
    r = await api(`/api/recipes/${id}`);
    r.image_url = "";
  } else {
    const d = state.draft || {};
    r = {
      title: d.title || "", description: d.description || "", source_url: d.source_url || "",
      image: "", image_url: d.image_url || "", servings: d.servings || 2, prep_minutes: d.prep_minutes || null,
      protein: d.protein || "vegetarisch", carb: d.carb || "sonstiges", cuisine: d.cuisine || "",
      tags: d.tags || [], steps: d.steps_text || "", notes: "", exclude_from_plan: 0,
      ingredients: d.ingredients || [],
    };
  }
  setTitle(id ? "Rezept bearbeiten" : "Neues Rezept", { back: true });
  const m = state.meta;
  const opt = (obj, sel) => Object.entries(obj).map(([k, v]) => `<option value="${k}" ${k === sel ? "selected" : ""}>${esc(v)}</option>`).join("");
  app.innerHTML = `
    ${state.draft && !id ? `<div class="card small">${state.draft.used_ai ? "✨ Von der KI erkannt" : "🔎 Automatisch erkannt"}, bitte kurz prüfen.
      <details><summary class="muted">Originaltext anzeigen</summary><pre style="white-space:pre-wrap;font-size:.8rem">${esc(state.draft.raw_text)}</pre></details></div>` : ""}
    <form id="form" autocomplete="off">
      <div class="card">
        <label>Titel</label><input name="title" required value="${esc(r.title)}">
        <label>Kurzbeschreibung</label><input name="description" value="${esc(r.description)}">
        <label>Foto</label>
        <div class="row" style="align-items:flex-start">
          <div class="img-preview" id="imgPrev">Kein Bild</div>
          <div style="display:flex;flex-direction:column;gap:6px">
            <label class="btn" style="margin:0;color:var(--text)">📷 Foto wählen<input type="file" accept="image/*" id="imgFile" hidden></label>
            <button type="button" id="imgRemove">Bild entfernen</button>
          </div>
        </div>
        <div class="field-row">
          <div><label>Portionen</label><input name="servings" type="number" min="1" max="50" value="${r.servings}"></div>
          <div><label>Zeit (Minuten)</label><input name="prep_minutes" type="number" min="0" value="${r.prep_minutes ?? ""}"></div>
        </div>
        <div class="field-row">
          <div><label>Protein</label><select name="protein">${opt(m.proteins, r.protein)}</select></div>
          <div><label>Beilage</label><select name="carb">${opt(m.carbs, r.carb)}</select></div>
        </div>
        <div class="field-row">
          <div><label>Küche</label><input name="cuisine" value="${esc(r.cuisine)}" placeholder="z. B. Italienisch"></div>
          <div><label>Schlagworte</label><input name="tags" value="${esc((r.tags || []).join(", "))}" placeholder="Schnell, Ofen …"></div>
        </div>
        <label>Quelle (Link)</label><input name="source_url" type="url" value="${esc(r.source_url)}">
      </div>
      <div class="card">
        <h2 style="margin-top:0">Zutaten <span class="small muted">für die angegebenen Portionen</span></h2>
        <div id="ingRows"></div>
        <div class="row"><button type="button" id="addIng">+ Zutat</button><button type="button" id="pasteIng">📋 Als Text einfügen</button></div>
      </div>
      <div class="card">
        <h2 style="margin-top:0">Zubereitung</h2>
        <p class="small muted" style="margin-top:0">Schritte durch eine Leerzeile trennen.</p>
        <textarea name="steps" style="min-height:200px">${esc(r.steps)}</textarea>
        <label>Notizen (eigene Anpassungen, Tipps)</label><textarea name="notes" style="min-height:70px">${esc(r.notes)}</textarea>
        <label class="row" style="color:var(--text)"><input type="checkbox" name="exclude_from_plan" style="width:auto" ${r.exclude_from_plan ? "checked" : ""}> Nicht automatisch einplanen (z. B. Dessert, Beilage)</label>
      </div>
      <div class="sticky-save"><button type="button" id="cancel">Abbrechen</button><button class="primary" id="saveBtn">Speichern</button></div>
    </form>`;

  let image = r.image || "", imageUrl = r.image_url || "";
  const drawImg = () => {
    const src = image ? imgUrl(image) : imageUrl;
    const p = $("#imgPrev");
    p.style.backgroundImage = src ? `url('${src.replace(/'/g, "%27")}')` : "";
    p.textContent = src ? "" : "Kein Bild";
  };
  drawImg();
  $("#imgFile").onchange = async e => {
    const f = e.target.files[0]; if (!f) return;
    $("#imgPrev").innerHTML = '<span class="spinner"></span>';
    try { const res = await uploadImage("/api/upload-image", f); image = res.image; imageUrl = ""; drawImg(); }
    catch (err) { toast(err.message, true); }
  };
  $("#imgRemove").onclick = () => { image = ""; imageUrl = ""; drawImg(); };

  const ingRows = $("#ingRows");
  const addRow = (i = {}) => {
    const row = h(`
      <div class="ing-block">
        <div class="ing-edit">
          <input class="i-amount" inputmode="decimal" placeholder="Menge" value="${i.amount != null ? String(Math.round(i.amount * 100) / 100).replace(".", ",") : ""}">
          <select class="i-unit">${[...new Set([...UNITS, i.unit || ""])].map(u => `<option ${u === (i.unit || "") ? "selected" : ""}>${esc(u)}</option>`).join("")}</select>
          <input class="i-name" placeholder="Zutat" value="${esc(i.name || "")}">
          <button type="button" class="icon-btn i-del" title="Entfernen">✕</button>
          <div class="extra">
            <input class="i-note" placeholder="Hinweis (z. B. gewürfelt)" value="${esc(i.note || "")}">
            <select class="i-aisle">${m.aisles.map(a => `<option ${a === (i.aisle || "Sonstiges") ? "selected" : ""}>${esc(a)}</option>`).join("")}</select>
          </div>
        </div>
      </div>`);
    $(".i-del", row).onclick = () => row.remove();
    ingRows.appendChild(row);
    return row;
  };
  (r.ingredients.length ? r.ingredients : [{}]).forEach(addRow);
  $("#addIng").onclick = () => $(".i-name", addRow()).focus();
  $("#pasteIng").onclick = () => openModal(`
    <h2 style="margin-top:0">Zutaten als Text</h2>
    <p class="small muted">Eine Zutat pro Zeile, z. B. „200 g Mehl“ oder „2 Zwiebeln, gewürfelt“.</p>
    <textarea id="pasteText" style="min-height:180px"></textarea>
    <div class="row" style="margin-top:10px"><button onclick="closeModal()">Abbrechen</button><button class="primary grow" id="pasteGo">Übernehmen</button></div>`,
    card => {
      $("#pasteGo", card).onclick = async () => {
        const list = await api("/api/parse-ingredients", { method: "POST", body: { text: $("#pasteText").value } });
        $$(".ing-block", ingRows).forEach(b => { if (!$(".i-name", b).value.trim()) b.remove(); });
        list.forEach(addRow); closeModal();
      };
    });

  $("#cancel").onclick = () => history.back();
  $("#form").onsubmit = async e => {
    e.preventDefault();
    const f = new FormData(e.target);
    const num = v => { const n = parseFloat(String(v).replace(",", ".")); return isNaN(n) ? null : n; };
    const body = {
      title: f.get("title"), description: f.get("description"), source_url: f.get("source_url"),
      image, image_url: imageUrl, servings: Number(f.get("servings")) || 2,
      prep_minutes: num(f.get("prep_minutes")), protein: f.get("protein"), carb: f.get("carb"),
      cuisine: f.get("cuisine"), tags: f.get("tags").split(",").map(t => t.trim()).filter(Boolean),
      steps: f.get("steps"), notes: f.get("notes"), exclude_from_plan: !!f.get("exclude_from_plan"),
      ingredients: $$(".ing-block", ingRows).map(b => ({
        amount: num($(".i-amount", b).value), unit: $(".i-unit", b).value, name: $(".i-name", b).value.trim(),
        note: $(".i-note", b).value.trim(), aisle: $(".i-aisle", b).value,
      })).filter(i => i.name),
    };
    const btn = $("#saveBtn"); btn.disabled = true;
    try {
      const res = await api(id ? `/api/recipes/${id}` : "/api/recipes", { method: id ? "PUT" : "POST", body });
      state.draft = null; toast("Gespeichert");
      if (id) history.back(); else location.replace(`#/rezept/${res.id}`);
    } catch (err) { toast(err.message, true); btn.disabled = false; }
  };
}

// ------------------------------------------------------------------ Wochenplan
async function viewPlan(start) {
  const ws = start ? mondayOf(parseIso(start)) : mondayOf(new Date());
  const plan = await api(`/api/plan?start=${isoDate(ws)}`);
  const weekEnd = addDays(ws, 6);
  const thisMonday = isoDate(mondayOf(new Date()));
  setTitle("Wochenplan", { actions: `<button class="icon-btn" id="rulesBtn" title="Regeln">⚖️</button>` });
  const todayIso = isoDate(new Date());
  const filled = plan.days.filter(d => d.recipe_id);
  const counts = {};
  filled.forEach(d => counts[d.protein] = (counts[d.protein] || 0) + 1);

  app.innerHTML = `
    <div class="week-nav">
      <a class="btn icon-btn" href="#/plan/${isoDate(addDays(ws, -7))}">‹</a>
      <div class="label">${fmtDay(ws)} – ${fmtDay(weekEnd)}${isoDate(ws) === thisMonday ? " · diese Woche" : ""}</div>
      <a class="btn icon-btn" href="#/plan/${isoDate(addDays(ws, 7))}">›</a>
    </div>
    <div class="row" style="margin-bottom:12px">
      <button class="primary grow" id="gen">🎲 ${filled.length ? "Offene Tage neu planen" : "Woche planen"}</button>
      <button id="shop" ${filled.length ? "" : "disabled"}>🛒 Einkaufsliste</button>
    </div>
    ${filled.length ? `<div class="balance" style="margin-bottom:10px">${Object.entries(counts).map(([p, n]) =>
      `<span class="chip ${p}">${PROTEIN_ICON[p] || ""} ${n}× ${esc(state.meta.proteins[p] || p)}</span>`).join("")}</div>` : ""}
    <div id="days">${plan.days.map((d, i) => {
      const date = parseIso(d.day);
      return `
      <div class="card day ${d.day === todayIso ? "today" : ""} ${d.locked ? "locked" : ""}" data-day="${d.day}">
        <div class="day-main">
          <div class="dname"><b>${WEEKDAYS[i]}</b><span>${fmtDay(date)}</span></div>
          ${d.recipe_id ? thumbHtml("dthumb", d.image, d.protein) : `<div class="dthumb">—</div>`}
          <div class="grow">
            ${d.recipe_id ? `<a class="dtitle" href="#/rezept/${d.recipe_id}">${esc(d.title)}</a>
              <div class="small muted">${d.prep_minutes ? `⏱ ${d.prep_minutes} min · ` : ""}${starsText(d.avg_rating)}</div>`
            : `<span class="muted">Nichts geplant</span>`}
          </div>
        </div>
        <div class="day-foot">
          <div class="small muted stepper">👥 <button class="sv-minus">−</button>${d.servings}<button class="sv-plus">+</button></div>
          <div class="day-actions">
            ${d.recipe_id ? `<button class="lock" title="${d.locked ? "Lösen" : "Festsetzen"}">${d.locked ? "🔒" : "🔓"}</button>` : ""}
            ${d.locked ? "" : `<button class="reroll" title="Neu würfeln">🎲</button>`}
            <button class="pick" title="Rezept wählen">☰</button>
            ${d.recipe_id ? `<button class="clear" title="Leeren">✕</button>` : ""}
          </div>
        </div>
      </div>`;
    }).join("")}</div>
    <p class="small muted">🎲 würfelt einen Tag neu · 🔒 hält einen Tag beim Neuplanen fest · ☰ wählt ein Rezept selbst aus.</p>`;

  const reload = () => viewPlan(isoDate(ws));
  $("#gen").onclick = async () => {
    const b = $("#gen"); b.disabled = true; b.innerHTML = '<span class="spinner"></span> Plane …';
    try {
      const open = plan.days.filter(d => !d.recipe_id || !d.locked).map(d => d.day);
      // Sind schon Tage gefüllt, nur die leeren planen; sonst die ganze Woche
      const days = filled.length ? plan.days.filter(d => !d.recipe_id).map(d => d.day) : open;
      if (!days.length) {
        if (!confirm("Alle Tage sind gefüllt. Alle nicht festgesetzten Tage neu planen?")) { reload(); return; }
        await api("/api/plan/generate", { method: "POST", body: { start: isoDate(ws), days: open } });
      } else {
        await api("/api/plan/generate", { method: "POST", body: { start: isoDate(ws), days } });
      }
      reload();
    } catch (e) { toast(e.message, true); reload(); }
  };
  $("#shop").onclick = async () => {
    const have = await api("/api/shopping");
    if (have.some(i => !i.manual) && !confirm("Die bisherige Einkaufsliste aus dem Plan wird ersetzt (eigene Einträge bleiben). Weiter?")) return;
    await api("/api/shopping/from-plan", { method: "POST", body: { start: isoDate(ws) } });
    location.hash = "#/einkauf";
  };
  $("#rulesBtn").onclick = rulesModal;
  $$(".day").forEach(el => {
    const day = el.dataset.day;
    const d = plan.days.find(x => x.day === day);
    const put = body => api(`/api/plan/${day}`, { method: "PUT", body }).then(reload).catch(e => toast(e.message, true));
    el.querySelector(".lock")?.addEventListener("click", () => put({ locked: !d.locked }));
    el.querySelector(".clear")?.addEventListener("click", () => put({ recipe_id: null }));
    el.querySelector(".reroll")?.addEventListener("click", async () => {
      await api(`/api/plan/${day}/reroll`, { method: "POST" }).catch(e => toast(e.message, true)); reload();
    });
    el.querySelector(".pick").addEventListener("click", () => pickRecipeModal(id => put({ recipe_id: id, locked: true })));
    el.querySelector(".sv-minus").addEventListener("click", () => d.servings > 1 && put({ servings: d.servings - 1 }));
    el.querySelector(".sv-plus").addEventListener("click", () => put({ servings: d.servings + 1 }));
  });
}

function pickRecipeModal(onPick) {
  openModal(`
    <h2 style="margin-top:0">Rezept wählen</h2>
    <input id="pq" type="search" placeholder="Suchen …">
    <div id="plist" style="margin-top:8px"></div>`, async card => {
    const load = async () => {
      const items = await api(`/api/recipes?sort=rating&q=${encodeURIComponent($("#pq").value)}`);
      $("#plist").innerHTML = items.map(r => `
        <div class="pick-item" data-id="${r.id}">${thumbHtml("dthumb", r.image, r.protein)}
          <div class="grow"><b>${esc(r.title)}</b><div class="small">${starsText(r.avg_rating)}</div></div></div>`).join("")
        || '<p class="muted">Nichts gefunden.</p>';
      $$(".pick-item", card).forEach(p => p.onclick = () => { closeModal(); onPick(Number(p.dataset.id)); });
    };
    let t; $("#pq").oninput = () => { clearTimeout(t); t = setTimeout(load, 200); };
    load();
  });
}

async function rulesModal() {
  const r = await api("/api/plan-rules");
  const n = (k, label, max = 7) => `<div><label>${label}</label><input type="number" min="0" max="${max}" name="${k}" value="${r[k]}"></div>`;
  openModal(`
    <h2 style="margin-top:0">⚖️ Regeln für „ausgewogen“</h2>
    <form id="rulesForm">
      <div class="field-row">
        ${n("max_red_meat", "Max. rotes Fleisch / Woche")}
        ${n("min_fish", "Min. Fisch / Woche")}
        ${n("min_veggie", "Min. vegetarisch / Woche")}
        ${n("max_same_carb", "Max. gleiche Beilage")}
        ${n("repeat_weeks", "Wiederholung frühestens nach (Wochen)", 12)}
        ${n("servings", "Standard-Portionen", 20)}
      </div>
      <label class="row" style="color:var(--text)"><input type="checkbox" name="quick_weekdays" style="width:auto" ${r.quick_weekdays ? "checked" : ""}>
        Unter der Woche schnelle Gerichte bevorzugen (bis <input type="number" name="quick_minutes" value="${r.quick_minutes}" style="width:70px;padding:4px"> min)</label>
      <label>Immer im Vorrat (kommt nicht auf die Einkaufsliste)</label>
      <input name="pantry" value="${esc(r.pantry)}">
      <p class="small muted">Gut bewertete Rezepte kommen öfter dran, 1-Stern-Rezepte praktisch nie, unbewertete werden zum Ausprobieren eingestreut.</p>
      <div class="row"><button type="button" onclick="closeModal()">Abbrechen</button><button class="primary grow">Speichern</button></div>
    </form>`, card => {
    $("#rulesForm", card).onsubmit = async e => {
      e.preventDefault();
      const f = new FormData(e.target);
      const body = { quick_weekdays: !!f.get("quick_weekdays"), pantry: f.get("pantry") };
      ["max_red_meat", "min_fish", "min_veggie", "max_same_carb", "repeat_weeks", "servings", "quick_minutes"].forEach(k => body[k] = Number(f.get(k)));
      await api("/api/plan-rules", { method: "PUT", body });
      closeModal(); toast("Regeln gespeichert");
    };
  });
}

// ------------------------------------------------------------------ Einkaufsliste
async function viewShopping() {
  setTitle("Einkaufsliste", { actions: `<button class="icon-btn" id="shopMenu" title="Aufräumen">🧹</button>` });
  app.innerHTML = `
    <form id="addForm" class="row" style="margin-bottom:8px">
      <input id="newItem" class="grow" placeholder="Hinzufügen, z. B. 2 l Milch" autocomplete="off">
      <button class="primary">+</button>
    </form>
    <div id="haLine" class="small muted" style="margin-bottom:4px"></div>
    <div id="recipeFilter"></div>
    <div id="shopList"></div>`;
  let items = [], recipes = [];
  api("/api/ha").then(st => {
    if (st.enabled && st.entity && $("#haLine"))
      $("#haLine").innerHTML = st.last_error ? `⚠️ Alexa-Abgleich: ${esc(st.last_error)}` : "🔊 Mit Alexa verbunden";
    if (st.enabled && st.entity) api("/api/ha/sync", { method: "POST" }).then(() => load()).catch(() => {});
  }).catch(() => {});
  const draw = () => {
    const list = $("#shopList"); if (!list) return;
    if (!items.length) {
      list.innerHTML = `<div class="empty">Die Liste ist leer.<br><br>Im <a href="#/plan">Wochenplan</a> auf „🛒 Einkaufsliste“ tippen, um sie automatisch zu füllen.</div>`;
      return;
    }
    let html = "", lastAisle = null;
    const open = items.filter(i => !i.checked), done = items.filter(i => i.checked);
    for (const i of open) {
      if (i.aisle !== lastAisle) { html += `<div class="aisle-title">${esc(i.aisle)}</div>`; lastAisle = i.aisle; }
      html += itemHtml(i);
    }
    if (done.length) html += `<div class="aisle-title" style="color:var(--muted)">Erledigt (${done.length})</div>` + done.map(itemHtml).join("");
    list.innerHTML = html + `<p class="small muted" style="text-align:center">${open.length} offen</p>`;
    $$(".shop-item", list).forEach(el => {
      const id = Number(el.dataset.id);
      el.onclick = async e => {
        if (e.target.closest(".del")) {
          items = items.filter(x => x.id !== id); draw();
          return api(`/api/shopping/${id}`, { method: "DELETE" });
        }
        const it = items.find(x => x.id === id); it.checked = it.checked ? 0 : 1; draw();
        api(`/api/shopping/${id}`, { method: "PATCH", body: { checked: !!it.checked } }).catch(err => toast(err.message, true));
      };
    });
  };
  const itemHtml = i => `
    <div class="shop-item ${i.checked ? "checked" : ""}" data-id="${i.id}">
      <input type="checkbox" ${i.checked ? "checked" : ""} tabindex="-1">
      <div class="grow"><span class="amt">${esc(i.display_amount)}</span>${esc(i.display_name || i.name)}
        ${i.detail ? `<div class="small muted">${esc(i.detail)}</div>` : ""}</div>
      <button class="del" title="Entfernen">✕</button>
    </div>`;
  const drawFilter = () => {
    const box = $("#recipeFilter"); if (!box) return;
    if (recipes.length < 2) { box.innerHTML = ""; return; }
    const off = recipes.filter(r => r.excluded).length;
    box.innerHTML = `
      <div class="small muted" style="margin:4px 0 6px">Einkaufen für${off ? ` · ${off} ausgeblendet` : ""}</div>
      <div class="recipe-filter">${recipes.map(r => {
        const wd = WEEKDAYS[(new Date(r.day + "T12:00:00").getDay() + 6) % 7];
        return `<button class="${r.excluded ? "" : "on"}" data-day="${r.day}" title="${esc(r.title)}">
          <b>${wd}</b><span>${esc(r.title)}</span></button>`;
      }).join("")}</div>`;
    $$(".recipe-filter button", box).forEach(b => b.onclick = async () => {
      const r = recipes.find(x => x.day === b.dataset.day); r.excluded = !r.excluded; drawFilter();
      try {
        recipes = await api("/api/shopping/exclude", { method: "PUT", body: { days: recipes.filter(x => x.excluded).map(x => x.day) } });
        items = await api("/api/shopping"); drawFilter(); draw();
      } catch (e) { toast(e.message, true); }
    });
  };
  const load = async () => {
    [items, recipes] = await Promise.all([api("/api/shopping"), api("/api/shopping/recipes")]);
    drawFilter(); draw();
  };
  $("#addForm").onsubmit = async e => {
    e.preventDefault();
    const v = $("#newItem").value.trim(); if (!v) return;
    items = await api("/api/shopping", { method: "POST", body: { name: v } });
    $("#newItem").value = ""; draw();
  };
  $("#shopMenu").onclick = () => openModal(`
    <h2 style="margin-top:0">Liste aufräumen</h2>
    <div style="display:flex;flex-direction:column;gap:8px">
      <button id="clrChecked">Erledigte entfernen</button>
      <button class="danger" id="clrAll">Ganze Liste leeren</button>
      <button onclick="closeModal()">Abbrechen</button>
    </div>`, card => {
    $("#clrChecked", card).onclick = async () => { items = await api("/api/shopping/clear?only_checked=true", { method: "POST" }); closeModal(); draw(); };
    $("#clrAll", card).onclick = async () => {
      if (!confirm("Wirklich alles löschen?")) return;
      items = await api("/api/shopping/clear?only_checked=false", { method: "POST" }); closeModal(); draw();
    };
  });
  await load();
  // Abgleich, damit zwei Leute gleichzeitig einkaufen können
  const timer = setInterval(() => { if (!document.hidden && $("#modal").classList.contains("hidden")) load().catch(() => {}); }, 8000);
  currentCleanup = () => clearInterval(timer);
}

// ------------------------------------------------------------------ Einstellungen
async function viewSettings() {
  setTitle("Mehr");
  const users = await api("/api/users");
  const isAdmin = state.user.is_admin;
  app.innerHTML = `
    <div class="card">
      <div class="row"><div class="grow">Angemeldet als <b>${esc(state.user.username)}</b>${isAdmin ? ' <span class="chip">Admin</span>' : ""}</div>
      <button id="logout">Abmelden</button></div>
    </div>
    <div class="card">
      <h2 style="margin-top:0">Passwort ändern</h2>
      <form id="pwForm">
        <input type="password" name="old" placeholder="Altes Passwort" required autocomplete="current-password">
        <input type="password" name="new" placeholder="Neues Passwort (min. 8 Zeichen)" required minlength="8" style="margin-top:8px" autocomplete="new-password">
        <button style="margin-top:8px">Ändern</button>
      </form>
    </div>
    <div class="card">
      <h2 style="margin-top:0">Benutzer</h2>
      ${users.map(u => `<div class="row" style="padding:6px 0;border-bottom:1px solid var(--line)">
        <div class="grow">${esc(u.username)} ${u.is_admin ? '<span class="chip">Admin</span>' : ""}</div>
        ${isAdmin && u.id !== state.user.id ? `<button class="danger small" data-del="${u.id}">Löschen</button>` : ""}</div>`).join("")}
      ${isAdmin ? `<form id="userForm" style="margin-top:10px">
        <div class="field-row"><input name="username" placeholder="Name" required><input name="password" type="password" placeholder="Passwort (min. 8 Zeichen)" required minlength="8"></div>
        <button style="margin-top:8px">+ Benutzer anlegen</button></form>` : ""}
    </div>
    <div class="card" id="haCard"></div>
    <div class="card">
      <h2 style="margin-top:0">KI-Import</h2>
      <p>${state.aiEnabled ? `✅ Aktiv (Modell: <code>${esc(state.aiModel)}</code>)` : "❌ Nicht eingerichtet. Setze die Variable <code>ANTHROPIC_API_KEY</code> im Docker-Container."}</p>
      <p class="small muted">Die KI wird nur beim Importieren eines Rezepts benutzt. Wochenplan und Einkaufsliste funktionieren komplett ohne KI.</p>
    </div>
    <div class="card small muted">
      Tipp: Im Browser „Zum Startbildschirm hinzufügen“, dann verhält sich das Kochbuch wie eine App.
      Auf Android kannst du danach Rezeptseiten direkt über „Teilen → Kochbuch“ importieren.
    </div>`;
  renderHaCard($("#haCard"), isAdmin);
  $("#logout").onclick = async () => { await api("/api/logout", { method: "POST" }); state.user = null; renderLogin(false); };
  $("#pwForm").onsubmit = async e => {
    e.preventDefault(); const f = new FormData(e.target);
    try { await api("/api/me/password", { method: "POST", body: { old_password: f.get("old"), new_password: f.get("new") } }); toast("Passwort geändert"); e.target.reset(); }
    catch (err) { toast(err.message, true); }
  };
  $("#userForm")?.addEventListener("submit", async e => {
    e.preventDefault(); const f = new FormData(e.target);
    try { await api("/api/users", { method: "POST", body: { username: f.get("username"), password: f.get("password") } }); toast("Benutzer angelegt"); viewSettings(); }
    catch (err) { toast(err.message, true); }
  });
  $$("[data-del]").forEach(b => b.onclick = async () => {
    if (!confirm("Benutzer wirklich löschen? Seine Bewertungen werden ebenfalls gelöscht.")) return;
    await api(`/api/users/${b.dataset.del}`, { method: "DELETE" }); viewSettings();
  });
}

// ------------------------------------------------------------------ Home Assistant / Alexa
async function renderHaCard(card, isAdmin) {
  const st = await api("/api/ha");
  const statusLine = st.enabled && st.entity
    ? (st.last_error ? `⚠️ ${esc(st.last_error)}` : `✅ Verbunden mit <code>${esc(st.entity)}</code>${st.last_sync ? ` · letzter Abgleich ${esc(st.last_sync)}` : ""}`)
    : "Nicht verbunden";
  if (!isAdmin) {
    card.innerHTML = `<h2 style="margin-top:0">🔊 Alexa-Einkaufsliste</h2><p>${statusLine}</p><p class="small muted">Einrichten kann nur ein Admin.</p>`;
    return;
  }
  card.innerHTML = `
    <h2 style="margin-top:0">🔊 Alexa-Einkaufsliste (über Home Assistant)</h2>
    <p class="small">${statusLine}</p>
    <details ${st.enabled ? "" : "open"}>
      <summary class="muted small">Einstellungen</summary>
      <form id="haForm">
        <label>Adresse von Home Assistant</label>
        <input name="url" placeholder="http://192.168.1.10:8123" value="${esc(st.url)}">
        <label>Langlebiger Zugriffstoken ${st.has_token ? '<span class="chip">gespeichert</span>' : ""}</label>
        <input name="token" type="password" placeholder="${st.has_token ? "leer lassen = behalten" : "Token einfügen"}" autocomplete="off">
        <p class="small muted" style="margin:4px 0 0">In Home Assistant: Profil (unten links) → Sicherheit → Langlebige Zugriffstoken → Token erstellen.</p>
        <div class="row" style="margin-top:10px"><button type="button" id="haLoad">Verbindung testen &amp; Listen laden</button></div>
        <label>Liste</label>
        <select name="entity" id="haEntity">${st.entity ? `<option value="${esc(st.entity)}">${esc(st.entity)}</option>` : '<option value="">– erst Listen laden –</option>'}</select>
        <label class="row" style="color:var(--text)"><input type="checkbox" name="push_plan_items" style="width:auto" ${st.push_plan_items ? "checked" : ""}> Zutaten aus dem Wochenplan auch an Alexa senden</label>
        <label class="row" style="color:var(--text)"><input type="checkbox" name="enabled" style="width:auto" ${st.enabled ? "checked" : ""}> Abgleich aktiv</label>
        <div class="row" style="margin-top:10px">
          <button class="primary grow">Speichern</button>
          ${st.enabled ? '<button type="button" id="haSync">🔄 Jetzt abgleichen</button>' : ""}
        </div>
      </form>
    </details>`;
  const form = $("#haForm", card);
  const values = () => {
    const f = new FormData(form);
    return { url: f.get("url"), token: f.get("token") || null, entity: f.get("entity") || "",
             enabled: !!f.get("enabled"), push_plan_items: !!f.get("push_plan_items") };
  };
  $("#haLoad", card).onclick = async () => {
    const btn = $("#haLoad", card); btn.disabled = true; btn.innerHTML = '<span class="spinner"></span> Verbinde …';
    try {
      const list = await api("/api/ha/entities", { method: "POST", body: values() });
      if (!list.length) toast("Keine To-do-Listen in Home Assistant gefunden", true);
      const sel = $("#haEntity", card), cur = sel.value;
      // Alexa-Listen nach oben, Einkaufslisten bevorzugt vorauswählen
      list.sort((a, b) => (/alexa|einkauf|shopping/i.test(b.entity_id + b.name) ? 1 : 0) - (/alexa|einkauf|shopping/i.test(a.entity_id + a.name) ? 1 : 0));
      sel.innerHTML = list.map(e => `<option value="${esc(e.entity_id)}">${esc(e.name)} (${esc(e.entity_id)})</option>`).join("");
      if (cur && list.some(e => e.entity_id === cur)) sel.value = cur;
      toast(`Verbunden: ${list.length} Liste${list.length === 1 ? "" : "n"} gefunden`);
    } catch (e) { toast(e.message, true); }
    finally { btn.disabled = false; btn.textContent = "Verbindung testen & Listen laden"; }
  };
  form.onsubmit = async e => {
    e.preventDefault();
    const v = values();
    if (v.enabled && !v.entity) return toast("Bitte zuerst eine Liste auswählen", true);
    try { await api("/api/ha", { method: "PUT", body: v }); toast("Gespeichert"); setTimeout(() => renderHaCard(card, isAdmin), 2500); }
    catch (err) { toast(err.message, true); }
  };
  $("#haSync", card)?.addEventListener("click", async () => {
    try {
      const r = await api("/api/ha/sync", { method: "POST" });
      const st = r.stats || {};
      toast(st.skipped ? "Abgleich ist nicht aktiv" : `Abgeglichen: ${st.added_local || 0} neu von Alexa, ${st.added_remote || 0} an Alexa gesendet`);
      renderHaCard(card, isAdmin);
    } catch (err) { toast(err.message, true); }
  });
}

boot().catch(e => { app.innerHTML = `<div class="empty">Server nicht erreichbar: ${esc(e.message)}</div>`; });
