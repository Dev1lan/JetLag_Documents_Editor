/* Optional live browser acceptance. Requires playwright and a running local server. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const root = path.resolve(__dirname, '..');
const output = path.join(root, 'workspace', 'browser-check');
fs.mkdirSync(output, { recursive: true });
const luminance = rgb => {
  const values = rgb.match(/[\d.]+/g).slice(0,3).map(Number).map(x=>{x/=255;return x<=.04045?x/12.92:((x+.055)/1.055)**2.4});
  return .2126*values[0]+.7152*values[1]+.0722*values[2];
};
(async () => {
  const browser = await chromium.launch({headless:true, ...(process.env.BROWSER_EXECUTABLE ? {executablePath:process.env.BROWSER_EXECUTABLE} : {channel:'chrome'})});
  const page = await browser.newPage({viewport:{width:1440,height:1000}});
  const errors=[]; page.on('pageerror',e=>errors.push(e.message));
  try {
    await page.goto(process.env.DEMO_URL || 'http://127.0.0.1:8767');
    await page.waitForSelector('#corpusSel option',{state:'attached'});
    for(const theme of ['light','dark']) {
      if(await page.locator('#themeSelect').count()) await page.selectOption('#themeSelect',theme);
      else if(await page.getAttribute('html','data-theme')!==theme) await page.click('#themeToggle');
      await page.reload();await page.waitForSelector('#corpusSel option',{state:'attached'});
      assert.equal(await page.getAttribute('html','data-theme'),theme);
      const colors = await page.locator('body').evaluate(el=>({fg:getComputedStyle(el).color,bg:getComputedStyle(el).backgroundColor}));
      const a=luminance(colors.fg), b=luminance(colors.bg);
      assert.ok((Math.max(a,b)+.05)/(Math.min(a,b)+.05)>=4.5,'Body contrast');
      await page.screenshot({path:path.join(output,theme+'.png'),fullPage:true});
    }
    await page.emulateMedia({colorScheme:'light'});
    if(await page.locator('#themeSelect').count()) await page.selectOption('#themeSelect','system');
    else {await page.evaluate(()=>localStorage.removeItem('sborshchik.theme'));await page.reload();await page.waitForSelector('#corpusSel option',{state:'attached'});}
    assert.equal(await page.getAttribute('html','data-theme'),'light');
    await page.emulateMedia({colorScheme:'dark'});await page.waitForFunction(()=>document.documentElement.dataset.theme==='dark');
    const files=fs.readdirSync(path.join(root,'fixtures/demo')).filter(n=>n.endsWith('.txt')).map(n=>path.join(root,'fixtures/demo',n));
    const uploaded=page.waitForResponse(r=>r.url().endsWith('/api/upload')&&r.request().method()==='POST');
    await page.setInputFiles('#fileInput',files);await page.click('#uploadBtn');assert.equal((await uploaded).status(),200);
    await page.waitForFunction(()=>document.querySelector('#uploadMsg').textContent.includes('Файлов: 5'));
    await page.click('#referenceSettings summary');await page.fill('#referenceFile','01-reference.txt');await page.fill('#referenceClause','3.2');
    await page.check('#referenceConfirmed');await page.fill('#analysisDate','2026-12-05');
    const analyzed=page.waitForResponse(r=>r.url().endsWith('/api/analyze')&&r.request().method()==='POST');
    await page.click('#runBtn');assert.equal((await analyzed).status(),200);
    await page.locator('#runBtn').waitFor({state:'visible'});
    await page.waitForFunction(()=>!document.querySelector('#runBtn').disabled);
    await page.click('[data-tab="collisions"]');await page.waitForSelector('#rankList .rank-item');
    await page.click('#rankList .rank-item');await page.waitForSelector('#indDetail .conf');
    await page.screenshot({path:path.join(output,'findings-dark.png'),fullPage:true});
    const accept=page.waitForResponse(r=>r.url().endsWith('/api/accept-all'));
    await page.click('#acceptAllBtn');await accept;
    const applied=page.waitForResponse(r=>r.url().endsWith('/api/apply'));
    await page.click('#applyAllBtn');assert.equal((await applied).status(),200);
    await page.click('#mClose');
    await page.click('[data-tab="journal"]');await page.waitForSelector('#editsList a');
    await page.reload();await page.waitForSelector('#editsList a');
    const href=await page.locator('#editsList a').first().getAttribute('href');assert.equal((await page.request.get(new URL(href,page.url()).href)).status(),200);
    await page.click('[data-tab="dashboard"]');
    const checked=page.waitForResponse(r=>r.url().endsWith('/api/recheck'));
    await page.click('#recheckBtn');assert.equal((await checked).status(),200);
    await page.waitForFunction(()=>!document.querySelector('#recheckBtn').disabled);
    await page.click('[data-tab="docs"]');await page.selectOption('#corpusSel','RRJ-95');
    if (await page.inputValue('#referenceFile')) {
      if (!(await page.locator('#referenceFile').isVisible())) await page.click('#referenceSettings summary');
      await page.fill('#referenceFile','');
    }
    const rrj=page.waitForResponse(r=>r.url().endsWith('/api/analyze'));await page.click('#runBtn');assert.equal((await rrj).status(),200);
    await page.waitForFunction(()=>!document.querySelector('#runBtn').disabled);
    await page.click('[data-tab="quality"]');await page.waitForFunction(()=>document.querySelector('#qualityPanel').textContent.includes('контрольных парах'));
    await page.screenshot({path:path.join(output,'rrj-quality.png'),fullPage:true});
    await page.click('[data-tab="docs"]');await page.setViewportSize({width:390,height:844});
    await page.waitForTimeout(300);assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'Mobile viewport overflow');
    await page.screenshot({path:path.join(output,'mobile.png'),fullPage:true});
    assert.deepEqual(errors,[]);
    fs.writeFileSync(path.join(output,'result.json'),JSON.stringify({passed:true,themes:['light','dark','system'],demo:'five TXT → decisions → copies → reload → download → recheck',rrj_quality:true,page_errors:errors},null,2));
    console.log('BROWSER PASS');
  } finally {await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
