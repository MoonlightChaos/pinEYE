"use strict";
var edaEsbuildExportName = (() => {
  const PANEL_ID = 'pineye-review-panel';
  const PENDING_ACTION_KEY = 'pineye_pending_action';

  async function openPinEyePanel(action) {
    if (action) {
      await eda.sys_Storage.setExtensionUserConfig(PENDING_ACTION_KEY, action).catch(() => {});
    } else {
      await eda.sys_Storage.deleteExtensionUserConfig(PENDING_ACTION_KEY).catch(() => {});
    }

    const exists = await eda.sys_IFrame.isIFrameAlreadyExist(PANEL_ID).catch(() => false);
    if (exists) {
      await eda.sys_IFrame.closeIFrame(PANEL_ID).catch(() => {});
    }

    const ok = await eda.sys_IFrame.openIFrame('/iframe/panel.html', 960, 700, PANEL_ID, {
      title: '全视之眼 (PinEye) — 硬件复核与降本工作台',
      minimizeButton: true,
      maximizeButton: true,
      grayscaleMask: false,
    });
    if (!ok) {
      eda.sys_Message.showToastMessage('无法打开 PinEye 面板，请确认已打开工程。', 'error', 3);
    }
  }

  function activate() {}

  async function openPanel() {
    await openPinEyePanel('');
  }

  async function runSchematicReview() {
    await openPinEyePanel('schematic');
  }

  async function runPlacementReview() {
    await openPinEyePanel('placement');
  }

  async function runSignoff() {
    await openPinEyePanel('signoff');
  }

  async function runCostOpt() {
    await openPinEyePanel('cost');
  }

  return {
    activate,
    openPanel,
    runSchematicReview,
    runPlacementReview,
    runSignoff,
    runCostOpt,
  };
})();
