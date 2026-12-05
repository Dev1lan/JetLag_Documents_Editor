/* Semantic tree: native disclosures, explicit source evidence and operator-scoped corrections. */
let ontologySelected = null;
let ontologyData = null;
let ontologySession = null;
let ontologyLeafCache = new Map();
const ontologyKinds = {project: 'Комплект', system: 'Направление', subsystem: 'Подсистема', equipment: 'Оборудование', indicator: 'Показатель'};
const ontologyStatus = {manual: 'Уточнено вручную', inferred: 'Предложено по источникам', unknown: 'Нужно уточнить направление'};
async function loadOntology() {
  const box = $("#ontologyTree");
  box.innerHTML = '<p class="muted" role="status">Собираем смысловую структуру…</p>';
  try {
    const data = await api('/api/ontology');
    if (data.session_id !== ontologySession) ontologySelected = null;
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
function renderOntology() {
  if (!ontologyData) return;
  const data = ontologyData, nodes = data.nodes;
  const visible = new Set(Object.values(nodes).filter(n => n.kind === 'indicator' && ontologyMatches(n)).map(n => n.id));
  if (nodes[ontologySelected]?.kind === 'indicator' && !visible.has(ontologySelected)) ontologySelected = data.root_id;
  const renderNode = id => {
    const n = nodes[id];
    if (!(n.concept_ids || []).some(x => visible.has(x))) return '';
    const count = n.concept_ids.filter(x => visible.has(x)).length;
    const label = `<span class="ontology-name">${esc(n.label)}</span><span class="ontology-count">${n.kind === 'indicator' ? esc(n.units.join(' / ') || '—') : count}</span>
      ${n.stats.open ? `<span class="ontology-alert" title="Открытые коллизии">${n.stats.open}</span>` : ''}`;
    const cls = ontologySelected === id ? ' selected' : '';
    if (n.kind === 'indicator') return `<li><button class="ontology-choice${cls}" data-ontology="${esc(id)}" aria-pressed="${ontologySelected === id}">${label}</button></li>`;
    const open = ['project', 'system'].includes(n.kind) || n.concept_ids.includes(ontologySelected) || ontologySelected === id;
    return `<li><details data-ontology-branch="${esc(id)}" ${open ? 'open' : ''}><summary><span class="sr">Раскрыть раздел </span>${esc(n.label)} <span class="ontology-count">${count}</span></summary>
      <button class="ontology-branch-select${cls}" data-ontology="${esc(id)}" aria-pressed="${ontologySelected === id}">Все показатели раздела${n.stats.open ? ` · открыто ${n.stats.open}` : ''}</button>
      <ul>${n.children.map(renderNode).join('')}</ul></details></li>`;
  };
  $('#ontologySummary').innerHTML = `<span><b>${data.summary.indicators}</b> смысловых показателей</span><span><b>${data.summary.mentions}</b> упоминаний</span>
    <span><b>${data.summary.open}</b> открытых коллизий</span><span><b>${data.unclassified}</b> без направления</span>`;
  $('#ontologyTree').innerHTML = visible.size ? `<ul class="ontology-root">${renderNode(data.root_id)}</ul>`
    : `<div class="empty">${data.summary.indicators ? 'По запросу ничего не найдено. Измените поиск или группу.' : 'Пока нет показателей. Загрузите документы и запустите анализ.'}</div>`;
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
    $$('[data-ontology-leaf]', detail).forEach(b => b.onclick = () => { ontologySelected = b.dataset.ontologyLeaf; renderOntology(); });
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
  $$('[data-ontology-review]', detail).forEach(b => b.onclick = () => openIndicator(b.dataset.ontologyReview));
  $$('[data-ontology-source]', detail).forEach(b => b.onclick = () => showTab('viewer', [b.dataset.ontologySource, b.dataset.claim]));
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
