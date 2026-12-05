/* Semantic tree: native disclosures, explicit source evidence and operator-scoped corrections. */
let ontologySelected = null;
let ontologyData = null;
let ontologySession = null;
let ontologyLeafCache = new Map();
let ontologyExpanded = null;
let ontologyRenderedSession = null;
let ontologyReturn = null;
let ontologyReturning = false;
function rememberOntologyExpansion() {
  if (ontologyRenderedSession === ontologySession && $('#ontologyTree details[data-ontology-branch]')) {
    ontologyExpanded = new Set($$('#ontologyTree details[open]').map(el => el.dataset.ontologyBranch));
  }
}
function updateOntologyBack(tab) {
  if (ontologyReturn && state.status?.last_run?.session_id !== ontologyReturn.session) ontologyReturn = null;
  if (tab === 'catalog' && !ontologyReturning) ontologyReturn = null;
  $('#ontologyReturnBar').hidden = !ontologyReturn || tab === 'catalog';
  positionOntologyBack();
}
function positionOntologyBack() {
  const nav = $('#tabs'), header = $('.top');
  const navOnTop = getComputedStyle(nav).top !== 'auto';
  const headerOnTop = ['sticky','fixed'].includes(getComputedStyle(header).position);
  $('#ontologyReturnBar').style.top = `${(headerOnTop ? header.getBoundingClientRect().height : 0) + (navOnTop ? nav.getBoundingClientRect().height : 0) + 8}px`;
}
window.addEventListener('resize', positionOntologyBack);
function leaveOntology(navigate) {
  rememberOntologyExpansion();
  ontologyReturn = {session: ontologySession, selected: ontologySelected, search: $('#catSearch').value,
    group: state.groupFilter, expanded: ontologyExpanded ? [...ontologyExpanded] : [],
    scroll: window.scrollY, treeScroll: $('#ontologyTree').scrollTop};
  return navigate();
}
async function returnToOntology() {
  const saved = ontologyReturn;
  if (!saved || saved.session !== state.status?.last_run?.session_id) return;
  ontologyReturning = true;
  try {
    ontologySelected = saved.selected;
    $('#catSearch').value = saved.search;
    state.groupFilter = saved.group;
    $('#ontologyDetail').innerHTML = '<p class="muted" role="status">Возвращаемся к показателю…</p>';
    await showTab('catalog');
    if (ontologySession !== saved.session) return;
    ontologyExpanded = new Set(saved.expanded);
    $$('#ontologyTree details[data-ontology-branch]').forEach(el => { el.open = ontologyExpanded.has(el.dataset.ontologyBranch); });
    await new Promise(resolve => requestAnimationFrame(resolve));
    const selected = $$('#ontologyTree [data-ontology], #ontologyTree summary').find(el =>
      el.dataset.ontology === saved.selected || el.parentElement.dataset.ontologyBranch === saved.selected);
    selected?.focus({preventScroll:true});
    $('#ontologyTree').scrollTop = saved.treeScroll;
    window.scrollTo(0, saved.scroll);
  } finally {
    ontologyReturning = false;
    ontologyReturn = null;
    $('#ontologyReturnBar').hidden = true;
  }
}
document.getElementById('ontologyBack').addEventListener('click', returnToOntology);
const ontologyKinds = {project: 'Комплект', system: 'Направление', subsystem: 'Подсистема', equipment: 'Оборудование', indicator: 'Показатель'};
const ontologyStatus = {manual: 'Уточнено вручную', inferred: 'Предложено по источникам', unknown: 'Нужно уточнить направление'};
async function loadOntology() {
  const box = $("#ontologyTree");
  rememberOntologyExpansion();
  box.innerHTML = '<p class="muted" role="status">Собираем смысловую структуру…</p>';
  try {
    const data = await api('/api/ontology');
    if (data.session_id !== ontologySession) { ontologySelected = null; ontologyExpanded = null; }
    ontologySession = data.session_id;
    ontologyData = data;
    ontologyLeafCache.clear();
    if (!data.nodes[ontologySelected]) ontologySelected = data.root_id;
  } catch (e) {
    ontologyData = null;
    box.innerHTML = `<p role="alert">Не удалось загрузить структуру: ${esc(e.message)}</p><button id="ontologyRetry">Повторить</button>`;
    $('#ontologyRetry').onclick = async () => { await loadOntology(); renderOntology(); };
    $('#ontologyDetail').innerHTML = '';
    $('#ontologySummary').textContent = '';
  }
}
function ontologyMatches(leaf) {
  const q = ($('#catSearch').value || '').toLocaleLowerCase();
  const ids = new Set(leaf.indicator_ids);
  const inds = state.indicators.filter(i => ids.has(i.indicator_id));
  if (state.groupFilter && !inds.some(i => i.group === state.groupFilter)) return false;
  return !q || [leaf.label, ...leaf.semantic_path, ...leaf.aliases, ...leaf.units,
    ...inds.flatMap(i => [i.name, i.entity, i.attribute, i.indicator_id, ...i.docs])].join(' ').toLocaleLowerCase().includes(q);
}
function renderOntology(reveal = false) {
  if (!ontologyData) return;
  rememberOntologyExpansion();
  const data = ontologyData, nodes = data.nodes;
  const visible = new Set(Object.values(nodes).filter(n => n.kind === 'indicator' && ontologyMatches(n)).map(n => n.id));
  if (nodes[ontologySelected]?.kind === 'indicator' && !visible.has(ontologySelected)) ontologySelected = data.root_id;
  const renderNode = id => {
    const n = nodes[id];
    if (!(n.concept_ids || []).some(x => visible.has(x))) return '';
    const count = n.concept_ids.filter(x => visible.has(x)).length;
    const label = `<span class="ontology-name" title="${esc(n.label)}">${esc(n.label)}</span><span class="ontology-count">${n.kind === 'indicator' ? esc(n.units.join(' / ') || '—') : count}</span>
      ${n.stats.open ? `<span class="ontology-alert" title="Открытые коллизии">${n.stats.open}</span>` : ''}`;
    const cls = ontologySelected === id ? ' selected' : '';
    if (n.kind === 'indicator') return `<li><button class="ontology-choice${cls}" data-ontology="${esc(id)}" aria-pressed="${ontologySelected === id}">${label}</button></li>`;
    const open = ontologyExpanded ? ontologyExpanded.has(id) || (reveal && n.concept_ids.includes(ontologySelected))
      : ['project', 'system'].includes(n.kind) || n.concept_ids.includes(ontologySelected) || ontologySelected === id;
    return `<li><details data-ontology-branch="${esc(id)}" ${open ? 'open' : ''}><summary title="${esc(n.label)}"${ontologySelected === id ? ' aria-current="true"' : ''}><span class="sr">Раскрыть раздел </span><span class="ontology-branch-label">${esc(n.label)}</span><span class="ontology-count">${count}</span></summary>
      ${n.kind === "project" ? `<button class="ontology-branch-select${cls}" data-ontology="${esc(id)}" aria-pressed="${ontologySelected === id}">Все показатели</button>` : ""}
      <ul>${n.children.map(renderNode).join('')}</ul></details></li>`;
  };
  $('#ontologySummary').innerHTML = `<span><b>${data.summary.indicators}</b> смысловых показателей</span><span><b>${data.summary.mentions}</b> упоминаний</span>
    <span><b>${data.summary.open}</b> открытых коллизий</span><span><b>${data.unclassified}</b> без направления</span>`;
  $('#ontologyTree').innerHTML = visible.size ? `<ul class="ontology-root">${renderNode(data.root_id)}</ul>`
    : `<div class="empty">${data.summary.indicators ? 'По запросу ничего не найдено. Измените поиск или группу.' : 'Пока нет показателей. Загрузите документы и запустите анализ.'}</div>`;
  ontologyRenderedSession = ontologySession;
  $$('#ontologyTree summary').forEach(summary => summary.addEventListener('click', () => {
    ontologySelected = summary.parentElement.dataset.ontologyBranch;
    $$('#ontologyTree [data-ontology]').forEach(el => { el.classList.remove('selected'); el.setAttribute('aria-pressed','false'); });
    $$('#ontologyTree summary').forEach(el => el.removeAttribute('aria-current'));
    summary.setAttribute('aria-current','true');
    renderOntologySelection(visible);
  }));
  $$('#ontologyTree [data-ontology]').forEach(b => b.onclick = () => {
    ontologySelected = b.dataset.ontology;
    renderOntology();
  });
  renderOntologySelection(visible);
}
function ontologyTotals(n) {
  return `<div class="ontology-metrics"><span><b>${n.stats.indicators}</b> показателей</span><span><b>${n.stats.conflicts}</b> коллизий</span>
    <span><b>${n.stats.critical}</b> критичных</span><span><b>${n.stats.closed}</b> решений принято</span></div>`;
}
async function renderOntologySelection(visible) {
  const node = ontologyData.nodes[ontologySelected];
  const detail = $('#ontologyDetail');
  if (!node) { detail.innerHTML = ''; return; }
  if (node.kind !== 'indicator') {
    const leaves = node.concept_ids.filter(x => visible.has(x)).map(x => ontologyData.nodes[x])
      .sort((a,b) => [...a.semantic_path,a.label].join(' / ').localeCompare([...b.semantic_path,b.label].join(' / '),'ru'));
    detail.innerHTML = `<div class="ontology-eyebrow">${esc(ontologyKinds[node.kind])}</div><h3>${esc(node.label)}</h3>${ontologyTotals(node)}
      <p class="muted">Выберите показатель, чтобы открыть значения, источники и коллизии.</p>
      ${leaves.length ? `<div class="ontology-leaf-list">${leaves.map(n => `<button data-ontology-leaf="${esc(n.id)}"><span><b>${esc(n.label)}</b>
        <small>${esc(n.semantic_path.join(' → '))}</small></span><span>${esc(n.units.join(' / ') || '—')}${n.stats.open ? ` · открыто ${n.stats.open}` : ''}</span></button>`).join('')}</div>` : '<p class="muted">В выбранном разделе нет показателей по текущему фильтру.</p>'}`;
    $$('[data-ontology-leaf]', detail).forEach(b => b.onclick = () => { ontologySelected = b.dataset.ontologyLeaf; renderOntology(true); });
    return;
  }
  const selected = node.id, session = ontologySession;
  if (!ontologyLeafCache.has(selected)) {
    detail.innerHTML = '<p class="muted" role="status">Загружаем цитаты и связи…</p>';
    try {
      const leaf = await api('/api/ontology/concepts/' + encodeURIComponent(selected));
      if (session !== ontologySession || leaf.session_id !== session || ontologySelected !== selected) return;
      ontologyLeafCache.set(selected, leaf);
    } catch (e) { if (ontologySelected === selected) detail.innerHTML = `<p role="alert">Не удалось открыть показатель: ${esc(e.message)}</p>`; return; }
  }
  const n = ontologyLeafCache.get(selected), cl = n.classification;
  detail.innerHTML = `<div class="ontology-eyebrow">${esc(n.semantic_path.join(' → '))}</div><div class="row-between"><h3>${esc(n.label)}</h3>
    <span class="badge ${n.manual ? 'st-accepted' : 'st-expert'}">${esc(ontologyStatus[cl.status])}</span></div>
    ${ontologyTotals(n)}<p class="muted small">${esc(cl.reason)}${n.manual ? ' Группировка уточнена оператором.' : ''}</p>
    <dl class="ontology-passport"><div><dt>Характеристика</dt><dd>${esc(n.attribute)}</dd></div><div><dt>Единицы</dt><dd>${esc(n.units.join(' / ') || 'Без единицы')}</dd></div>
    <div><dt>Тип значения</dt><dd>${esc(n.value_types.map(t => ({number:'Числовой',numeric:'Числовой',enum:'Списковый',text:'Текстовый',reference:'Ссылка',modality:'Обязательность'}[t] || t)).join(', '))}</dd></div><div><dt>Модификации</dt><dd>${esc(n.variant_labels.join(', ') || 'Не указаны')}</dd></div></dl>
    <details><summary>Синонимы и формулировки · ${n.aliases.length}</summary><p>${n.aliases.map(esc).join(' · ')}</p></details>
    <details class="ontology-edit"><summary>Уточнить группировку и синонимы</summary><p class="muted small">Группировка сохраняется для этого комплекта. Изменение дерева не пересчитывает принятые решения по коллизиям.</p>
      <form id="ontologyEditForm"><div class="grid2"><label class="lbl">Направление<input name="direction" type="text" required maxlength="120" value="${esc(cl.direction)}" list="ontologyDirections"></label>
      <label class="lbl">Подсистема (необязательно)<input name="subsystem" type="text" maxlength="120" value="${esc(cl.subsystem || '')}"></label>
      <label class="lbl">Оборудование / объект<input name="object_label" type="text" required maxlength="300" value="${esc(cl.object_label)}"></label>
      <label class="lbl">Название характеристики<input name="label" type="text" required maxlength="300" value="${esc(n.label)}"></label></div>
      <label class="lbl">Дополнительные синонимы — по одному в строке<textarea name="aliases" rows="3">${esc(n.manual_aliases.join('\n'))}</textarea></label>
      <div class="btnrow"><button class="primary" type="submit">Сохранить группировку</button><button id="ontologyReset" type="button" ${n.manual ? '' : 'disabled'}>Вернуть предложенную</button></div>
      <p id="ontologySaveMsg" role="status"></p></form></details>
    <datalist id="ontologyDirections">${[...new Set([...(ontologyData.directions || []),...Object.values(ontologyData.nodes).filter(x => x.kind === 'system').map(x => x.label)])].map(x => `<option value="${esc(x)}">`).join('')}</datalist>
    <h4>Значения и источники · ${n.sources.length}</h4><div class="ontology-sources">${n.sources.length ? n.sources.map(s => `<article><div class="row-between"><b>${esc(s.filename || s.doc_id)} · ${esc(s.location || s.clause)}</b><span>${esc(s.value || '—')}</span></div>
      <blockquote>${esc(s.quote)}</blockquote>${s.context && s.context !== s.quote ? `<details><summary>Полный контекст</summary><p>${esc(s.context)}</p></details>` : ''}
      <button data-ontology-source="${esc(s.doc_id)}" data-claim="${esc(s.claim_id)}">Открыть в документе</button></article>`).join('') : '<p class="muted">Подтверждённых упоминаний пока нет.</p>'}</div>
    <h4>Разбор коллизий</h4><div class="btnrow">${n.indicator_ids.map(id => `<button class="primary" data-ontology-review="${esc(id)}">Открыть ${esc(id)} · значения и коллизии</button>`).join('')}</div>
    <details class="ontology-relations"><summary>Смысловые связи и идентификатор</summary><code>${esc(n.id)}</code><ul><li>${esc(cl.object_label)} — часть ${esc(cl.subsystem || cl.direction)}</li>
      <li>${esc(n.label)} — характеристика ${esc(cl.object_label)}</li>${n.variant_labels.map(v => `<li>${esc(v)} — вариант ${esc(cl.object_label)}</li>`).join('')}</ul></details>`;
  $$('[data-ontology-review]', detail).forEach(b => b.onclick = () => leaveOntology(() => openIndicator(b.dataset.ontologyReview)));
  $$('[data-ontology-source]', detail).forEach(b => b.onclick = () => leaveOntology(() => showTab('viewer', [b.dataset.ontologySource, b.dataset.claim])));
  const form = $('#ontologyEditForm');
  form.onsubmit = async e => {
    e.preventDefault(); const button = form.querySelector('[type=submit]'); button.disabled = true;
    const values = Object.fromEntries(new FormData(form)); values.aliases = values.aliases.split('\n').map(x => x.trim()).filter(Boolean); values.session_id = session;
    try { await api('/api/ontology/concepts/' + encodeURIComponent(selected), {method:'PUT',body:JSON.stringify(values)}); await loadOntology(); renderOntology(); toast('Группировка сохранена'); }
    catch (e) { $('#ontologySaveMsg').textContent = 'Не удалось сохранить: ' + e.message; }
    finally { button.disabled = false; }
  };
  $('#ontologyReset').onclick = async () => {
    try { await api('/api/ontology/concepts/' + encodeURIComponent(selected) + '?session_id=' + session, {method:'DELETE'}); await loadOntology(); renderOntology(); toast('Возвращена предложенная группировка'); }
    catch (e) { $('#ontologySaveMsg').textContent = e.message; }
  };
}
