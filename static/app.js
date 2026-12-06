"use strict";
// Сборщик правок — одностраничный интерфейс (vanilla JS).

const $ = (s, el = document) => el.querySelector(s);
const $$ = (s, el = document) => [...el.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const TYPE_LABEL = {
  enum: "Списковое значение", numeric: "Числовое значение", unit: "Единицы измерения", date_term: "Даты и сроки", terminology: "Терминология",
  revision: "Ссылка на редакцию", modality: "Логика требований", internal: "Внутреннее противоречие",
  revision_superseded: "Смена редакции (значение)", supersession: "Отмена / дополнение документа",
};
const SEV_LABEL = { critical: "критическая", high: "высокая", medium: "средняя", low: "низкая", info: "инфо" };
const SEV_ICON = { critical: "▲", high: "▲", medium: "●", low: "○", info: "i" };
const STATUS_LABEL = { open: "открыта", accepted: "принята", edited: "изменена", rejected: "отклонена", expert: "у эксперта", info: "информационная" };


const state = { status: null, indicators: [], conflicts: [], currentInd: null, groupFilter: "", docs: [] };
const modeLabel = (backend, model) => ({
  rules: "Без ИИ — правила", openai_compat: `С ИИ — ${model || "Qwen"}`
}[backend] || backend || "—");
const recheckLabel = (v) => modeLabel(v.backend) + (v.requested_backend && v.requested_backend !== v.backend
  ? ` (выбран ${modeLabel(v.requested_backend)})` : "");

async function api(path, opts = {}) {
  const r = await fetch(path, { headers: { "Content-Type": "application/json" }, ...opts });
  const ct = r.headers.get("content-type") || "";
  const body = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(Array.isArray(body.detail) ? body.detail.map(x => x.msg).join("; ") : body.detail || body || r.statusText);
  return body;
}
function toast(msg, ms = 3200) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), ms);
}
const badge = (cls, txt) => `<span class="badge ${cls}">${esc(txt)}</span>`;
const sevBadge = (s) => s ? badge("sev-" + s, `${SEV_ICON[s]} ${SEV_LABEL[s]}`) : "";
const stBadge = (s) => badge("st-" + s, STATUS_LABEL[s] || s);

// ---------------------------------------------------------------- вкладки
$$("#tabs button").forEach((b) => b.addEventListener("click", () => showTab(b.dataset.tab)));
$("#brandHome").addEventListener("click", (event) => {
  if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  showTab("docs");
  $("#main").focus({preventScroll: true});
  window.scrollTo(0, 0);
});
function showTab(name, viewerTarget = []) {
  if (!$("#tab-" + name)) return;
  updateOntologyBack(name);
  if (location.hash.replace("#", "") !== name) history.replaceState(null, "", "#" + name);
  $$("#tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === name));
  $$(".tab").forEach((t) => t.classList.toggle("active", t.id === "tab-" + name));
  return ({ catalog: loadCatalog, collisions: loadCollisions, dashboard: loadDashboard, journal: loadJournal,
     sessions: loadSessions, quality: loadQuality, viewer: () => loadViewer(...viewerTarget), docs: loadDocs })[name]?.();
}

// ---------------------------------------------------------------- 1. документы
async function loadStatus() {
  const s = await api("/api/status");
  state.status = s;
  const cs = $("#corpusSel"); const prev = cs.value;
  const entries = Object.entries(s.corpora);
  const counts = new Map();
  for (const [id, info] of entries) {
    const name = info.name || id;
    counts.set(name, (counts.get(name) || 0) + 1);
  }
  cs.innerHTML = entries.map(([id, info]) => {
    const name = info.name || id;
    const suffix = counts.get(name) > 1 ? ` · #${id.split("-").at(-1)}` : "";
    return `<option value="${esc(id)}">${esc(name + suffix)} — ${info.files.length} файл(ов)</option>`;
  }).join("");
  if (prev && s.corpora[prev]) cs.value = prev;
  else if (s.last_run?.corpus && s.corpora[s.last_run.corpus]) cs.value = s.last_run.corpus;
  updatePrivacyDemoHint();
  const bs = $("#backendSel");
  const previousBackend = bs.value;
  const aiAvailable = s.backends.openai_compat;
  const model = s.configured_model || "Qwen";
  bs.innerHTML = `<option value="rules">Без ИИ — правила</option>
    <option value="openai_compat" ${aiAvailable ? "" : "disabled"}>С ИИ — ${esc(model)}${aiAvailable ? "" : " (не настроен)"}</option>`;
  const selectedBackend = previousBackend || s.last_run?.backend || s.default_backend;
  bs.value = selectedBackend === "openai_compat" && aiAvailable ? selectedBackend : "rules";
  const backendHint = $("#backendHint");
  $("#backendHelp").hidden = aiAvailable;
  backendHint.textContent = aiAvailable ? "" : "Для режима с ИИ запустите сервер с настройками модели из .env.";
  if (!$("#analysisDate").value) $("#analysisDate").value = s.last_run?.analysis_date || s.today;
  renderRunInfo(s.last_run);
  updateOntologyBack(location.hash.replace("#", "") || "docs");
}
function renderRunInfo(r) {
  const name = r?.corpus_name || r?.corpus;
  $("#documentsHeading").textContent = "Документы последнего анализа" + (name ? ` — ${name}` : "");
  $("#runInfo").innerHTML = r
    ? `<b>${esc(name || "Загруженные документы")}</b> · ${esc(modeLabel(r.backend, r.model))}<details><summary>Сведения о запуске</summary>${esc(r.ts || "")} · ${r.n_docs} документов · ${r.n_indicators} показателей · ${r.n_conflicts} находок · ${r.duration_s} с</details>`
    : "Анализ ещё не запускался";
  $("#analyzedCorpus").textContent = r ? `${modeLabel(r.backend, r.model)} · дата анализа ${r.analysis_date}` : "Комплект ещё не проверен";
}
async function loadDocs() {
  let docs = [];
  try { docs = await api("/api/documents"); } catch (e) { /* пусто */ }
  state.docs = docs;
  $("#docsTbl").innerHTML = docs.length ? `<tr><th>ID</th><th>Документ</th><th>Тип</th><th class="num">Уровень</th><th>Редакция</th><th>Статус</th><th class="num">Утверждений</th><th class="num">Коллизий</th><th>Источник</th><th>Исправленная копия</th></tr>` +
    docs.map((d) => `<tr class="click" data-doc="${esc(d.doc_id)}"><td>${esc(d.doc_id)}</td><td><b>${esc(d.title)}</b><div class="muted small">${esc(d.filename)}</div>${d.warning ? `<div class="small">${badge("st-expert", d.needs_manual_review ? "ручная проверка" : "язык: " + esc(d.language))} ${esc(d.warning)}</div>` : ""}</td>
      <td>${esc(d.doc_type_label)}</td><td class="num">${d.priority_level}</td><td>${esc(d.doc_code)} ред. ${esc(d.revision)}<div class="muted small">${esc(d.version_date)}</div></td>
      <td>${d.in_force ? badge("st-accepted", "действует") : badge("st-open", "не действует") + `<div class="muted small">${esc(d.force_note)}</div>`}</td>
      <td class="num">${d.n_claims}</td><td class="num">${d.n_conflicts}</td>
      <td class="small">${esc(d.source_url || "—")}${d.retrieved ? `<div class="muted">получено ${esc(d.retrieved)}</div>` : ""}${d.created_for_testing ? `<div class="muted">created_for_testing: true</div>` : ""}</td>
      <td>${d.copy ? copyLinks(d.copy, true) + manualInstructions(d.copy) : ""}
        ${d.can_apply ? `<div><button data-apply-doc="${esc(d.doc_id)}">${d.copy ? "Записать новую версию" : "Внести принятые правки в копию"}</button></div>` : d.copy ? "" : "—"}</td></tr>`).join("")
    : `<tr><td class="muted">Нет данных — запустите анализ.</td></tr>`;
  $$("#docsTbl tr.click").forEach((tr) => tr.addEventListener("click", (e) => {
    if (!e.target.closest("a, button, details")) showTab("viewer", [tr.dataset.doc]);
  }));
  $$("#docsTbl [data-apply-doc]").forEach(b => b.onclick = () => applyCopies(b.dataset.applyDoc));
  fillDocFilters(docs);
}
function fillDocFilters(docs) {
  const opts = docs.map((d) => `<option value="${esc(d.doc_id)}">${esc(d.doc_id)} — ${esc(d.title.slice(0, 60))}</option>`).join("");
  const fd = $("#fDoc"); const v = fd.value; fd.innerHTML = `<option value="">Все документы</option>` + opts; fd.value = v;
  const vd = $("#viewerDoc"); const v2 = vd.value; vd.innerHTML = opts; if (v2) vd.value = v2;
}
$("#runBtn").addEventListener("click", async () => {
  const btn = $("#runBtn"); btn.disabled = true;
  const backend = $("#backendSel").value;
  $("#runMsg").textContent = backend === "openai_compat" ? "Идёт анализ с ИИ…" : "Идёт анализ по правилам…";
  try {
    const r = await api("/api/analyze", { method: "POST", body: JSON.stringify({ corpus: $("#corpusSel").value, backend, analysis_date: $("#analysisDate").value, reference: $("#referenceFile").value.trim() ? {filename: $("#referenceFile").value.trim(), clause: $("#referenceClause").value.trim(), confirmed: $("#referenceConfirmed").checked} : null }) });
    const workflow = r.run.workflow || {};
    const errs = workflow.errors || [];
    const complete = workflow.complete;
    const manual = workflow.manual_review || [];
    const tableReview = manual.filter(item => item.scope === "table");
    const manualOnly = !complete && manual.length && !errs.length && !workflow.dropped
      && !workflow.unreadable_files && !workflow.provider_stopped;
    const heading = complete ? "Анализ завершён" : manualOnly ? "Автоматический анализ закончен. Нужна ручная сверка" : "Анализ неполный";
    $("#runMsg").innerHTML = `<strong>${heading}</strong><div>${r.run.n_docs} документов · ${r.run.n_indicators} показателей · ${r.run.n_conflicts} находок</div>` +
      (r.run.workflow?.unreadable_files
        ? `<br><span class="bad-ic">Пропущено нечитаемых файлов: ${r.run.workflow.unreadable_files}. Результаты остальных файлов сохранены по правилам.</span>`
        : errs.length ? `<br><span class="bad-ic">Ошибки этапов ИИ: ${errs.length}. Результаты правил сохранены.</span>` : "");
    if (r.run.workflow?.mode?.startsWith("llm_")) {
      const {transport, provider_stopped: stopped, dropped, normalization_skipped_groups: separated} = r.run.workflow;
      if (dropped) $("#runMsg").innerHTML += `<p class="muted">Отклонено записей ИИ при проверке: ${dropped}. Результаты правил сохранены.</p>`;
      if (separated) $("#runMsg").innerHTML += `<p class="muted">Группы с разными типами значений оставлены раздельно: ${separated}.</p>`;
      if (transport || stopped || errs.length) {
        const failures = transport?.requests.filter(item => item.status !== 200) || [];
        const reasons = failures.map(item => `${item.status ? "HTTP " + item.status : "Сбой соединения"} · ${item.duration_s} с${item.retry_after_s ? ` · повтор через ${Math.ceil(item.retry_after_s)} с` : ""}`);
        const tokens = transport?.responses_with_usage ? `Вход: ${transport.input_tokens}; выход: ${transport.output_tokens} токенов по данным провайдера.` : "Провайдер не отчитался о токенах.";
        const candidates = r.run.workflow.candidate_count;
        const candidatesInfo = candidates == null ? "" : `<p>Кандидатов на разбор ИИ после правил: ${candidates}.</p>`;
        $("#runMsg").innerHTML += `<details><summary>Диагностика ИИ</summary>${candidatesInfo}<p>HTTP-запросов: ${transport?.requests?.length || 0} · ответов из кэша: ${transport?.cache_hits || 0}.</p><p>${esc(tokens)}</p>${reasons.length ? `<p>${esc(reasons.join(", "))}</p>` : ""}${errs.map(e => `<p>${esc(e.error)}</p>`).join("")}</details>`;
      }
    }
    const coverage = r.run.workflow?.coverage;
    if (tableReview.length) {
      $("#runMsg").innerHTML += `<details open><summary>Таблицы для ручной сверки</summary>
        <ul>${tableReview.map(item => `<li>${esc(item.filename)} · ${esc(item.location)}</li>`).join("")}</ul>
        <p>${esc(tableReview[0].reason)}</p></details>`;
    }
    if (coverage?.needs_review) {
      $("#runMsg").innerHTML += `<details open><summary>Есть места для ручной сверки</summary>
        <p>Величины без подтверждённого показателя: ${coverage.unparsed_values.length}. Несопоставленные объекты: ${coverage.unmatched_objects.length}.</p>
        <p>Откройте «Сверка и итог»: там указаны документы, цитаты и причины. Эти места не засчитаны как полностью проверенные.</p></details>`;
    }
    const privacyCounts = Object.entries(r.run.privacy?.counts || {});
    if (privacyCounts.length) {
      const labels = {EMAIL: "Почта", PHONE: "Телефон", PERSON: "ФИО", PASSPORT: "Паспорт", SNILS: "СНИЛС", INN: "ИНН"};
      $("#runMsg").innerHTML += `<details class="privacy-result" ${r.run.corpus === "privacy-demo" ? "open" : ""}><summary>Персональные данные обезличены</summary><ul>${privacyCounts.map(([kind, count]) => `<li>${esc(labels[kind.toUpperCase()] || kind)} · ${esc(count)}</li>`).join("")}</ul><a href="/api/export/json">Скачать обезличенный JSON</a></details>`;
    }
    await loadStatus(); await loadDocs();
    state.currentInd = null; state.reviewDoc = null;
    toast(heading);
  } catch (e) { $("#runMsg").textContent = "Ошибка: " + e.message; }
  btn.disabled = false;
});
function updatePrivacyDemoHint() {
  $("#privacyDemoHint").hidden = $("#corpusSel").value !== "privacy-demo";
}
$("#corpusSel").addEventListener("change", updatePrivacyDemoHint);
const dz = $("#dropzone");
let pendingFiles = [];
["dragenter", "dragover"].forEach((e) => dz.addEventListener(e, (ev) => { ev.preventDefault(); dz.classList.add("over"); }));
["dragleave", "drop"].forEach((e) => dz.addEventListener(e, () => dz.classList.remove("over")));
dz.addEventListener("drop", (ev) => { ev.preventDefault(); selectFiles(ev.dataTransfer.files); });
$("#fileInput").addEventListener("change", (ev) => selectFiles(ev.target.files));
function selectFiles(files) {
  if ($("#fileInput").disabled) return;
  pendingFiles = [...files];
  $("#uploadBtn").disabled = pendingFiles.length === 0;
  $("#uploadMsg").textContent = pendingFiles.length ? `Выбрано файлов: ${pendingFiles.length}` : "";
}
$("#uploadForm").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (!pendingFiles.length || $("#fileInput").disabled) return;
  const fd = new FormData();
  pendingFiles.forEach(f => fd.append("files", f));
  fd.append("name", $("#corpusName").value);
  const fileInput = $("#fileInput"), nameInput = $("#corpusName"), button = $("#uploadBtn");
  fileInput.disabled = nameInput.disabled = button.disabled = true;
  $("#uploadMsg").textContent = "Загрузка…";
  try {
    const j = await api("/api/upload", { method: "POST", headers: {}, body: fd });
    pendingFiles = [];
    fileInput.value = nameInput.value = "";
    await loadStatus(); $("#corpusSel").value = j.corpus; updatePrivacyDemoHint();
    $("#uploadMsg").textContent = `Комплект «${j.corpus_name}» загружен. Файлов: ${j.files.length}.`;
  } catch (e) { $("#uploadMsg").textContent = "Ошибка: " + e.message; }
  finally {
    fileInput.disabled = nameInput.disabled = false;
    button.disabled = pendingFiles.length === 0;
  }
});

// ---------------------------------------------------------------- 2. каталог
async function loadCatalog() {
  state.indicators = await api("/api/indicators");
  const groups = [...new Set(state.indicators.map((i) => i.group))].sort();
  $("#groupChips").innerHTML = [`<span class="chip ${state.groupFilter ? "" : "active"}" data-g="">Все группы (${state.indicators.length})</span>`]
    .concat(groups.map((g) => `<span class="chip ${state.groupFilter === g ? "active" : ""}" data-g="${esc(g)}">${esc(g)} (${state.indicators.filter((i) => i.group === g).length})</span>`)).join("");
  $$("#groupChips .chip").forEach((c) => c.addEventListener("click", () => { state.groupFilter = c.dataset.g; loadCatalog(); }));
  await loadOntology();
  renderCatalog();
}
function renderCatalog() {
  const q = ($("#catSearch").value || "").toLowerCase();
  const rows = state.indicators.filter((i) => (!state.groupFilter || i.group === state.groupFilter) &&
    (!q || [i.name, ...(i.aliases || []), i.docs.join(" "), i.indicator_id].join(" ").toLowerCase().includes(q)));
  $("#catTbl").innerHTML = `<tr><th>ID</th><th>Показатель (каноническое имя)</th><th>Синонимы / формулировки</th><th>Группа</th><th>Ед. / размерность</th><th>Тип значения</th><th>Документы</th><th class="num">Упом.</th><th class="num">Коллизий</th><th class="num">Ранг</th></tr>` +
    rows.map((i) => `<tr class="click" data-ind="${esc(i.indicator_id)}"><td>${esc(i.indicator_id)}</td><td><b>${esc(i.name)}</b><div class="muted small">объект: ${esc(i.entity || "—")} · параметр: ${esc(i.attribute)}</div></td>
      <td class="small">${(i.aliases || []).map(esc).join("<br>") || "—"}</td><td>${esc(i.group)}</td>
      <td>${esc(i.unit || "—")}<div class="muted small">${esc(i.dim_label)}</div></td><td>${esc(i.value_type)}${i.enum_values?.length ? `<div class="muted small">${i.enum_values.map(esc).join(" / ")}</div>` : ""}</td>
      <td class="small">${i.docs.map(esc).join(", ")}</td><td class="num">${i.n_mentions}</td>
      <td class="num">${i.n_conflicts ? `<b>${i.n_conflicts}</b> ${sevBadge(i.max_severity)}` : (i.n_info ? `<span class="muted">${i.n_info} инфо</span>` : "0")}</td><td class="num">${i.rank}</td></tr>`).join("");
  $$("#catTbl tr.click").forEach((tr) => tr.addEventListener("click", () => openIndicator(tr.dataset.ind)));
  renderOntology();
}
$("#catSearch").addEventListener("input", renderCatalog);

// ---------------------------------------------------------------- 3. коллизии
function initFilters() {
  $("#fType").innerHTML = `<option value="">Все типы</option>` + Object.entries(TYPE_LABEL).map(([k, v]) => `<option value="${k}">${v}</option>`).join("");
  $("#fSev").innerHTML = `<option value="">Любая критичность</option>` + Object.entries(SEV_LABEL).map(([k, v]) => `<option value="${k}">${v}</option>`).join("");
  $("#fStatus").innerHTML = `<option value="">Любой статус</option>` + Object.entries(STATUS_LABEL).map(([k, v]) => `<option value="${k}">${v}</option>`).join("");
  ["#fType", "#fSev", "#fStatus", "#fSource", "#fOnlyOpen"].forEach(s => $(s).addEventListener("change", loadCollisions));
  $("#fDoc").addEventListener("change", () => { state.reviewDoc = null; loadCollisions(); });
}
async function loadCollisions() {
  const [inds, confs] = await Promise.all([api("/api/indicators"), api("/api/conflicts")]);
  state.indicators = inds; state.conflicts = confs;
  loadFileReview().catch(e => toast(e.message));
  const f = { type: $("#fType").value, sev: $("#fSev").value, st: $("#fStatus").value,
    doc: state.reviewDoc || $("#fDoc").value, src: $("#fSource").value, open: $("#fOnlyOpen").checked };
  const match = (c) => (!f.type || c.type === f.type) && (!f.sev || c.severity === f.sev) && (!f.st || c.status === f.st) &&
    (!f.doc || c.doc_a === f.doc || c.doc_b === f.doc) && (!f.src || (c.source || "rules") === f.src) && (!f.open || ["open", "expert"].includes(c.status));
  const byInd = {};
  confs.filter(match).forEach((c) => (byInd[c.indicator_id] ||= []).push(c));
  state.reviewCards = confs.filter(match).map(c => c.conflict_id);
  const list = inds.filter((i) => byInd[i.indicator_id]).sort((a, b) => a.rank - b.rank);
  const maxScore = Math.max(1, ...list.map((i) => i.score));
  $("#rankList").innerHTML = `<div class="muted small ui-help-row ui-rank-summary">
      <button class="ui-help" type="button" aria-label="Справка о ранжировании" aria-describedby="rankHelpText">?</button>
      <span id="rankHelpText" hidden>Ранжировано по значимости: критичность × число коллизий × разрыв уровней иерархии × важность группы.</span>
      <span>Показано ${list.length} из ${inds.length} показателей.</span>
    </div>` +
    (list.map((i) => {
      const cs = byInd[i.indicator_id];
      const open = cs.filter((c) => ["open", "expert"].includes(c.status)).length;
      const maxSev = cs.map((c) => c.severity).sort((a, b) => sevRank(b) - sevRank(a))[0];
      return `<div class="rank-item ${state.currentInd === i.indicator_id ? "active" : ""}" data-ind="${esc(i.indicator_id)}">
        <div class="t">#${i.rank} · ${esc(i.name)}</div>
        <div class="m"><span>${esc(i.group)} · ${cs.every((c) => c.is_info) ? `${cs.length} инфо` : `${cs.filter((c) => !c.is_info).length} колл.`}</span> ${sevBadge(maxSev)}</div>
        <div class="ui-rank-status">${open ? badge("st-open", `открыто ${open}`) : cs.every((c) => c.is_info) ? badge("st-info", "к сведению") : badge("st-accepted", "карточки обработаны")}</div>
        <div class="scorebar" title="Значимость ${i.score}"><div style="width:${Math.max(3, 100 * i.score / maxScore)}%"></div></div></div>`;
    }).join("") || `<div class="empty muted" style="padding:20px">Нет коллизий по фильтру.</div>`);
  $$("#rankList .rank-item").forEach((el) => el.addEventListener("click", () => openIndicator(el.dataset.ind, false)));
  if (state.currentInd && inds.some((i) => i.indicator_id === state.currentInd)
      && (!state.reviewDoc || list.some(i => i.indicator_id === state.currentInd))) return renderIndicator(state.currentInd);
  else if (list.length) return renderIndicator(list[0].indicator_id);
  else $("#indDetail").innerHTML = `<div class="empty">Коллизий нет${inds.length ? "" : " — запустите анализ на вкладке «Документы»"}.</div>`;
}
const sevRank = (s) => ({ critical: 4, high: 3, medium: 2, low: 1, info: 0 }[s] ?? -1);

async function openIndicator(id, switchTab = true) {
  if (switchTab) {
    state.reviewDoc = null;
    $("#fDoc").value = "";
  }
  state.currentInd = id;
  if (switchTab) { showTab("collisions"); return; }
  $$("#rankList .rank-item").forEach((el) => el.classList.toggle("active", el.dataset.ind === id));
  renderIndicator(id);
}
function markQuote(c) {
  const q = c.quote || ""; const v = c.value_raw || "";
  const k = v ? q.indexOf(v) : -1;
  return k >= 0 ? esc(q.slice(0, k)) + "<mark>" + esc(v) + "</mark>" + esc(q.slice(k + v.length)) : esc(q);
}
function sideHtml(c, conf, label) {
  if (!c) return `<div class="side"><div class="src">${label}</div><span class="muted">—</span></div>`;
  const win = conf.winner_claim === c.claim_id;
  return `<div class="side ${win ? "win" : ""}">
    <div class="src">${label} · <b>${esc(c.doc_id)}</b> «${esc((c.doc_title || "").slice(0, 70))}» · ${esc(c.location)}<br>
      ${esc(c.doc_type_label || "")} · уровень ${c.priority_level ?? "—"} · ред. от ${esc(c.version_date || "—")}${c.doc_in_force === false ? " · " + badge("st-open", "не действует") : ""}
      ${win ? " · " + badge("st-accepted", "приоритетное значение") : ""}</div>
    <div class="quote">«${markQuote(c)}»</div>
    ${c.condition ? `<div class="cond">Условие применения: ${esc(c.condition)}</div>` : ""}
    <div class="small muted">Значение: <b>${esc(c.value_display || c.value_raw)}</b> · источник извлечения: ${esc(c.source)} · ${esc(c.claim_id)}</div>
    ${c.context && c.context !== c.quote ? `<details class="ctx"><summary>Контекст пункта</summary>${esc(c.context)}</details>` : ""}
    <a href="#" class="small" data-goto="${esc(c.doc_id)}" data-claim="${esc(c.claim_id)}">${c.source === "registry" ? "Открыть документ-основание" : "Показать в тексте документа"} →</a>
  </div>`;
}
function confHtml(c) {
  const decided = !["open", "info"].includes(c.status);
  const d = c.decision;
  const actionAttrs = (action, claim) => {
    const selected = d?.action === action && (action !== 'choose' || d.value === claim);
    return `aria-pressed="${selected}"${selected ? ` data-selected-action="${action}"` : ''}`;
  };
  const canAccept = !c.edit_block_reason && c.target_claim && c.proposed_value && c.status !== "info"
    && (!state.reviewDoc || [c.claim_a_obj, c.claim_b_obj].some(x => x?.claim_id === c.target_claim && x.doc_id === state.reviewDoc));
  const llmNote = c.needs_confirmation ? `<div class="small llm-note">${c.source === 'semantic-rule' ? esc(c.confirmation_reason) : `Находка вспомогательной проверки пары LLM. Правила эти места не связали; цитаты сверены с текстом, приоритет выбран правилом. Перед принятием подтвердите, что противоречие есть. Довод модели: ${esc(c.llm_reason || "")}`}</div>` : "";
  const a = c.claim_a_obj, b = c.claim_b_obj;
  // «выбрать значение X» правит другое утверждение — недоступно, если другое — запись реестра или его нет
  const other = (x) => (x === a ? b : a);
  const chooseBtns = c.status === "info" || c.edit_block_reason ? "" : [a, b].filter(x => x && other(x)
    && !["registry", "reference-bank"].includes(other(x).source) && (!state.reviewDoc || other(x).doc_id === state.reviewDoc)).map(x =>
    `<button data-act="choose" data-claim="${esc(x.claim_id)}" ${actionAttrs("choose", x.claim_id)}>Выбрать значение ${esc(x.doc_id)}</button>`).join("");
  return `<div class="conf ${decided ? "decided" : ""}" id="c-${esc(c.conflict_id)}">
    <div class="conf-h"><b>${esc(c.conflict_id)}</b> ${badge("type", TYPE_LABEL[c.type] || c.type)} ${sevBadge(c.severity)} ${stBadge(c.status)}
      <span class="muted">уверенность ${Math.round(c.confidence * 100)}%</span>${c.expert_required ? badge("st-expert", "требуется решение эксперта") : ""}${c.ocr_suspect ? " " + badge("st-open", "вероятно OCR / опечатка — сверить с оригиналом") : ""}${c.needs_confirmation ? " " + badge("llm-pair", c.source === 'semantic-rule' ? "Смысловое правило · подтвердить экспертом" : "LLM-пара · подтвердить экспертом") : ""}</div>
    ${(c.supporting_sources || []).map(s => `<details><summary>Документ-основание: ${esc(s.filename)}, ${esc(s.clause)}</summary><blockquote>${esc(s.quote)}</blockquote></details>`).join("")}
    ${(c.knowledge_sources || []).map(s => `<details><summary>Справочное основание: ${esc(s.file)}</summary><blockquote>${esc(s.quote)}</blockquote><p>${esc(s.source_url)} · получено ${esc(s.retrieved)}</p><p>${esc(s.limitation)}</p></details>`).join("")}
    ${llmNote}${c.edit_block_reason ? `<p role="status">${esc(c.edit_block_reason)}</p>` : ""}<div class="sides">${sideHtml(a, c, "A")}${sideHtml(b, c, "B")}</div>
    <div class="why"><b>Правило:</b> ${esc(c.rule_label)} <span class="muted">(${esc(c.rule_applied)})</span> — ${esc(c.explanation)}
      ${c.note ? `<div class="muted small">${esc(c.note)}</div>` : ""}
      <div class="prop"><b>Предложение:</b> ${esc(c.proposal)}</div>
      ${d ? `<div class="small" style="margin-top:6px">Решение: <b>${esc(d.action)}</b>${d.new_value ? ` → «${esc(d.new_value)}»` : ""}${d.comment ? ` · ${esc(d.comment)}` : ""} · ${esc(d.ts)}</div>` : ""}
    </div>
    ${passportHtml(c.passport)}
    ${c.status === "info" ? "" : `<div class="actions" data-cid="${esc(c.conflict_id)}">
      <button class="ok" data-act="accept" ${actionAttrs("accept")} ${canAccept ? "" : "disabled title='Нет автоматического предложения'"}>✓ ${c.needs_confirmation ? "Подтвердить и принять" : "Принять предложение"}</button>
      ${chooseBtns}
      <button data-act="edit" ${actionAttrs("edit")} ${c.edit_block_reason ? "disabled" : ""}>✎ Изменить</button>
      <button data-act="reject" ${actionAttrs("reject")}>✕ Отклонить (не коллизия)</button>
      <button data-act="expert" ${actionAttrs("expert")}>→ Эксперту</button>
      ${decided || d?.action === "reopen" ? `<button data-act="reopen" ${actionAttrs("reopen")}>↺ Вернуть в работу</button>` : ""}
    </div>`}
  </div>`;
}
let indicatorRequest = 0;
async function renderIndicator(id) {
  const request = ++indicatorRequest;
  state.currentInd = id;
  const r = await api("/api/indicators/" + encodeURIComponent(id));
  if (request !== indicatorRequest) return;
  const i = r.indicator;
  const noteLine = (n) => {
    const sources = n.passport.sources.map(s => `<div class="side"><a href="#" data-goto="${esc(s.doc_id)}"
      data-claim="${esc(s.claim_id)}">${esc(s.filename || s.doc_id)} · ${esc(s.location || s.clause)}</a>
      <div class="quote">«${esc(s.quote)}»</div>${s.modification ? `<div>Модификация ${esc(s.modification)}</div>` : ""}
      ${s.condition ? `<div class="cond">${esc(s.condition)}</div>` : ""}</div>`);
    return `<li><div class="sides">${sources.join("")}</div><p>${esc(n.note)}</p>${passportHtml(n.passport)}</li>`;
  };
  const cards = r.conflicts.filter(c => !state.reviewDoc || [c.doc_a, c.doc_b].includes(state.reviewDoc));
  const real = cards.filter((c) => !c.is_info);
  const info = cards.filter((c) => c.is_info);
  $("#indDetail").innerHTML = `
    <div class="ind-head"><div><h2>${esc(i.name)}</h2>${i.warning ? `<p>${esc(i.warning)}</p>` : ""}<div class="muted small">${esc(i.indicator_id)} · ранг ${i.rank} · значимость ${i.score}</div></div>
      <div>${badge("type", i.group)}</div></div>
    <div class="kv"><div><span>Объект</span>${esc(i.entity || "—")}</div><div><span>Параметр</span>${esc(i.attribute)}</div>
      <div><span>Единица / размерность</span>${esc(i.unit || "—")} · ${esc(i.dim_label)}</div><div><span>Тип значения</span>${esc(i.value_type)}</div>
      <div><span>Документы</span>${i.docs.map(esc).join(", ")}</div><div><span>Синонимы</span>${(i.aliases || []).map(esc).join("; ") || "—"}</div></div>
    <div class="sect"><h3>Все упоминания (${r.mentions.length}) — по приоритету источника</h3>
      <table class="tbl mentions"><tr><th>Документ</th><th>Уровень</th><th>Место</th><th>Значение</th><th>Условие</th><th>Цитата</th></tr>
      ${r.mentions.map((m) => `<tr><td>${esc(m.doc_id)}${m.doc_in_force ? "" : " " + badge("st-open", "не действует")}<div class="muted small">${esc(m.doc_type_label)}</div></td><td class="num">${m.priority_level}</td>
        <td class="small">${esc(m.location)}</td><td class="v">${esc(m.value_display || m.value_raw)}<div class="muted small">${esc(m.value_raw)}</div></td>
        <td class="small cond">${esc(m.condition || "—")}</td><td class="small">«${markQuote(m)}»<details><summary>Полный контекст</summary>${esc(m.context)}</details></td></tr>`).join("")}</table></div>
    <div class="sect"><h3>Коллизии ${badge(real.length ? "st-open" : "st-accepted", real.length)}</h3>${real.map(confHtml).join("") || `<div class="muted">Несоответствий не найдено.</div>`}</div>
    ${info.length ? `<div class="sect"><h3>Смена редакции (информационно) ${badge("sev-info", info.length)}</h3>${info.map(confHtml).join("")}</div>` : ""}
    <div class="sect"><h3>Почему это не конфликт ${badge("st-expert", r.compatible.length)}</h3>
      <ul class="note-list">${r.compatible.map(noteLine).join("") || `<li class="muted">нет</li>`}</ul></div>
    <div class="sect"><h3>Согласованные значения ${badge("st-accepted", r.consistent.length)}</h3>
      <ul class="note-list">${r.consistent.map(noteLine).join("") || `<li class="muted">нет пар для сравнения</li>`}</ul></div>`;
  $$("#indDetail .actions button").forEach((b) => b.addEventListener("click", () => act(b.closest(".actions").dataset.cid, b.dataset.act, b.dataset.claim)));
  $$("#indDetail [data-goto]").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault();
    showTab("viewer", [a.dataset.goto, a.dataset.claim]);
  }));
}
function passportHtml(p) {
  if (!p) return "";
  const units = {comparable: "сопоставимы", needs_expert: "требуют уточнения", not_applicable: "сверка не требуется"};
  const scope = {assessed: "учтена", different: "разные области", needs_expert: "требует уточнения", not_applicable: "нет пары"};
  return `<details class="ctx"><summary>Паспорт проверки</summary><ul>
    ${p.sources.map(s => `<li>${esc(s.filename || s.doc_id)} · ${esc(s.location || "пункт не определён")}
      · ${s.quote_check === "verified" ? "цитата сверена с источником" : "позицию цитаты нужно сверить"}</li>`).join("")}
    <li>Единицы · ${units[p.units]}${p.quantities.length ? " · " + p.quantities.map(q => `${esc(q.original)} → ${esc(q.normalized)}`).join(" / ") : ""}</li>
    <li>Применимость · ${scope[p.applicability]}</li>
    ${p.rule ? `<li>Правило · ${esc(p.rule)}</li>` : ""}</ul>
    ${p.question ? `<p><b>Вопрос эксперту</b> · ${esc(p.question)}</p>` : ""}</details>`;
}
async function act(cid, action, claimId) {
  let body = { action, review_doc_id: state.reviewDoc, session_id: state.status?.last_run?.session_id };
  if (action === "choose") body.claim_id = claimId;
  if (["edit", "reject", "expert"].includes(action)) {
    const res = await modalForm(action, cid);
    if (!res) return;
    body = { ...body, ...res };
  }
  try {
    const r = await api(`/api/conflicts/${cid}/decision`, { method: "POST", body: JSON.stringify(body) });
    toast(`${cid}: ${STATUS_LABEL[r.conflict.status]}` + (r.siblings?.length ? ` (та же правка закрыла: ${r.siblings.join(", ")})` : ""));
    await loadCollisions();
  } catch (e) { toast("Ошибка: " + e.message, 5000); }
}
function modalForm(action, cid) {
  const c = state.conflicts.find((x) => x.conflict_id === cid) || {};
  const opts = [c.claim_a_obj, c.claim_b_obj].filter(x => x && !["registry", "reference-bank"].includes(x.source)
    && (!state.reviewDoc || x.doc_id === state.reviewDoc));
  if (action === "edit" && !opts.length) {
    toast("Для выбранного файла в этой карточке нет доступной правки");
    return Promise.resolve(null);
  }
  const title = { edit: "Изменить значение вручную", reject: "Отклонить (не является коллизией)", expert: "Передать эксперту" }[action];
  $("#modalBox").innerHTML = `<h3>${esc(title)} · ${esc(cid)}</h3>
    ${action === "edit" ? `<label class="lbl">Какой фрагмент править</label><select id="mClaim">${opts.map((o) => `<option value="${esc(o.claim_id)}" ${o.claim_id === c.target_claim ? "selected" : ""}>${esc(o.doc_id)} ${esc(o.location)}: «${esc(o.value_raw)}»</option>`).join("")}</select>
      <label><input type="checkbox" id="mWholeQuote"> Заменить всю цитату (например, уточнить модификацию)</label>
      <label class="lbl" for="mValue">Новый текст фрагмента</label><input type="text" id="mValue" value="${esc(c.proposed_value || "")}">` : ""}
    <label class="lbl">Комментарий (попадёт в журнал решений)</label><textarea id="mComment" rows="3"></textarea>
    <div class="btnrow" style="justify-content:flex-end"><button id="mCancel">Отмена</button><button class="primary" id="mOk">Сохранить</button></div>`;
  $("#modal").classList.remove("hidden");
  if (action === "edit") {
    const fillQuote = () => {
      if ($("#mWholeQuote").checked) $("#mValue").value = opts.find(o => o.claim_id === $("#mClaim").value)?.quote || "";
    };
    $("#mWholeQuote").onchange = fillQuote;
    $("#mClaim").onchange = fillQuote;
  }
  return new Promise((resolve) => {
    $("#mCancel").onclick = () => { $("#modal").classList.add("hidden"); resolve(null); };
    $("#mOk").onclick = () => {
      const out = { comment: $("#mComment").value };
      if (action === "edit") {
        out.value = $("#mValue").value; out.claim_id = $("#mClaim").value; out.whole_quote = $("#mWholeQuote").checked;
      }
      $("#modal").classList.add("hidden"); resolve(out);
    };
  });
}
$("#acceptAllBtn").addEventListener("click", async () => {
  try {
    const scope = {session_id: state.status?.last_run?.session_id,
      ...(state.reviewDoc ? {doc_id: state.reviewDoc, conflict_ids: state.reviewCards || []} : {})};
    const r = await api("/api/accept-all", { method: "POST", body: JSON.stringify(scope) });
    toast(`Принято предложений: ${r.accepted.length}` + (r.skipped_expert.length ? `; ждут эксперта: ${r.skipped_expert.length}` : ""), 5000);
    await loadCollisions();
  } catch (e) { toast("Ошибка: " + e.message, 5000); }
});
$("#applyAllBtn").addEventListener("click", () => applyCopies(state.reviewDoc));
async function applyCopies(docId) {
  try {
    const r = await api("/api/apply", { method: "POST", body: JSON.stringify({
      doc_id: docId, session_id: state.status?.last_run?.session_id}) });
    showDiffs(r);
    await loadDocs();
  } catch (e) { toast("Ошибка: " + e.message, 5000); }
}
function copyLinks(copy, primary=false) {
  if (copy.download_block_reason) return esc(copy.download_block_reason);
  if (!copy.downloadable && Object.hasOwn(copy, "downloadable")) return "Сформируйте публичную копию заново";
  const formats = Object.keys(copy.files || {});
  const chosen = formats.includes("pdf") ? "pdf" : formats.includes("txt") ? "txt" : formats[0];
  return formats.sort((a, b) => Number(b === chosen) - Number(a === chosen)).map(k => {
    const label = primary && k === chosen && !copy.manual_review?.length
      ? `Скачать исправленный файл (${k.toUpperCase()})` : k.toUpperCase();
    return `<a href="/api/output/${encodeURIComponent(copy.files[k])}" download>${label}</a>`;
  }).join(" · ");
}
function manualInstructions(copy) {
  if (!copy.manual_review?.length) return "";
  return `<details><summary>PDF требует ручной правки · доступен текстовый черновик</summary>
    ${copy.manual_review.map(m => `<p>${esc(m.location)} · «${esc(m.quote)}»<br>${esc(m.reason)}
      <br>Предлагаемая замена · «${esc(m.replacement)}»</p>`).join("")}</details>`;
}
function showDiffs(r) {
  $("#modalBox").innerHTML = `<h3>Результаты записи правок</h3><p class="muted small">${esc(r.note)}</p>` +
    r.results.map((x) => `<div><b>${esc(x.doc_id)}</b>: ${copyLinks(x, true)}${manualInstructions(x)}
      <pre class="diff">${esc(x.diff).split("\n").map((l) => l.startsWith("+") && !l.startsWith("+++") ? `<span class="add">${l}</span>` : l.startsWith("-") && !l.startsWith("---") ? `<span class="del">${l}</span>` : l).join("\n")}</pre></div>`).join("") +
    `<div class="btnrow" style="justify-content:flex-end"><button class="primary" id="mClose">Закрыть</button></div>`;
  $(".modal-box").style.width = "min(900px, 94vw)";
  $("#modal").classList.remove("hidden");
  $("#mClose").onclick = () => { $("#modal").classList.add("hidden"); $(".modal-box").style.width = ""; };
}

let reviewRequest = 0;
async function loadFileReview() {
  const request = ++reviewRequest;
  const [queue, bank] = await Promise.all([api("/api/file-review"), api("/api/reference-bank")]);
  const selected = queue.documents.find(d => d.doc_id === state.reviewDoc);
  const doc = selected && !selected.unreadable && selected.status === "reviewed"
    ? await api("/api/documents/" + encodeURIComponent(selected.doc_id)) : null;
  if (request !== reviewRequest) return;
  const labels = {pending: "к ревью", reviewed: "ревью завершено", deferred: "отложен"};
  const next = queue.documents.find(d => d.doc_id !== selected?.doc_id && d.status === "pending") ||
    queue.documents.find(d => d.doc_id !== selected?.doc_id && d.status === "deferred");
  const candidates = doc?.reference_candidates || [];
  $("#acceptAllBtn").textContent = selected ? "Принять предложения по файлу" : "Принять все предложения";
  $("#applyAllBtn").textContent = selected ? "Записать копию файла" : "Внести принятые правки в копии документов";
  $("#applyAllBtn").disabled = $("#acceptAllBtn").disabled = Boolean(selected?.unreadable);
  $("#fileReview").innerHTML = queue.documents.length ? `
    <h3>Пофайловое ревью · ${queue.documents.filter(d => d.status === "reviewed").length} из ${queue.documents.length} просмотрено</h3>
    <div class="btnrow"><label for="reviewDoc">Документ</label><select id="reviewDoc">
      <option value="">Весь комплект</option>${queue.documents.map(d => `<option value="${esc(d.doc_id)}" ${d === selected ? "selected" : ""}>
        ${esc(d.filename)} · ${labels[d.status]} · открыто ${d.open}</option>`).join("")}</select>
      ${selected && !selected.unreadable ? '<button id="reviewText">Показать пункты в тексте</button>' : ""}
      ${selected && selected.status !== "reviewed" && !selected.warning && !selected.open ? '<button id="finishFile">Завершить ревью файла</button>' : ""}
      ${selected && selected.status !== "deferred" ? '<button id="deferFile">Отложить файл</button>' : ""}
      ${next ? '<button id="nextFile">Следующий файл</button>' : ""}
    </div>
    ${selected?.warning ? `<p>${esc(selected.warning)}</p>` : ""}
    ${candidates.length ? `<details id="referenceConfirm"><summary>Подтвердить пункт для базы эталонов</summary>
      <label class="lbl" for="referenceCandidate">Пункт</label><select id="referenceCandidate">
      ${candidates.map(c => `<option value="${esc(c.claim_id)}">${esc(c.location)} · ${esc(c.quote)} ·
        ${esc(c.modification || "общая модификация")} · ${esc(c.condition || "без дополнительных условий")}</option>`).join("")}</select>
      <label><input id="confirmScope" type="checkbox"> Подтверждаю пункт и его область применения</label>
      <button id="saveReference">Сохранить эталон</button><span id="referenceMsg" role="status"></span></details>` : ""}
    <details id="savedReferences"><summary>База эталонов · ${bank.length}</summary><ul>${bank.map(e =>
      `<li>${esc(e.filename)} · ${esc(e.claim.location)} · «${esc(e.claim.quote)}» · ${esc(e.claim.modification || e.claim.condition || "общая область")}</li>`).join("")}</ul></details>` : "";
  const pick = (docId) => {
    state.reviewDoc = docId;
    state.currentInd = null;
    $("#fDoc").value = docId;
    loadCollisions();
  };
  const setStatus = async (status) => {
    try {
      await api("/api/file-review/" + encodeURIComponent(selected.doc_id), {method: "POST",
        body: JSON.stringify({session_id: queue.session_id, status})});
      await loadFileReview();
    } catch (e) { toast(e.message); }
  };
  if ($("#reviewDoc")) $("#reviewDoc").onchange = e => pick(e.target.value);
  if ($("#nextFile")) $("#nextFile").onclick = () => pick(next.doc_id);
  if ($("#reviewText")) $("#reviewText").onclick = () => showTab("viewer", [selected.doc_id]);
  if ($("#finishFile")) $("#finishFile").onclick = () => setStatus("reviewed");
  if ($("#deferFile")) $("#deferFile").onclick = () => setStatus("deferred");
  if ($("#saveReference")) $("#saveReference").onclick = async () => {
    try {
      await api("/api/reference-bank", {method: "POST", body: JSON.stringify({session_id: queue.session_id,
        claim_id: $("#referenceCandidate").value, confirmed: $("#confirmScope").checked})});
      await loadFileReview();
      $("#savedReferences").open = true;
      toast("Эталон сохранён");
    } catch (e) { $("#referenceMsg").textContent = e.message; }
  };
}

// ---------------------------------------------------------------- просмотр документа
let viewerRequest = 0;
async function loadViewer(docId, claimId) {
  const request = ++viewerRequest;
  if (!state.docs.length) await loadDocs();
  if (request !== viewerRequest) return;
  if (docId) $("#viewerDoc").value = docId;
  if (docId && $("#viewerDoc").value !== docId) {
    $("#docMeta").textContent = docId;
    $("#docText").textContent = "Документ-основание отсутствует в загруженном комплекте.";
    return;
  }
  const id = $("#viewerDoc").value || state.docs[0]?.doc_id;
  if (!id) { $("#docText").textContent = "Нет документов."; return; }
  const d = await api("/api/documents/" + encodeURIComponent(id));
  if (request !== viewerRequest) return;
  $("#docMeta").innerHTML = `<b>${esc(d.doc_id)}</b> · ${esc(d.title)} · ${esc(d.doc_type_label)}, уровень ${d.priority_level} · ${esc(d.doc_code)} ред. ${esc(d.revision)} от ${esc(d.version_date)} · ${d.in_force ? "действует" : "не действует (" + esc(d.force_note) + ")"} · файл ${esc(d.filename)}`;
  const chars = Array.from(d.text);
  const selected = claimId && d.marks.find(m => m.claim_id === claimId);
  const focus = selected && selected.quote_start >= 0 && selected.quote_end > selected.quote_start
      && selected.quote_end <= chars.length ? { ...selected, start: selected.quote_start, end: selected.quote_end } : null;
  const marks = d.marks.filter(m => m.start >= 0 && m.end > m.start
      && (!focus || m.end <= focus.start || m.start >= focus.end));
  if (focus) marks.push(focus);
  marks.sort((a, b) => a.start - b.start);
  let html = "", pos = 0;
  for (const m of marks) {
    if (m.start < pos) continue;
    html += esc(chars.slice(pos, m.start).join(""));
    const tip = m.conflicts.length ? m.conflicts.map((c) => `${c.conflict_id}: ${TYPE_LABEL[c.type]}, ${SEV_LABEL[c.severity]}, ${STATUS_LABEL[c.status]}`).join("; ") : "согласовано";
    html += `<span class="m m-${m.state}" data-ind="${esc(m.indicator_id)}" data-claim="${esc(m.claim_id)}" data-tip="${esc(m.indicator_id + " · " + tip)}">${esc(chars.slice(m.start, m.end).join(""))}</span>`;
    pos = m.end;
  }
  html += esc(chars.slice(pos).join(""));
  $("#docText").innerHTML = html;
  $$("#docText .m").forEach((el) => {
    el.addEventListener("click", () => openIndicator(el.dataset.ind));
    bindTip(el, () => el.dataset.tip + " — нажмите, чтобы открыть показатель");
  });
  if (claimId) {
    const el = $$("#docText .m").find(mark => mark.dataset.claim === claimId);
    if (el) { el.scrollIntoView({ block: "center" }); el.classList.add("flash"); setTimeout(() => el.classList.remove("flash"), 2500); }
  }
}
$("#viewerDoc").addEventListener("change", () => loadViewer());

// ---------------------------------------------------------------- tooltip
function bindTip(el, fn) {
  const t = $("#tooltip");
  el.addEventListener("mousemove", (e) => { t.textContent = fn(); t.style.left = Math.min(e.clientX + 14, innerWidth - 330) + "px"; t.style.top = e.clientY + 14 + "px"; t.style.opacity = 1; });
  el.addEventListener("mouseleave", () => { t.style.opacity = 0; });
}

// ---------------------------------------------------------------- 4. дашборд
async function loadDashboard() {
  let d;
  try { d = await api("/api/dashboard"); }
  catch (e) { loadChanges(); $("#progressPanel").innerHTML = `<div class="empty">Анализ ещё не запускался — начните с шага 1 «Документы».</div>`; return; }
  state.recheck = d.verification;
  const mode = $("#recheckMode");
  if (state.recheckSession !== d.run.session_id) {
    state.recheckSession = d.run.session_id;
    mode.value = d.run.backend === "openai_compat" ? "openai_compat" : "rules";
  }
  mode.options[1].disabled = !state.status?.backends?.openai_compat;
  $("#recheckBtn").disabled = !d.run.session_id;
  $("#continueBtn").hidden = !d.verification?.remaining;
  $("#recheckMsg").textContent = d.verification ? `${d.resolution_label} · ${recheckLabel(d.verification)}` : "";
  const kpi = (v, l) => `<div class="kpi"><div class="v">${v}</div><div class="l">${l}</div></div>`;
  $("#kpis").innerHTML = kpi(d.indicators_total, "показателей в каталоге") + kpi(d.indicators_with_conflicts, "показателей с коллизиями") +
    kpi(d.conflicts_total, "коллизий") + kpi(d.critical, "критичных") + kpi(d.applied, "правок применено") + kpi(d.approved, "согласовано") + kpi(d.workflow?.dropped || 0, "непроверенных записей отброшено") +
    kpi(d.rejected, "отклонено") + kpi(d.expert, "у эксперта") + kpi(d.open, "открыто") + kpi(d.compatible, "совместимо при разных условиях");
  const pct = Math.round(100 * d.progress);
  $("#progressPanel").innerHTML = `<button class="ui-help ui-review-help" type="button" aria-label="Справка о ходе ревью" aria-describedby="reviewHelpText">?</button>
    <span id="reviewHelpText" hidden>Ход ревью показывает, по скольким карточкам приняли, изменили или отклонили предложение. Устранение проверяется отдельно по копиям. Информационные записи (${d.info}) в этот счёт не входят.</span>
    <div class="row-between ui-review-summary"><div class="verdict">
      <span class="ic" style="background:${d.review_complete ? "var(--good)" : "var(--critical)"}">${d.review_complete ? "✓" : "!"}</span>
      Решения зафиксированы по ${d.closed} из ${d.conflicts_total} карточек. ${esc(d.resolution_label)}</div><div class="muted">Документов с применёнными правками: ${d.edits}${d.recheck_summary ? ` · подтверждено устранение: ${d.recheck_summary.fixed} · не проверено: ${d.recheck_summary.unchecked}` : ""}</div></div>
    <div class="progress" role="progressbar" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100"><div style="width:${pct}%"></div></div>
    ${(d.verification?.workflow?.manual_review || d.workflow?.manual_review || []).map(item =>
      `<div class="card"><b>Ручная проверка · ${esc(item.filename)} ${esc(item.location)}</b><p>${esc(item.reason)}</p>
        ${item.quote ? `<blockquote>${esc(item.quote)}</blockquote><p>Предложение · ${esc(item.replacement)}</p>` : ""}</div>`).join("")}
    ${d.verification ? `<details id="recheckFindings"><summary>Находки повторной сверки: ${d.verification.remaining}</summary>${d.verification.conflicts.map(c => {
      const cm = Object.fromEntries(d.verification.claims.map(x => [x.claim_id,x]));
      return `<div class="card" id="rc-${esc(c.conflict_id)}"><b>${esc(c.type_label)}</b><p>${esc(c.explanation)}</p>${[c.claim_a,c.claim_b].map(id => cm[id] ? `<p>${esc(cm[id].doc_id)} ${esc(cm[id].location)}: «${esc(cm[id].quote)}»</p><details><summary>Контекст</summary>${esc(cm[id].context)}</details>` : "").join("")}</div>`;
    }).join("")}</details>` : ""}`;
  // по группам: закрыто / открыто (две серии, фиксированный порядок цветов)
  const g = d.groups.filter((x) => x.conflicts > 0);
  const maxG = Math.max(1, ...g.map((x) => x.conflicts));
  $("#chartGroups").innerHTML = `<div class="legend"><span><i style="background:var(--s1)"></i>закрыто</span><span><i style="background:var(--s2)"></i>открыто</span></div>` +
    (g.map((x) => `<div class="row"><div class="lab" title="${esc(x.group)}">${esc(x.group)}</div><div class="bar" style="width:${100 * x.conflicts / maxG}%">
      ${x.closed ? `<span style="flex:${x.closed};background:var(--s1)" data-tip="${esc(x.group)}: закрыто ${x.closed}"></span>` : ""}
      ${x.open ? `<span style="flex:${x.open};background:var(--s2)" data-tip="${esc(x.group)}: открыто ${x.open}, из них критичных ${x.critical}"></span>` : ""}</div><div class="val">${x.conflicts}</div></div>`).join("") || `<div class="muted">Коллизий нет</div>`);
  const t = Object.entries(d.by_type).sort((a, b) => b[1] - a[1]);
  const maxT = Math.max(1, ...t.map((x) => x[1]));
  $("#chartTypes").innerHTML = t.map(([k, v]) => `<div class="row"><div class="lab">${esc(TYPE_LABEL[k] || k)}</div><div class="bar" style="width:${100 * v / maxT}%"><span style="flex:1;background:var(--s1)" data-tip="${esc(TYPE_LABEL[k])}: ${v}"></span></div><div class="val">${v}</div></div>`).join("") || `<div class="muted">—</div>`;
  const sevs = ["critical", "high", "medium", "low"];
  const sc = { critical: "var(--critical)", high: "var(--serious)", medium: "var(--warning)", low: "var(--neutral)" };
  const maxS = Math.max(1, ...sevs.map((s) => d.by_severity[s] || 0));
  $("#chartSev").innerHTML = sevs.map((s) => `<div class="row"><div class="lab">${SEV_ICON[s]} ${SEV_LABEL[s]}</div><div class="bar" style="width:${100 * (d.by_severity[s] || 0) / maxS}%">${d.by_severity[s] ? `<span style="flex:1;background:${sc[s]}" data-tip="${SEV_LABEL[s]}: ${d.by_severity[s]}"></span>` : ""}</div><div class="val">${d.by_severity[s] || 0}</div></div>`).join("");
  $$(".chart [data-tip]").forEach((el) => bindTip(el, () => el.dataset.tip));
  $("#groupTbl").innerHTML = `<tr><th>Группа</th><th class="num">Показателей</th><th class="num">С коллизиями</th><th class="num">Коллизий</th><th class="num">Критичных</th><th class="num">Закрыто</th><th class="num">Открыто</th></tr>` +
    d.groups.map((x) => `<tr><td>${esc(x.group)}</td><td class="num">${x.indicators}</td><td class="num">${x.with_conflicts}</td><td class="num">${x.conflicts}</td><td class="num">${x.critical}</td><td class="num">${x.closed}</td><td class="num">${x.open}</td></tr>`).join("");
  $("#docStatTbl").innerHTML = `<tr><th>Документ</th><th class="num">Уровень</th><th>Статус</th><th class="num">Утверждений</th><th class="num">Коллизий</th><th class="num">Критичных</th><th class="num">Открыто</th></tr>` +
    d.per_doc.map((x) => `<tr><td><b>${esc(x.doc_id)}</b> ${esc(x.title)}</td><td class="num">${x.priority_level}</td><td>${x.in_force ? "действует" : "не действует"}</td><td class="num">${x.claims}</td><td class="num">${x.conflicts}</td><td class="num">${x.critical}</td><td class="num">${x.open}</td></tr>`).join("");
  await loadChanges();
}

// ---------------------------------------------------------------- журнал
async function loadJournal() {
  const j = await api("/api/journal");
  $("#journalTbl").innerHTML = `<tr><th>#</th><th>Время</th><th>Коллизия</th><th>Действие</th><th>Документ</th><th>Было</th><th>Стало</th><th>Комментарий</th><th>Кто</th></tr>` +
    (j.decisions.map((d) => `<tr style="${d.active ? "" : "opacity:.45"}"><td>${d.id}</td><td class="small">${esc(d.ts)}</td><td>${esc(d.conflict_id)}</td><td>${esc(d.action)}</td><td>${esc(d.target_doc || "")}</td><td class="small">${esc(d.old_value || "")}</td><td class="small">${esc(d.new_value || "")}</td><td class="small">${esc(d.comment || "")}</td><td class="small">${esc(d.user || "")}</td></tr>`).join("") || `<tr><td colspan="9" class="muted">Решений пока нет.</td></tr>`);
  $("#editsList").innerHTML = j.edits.length ? [...j.edits].reverse().map(e =>
    `<div>${esc(e.ts)} · <b>${esc(e.filename || e.doc_id)}</b> · сессия ${esc(e.session_id || "—")} ·
      ${copyLinks(e)}${manualInstructions(e)}</div>`).join("") : "Правки ещё не вносились.";
}
$("#resetJournal").addEventListener("click", async () => {
  if (!confirm("Сбросить все решения? Журнал сохранится (записи станут неактивными).")) return;
  await api("/api/journal/reset", { method: "POST", body: "{}" }); toast("Решения сброшены"); loadJournal();
});

// ---------------------------------------------------------------- качество
async function loadSessions() {
  const sessions = await api("/api/sessions");
  $("#sessionsTbl").innerHTML = sessions.length
    ? `<tr><th>Сессия</th><th>Комплект</th><th>Дата анализа</th><th>Анализ</th><th>Сверка копий</th><th>Отчёт</th></tr>` +
      sessions.map(s => `<tr><td>#${s.session_id} · ${esc(s.ts)}${s.parent_session_id ? `<div>Продолжение #${s.parent_session_id}</div>` : ""}</td><td>${esc(s.corpus_name || s.corpus)} · ${s.n_docs} документов</td>
        <td>${esc(s.analysis_date)}</td><td>${esc(modeLabel(s.backend, s.model))}<details><summary>Технические сведения</summary>${esc(s.backend)}</details></td><td>${s.recheck
          ? `${esc(recheckLabel(s.recheck))}<div>${s.recheck.complete ? "Осталось находок: " + s.recheck.remaining : "Сверка неполная"}</div>`
          : "—"}${s.rechecks.length > 1 || !s.recheck && s.rechecks.length
          ? `<details><summary>Прогоны сверки (${s.rechecks.length})</summary>${s.rechecks.map(v =>
            `<div>${esc(v.ts)} · ${esc(recheckLabel(v))} · ${v.complete ? "осталось " + v.remaining : "Сверка неполная"}</div>`).join("")}</details>` : ""}</td>
        <td><a href="/api/sessions/${s.session_id}/html" target="_blank" rel="noopener">HTML</a>
        · <a href="/api/sessions/${s.session_id}">JSON</a></td></tr>`).join("")
    : `<tr><td>Сохранённые сессии появятся после анализа.</td></tr>`;
}

async function loadQuality() {
  const m = await api("/api/metrics");
  if (m.applicable && m.dataset_id?.startsWith("rrj95")) { await renderRRJQuality(m); return; }
  if (!m.applicable) { $("#qualityPanel").innerHTML = `<h2>Метрики качества</h2><p class="muted">${esc(m.reason || "Нет разметки")}. Выберите комплект RRJ‑95 с датой 05.12.2026 или синтетический комплект и запустите анализ.</p>`; return; }
  const pct = (x) => x == null ? "—" : (100 * x).toFixed(0) + "%";
  $("#qualityPanel").innerHTML = `<h2>Метрики качества: ${esc(m.dataset_title || "синтетический комплект")}</h2><p class="muted">${esc(modeLabel(m.backend,m.model))} · ${esc(m.analysis_date)} · ${m.duration_s ?? "—"} с</p>
    <div class="metric-big"><div><b>${pct(m.precision)}</b>Precision</div><div><b>${pct(m.recall)}</b>Recall</div><div><b>${pct(m.f1)}</b>F1</div>
      <div><b>${pct(m.rule_accuracy)}</b>верное правило выбора</div><div><b>${m.compatible_ok}/${m.compatible_total}</b>совместимых случаев не помечены как коллизия</div></div>
    <p class="muted small">TP ${m.tp} · FP ${m.fp} · FN ${m.fn}. Корпус синтетический (created_for_testing: true), противоречия внесены намеренно; на реальных документах качество будет ниже — см. docs/architecture.md, раздел «Ограничения».</p>
    <h3>По типам</h3><table class="tbl"><tr><th>Тип</th><th class="num">TP</th><th class="num">FP</th><th class="num">FN</th><th class="num">Precision</th><th class="num">Recall</th></tr>
    ${Object.entries(m.per_type).map(([k, v]) => `<tr><td>${esc(TYPE_LABEL[k] || k)}</td><td class="num">${v.tp}</td><td class="num">${v.fp}</td><td class="num">${v.fn}</td><td class="num">${pct(v.precision)}</td><td class="num">${pct(v.recall)}</td></tr>`).join("")}</table>
    <h3 style="margin-top:16px">Контрольные сценарии</h3><table class="tbl"><tr><th>GT</th><th>Сценарий</th><th>Найдено</th><th>Правило</th><th>Ожидалось</th></tr>
    ${m.rows.map((r) => `<tr><td>${esc(r.gt)}</td><td>${esc(r.desc)}</td><td>${r.found ? `<span class="ok-ic">✓</span> ${esc(r.found)}` : `<span class="bad-ic">✕ пропущено</span>`}</td><td>${esc(r.rule || "—")} ${r.found ? (r.rule_ok ? '<span class="ok-ic">✓</span>' : '<span class="bad-ic">✕</span>') : ""}</td><td>${esc(r.expect_rule || "")}</td></tr>`).join("")}</table>
    <h3 style="margin-top:16px">Совместимые случаи (не должны стать коллизиями)</h3><table class="tbl"><tr><th>GT</th><th>Случай</th><th>Результат</th></tr>
    ${m.compatible_rows.map((r) => `<tr><td>${esc(r.gt)}</td><td>${esc(r.desc)}</td><td>${r.ok ? '<span class="ok-ic">✓ не помечен</span>' : `<span class="bad-ic">✕ помечен как ${esc(r.flagged_as.join(", "))}</span>`}</td></tr>`).join("")}</table>
    ${m.false_positives.length ? `<h3 style="margin-top:16px">Ложные срабатывания</h3><ul>${m.false_positives.map((f) => `<li>${esc(f.conflict_id)} ${esc(f.type)} ${esc(f.a)} ⟷ ${esc(f.b)}</li>`).join("")}</ul>` : ""}`;
}

async function renderRRJQuality(m) {
  const comparison = await api("/api/benchmarks/rrj95");
  const percent = x => x == null ? "Не определено" : (x*100).toFixed(1)+"%";
  const outcomes = {expert:"Вопрос эксперту", conflict:"Коллизия", compatible:"Совместимо", info:"Смена редакции / связь", not_reported:"Не выделено в находку"};
  $("#qualityPanel").innerHTML = `<h2>${esc(m.dataset_title)}</h2>
    <p>${esc(modeLabel(m.backend,m.model))} · дата анализа ${esc(m.analysis_date)} · ${m.duration_s} с · ${m.complete ? "обработка завершена" : "обработка неполная"}</p>
    ${m.backend !== "rules" && m.llm_catalog_count === 0 ? `<p class="quality-scope">ИИ не выделила показатели. Находки этого запуска получены правилами; они не подтверждают качество извлечения модели.</p>` : ""}
    <div class="quality-scope"><b>Контрольная выборка: ${m.rows.length} пар. Требуется предметная экспертная проверка.</b><p>${esc(m.description)}</p><p>${esc(m.metric_scope)}</p></div>
    <div class="metric-big"><div><b>${m.outcomes_correct}/${m.case_count}</b>Совпадение ожидаемых решений</div><div><b>${percent(m.precision)}</b>Precision на контрольных парах</div><div><b>${percent(m.recall)}</b>Recall на контрольных парах</div><div><b>${m.fp}</b>Ложные находки</div><div><b>${m.fn}</b>Пропуски</div></div>
    <p>Подтверждённых технических конфликтов в разметке: ${m.confirmed_conflict_count}. Метрики обнаружения технических конфликтов по этой выборке не устанавливаются.</p>
    <table class="tbl"><tr><th>Случай</th><th>Ожидалось</th><th>Система</th><th>Основание и источники</th></tr>${m.rows.map(r=>`<tr><td>${esc(r.id)}${r.missed ? " — пропущено" : r.false_positive ? " — ложная находка" : ""}</td><td>${esc(outcomes[r.expected_outcome])}<div class="muted">${esc(r.expected_rule)}</div></td><td>${esc(outcomes[r.observed_outcome])}<div class="muted">${r.rule_ok ? "Правило совпало" : "Правило не подтверждено / не совпало"}</div></td><td>${esc(r.reason)}<details><summary>Цитаты и пункты</summary>${r.sources.map(a=>`<p><b>${esc(a.doc_id)} · ${esc(a.clause)}</b></p><blockquote>${esc(a.quote)}</blockquote>`).join("")}</details></td></tr>`).join("")}</table>
    <p class="muted">Находок вне размеченной выборки: ${m.unlabelled_findings.length}. Они не включены в ложные срабатывания без ручной разметки.</p>
    <h3>Сравнение правил и Qwen</h3><p class="muted">Сохранённый контрольный прогон: ${esc(comparison.generated_at || "не выполнен")}. Эти результаты не пересчитываются при открытии вкладки.</p>
    <table class="tbl"><tr><th>Режим</th><th>Обработка</th><th>Время</th><th>Каталог / упоминания LLM</th><th>FP / FN на выборке</th></tr>${comparison.runs.map(r=>`<tr><td>${esc(modeLabel(r.backend,r.metrics?.model))}</td><td>${r.status === "completed" ? "Запросы завершены" : "Неполный прогон"}</td><td>${r.metrics?.duration_s ?? "—"} с</td><td>${r.diagnostics?.catalog_count ?? "—"} / ${r.diagnostics?.mentions ?? "—"}</td><td>${r.metrics?.fp ?? "—"} / ${r.metrics?.fn ?? "—"}</td></tr>`).join("")}</table>
    ${comparison.runs.filter(r=>r.interpretation).map(r=>`<p class="quality-scope">${esc(r.interpretation)}</p>`).join("")}
    <details><summary>Повторить сравнительный прогон</summary><p>Команда: scripts/run_rrj_with_env.py. Используйте тот же комплект, дату и проверенную разметку. Не сравнивайте холодный и кэшированный запуск как равные условия.</p></details>`;
}

// ---------------------------------------------------------------- старт
initFilters();
loadStatus().then(loadDocs).then(() => {
  const h = location.hash.replace("#", "") || (MOCK_MODE?.startsWith("recheck") ? "dashboard" : "");
  if (h) showTab(h);
}).catch((e) => { toast("Сервер недоступен: " + e.message); if (MOCK_MODE?.startsWith("recheck")) showTab("dashboard"); });
window.addEventListener("hashchange", () => showTab(location.hash.replace("#", "") || "docs"));

$("#recheckBtn").addEventListener("click", async () => {
  const button = $("#recheckBtn"); button.disabled = true;
  $("#recheckMsg").textContent = "Повторная сверка исходников и исправленных копий…";
  try {
    await api("/api/recheck", {method: "POST", body: JSON.stringify({
      backend: $("#recheckMode").value, session_id: state.recheckSession})});
    await loadDashboard();
  } catch(e) { $("#recheckMsg").textContent = e.message; }
  finally { button.disabled = false; }
});
let continuingReview = false;
async function continueReview(button, conflictId) {
  if (continuingReview) return;
  continuingReview = true;
  button.disabled = true;
  try {
    const next = await api("/api/continue", {method: "POST", body: JSON.stringify({
      session_id: state.recheckSession, signature: state.recheck?.signature,
      verification_id: state.recheck?.verification_id, conflict_id: conflictId})});
    state.currentInd = next.indicator_id || null; state.reviewDoc = null;
    for (const id of ["#fDoc", "#fType", "#fSev", "#fStatus", "#fSource"]) $(id).value = "";
    $("#fOnlyOpen").checked = false;
    await loadStatus(); await loadDocs();
    await showTab("collisions");
    if (next.conflict_id) highlightReviewCard(next.conflict_id);
    toast("Открыт новый проход с исправленными копиями");
  } catch (e) { $("#recheckMsg").textContent = e.message; }
  finally { button.disabled = false; continuingReview = false; }
}
$("#continueBtn").addEventListener("click", (event) => continueReview(event.currentTarget));

// ---------------------------------------------------------------- «Что изменилось после правок»
// Контракт: GET /api/recheck/report. Если эндпоинта нет (404) или сверки не было — экран скрыт.
// Запасной вариант для показа: ?mock=recheck (полная сверка) или ?mock=recheck-partial (частичная).
const MOCK_MODE = new URLSearchParams(location.search).get("mock");
function mockRecheckReport(partial) {
  // Демо-набор data/demo-recheck: эталон 01-reference.txt п. 3.2 — 12 месяцев.
  const ref = { doc: "01-reference.txt", clause: "п. 3.2",
    quote: "Эталон оператора, пункт 3.2\nДля насоса Н-1 модификации А в штатном режиме интервал периодического контроля составляет 12 месяцев." };
  const fixed = [
    { id: "CNF-0001", kind: "deadline", kind_label: "Срок", title: "Интервал контроля насоса Н-1", status: "accepted", reference: ref,
      before: { value: "24 месяца", doc: "02-regulation.txt", clause: "п. 4.2", quote: "Регламент, пункт 4.2\nДля насоса Н-1 модификации А в штатном режиме интервал периодического контроля составляет 24 месяца." },
      after: { value: "12 месяцев", doc: "02-regulation.txt", clause: "п. 4.2", quote: "Регламент, пункт 4.2\nДля насоса Н-1 модификации А в штатном режиме интервал периодического контроля составляет 12 месяцев." },
      question: null, reason: null, open_url: "#conflict/CNF-0001" },
    { id: "CNF-0002", kind: "deadline", kind_label: "Срок", title: "Интервал контроля насоса Н-1 в инструкции", status: "accepted", reference: ref,
      before: { value: "каждые 18 месяцев", doc: "03-instruction.txt", clause: "п. 7.1", quote: "Инструкция, пункт 7.1\nНасос Н-1 модификации А в штатном режиме контролируют каждые 18 месяцев." },
      after: { value: "каждые 12 месяцев", doc: "03-instruction.txt", clause: "п. 7.1", quote: "Инструкция, пункт 7.1\nНасос Н-1 модификации А в штатном режиме контролируют каждые 12 месяцев." },
      question: null, reason: null, open_url: "#conflict/CNF-0002" },
  ];
  const cardQuote = "Карта контроля, пункт 2.4\nДля насоса Н-1 в штатном режиме интервал периодического контроля составляет 24 месяца.";
  const remaining = [{ id: "CNF-0003", kind: "deadline", kind_label: "Срок", title: "Интервал контроля насоса Н-1 в карте контроля", status: "expert", reference: ref,
    before: { value: "24 месяца", doc: "05-unspecified-modification.txt", clause: "п. 2.4", quote: cardQuote },
    after: { value: "24 месяца", doc: "05-unspecified-modification.txt", clause: "п. 2.4", quote: cardQuote },
    question: "К какой модификации относится требование 05-unspecified-modification.txt, п. 2.4: к модификации А (тогда 12 месяцев) или Б?", reason: null, open_url: "#conflict/CNF-0003" }];
  const fresh = [{ id: "CNF-0004", kind: "deadline", kind_label: "Срок", title: "Интервал контроля насоса Н-1 модификации Б", status: "open", reference: null, before: null,
    after: { value: "36 месяцев", doc: "02-regulation.txt", clause: "п. 4.2", quote: "Для насоса Н-1 модификации Б интервал периодического контроля составляет 36 месяцев." },
    sides: [
      { value: "36 месяцев", doc: "02-regulation.txt", clause: "п. 4.2", quote: "Для насоса Н-1 модификации Б интервал периодического контроля составляет 36 месяцев." },
      { value: "24 месяца", doc: "04-program-mod-b.txt", clause: "п. 1.3", quote: "Программа для модификации Б, пункт 1.3\nИнтервал периодического контроля насоса Н-1 модификации Б — 24 месяца." }],
    question: null, reason: null, open_url: "#recheck-conflict/CNF-0004" }];
  const unchecked = partial ? [{ ...fixed[1], after: null, question: null,
    reason: "Копия не перепроверена: провайдер ИИ недоступен, сверка оборвалась. Правка не засчитана как устранённая." }] : [];
  const fixedShown = partial ? fixed.slice(0, 1) : fixed;
  return { available: true, mode: partial ? "partial" : "full",
    mode_label: partial ? "Сверка прошла частично: 1 случай не проверен" : "Сверка прошла по всем случаям",
    checked_at: new Date().toISOString(), mock: true,
    summary: { fixed: fixedShown.length, remaining: remaining.length, new: fresh.length, unchecked: unchecked.length },
    fixed: fixedShown, remaining, new: fresh, unchecked };
}
async function fetchRecheckReport() {
  if (MOCK_MODE === "recheck" || MOCK_MODE === "recheck-partial") return mockRecheckReport(MOCK_MODE === "recheck-partial");
  try {
    const r = await fetch("/api/recheck/report");
    if (!r.ok) return null;                      // 404 — эндпоинта ещё нет, экран не показываем
    return await r.json();                       // available:false + reason — показываем причину и кнопку
  } catch (_) { return null; }
}
const plural = (n, one, few, many) => {
  const m10 = n % 10, m100 = n % 100;
  return m10 === 1 && m100 !== 11 ? one : m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20) ? few : many;
};
function chQuote(cls, head, q) {
  if (!q) return "";
  return `<div class="ch-q ${cls}"><div class="h">${esc(head)}</div>
    <blockquote>${q.quote ? "«" + esc(q.quote) + "»" : esc(q.value || "—")}</blockquote>
    <div class="src">${esc([q.doc, q.clause].filter(Boolean).join(" · "))}${q.value && q.quote && q.value !== q.quote ? ` · значение: <b>${esc(q.value)}</b>` : ""}</div></div>`;
}
const chStatus = (it) => it.status ? ` ${stBadge(it.status)}` : "";
function chSides(it) {
  return (it.sides || []).filter(Boolean).map((x, i) => chQuote(i ? "before" : "after", `Сторона ${i ? "Б" : "А"}`, x)).join("");
}
function chFixedItem(it) {
  const b = it.before?.value, a = it.after?.value;
  const compact = [b, a].every(value => !value || value.length <= 72);
  return `<details class="ch-item"><summary>
      <span class="ttl"><span class="kind">${esc(it.kind_label || "")}${chStatus(it)}</span>${esc(it.title)}</span>
      ${compact && (b || a) ? `<span class="ch-delta" aria-label="было ${esc(b || "—")}, стало ${esc(a || "—")}"><s>${esc(b || "—")}</s><span class="arr" aria-hidden="true">→</span><span class="to">${esc(a || "—")}</span></span>` : ""}
      <span class="chev"><span class="o">Подробнее ▾</span><span class="c">Свернуть ▴</span></span></summary>
    <div class="ch-body">${chQuote("before", "Было", it.before)}${chQuote("after", "Стало", it.after)}${chQuote("ref", "Эталон", it.reference)}</div></details>`;
}
function chOpenItem(it, btnLabel, primary, unchecked = false) {
  const value = it.after?.value || it.before?.value;
  const approved = ["accepted", "edited"].includes(it.status);
  const reason = it.reason?.replace(/^Копия не перепроверена:\s*/i, "");
  const quotes = it.sides?.length ? chSides(it) + chQuote("ref", "Эталон", it.reference)
    : chQuote("before", "Было", it.before) + chQuote("after", "Сейчас в копии", it.after) + chQuote("ref", "Эталон", it.reference);
  return `<div class="ch-item"><div class="ch-row"><span class="ttl"><span class="kind">${esc(it.kind_label || "")}${chStatus(it)}</span>${esc(it.title)}</span>
      ${value && value.length <= 72 ? `<span class="ch-delta">${esc(value)}</span>` : ""}</div>
    ${unchecked ? `<div class="ch-question"><p><b>${approved ? "Решение принято. Устранение не подтверждено." : "Результат сверки не подтверждён."}</b>
      ${reason ? `<br><span class="ch-reason">Причина: ${esc(reason)}</span>` : ""}</p></div>`
      : it.question || reason ? `<div class="ch-question"><p>${[it.question ? `<b>Нужно решить:</b> ${esc(it.question)}` : "", reason ? `<span class="ch-reason">${esc(reason)}</span>` : ""].filter(Boolean).join("<br>")}</p></div>` : ""}
    <div class="ch-question">${quotes ? `<details ${it.sides?.length ? "open" : ""}><summary>Цитаты</summary><div class="ch-body" style="padding:12px 0 0">${quotes}</div></details>` : "<span></span>"}
      <button class="${primary ? "primary" : ""}" data-open="${esc(it.open_url || "")}" data-cid="${esc(it.id)}">${esc(btnLabel)}</button></div></div>`;
}
async function loadChanges() {
  const box = $("#changes");
  const rep = await fetchRecheckReport();
  if (!rep) { box.hidden = true; box.innerHTML = ""; return; }
  if (!rep.available) {
    const canRun = !$("#recheckBtn").disabled;
    box.innerHTML = `<div class="changes-head"><div><h2 id="changesTitle">Что изменилось после правок</h2>
      <div class="meta">${esc(rep.reason || "Повторной сверки ещё не было")}</div></div></div>
      ${canRun ? `<button class="primary" id="changesRecheck">Сверить копии заново</button>` : `<p class="muted">Сначала запустите анализ и внесите правки в копии.</p>`}`;
    box.hidden = false;
    if ($("#changesRecheck")) $("#changesRecheck").onclick = () => $("#recheckBtn").click();
    return;
  }
  const s = rep.summary || {};
  const n = (k) => s[k] ?? (rep[k] || []).length;
  const partial = rep.mode === "partial";
  const when = rep.checked_at ? new Date(rep.checked_at).toLocaleString("ru-RU", { dateStyle: "medium", timeStyle: "short" }) : "";
  const block = (key, title, items, render, empty) => `<section class="ch-block ${key}" id="ch-${key}" aria-labelledby="ch-${key}-h">
      <h3 id="ch-${key}-h"><span class="dot" aria-hidden="true"></span>${title}: ${items.length}</h3>
      ${items.length ? items.map(render).join("") : `<div class="none">${empty}</div>`}</section>`;
  const sumCard = (key, label) => `<a class="${key}" href="#ch-${key}"><b>${n(key)}</b>${label}</a>`;
  box.innerHTML = `<div class="changes-head"><div><h2 id="changesTitle">Что изменилось после правок</h2>
      <div class="meta">${esc(rep.mode_label || (partial ? "Сверка прошла частично" : "Сверка прошла полностью"))}${when ? " · " + esc(when) : ""}</div></div>
      ${rep.mock ? `<span class="mock-flag">Демонстрационные данные</span>` : ""}</div>
    ${partial ? `<div class="partial-banner" role="alert"><span class="ic" aria-hidden="true">!</span><div><b>Сверка прошла частично</b>
      ${n("unchecked") ? `Не проверено: ${n("unchecked")} ${plural(n("unchecked"), "случай", "случая", "случаев")}. Для них пока нельзя подтвердить результат по копиям.` : "Часть комплекта требует дополнительной проверки."}</div></div>` : ""}
    <div class="ch-summary">${sumCard("fixed", "устранено")}${sumCard("remaining", "осталось")}${sumCard("new", "появилось")}${partial && n("unchecked") ? sumCard("unchecked", "не проверено") : ""}</div>
    ${block("fixed", "Устранено", rep.fixed || [], chFixedItem, "Устранение ни одной коллизии не подтверждено.")}
    ${block("remaining", "Осталось", rep.remaining || [], (it) => chOpenItem(it, "Продолжить работу", true), partial ? "В проверенной части оставшихся коллизий не найдено." : "Открытых находок нет.")}
    ${block("new", "Появилось", rep.new || [], (it) => chOpenItem(it, "Открыть на ревью", false), partial ? "В проверенной части новых коллизий не найдено." : "Повторная сверка новых коллизий не нашла.")}
    ${partial && n("unchecked") ? block("unchecked", "Не проверено", rep.unchecked || [], (it) => chOpenItem(it, "Открыть исходную карточку", false, true), "—") : ""}`;
  box.hidden = false;
  $$("#changes [data-open]").forEach((b) => {
    b.disabled = Boolean(rep.mock);
    b.addEventListener("click", () => openConflictFromReport(b));
  });
}
function highlightReviewCard(id) {
  const el = document.getElementById("c-" + id);
  if (el) {
    el.scrollIntoView({ block: "start", behavior: "smooth" });
    el.classList.add("flash-card");
    setTimeout(() => el.classList.remove("flash-card"), 2500);
  }
}
async function openConflictFromReport(button) {
  const url = button.dataset.open;
  if (url.startsWith("#recheck-conflict/")) {
    return continueReview(button, url.slice("#recheck-conflict/".length));
  }
  const id = url.startsWith("#conflict/") ? url.slice("#conflict/".length) : button.dataset.cid;
  try {
    const conf = (await api("/api/conflicts")).find((c) => c.conflict_id === id);
    if (!conf) throw Error(`Карточка ${id} не найдена в текущем проходе`);
    state.reviewDoc = null;
    for (const selector of ["#fDoc", "#fType", "#fSev", "#fStatus", "#fSource"]) $(selector).value = "";
    $("#fOnlyOpen").checked = false;
    state.currentInd = conf.indicator_id;
    await showTab("collisions");
    highlightReviewCard(id);
  } catch (e) { toast(e.message); }
}
