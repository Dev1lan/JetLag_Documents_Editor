/* Live regression checks for persisted actions, compact tree, return navigation and recheck. */
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const {chromium}=require(process.env.PLAYWRIGHT_MODULE||'playwright');
const url=process.env.DEMO_URL||'http://127.0.0.1:8783/';
const out=path.resolve(process.env.DEMO_OUTPUT||'workspace/review-tree-browser-results');fs.mkdirSync(out,{recursive:true});
(async()=>{
 const browser=await chromium.launch({headless:true,...(process.env.BROWSER_EXECUTABLE?{executablePath:process.env.BROWSER_EXECUTABLE}:{channel:'chrome'})});
 const page=await browser.newPage({viewport:{width:1440,height:1000},colorScheme:'dark'});
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 const tab=async name=>{await page.click(`#tabs [data-tab=${name}]`);await page.waitForSelector(`#tab-${name}.active`);};
 const post=async(route,data={})=>{const r=await page.request.post(new URL('/api/'+route,url).href,{data});assert.ok(r.ok(),await r.text());return r.json();};
 try {
  await page.goto(url);await page.waitForSelector('#corpusSel option',{state:'attached'});
  await page.selectOption('#corpusSel','Ontology-demo');await page.fill('#analysisDate','2026-12-05');
  let response=page.waitForResponse(r=>r.url().endsWith('/api/analyze')&&r.request().method()==='POST');
  await page.click('#runBtn');assert.equal((await response).status(),200);
  await page.waitForFunction(()=>!document.querySelector('#runBtn').disabled);
  const existing=await(await page.request.get(new URL('/api/ontology',url).href)).json();
  for(const n of Object.values(existing.nodes).filter(n=>n.manual)){const r=await page.request.delete(new URL(`/api/ontology/concepts/${n.id}?session_id=${existing.session_id}`,url).href);assert.ok(r.ok());}
  await tab('catalog');await page.waitForSelector('#ontologyTree [data-ontology]');
  assert.equal(await page.locator('.ontology-branch-select').count(),1);
  assert.equal(await page.locator('.ontology-branch-select').innerText(),'Все показатели');
  assert.ok(!(await page.locator('#ontologyTree').innerText()).includes('Все показатели раздела'));
  const graph=await(await page.request.get(new URL('/api/ontology',url).href)).json();
  const leaf=Object.values(graph.nodes).find(n=>n.kind==='indicator'&&n.label==='Давление'&&n.semantic_path[0]==='Гидравлическая система'&&n.semantic_path.at(-1)==='Насос P-1');
  assert.ok(leaf);
  await page.fill('#catSearch','Насос P-1');
  await page.locator(`[data-ontology-leaf="${leaf.id}"]`).click();await page.waitForSelector('[data-ontology-source]');
  const before={selected:leaf.id,search:await page.inputValue('#catSearch'),open:await page.locator('#ontologyTree details[open]').evaluateAll(els=>els.map(e=>e.dataset.ontologyBranch).sort())};
  console.log('Tree baseline and filter passed');
  await page.locator('[data-ontology-source]').first().click();await page.waitForSelector('#tab-viewer.active');
  assert.ok(await page.locator('#ontologyBack').isVisible());
  await page.click('#ontologyBack');await page.waitForSelector('#tab-catalog.active');await page.waitForSelector('#ontologyEditForm',{state:'attached'});
  assert.equal(await page.inputValue('#catSearch'),before.search);
  assert.equal(await page.locator('#ontologyTree .ontology-choice.selected').getAttribute('data-ontology'),leaf.id);
  assert.deepEqual(await page.locator('#ontologyTree details[open]').evaluateAll(els=>els.map(e=>e.dataset.ontologyBranch).sort()),before.open);
  assert.ok(!(await page.locator('#ontologyBack').isVisible()));
  await page.locator('[data-ontology-review]').first().click();await page.waitForSelector('#indDetail .actions');
  assert.ok(await page.locator('#ontologyBack').isVisible());
  const cid=await page.locator('#indDetail .actions').first().getAttribute('data-cid');
  const card=()=>page.locator(`#c-${cid}`);
  const indicator=await page.evaluate(()=>state.currentInd);
  const selected=async action=>{
    await page.waitForFunction(({cid,action})=>document.querySelector(`#c-${cid} [data-selected-action="${action}"]`)?.getAttribute('aria-pressed')==='true',{cid,action});
    assert.equal(await card().locator('[aria-pressed=true]').count(),1);
  };
  const clickAction=async(action,modal=false)=>{
    const result=page.waitForResponse(r=>r.url().endsWith(`/api/conflicts/${cid}/decision`)&&r.request().method()==='POST');
    await card().locator(`[data-act=${action}]`).first().click();
    if(modal){await page.waitForSelector('#mOk');if(action==='edit')await page.fill('#mValue','6 MPa');await page.click('#mOk');}
    assert.equal((await result).status(),200);await selected(action);
  };
  console.log('Source return passed');
  await clickAction('accept');await page.mouse.move(10,10);await card().screenshot({path:path.join(out,'accepted-dark.png')});
  const appearance=await card().locator('[data-act=accept]').evaluate(el=>({bg:getComputedStyle(el).backgroundColor,color:getComputedStyle(el).color}));
  assert.notEqual(appearance.bg,'rgba(0, 0, 0, 0)');
  await page.reload();await page.waitForSelector('#rankList .rank-item');
  await page.locator(`#rankList [data-ind="${indicator}"]`).click();await selected('accept');
  // A fresh navigation after reload establishes a new return location.
  await tab('catalog');await page.waitForSelector('#ontologyTree [data-ontology]');
  await page.fill('#catSearch',before.search);
  await page.locator(`[data-ontology-leaf="${leaf.id}"]`).click();await page.waitForSelector('[data-ontology-review]');
  await page.locator('[data-ontology-review]').first().click();await page.waitForSelector('#indDetail .actions');
  const choice=card().locator('[data-act=choose]').first(), choiceId=await choice.getAttribute('data-claim');
  await clickAction('choose');assert.equal(await card().locator('[data-selected-action=choose]').getAttribute('data-claim'),choiceId);
  await clickAction('edit',true);await clickAction('reject',true);
  // Cancelling a modal leaves the previous persisted decision selected.
  await card().locator('[data-act=expert]').click();await page.click('#mCancel');await selected('reject');
  await clickAction('expert',true);await clickAction('reopen');await clickAction('accept');
  await page.click('#ontologyBack');await page.waitForSelector('#ontologyEditForm',{state:'attached'});
  assert.equal(await page.inputValue('#catSearch'),before.search);
  console.log('Persisted actions and review return passed');
  // Renaming changes the search match, so finish the return-filter check before clearing it.
  await page.fill('#catSearch','');await page.waitForSelector('#ontologyEditForm',{state:'attached'});
  // Long branch and leaf names are visually truncated, but their full text remains available.
  await page.locator('.ontology-edit summary').click();
  const long='Общий визуальный осмотр кронштейнов крепления тяг нижней створки основной опоры шасси '.repeat(3).trim();
  await page.fill('#ontologyEditForm [name=object_label]',long.slice(0,290));
  await page.fill('#ontologyEditForm [name=label]',long.slice(0,290));
  assert.ok(await page.locator('#ontologyEditForm').evaluate(f=>f.checkValidity()));
  const [saved]=await Promise.all([page.waitForResponse(r=>r.url().includes('/api/ontology/concepts/')&&r.request().method()==='PUT'),page.locator('#ontologyEditForm [type=submit]').click()]);
  assert.equal(saved.status(),200);
  await page.waitForFunction(()=>document.querySelector('#ontologyDetail').textContent.includes('Уточнено вручную'));
  console.log('Long label saved');
  await page.fill('#catSearch','');
  const longSummary=page.locator('#ontologyTree summary').filter({has:page.locator('.ontology-branch-label')}).filter({hasText:'Общий визуальный осмотр'}).first();
  const label=longSummary.locator('.ontology-branch-label');
  assert.ok(await longSummary.getAttribute('title'));
  assert.ok(await label.evaluate(el=>el.scrollHeight>el.clientHeight&&parseFloat(getComputedStyle(el).webkitLineClamp)===2));
  if(!(await longSummary.locator('xpath=..').getAttribute('open')!==null)) await longSummary.click();
  const longLeaf=page.locator('#ontologyTree .ontology-name').filter({hasText:'Общий визуальный осмотр'}).first();
  assert.equal(await longLeaf.getAttribute('title'),long.slice(0,290));
  assert.ok(await longLeaf.evaluate(el=>el.scrollWidth>el.clientWidth&&getComputedStyle(el).textOverflow==='ellipsis'));
  await page.screenshot({path:path.join(out,'compact-tree-dark.png'),fullPage:true});
  // Changing the tree presentation must not affect accepted numerical decisions.
  await post('accept-all');await post('apply');await tab('dashboard');
  response=page.waitForResponse(r=>r.url().endsWith('/api/recheck')&&r.request().method()==='POST');
  await page.click('#recheckBtn');assert.equal((await response).status(),200);await page.waitForFunction(()=>!document.querySelector('#recheckBtn').disabled);
  await page.waitForSelector('#ch-fixed');
  const report=await(await page.request.get(new URL('/api/recheck/report',url).href)).json();
  assert.deepEqual(report.summary,{fixed:4,remaining:0,new:0,unchecked:0});assert.equal(report.mode,'full');
  await page.screenshot({path:path.join(out,'four-fixed.png'),fullPage:true});
  await page.click('#themeToggle');await tab('collisions');await page.locator(`#rankList [data-ind="${indicator}"]`).click();await selected('accept');
  await page.waitForLoadState('networkidle');
  await page.screenshot({path:path.join(out,'accepted-light.png'),fullPage:true});
  await page.setViewportSize({width:390,height:844});
  const [catalog] = await Promise.all([
    page.waitForResponse(r=>new URL(r.url()).pathname==='/api/ontology'&&r.request().method()==='GET'),
    tab('catalog'),
  ]);
  assert.ok(catalog.ok());
  await page.locator('.ontology-branch-select').waitFor({state:'attached'});
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  assert.equal(await page.locator('.ontology-branch-select').count(),1);
  await page.screenshot({path:path.join(out,'tree-mobile.png'),fullPage:true});
  // A new analysis invalidates the return location from a previous session.
  await page.locator('.ontology-branch-select').click();await page.locator('[data-ontology-leaf]').first().click();
  await page.waitForSelector('[data-ontology-source]');await page.locator('[data-ontology-source]').first().click();
  await page.waitForSelector('#tab-viewer.active');assert.ok(await page.locator('#ontologyBack').isVisible());
  await page.click('#brandHome');
  response=page.waitForResponse(r=>r.url().endsWith('/api/analyze')&&r.request().method()==='POST');
  await page.click('#runBtn');assert.equal((await response).status(),200);
  await page.waitForFunction(()=>!document.querySelector('#runBtn').disabled);
  assert.ok(!(await page.locator('#ontologyBack').isVisible()));
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(out,'result.json'),JSON.stringify({passed:true,actions:['accept','choose','edit','reject','expert','reopen'],reload_persistence:true,cancel_preserves_decision:true,tree_all_button_count:1,source_and_review_back:true,search_selection_expansion_restored:true,new_analysis_clears_old_return:true,long_labels_truncated_with_full_title:true,report_summary:report.summary,mobile_width:390,themes:['dark','light'],page_errors:errors},null,2));
  console.log('REVIEW TREE AND RECHECK BROWSER PASS');
 } catch(error) {
  await page.screenshot({path:path.join(out,'failure.png'),fullPage:true});
  if(await page.locator('#ontologyEditForm').count()) console.log('Form state',await page.locator('#ontologyEditForm').evaluate(f=>[...f.elements].filter(e=>e.name).map(e=>[e.name,e.value,e.validationMessage])));
  throw error;
 } finally {await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
