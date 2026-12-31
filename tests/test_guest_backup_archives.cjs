// Run the shipped archive client with only its authenticated transport replaced.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');
const source = fs.readFileSync('AppImage/lib/guest-backup-archives.ts', 'utf8');
const js = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 } }).outputText;
const backup = { volid: 'local:backup/vzdump-lxc-100-fixture.tar.zst', storage: 'local' };

async function run(responses, compare = false, target) {
  const calls = [];
  const context = { exports: {}, AbortSignal, URLSearchParams, Date, setTimeout: callback => callback(), require: name => {
    assert.equal(name, './api-config');
    return { fetchApi: async (path, options) => {
      calls.push({ path, options });
      assert.ok(responses.length, `unexpected call: ${path}`);
      const response = responses.shift();
      if (response instanceof Error) throw response;
      return response;
    } };
  } };
  vm.runInNewContext(js, context);
  let results, error;
  try {
    const response = compare === 'files'
      ? await context.exports.changedFiles(100, { ...backup, type: 'lxc', ...target, timestamp: 123 }, AbortSignal.timeout(1000))
      : compare === 'history'
      ? await context.exports.packageHistory(100, { ...backup, type: 'lxc', ...target, timestamp: 123 }, AbortSignal.timeout(1000))
      : compare
      ? await context.exports.compareGuestBackup(100, { ...backup, type: 'lxc' }, AbortSignal.timeout(1000), target)
      : await context.exports.deleteGuestBackups(100, [backup]);
    results = JSON.parse(JSON.stringify(response));
  }
  catch (caught) { error = caught; }
  return { calls, results, error };
}

// Render the shipped list with stand-ins for the Monitor layout and hooks.
function checkVerification(component) {
  const React = require('react');
  const { renderToStaticMarkup } = require('react-dom/server');
  const { outputText } = ts.transpileModule(component, { fileName: 'guest-backup-list.tsx',
    compilerOptions: { module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX } });
  let messages;
  const context = { exports: {}, require(name) {
    if (name === 'react' || name === 'react/jsx-runtime') return require(name);
    if (name === '@/lib/i18n/provider') return { useT: () => key => messages[key.split('.').pop()] };
    if (name === '../lib/access') return { useAccess: () => ({ capabilities: { backup: false } }) };
    if (name === './ui/dialog') return { Dialog: () => null };
    if (name === '../lib/guest-backup-archives') return {};
    return new Proxy({}, { get: () => ({ children }) => children ?? null });
  } };
  vm.runInNewContext(outputText, context);
  const render = (verification) => renderToStaticMarkup(React.createElement(context.exports.GuestBackupList, {
    vmid: 100, loading: false, backups: [{ ...backup, date: 'fixture date', protected: true, verification }],
  }));
  for (const locale of ['de', 'en', 'es', 'fr', 'it', 'pt', 'ru', 'sk', 'sv']) {
    messages = JSON.parse(fs.readFileSync(`AppImage/messages/${locale}/common.json`)).vmLxc.backups;
    for (const [state, key] of [['ok', 'verificationOk'], ['failed', 'verificationFailed'], ['unknown', 'verificationUnknown']]) {
      const row = render(state);
      assert.ok(messages[key] && row.includes(messages[key]), `${locale}: ${key}`);
      assert.ok(row.includes(messages.protected));
      if (state !== 'ok') assert.ok(!row.includes('green-') && !row.includes(messages.verificationOk));
      assert.ok(!render(undefined).includes(messages[key]), 'non-PBS or older cached row');
    }
  }
}

process.exitCode = 1;
(async () => {
  const files = { timestamp: 123, limited: true, files: [{ path: '/etc/a.ini', modified: 124 }] };
  const checked = await run([files], 'files');
  assert.deepEqual(checked.results, files);
  const filesUrl = new URL(checked.calls[0].path, 'https://fixture.invalid');
  assert.equal(filesUrl.pathname, '/api/vms/100/backups/changed-files');
  assert.deepEqual(Object.fromEntries(filesUrl.searchParams), backup);
  for (const data of [{ ...files, timestamp: 120 }, { ...files, limited: 1 }, { ...files, files: [null] },
    { ...files, files: [{ path: '/etc/a.ini', modified: 123 }] }]) {
    assert.ok((await run([data], 'files')).error);
  }
  const history = await run([{ timestamp: 123, events: [] }], 'history');
  assert.deepEqual(history.results, []);
  const historyUrl = new URL(history.calls[0].path, 'https://fixture.invalid');
  assert.equal(historyUrl.pathname, '/api/vms/100/backups/packages');
  assert.deepEqual(Object.fromEntries(historyUrl.searchParams), backup);
  const vmBackup = { ...backup, type: 'qemu', volid: 'local:backup/vzdump-qemu-100-fixture.vma.zst' };
  const vmFiles = await run([files], 'files', vmBackup);
  assert.deepEqual(vmFiles.results, files);
  assert.deepEqual(Object.fromEntries(new URL(vmFiles.calls[0].path, 'https://fixture.invalid').searchParams),
    { storage: 'local', volid: vmBackup.volid, kind: 'qemu' });
  const vmHistory = await run([{ timestamp: 123, events: [] }], 'history', vmBackup);
  assert.deepEqual(Object.fromEntries(new URL(vmHistory.calls[0].path, 'https://fixture.invalid').searchParams),
    { storage: 'local', volid: vmBackup.volid, kind: 'qemu' });
  for (const data of [{ timestamp: 124, events: [] }, { timestamp: 123 },
    { timestamp: 123, events: [{ time: '2026-12-27 17:00:00', action: 'unknown', package: 'demo' }] }]) {
    assert.ok((await run([data], 'history')).error);
  }
  const changes = { added: ['mp0'], modified: ['memory'], removed: [] };
  const diff = await run([changes], true);
  assert.deepEqual(diff.results, changes);
  assert.equal(diff.calls.length, 1);
  const url = new URL(diff.calls[0].path, 'https://fixture.invalid');
  assert.equal(url.pathname, '/api/vms/100/backups/compare');
  assert.deepEqual(Object.fromEntries(url.searchParams), { kind: 'lxc', ...backup });
  assert.deepEqual(Object.keys(diff.calls[0].options), ['signal']);
  const target = { type: 'lxc', storage: 'pbs', volid: 'pbs:backup/ct/100/2026-12-27T00:00:25Z', protected: true };
  const pair = await run([changes], true, target);
  assert.deepEqual(pair.results, changes);
  assert.equal(pair.calls.length, 1);
  assert.deepEqual(Object.fromEntries(new URL(pair.calls[0].path, 'https://fixture.invalid').searchParams),
    { kind: 'lxc', ...backup, target_storage: target.storage, target_volid: target.volid });
  assert.deepEqual(Object.keys(pair.calls[0].options), ['signal']);
  for (const invalid of [{ ...backup, type: 'lxc' }, { ...target, type: 'qemu' }, { ...target, volid: '' }, { ...target, storage: '' }]) {
    const refused = await run([], true, invalid);
    assert.equal(refused.calls.length, 0);
    assert.equal(refused.error.message, 'comparisonUnavailable');
  }
  for (const response of [{}, { ...changes, modified: null }, { ...changes, removed: [1] }]) {
    assert.equal((await run([response], true)).error.message, 'comparisonUnavailable');
  }
  const success = await run([{ results: [{ volid: backup.volid, status: 'deleted' }] }]);
  assert.equal(success.results[0].status, 'deleted');
  assert.deepEqual(JSON.parse(success.calls[0].options.body), { confirm: true, backups: [backup] });
  assert.equal(success.calls[0].options.method, 'POST');
  assert.equal(success.calls.length, 1);
  const task = 'UPID:pve1:01:02:03:imgdel:100:root@pam:';
  const pending = { results: [{ volid: backup.volid, status: 'pending', task }] };
  const completed = await run([pending, { volid: backup.volid, status: 'pending' }, { volid: backup.volid, status: 'deleted' }]);
  assert.equal(completed.results[0].status, 'deleted');
  assert.equal(completed.calls.length, 3);
  assert.equal(completed.calls[1].path, `/api/vms/100/backups/delete-status?task=${encodeURIComponent(task)}`);
  assert.equal(completed.calls.filter(call => call.options.method === 'POST').length, 1);
  const failed = await run([pending, { volid: backup.volid, status: 'unconfirmed', error: 'protected' }]);
  assert.equal(failed.results[0].status, 'unconfirmed');
  const lostPost = await run([new Error('network failure')]);
  assert.equal(lostPost.error.message, 'network failure');
  assert.equal(lostPost.calls.length, 1, 'never retry destructive POST');
  const lostStatus = await run([pending, new Error('timeout'), new Error('timeout'), new Error('timeout')]);
  assert.equal(lostStatus.results[0].status, 'unconfirmed');
  assert.equal(lostStatus.calls.length, 4, 'bounded read failures');
  for (const response of [{ results: [] }, { results: [{ volid: 'other', status: 'deleted' }] },
                           { results: [{ volid: backup.volid, status: 'accepted' }] }]) {
    assert.equal((await run([response])).error.message, 'deletionUnconfirmed');
  }
  const foreignStatus = await run([pending, { volid: 'other', status: 'deleted' }]);
  assert.equal(foreignStatus.results[0].status, 'unconfirmed');

  // A delayed refresh may run after the operator has opened a different guest.
  const view = fs.readFileSync('AppImage/components/virtual-machines.tsx', 'utf8');
  const fetcher = view.slice(view.indexOf('const fetchVmBackups ='), view.indexOf('const openBackupModal ='));
  const reads = [], rows = [], loading = [];
  const cache = { backups: new Map(), backupReads: new Map() };
  const vmData = [{ vmid: 100, type: 'lxc' }, { vmid: 101, type: 'qemu' }];
  const fetchList = vm.runInNewContext(ts.transpileModule(fetcher + '\nfetchVmBackups', {
    compilerOptions: { target: ts.ScriptTarget.ES2020 },
  }).outputText, {
    selectedVMRef: { current: vmData[1] }, vmData, vmModalCacheRef: { current: cache },
    fetchApi: path => new Promise(resolve => reads.push({ path, resolve })),
    setBackupInventory: state => rows.push(state), setLoadingBackups: value => loading.push(value),
  });
  const previous = fetchList(100);
  reads.shift().resolve({ backups: [] });
  await previous;
  assert.deepEqual(loading, [], 'Refreshing another guest must not toggle the spinner');
  assert.equal(rows.length, 0);
  const older = fetchList(101);
  const newer = fetchList(101, true);
  reads[1].resolve({ backups: [], incomplete: true });
  await newer;
  reads[0].resolve({ backups: [backup] });
  await older;
  assert.equal(cache.backups.get(101).warning, 'unavailable');
  assert.equal(rows.length, 1, 'An old response must not replace the current list');
  assert.equal(loading.at(-1), false);
  for (const payload of [
    { vmid: 101, backups: [{ ...backup, type: 'lxc' }] },
    { vmid: 100, backups: [{ ...backup, type: 'qemu' }] },
  ]) {
    const changed = fetchList(101);
    reads.at(-1).resolve(payload);
    await changed;
    assert.equal(rows.at(-1).backups.length, 0, 'Never offer another guest’s backup for deletion');
    assert.equal(cache.backups.get(101).warning, 'unavailable');
  }

  const component = fs.readFileSync('AppImage/components/guest-backup-list.tsx', 'utf8');
  checkVerification(component);
  const english = JSON.parse(fs.readFileSync('AppImage/messages/en/common.json')).vmLxc.backups;
  for (const [, key] of component.matchAll(/t\("vmLxc\.backups\.([A-Za-z]+)"/g)) {
    assert.ok(typeof english[key] === 'string' && english[key].length, `English translation: ${key}`);
  }
  assert.ok(component.includes('disabled={disabled || !!backup.protected'));
  assert.ok(component.includes('!backup.protected'));
  assert.ok(component.includes('DialogDescription'));
  const parent = fs.readFileSync('AppImage/components/virtual-machines.tsx', 'utf8');
  assert.ok(parent.includes('<GuestBackupList'));
  assert.ok(parent.includes('await fetchVmBackups(selectedVM.vmid, true)'));
  console.log('PASS: backup comparison targets, native task completion, partial/unconfirmed outcomes, lost responses, no destructive retries, translated UI and forced refresh');
  process.exitCode = 0;
})().catch(error => { console.error(error); process.exitCode = 1; });
