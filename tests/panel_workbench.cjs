// Exercise the real panel click handlers using an offline EDA/Bridge fixture.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../extension/iframe/panel.html'), 'utf8');
const elements = new Map();
function element(id, attributes = {}) {
  if (!elements.has(id)) {
    const classes = new Set();
    elements.set(id, {
      value: '', innerHTML: '', textContent: '', disabled: false,
      classList: { add: key => classes.add(key), remove: key => classes.delete(key), toggle() {} },
      addEventListener(event, fn) { this[event] = fn; },
      getAttribute: key => attributes[key], focus() {}, prepend() {},
    });
  }
  return elements.get(id);
}
const page = element('resultArea');
let links = [];
page.querySelectorAll = selector => {
  if (selector !== '[data-locate]') return [];
  links = Array.from(page.innerHTML.matchAll(/data-locate="(\d+)">([^<]+)/g), ([, id, label]) => {
    const btn = element('locate ' + id + label, { 'data-locate': id });
    btn.label = label;
    return btn;
  });
  return links;
};
const signoff = element('signoff', { 'data-action': 'signoff' });
const control = id => element(id);
const tick = () => new Promise(resolve => setImmediate(resolve));

async function main() {
  let project = 'A', doc = '', copied = '', selected = '', zoomTab = '', rejectPads = false, ambiguous = false;
  const key = 'pineye_review_project_v2_A';
  const store = new Map([[key, { rulesYaml: 'saved rules', ignores: {} }]]);
  const requests = [];
  const schPages = ['page1', 'page2'].map(uuid => ({ uuid, parentSchematicUuid: 'sch' }));
  const eda = {
    dmt_Project: { getCurrentProjectInfo: async () => ({ uuid: project }) },
    dmt_EditorControl: {
      openDocument: async uuid => { doc = uuid; return uuid; },
      waitForDocumentReady: async () => true,
      activateDocument: async tab => { doc = tab; return true; },
      zoomToSelectedPrimitives: async tab => { zoomTab = tab; return {}; },
    },
    dmt_Schematic: { getAllSchematicPagesInfo: async () => schPages },
    dmt_Pcb: { getAllPcbsInfo: async () => [{ uuid: 'pcb', name: 'A' }] },
    sch_ManufactureData: {
      getNetlistFile: async () => ({ text: async () => '{"components":{}}' }),
      getBomFile: async () => new Blob(['Designator,Value\nU1,test']),
    },
    sch_PrimitiveComponent: {
      getAll: async () => doc === 'page2' || ambiguous ? [{ primitiveId: doc + '-U1', designator: 'U1' }] : [],
      getAllPinsByPrimitiveId: async () => [{ primitiveId: 'sch.pin.3', pinNumber: '3' }],
    },
    pcb_PrimitiveComponent: {
      getAll: async () => [{ getState_PrimitiveId: () => 'pcb.U1', getState_Designator: () => 'U1' }],
      getAllPinsByPrimitiveId: async () => [{ getState_PrimitiveId: () => 'pcb.pad.A2', getState_PadNumber: () => 'A2' }],
    },
    sys_Storage: {
      getExtensionUserConfig: async k => store.get(k),
      setExtensionUserConfig: async (k, value) => store.set(k, structuredClone(value)),
    },
    sys_Message: { showToastMessage() {} },
  };
  eda.sch_SelectControl = eda.pcb_SelectControl = {
    clearSelected: async () => { selected = ''; },
    doSelectPrimitives: async ids => {
      if (rejectPads && Array.isArray(ids)) throw Error('sub-selection unavailable');
      selected = String(ids);
      return true;
    },
  };
  const findings = [
    { stage: 'schematic', rule_id: 'route', title: 'route', designator: 'U1 -> U2', pin: '3 (TX) -> 5 (RX)' },
    { stage: 'schematic', source: 'drc', rule_id: 'erc', designator: 'U1, U5, U12', pin: '-' },
    { stage: 'placement', rule_id: 'consistency_pcb_pad_net_mismatch', designator: 'U1', pin: 'A2' },
    { stage: 'placement', rule_id: 'consistency_pcb_missing_pad', designator: 'U1', pin: '7' },
  ];
  const json = obj => ({ ok: true, json: async () => obj });
  const fetch = async (url, options) => {
    if (url.endsWith('/health')) return json({ version: 'test' });
    requests.push({ url, body: JSON.parse(options.body) });
    if (url.endsWith('/api/draft-rules')) return json({ ok: true, rulesYaml: 'version: 1\n', summary: { connections: 2, bom_rules: 1 } });
    return json({ ok: true, stage: 'signoff', evidence: { pcb: true, bom: true },
      summary: { error_count: 3, warning_count: 0, ignored_count: 0, score: 40, light: 'RED' },
      coverage: { pins: { covered: 1, total: 4, percent: 25 }, nets: { covered: 0, total: 2, percent: 0 }, bom: null,
        uncovered_interfaces: ['SPI<&>'] }, findings,
    });
  };
  vm.runInNewContext(source.match(/<script>([\s\S]*?)<\/script>/)[1], {
    document: { getElementById: control, querySelectorAll: () => [signoff], createTextNode: x => x },
    eda, fetch, TextDecoder, Uint8Array, navigator: { clipboard: { writeText: async text => { copied = text; } } },
  });
  await tick();
  signoff.click();
  await tick();
  assert.match(page.innerHTML, /发现 2 项差异/);
  assert.match(page.innerHTML, /1 \/ 4（25%）/);
  assert.match(page.innerHTML, /SPI&lt;&amp;&gt;/);
  assert.equal(links.length, 7);
  assert.ok(links.find(x => x.label === '定位原理图 U1.7'));
  const sch = links.find(x => x.label === '定位原理图 U1.3');
  const pcb = links.find(x => x.label === '定位 PCB U1.A2');
  assert.ok(sch && pcb);
  await sch.click();
  assert.equal(selected, 'sch.pin.3');
  assert.equal(zoomTab, 'page2');
  await pcb.click();
  assert.equal(selected, 'pcb.pad.A2');
  assert.equal(zoomTab, 'pcb');
  rejectPads = true;
  await pcb.click();
  assert.equal(selected, 'pcb.U1');
  assert.match(control('locateStatus2').textContent, /请在器件上核对 A2/);
  ambiguous = true;
  await sch.click();
  assert.match(control('locateStatus0').textContent, /多个匹配/);
  assert.equal(selected, 'pcb.U1');
  await links.find(x => x.label === '定位原理图 U5').click();
  assert.match(control('locateStatus1').textContent, /未找到器件/);
  project = 'B';
  await sch.click();
  assert.equal(selected, 'pcb.U1');
  assert.match(control('locateStatus0').textContent, /工程或报告已变化/);
  project = 'A';

  // Generating and loading a draft are distinct from persisting it.
  control('cfgRulesYaml').value = 'unsaved edit';
  await control('btnDraftRules').click();
  const draftRequest = requests.at(-1);
  assert.ok(draftRequest.url.endsWith('/api/draft-rules'));
  assert.deepEqual(Object.keys(draftRequest.body).sort(), ['bomCsv', 'netlist']);
  assert.equal(control('draftPreview').value, 'version: 1\n');
  await control('btnCopyDraft').click();
  assert.equal(copied, 'version: 1\n');
  assert.equal(control('cfgRulesYaml').value, 'unsaved edit');
  await control('btnLoadDraft').click();
  assert.equal(control('cfgRulesYaml').value, 'unsaved edit');
  await control('btnLoadDraft').click();
  assert.equal(control('cfgRulesYaml').value, copied);
  assert.equal(store.get(key).rulesYaml, 'saved rules');
  await control('btnSaveSettings').click();
  assert.equal(store.get(key).rulesYaml, copied);
  project = 'B';
  copied = '';
  await control('btnCopyDraft').click();
  assert.equal(copied, '');
  assert.equal(control('draftPreview').value, '');
  assert.equal(store.has('pineye_review_project_v2_B'), false);
  console.log('Panel navigation, coverage and draft workflow OK');
}
main().catch(err => { console.error(err); process.exitCode = 1; });
