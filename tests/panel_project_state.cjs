// 以实际面板入口验证本地 EDA 工程切换，无需启动桌面客户端。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const panel = fs.readFileSync(path.join(__dirname, '../extension/iframe/panel.html'), 'utf8');
const controls = new Map();
function control(id) {
  if (!controls.has(id)) {
    controls.set(id, { value: '', classList: { add() {}, toggle() {} },
      addEventListener(event, handler) { this[event] = handler; }, prepend() {} });
  }
  return controls.get(id);
}

async function main() {
  let project = 'board-A';
  const stored = new Map([
    ['pineye_ext_config_v1', { rulesYaml: 'legacy rules', aiModel: 'old-model' }],
    ['pineye_ext_ignores_v1', { legacy: { reason: 'old acknowledgment' } }],
  ]);
  const eda = {
    dmt_Project: { getCurrentProjectInfo: async () => ({ uuid: project }) },
    sys_Storage: {
      getExtensionUserConfig: async key => structuredClone(stored.get(key)),
      setExtensionUserConfig: async (key, value) => stored.set(key, structuredClone(value)),
    },
    sys_Message: { showToastMessage() {} },
  };
  vm.runInNewContext(panel.match(/<script>([\s\S]*?)<\/script>/)[1], {
    eda, document: { getElementById: control, querySelectorAll: () => [], createTextNode: x => x },
    fetch: async () => ({ ok: true, json: async () => ({ version: 'test' }) }),
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(control('cfgAiModel').value, 'old-model');
  assert.equal(control('cfgRulesYaml').value, '');
  control('cfgRulesYaml').value = 'rules A';
  await control('btnSaveSettings').click();
  const a = 'pineye_review_project_v2_board-A';
  const b = 'pineye_review_project_v2_board-B';
  assert.deepEqual(Object.keys(stored.get(a).ignores), []);
  stored.get(a).ignores.x = { reason: 'only A' };
  project = 'board-B';
  control('cfgRulesYaml').value = 'stale edit from A';
  await control('btnSaveSettings').click();
  assert.equal(stored.has(b), false);
  assert.equal(stored.get(a).rulesYaml, 'rules A');
  await control('btnToggleSettings').click();
  assert.equal(control('cfgRulesYaml').value, '');
  control('cfgRulesYaml').value = 'rules B';
  await control('btnSaveSettings').click();
  assert.deepEqual(Object.keys(stored.get(b).ignores), []);
  assert.equal(stored.get(a).ignores.x.reason, 'only A');
  project = 'board-A';
  await control('btnToggleSettings').click();
  assert.equal(control('cfgRulesYaml').value, 'rules A');
  control('cfgRulesYaml').value = 'rules A revised';
  await control('btnSaveSettings').click();
  assert.deepEqual(Object.keys(stored.get(a).ignores), []);
  project = '';
  await control('btnToggleSettings').click();
  control('cfgRulesYaml').value = 'anonymous';
  await control('btnSaveSettings').click();
  assert.equal(stored.has('pineye_review_project_v2_'), false);
  assert.equal(stored.get(b).rulesYaml, 'rules B');
  console.log('Panel project scope OK');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
