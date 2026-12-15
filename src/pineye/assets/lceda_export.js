// 运行在嘉立创 EDA 专业版会话中的只读导出脚本（通过 `lceda-pro invoke --ext-uuid eda` 调用）
const args = __CLI__.args || {};
const outDir = args.outDir || '';
const epro2Path = args.epro2Path || '';
const projDir = args.projDir || '';
const includeDrc = Boolean(args.includeDrc);
const includePcb = Boolean(args.includePcb) || includeDrc;
const inlineReturn = Boolean(args.inlineReturn);
const edition = String(args.edition || 'lceda').toLowerCase();

if (!inlineReturn && !outDir) {
  throw new Error('Missing args.outDir');
}

function uint8ToBase64(bytes) {
  let binary = '';
  const chunkSize = 8192;
  for (let i = 0; i < bytes.length; i += chunkSize) {
    const slice = bytes.subarray(i, i + chunkSize);
    binary += String.fromCharCode.apply(null, slice);
  }
  return btoa(binary);
}

let importedInfo = null;
if (epro2Path) {
  const eproFile = await eda.sys_FileSystem.readFileFromFileSystem(epro2Path);
  if (!eproFile) {
    throw new Error('Failed to read epro2 file: ' + epro2Path);
  }
  const importTypes = edition === 'easyeda' ? ['EasyEDA Pro', 'JLCEDA Pro'] : ['JLCEDA Pro', 'EasyEDA Pro'];
  let lastImportErr = null;
  for (const fType of importTypes) {
    try {
      importedInfo = await eda.sys_FileManager.importProjectByProjectFile(
        eproFile,
        fType,
        undefined,
        {
          operation: 'Offline Client Local Path',
          folderPath: projDir,
          fileFormat: 'eprj3',
        }
      );
      if (importedInfo && importedInfo.uuid) break;
    } catch (err) {
      lastImportErr = err;
    }
  }
  if (!importedInfo || !importedInfo.uuid) {
    throw new Error('Failed to import epro2 project: ' + (lastImportErr ? lastImportErr.message : 'unknown'));
  }
  const opened = await eda.dmt_Project.openProject(importedInfo.uuid);
  if (!opened) {
    throw new Error('Failed to open imported project: ' + importedInfo.uuid);
  }
}

await eda.dmt_Project.waitForReady().catch(() => false);
const projectInfo = await eda.dmt_Project.getCurrentProjectInfo();
let edaVersion = null;
try {
  edaVersion = await eda.sys_Environment?.getEditorCurrentVersion?.() || null;
} catch {
  // Older clients may omit the environment API.
}

const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
if (!pages || pages.length === 0) {
  throw new Error('EDA 会话未返回原理图页。请确认当前窗口已打开包含原理图的工程；目录工程可改用同版 .epro2 归档导出。');
}

// 记录当前活跃标签页（若后续为了取数切换了标签页，结束时尽量恢复用户的视图）
let prevActiveTabId = null;
if (eda.dmt_EditorControl.getSplitScreenTree) {
  const tree = await eda.dmt_EditorControl.getSplitScreenTree().catch(() => null);
  (function findActive(node) {
    if (!node || prevActiveTabId) return;
    if (node.activeTabId) {
      prevActiveTabId = node.activeTabId;
      return;
    }
    if (Array.isArray(node.children)) {
      for (const child of node.children) findActive(child);
    }
  })(tree);
}

let netJlc = null;
let bomCsv = null;
let pcbSnapshot = null;
let schDrc;
let pcbDrc;
let pcbExported = false;

try {
  const schTabId = await eda.dmt_EditorControl.openDocument(pages[0].uuid);
  if (!schTabId) {
    throw new Error('Failed to open schematic page: ' + pages[0].uuid);
  }
  const schReady = await eda.dmt_EditorControl.waitForDocumentReady(schTabId, 60000);
  if (!schReady) {
    throw new Error('Schematic page timed out waiting for ready');
  }

  if (includePcb && pages.length > 1 && (pages.some(p => !p.parentSchematicUuid) ||
      new Set(pages.map(p => p.parentSchematicUuid)).size !== 1)) {
    throw new Error('布局快照需要一个明确的原理图；此工程包含多套或未标明归属的图页');
  }
  if (includeDrc) {
    schDrc = await eda.sch_Drc.check(true, false, true);
  }

  const netTypes = edition === 'easyeda' ? ['EasyEDA', 'JLCEDA'] : ['JLCEDA', 'EasyEDA'];
  for (const nType of netTypes) {
    try {
      netJlc = await eda.sch_ManufactureData.getNetlistFile('pineye_netlist', nType);
      if (netJlc) break;
    } catch (err) {}
  }
  if (!netJlc) {
    throw new Error('Failed to export JLCEDA/EasyEDA JSON netlist');
  }

  bomCsv = await eda.sch_ManufactureData.getBomFile('pineye_bom', 'csv');
  if (!bomCsv) {
    throw new Error('Failed to export BOM csv');
  }
  // A cold-opened document can initially return [] even for a known warning.
  // Keep any positive result. Recheck a clean result after loading the netlist and BOM.
  if (includeDrc && Array.isArray(schDrc) && schDrc.length === 0) {
    schDrc = await eda.sch_Drc.check(true, false, true);
  }

  if (includePcb && eda.dmt_Pcb && eda.dmt_Pcb.getAllPcbsInfo) {
    const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
    if (pcbs?.length > 1) {
      throw new Error('发现多个 PCB 文档，需要明确的单板快照');
    }
    if (pcbs && pcbs.length > 0) {
      const pcbTabId = await eda.dmt_EditorControl.openDocument(pcbs[0].uuid);
      if (pcbTabId && (await eda.dmt_EditorControl.waitForDocumentReady(pcbTabId, 60000))) {
        if (includeDrc) pcbDrc = await eda.pcb_Drc.checkDetailed();
        const rawComponents = await eda.pcb_PrimitiveComponent.getAll();
        const components = [];
        for (const comp of Array.isArray(rawComponents) ? rawComponents : []) {
          const compId = comp.getState_PrimitiveId ? comp.getState_PrimitiveId() : comp.primitiveId;
          const des = comp.getState_Designator ? comp.getState_Designator() : (comp.designator || '');
          const rawPins = compId
            ? await eda.pcb_PrimitiveComponent.getAllPinsByPrimitiveId(compId)
            : [];
          const pads = (Array.isArray(rawPins) ? rawPins : []).map((p) => ({
            primitiveId: p.getState_PrimitiveId ? p.getState_PrimitiveId() : p.primitiveId,
            padNumber: p.getState_PadNumber ? p.getState_PadNumber() : (p.padNumber || ''),
            net: p.getState_Net ? p.getState_Net() : (p.net || ''),
            x: p.getState_X ? p.getState_X() : p.x,
            y: p.getState_Y ? p.getState_Y() : p.y,
            layer: p.getState_Layer ? p.getState_Layer() : p.layer,
          }));
          components.push({
            primitiveId: compId,
            designator: des,
            x: comp.getState_X ? comp.getState_X() : comp.x,
            y: comp.getState_Y ? comp.getState_Y() : comp.y,
            layer: comp.getState_Layer ? comp.getState_Layer() : comp.layer,
            rotation: comp.getState_Rotation ? comp.getState_Rotation() : comp.rotation,
            pads,
          });
        }
        pcbSnapshot = {
          pcbName: pcbs[0].name,
          pcbUuid: pcbs[0].uuid,
          componentCount: components.length,
          padCount: components.reduce((acc, c) => acc + c.pads.length, 0),
          components,
        };
        pcbExported = true;
      }
    }
  }
} finally {
  if (prevActiveTabId && eda.dmt_EditorControl.activateDocument) {
    await eda.dmt_EditorControl.activateDocument(prevActiveTabId).catch(() => false);
  }
}

if (includePcb && !pcbExported) {
  throw new Error('Requested PCB layout could not be exported');
}

if (inlineReturn) {
  const netlistText = await netJlc.text();
  const bomBytes = new Uint8Array(await bomCsv.arrayBuffer());
  const bomBase64 = uint8ToBase64(bomBytes);
  return {
    projectName: projectInfo ? projectInfo.friendlyName : (importedInfo ? importedInfo.friendlyName : ''),
    edaVersion,
    projectUuid: projectInfo ? projectInfo.uuid : '',
    pagesCount: pages.length,
    pcbExported,
    schDrc, pcbDrc,
    inlineData: {
      netlistText,
      bomBase64,
      pcbSnapshot,
    },
  };
}

const netSaved = await eda.sys_FileSystem.saveFileToFileSystem(outDir + '/', netJlc, 'netlist.json');
if (!netSaved) {
  throw new Error('Failed to save netlist.json to ' + outDir);
}
const bomSaved = await eda.sys_FileSystem.saveFileToFileSystem(outDir + '/', bomCsv, 'bom.csv');
if (!bomSaved) {
  throw new Error('Failed to save bom.csv to ' + outDir);
}
if (includePcb && pcbSnapshot) {
  const blob = new Blob([JSON.stringify(pcbSnapshot, null, 2)], { type: 'application/json' });
  const savedPcb = await eda.sys_FileSystem.saveFileToFileSystem(outDir + '/', blob, 'pcb_layout.json');
  if (!savedPcb) {
    throw new Error('Failed to save pcb_layout.json to ' + outDir);
  }
}

return {
  projectName: projectInfo ? projectInfo.friendlyName : (importedInfo ? importedInfo.friendlyName : ''),
  edaVersion,
  projectUuid: projectInfo ? projectInfo.uuid : '',
  pagesCount: pages.length,
  schDrc, pcbDrc,
  netlistFile: outDir + '/netlist.json',
  bomFile: outDir + '/bom.csv',
  pcbExported,
};
