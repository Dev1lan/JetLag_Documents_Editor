/* Review provenance and manual confirmation for the three semantic regressions. */
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright');
const url = process.env.DEMO_URL || 'http://127.0.0.1:8784/';
const out = path.resolve(process.env.DEMO_OUTPUT || 'workspace/semantic-browser');
(async () => {
  fs.mkdirSync(out, {recursive: true});
  const browser = await chromium.launch({headless: true, ...(process.env.BROWSER_EXECUTABLE
    ? {executablePath: process.env.BROWSER_EXECUTABLE} : {channel: 'chrome'})});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 1600}, colorScheme: 'light'});
    const errors = [], checked = [];
    page.on('pageerror', e => errors.push(e.message));
    for (const set of ['set6', 'set7']) {
      const r = await page.request.post(new URL('/api/analyze', url).href, {data: {
        corpus: `blind/${set}`, backend: 'rules', analysis_date: '2026-12-01'}});
      assert.ok(r.ok(), await r.text());
      await page.goto(url);
      await page.waitForSelector('#corpusSel option', {state: 'attached'});
      const cards = (await (await page.request.get(new URL('/api/conflicts', url).href)).json())
        .filter(c => c.source === 'semantic-rule');
      assert.equal(cards.length, set === 'set6' ? 2 : 1);
      for (const c of cards) {
        await page.evaluate(id => openIndicator(id), c.indicator_id);
        await page.waitForFunction(id => document.querySelector(`#c-${id} .llm-note`)?.textContent
          .includes('Смысловое сопоставление по правилам'), c.conflict_id);
        const card = page.locator(`#c-${c.conflict_id}`);
        assert.equal(await card.locator('[data-act=accept]').isDisabled(), true);
        assert.ok(!(await card.innerText()).includes('LLM-пара'));
        if (c.supporting_sources.length) assert.ok((await card.innerText()).includes('Документ-основание'));
        for (const source of c.knowledge_sources) {
          await card.locator('details').filter({hasText: 'Справочное основание:'}).evaluateAll(
            elements => elements.forEach(element => { element.open = true; }));
          assert.ok((await card.innerText()).includes(source.source_url));
          assert.ok((await card.innerText()).includes(source.limitation));
        }
        checked.push({rule: c.semantic_rule_id, manual_confirmation: true,
          header_sources: c.supporting_sources.length, knowledge_sources: c.knowledge_sources.length});
      }
      await page.screenshot({path: path.join(out, `${set}.png`), fullPage: true});
    }
    assert.deepEqual(errors, []);
    fs.writeFileSync(path.join(out, 'result.json'), JSON.stringify({passed: true, checked, page_errors: errors}, null, 2));
    console.log('SEMANTIC BROWSER PASS: all three rules, sources and disabled automatic acceptance');
  } finally { await browser.close(); }
})().catch(e => {console.error(e); process.exitCode = 1;});
