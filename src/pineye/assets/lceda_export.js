// 运行在嘉立创 EDA 专业版无头会话中的只读导出脚本（通过 `lceda-pro invoke --ext-uuid eda` 调用）
const args = __CLI__.args || {};
const outDir = args.outDir;
const epro2Path = args.epro2Path || '';
const projDir = args.projDir || '';
const includePcb = Boolean(args.includePcb);

if (!outDir) {
  throw new Error('Missing args.outDir');
}

let importedInfo = null;
if (epro2Path) {
  const eproFile = await eda.sys_FileSystem.readFileFromFileSystem(epro2Path);
  if (!eproFile) {
    throw new Error('Failed to read epro2 file: ' + epro2Path);
  }
  importedInfo = await eda.sys_FileManager.importProjectByProjectFile(
    eproFile,
    'JLCEDA Pro',
    undefined,
    {
      operation: 'Offline Client Local Path',
      folderPath: projDir,
      fileFormat: 'eprj3',
    }
  );
  if (!importedInfo || !importedInfo.uuid) {
    throw new Error('Failed to import epro2 project');
  }
  const opened = await eda.dmt_Project.openProject(importedInfo.uuid);
  if (!opened) {
    throw new Error('Failed to open imported project: ' + importedInfo.uuid);
  }
}

await eda.dmt_Project.waitForReady().catch(() => false);
const projectInfo = await eda.dmt_Project.getCurrentProjectInfo();

const pages = await eda.dmt_Schematic.getAllSchematicPagesInfo();
if (!pages || pages.length === 0) {
  throw new Error('EDA 会话未返回原理图页。请确认工程内有原理图；目录工程可改用同一版 .epro2 归档导出。');
}

const schTabId = await eda.dmt_EditorControl.openDocument(pages[0].uuid);
if (!schTabId) {
  throw new Error('Failed to open schematic page: ' + pages[0].uuid);
}
const schReady = await eda.dmt_EditorControl.waitForDocumentReady(schTabId, 60000);
if (!schReady) {
  throw new Error('Schematic page timed out waiting for ready');
}

const netJlc = await eda.sch_ManufactureData.getNetlistFile('pineye_netlist', 'JLCEDA');
if (!netJlc) {
  throw new Error('Failed to export JLCEDA netlist');
}
const netSaved = await eda.sys_FileSystem.saveFileToFileSystem(outDir + '/', netJlc, 'netlist.json');
if (!netSaved) {
  throw new Error('Failed to save netlist.json to ' + outDir);
}

const bomCsv = await eda.sch_ManufactureData.getBomFile('pineye_bom', 'csv');
if (!bomCsv) {
  throw new Error('Failed to export BOM csv');
}
const bomSaved = await eda.sys_FileSystem.saveFileToFileSystem(outDir + '/', bomCsv, 'bom.csv');
if (!bomSaved) {
  throw new Error('Failed to save bom.csv to ' + outDir);
}

let pcbExported = false;
if (includePcb && eda.dmt_Pcb && eda.dmt_Pcb.getAllPcbsInfo) {
  const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
  if (pcbs && pcbs.length > 0) {
    const pcbTabId = await eda.dmt_EditorControl.openDocument(pcbs[0].uuid);
    if (pcbTabId && (await eda.dmt_EditorControl.waitForDocumentReady(pcbTabId, 60000))) {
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
      const pcbSnapshot = {
        pcbName: pcbs[0].name,
        pcbUuid: pcbs[0].uuid,
        componentCount: components.length,
        padCount: components.reduce((acc, c) => acc + c.pads.length, 0),
        components,
      };
      const blob = new Blob([JSON.stringify(pcbSnapshot, null, 2)], { type: 'application/json' });
      pcbExported = await eda.sys_FileSystem.saveFileToFileSystem(outDir + '/', blob, 'pcb_layout.json');
    }
  }
}

if (includePcb && !pcbExported) {
  throw new Error('Requested PCB layout could not be exported');
}

return {
  projectName: projectInfo ? projectInfo.friendlyName : (importedInfo ? importedInfo.friendlyName : ''),
  projectUuid: projectInfo ? projectInfo.uuid : '',
  pagesCount: pages.length,
  netlistFile: outDir + '/netlist.json',
  bomFile: outDir + '/bom.csv',
  pcbExported,
};
