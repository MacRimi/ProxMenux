// Render the real summary JSX with fixture state, without API calls or effects.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');
const app = path.resolve(__dirname, '../AppImage');
const appRequire = createRequire(path.join(app, 'package.json'));
const React = appRequire('react');
const { renderToStaticMarkup } = appRequire('react-dom/server');
const ts = appRequire('typescript');
const {load} = require('./test_audit_presentation.cjs');
const source = fs.readFileSync(path.join(app, 'components/audit-report.tsx'), 'utf8');
const compiled = ts.transpileModule(source, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020,
}}).outputText;
function render(locale, findings, status = 'partial', profile = 'full', admin = true) {
  const messages = JSON.parse(fs.readFileSync(path.join(app, 'messages', locale, 'common.json')));
  const t = (key, values = {}) => {
    let text = key.split('.').reduce((o, k) => o?.[k], messages) ?? key;
    for (const [key, value] of Object.entries(values)) text = text.replaceAll(`{${key}}`, value);
    return text;
  };
  const summary = findings.reduce((o, f) => ({...o, [f.classification]: (o[f.classification] || 0) + 1}), {});
  // Positional: one entry per useState in audit-report.tsx, in order.
  const states = ['assessment', false, {status, finished_at: Date.now()/1000}, findings, summary,
    'all', new Set(findings.map(f=>f.check_id)), null, false, null, '', '', '', false,
    {completed: 0, total: 36}, profile, [], null, false, false];
  let index = 0;
  const ui = tag => ({children, ...props}) => React.createElement(tag, props, children);
  const imports = {
    react: {...React, useState: () => [states[index++], () => {}], useEffect: () => {},
      useMemo: cb => cb(), useCallback: cb => cb},
    './ui/card': {Card: ui('section'), CardContent: ui('div'), CardHeader: ui('header'), CardTitle: ui('h2')},
    './ui/button': {Button: ui('button')}, './ui/badge': {Badge: ui('span')},
    './ui/dialog': {Dialog: () => null},
    '../lib/api-config': {fetchApi: () => {throw Error('unexpected API call')}},
    '../lib/i18n/provider': {useT: () => t, useI18n:()=>({language:locale})},
    './audit-inventory': {AuditInventory:()=>null},
    './audit-policy': {AuditPolicy:()=>null},
    './audit-lxc': {AuditLxc:()=>null},
    './audit-changes': {AuditChanges:()=>null},
    './audit-comparison': {AuditComparison:()=>null},
    './ui/label': {Label: ui('label')},
    './ui/select': {Select: ui('div'), SelectContent: ui('div'), SelectItem: ui('option'),
                    SelectTrigger: ui('div'), SelectValue: ui('span')},
    '../lib/audit-document': {},
    './audit-evidence': load(path.join(app,'components/audit-evidence.tsx')),
    './audit-finding-data': load(path.join(app,'components/audit-finding-data.tsx')),
    '../lib/audit-presentation': load(path.join(app,'lib/audit-presentation.ts')),
    '../lib/access': {useAccess: () => ({mode: 'password', capabilities: require('./access-fixture.cjs').withAreas({admin})})},
  };
  const module = {exports: {}};
  new Function('require', 'module', 'exports', compiled)(name => imports[name] || appRequire(name), module, module.exports);
  return {html: renderToStaticMarkup(React.createElement(module.exports.AuditReport)), t};
}
// renderToStaticMarkup escapes text, so a translation containing an
// apostrophe never matches its raw form. Compare against what React
// actually writes.
const esc = (text) => text.replace(/&/g, '&amp;').replace(/</g, '&lt;')
  .replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/'/g, '&#x27;');
const finding = (check_id, state, severity, incomplete = false) => ({
  check_id, state, severity, classification: {fail:'critical',warn:'warning',unknown:'unverified'}[state] || state,
  incomplete, area: check_id.split('.')[0], affected: [], evidence:null, summary_key: null,
});
for (const locale of ['en', 'es', 'de', 'fr', 'it', 'pt', 'ru', 'sk', 'sv']) {
  const fixtures = [finding('backup.guest_coverage', 'fail', 'CRITICAL'),
    finding('system.pending_reboot', 'warn', 'WARNING'),
    finding('hardware.disk_service_life', 'unknown', 'INFO'),
    finding('security.lynis_warnings', 'unknown', 'WARNING')];
  const {html, t} = render(locale, fixtures);
  const action = esc(t('audit.lxc.run'));
  assert(html.includes(action));
  assert(!render(locale, [], 'complete', 'security').html.includes(action));
  assert(!render(locale, [], 'complete', 'full', false).html.includes(action));
  const tools = esc(t('audit.tools.title'));
  assert(html.includes(tools));
  assert(!render(locale, [], 'complete', 'full', false).html.includes(tools));
  const vmAction = esc(t('audit.vm.run'));
  assert(html.includes(vmAction));
  assert(!render(locale, [], 'complete', 'security').html.includes(vmAction));
  assert(!render(locale, [], 'complete', 'full', false).html.includes(vmAction));
  const vm = {...finding('guests.vm_release_support', 'warn', 'WARNING'),
    classification: 'warning', summary_key: 'result', summary_params: {selected: '200', found: 1, unread: 0},
    affected: [{type: 'qemu', vmid: 200, classification: 'warning', reason_key: 'lxcSupportSoon',
      release: 'Debian 12', support_end: '2026-07-11'}]};
  const panelVm = render(locale, [vm], 'complete', 'diagnostic').html;
  assert(panelVm.includes(esc(t('audit.checks.guests.vm_release_support.summary.result', vm.summary_params))));
  assert(panelVm.includes('VM 200') && panelVm.includes('2026-07-11'));
  const failedVm = {...vm, check_id: 'guests.vm_failed_services',
    affected: [{type: 'qemu', vmid: 200, classification: 'warning', reason_key: 'lxcServiceFailed'}]};
  const servicePanel = render(locale, [failedVm], 'complete', 'diagnostic').html;
  assert(servicePanel.includes(esc(t('audit.checks.guests.vm_failed_services.summary.result', failedVm.summary_params))));
  assert(servicePanel.includes('VM 200') && servicePanel.includes(esc(t('audit.presentation.reasons.lxcServiceFailed'))));
  const retryVm = {...vm, check_id: 'guests.vm_restart_attempts',
    affected: [{type: 'qemu', vmid: 200, classification: 'warning', reason_key: 'lxcRestartAttempts'}]};
  const retryHtml = render(locale, [retryVm], 'complete', 'diagnostic').html;
  assert(retryHtml.includes('VM 200') && retryHtml.includes(esc(t('audit.presentation.reasons.lxcRestartAttempts'))));
  assert(retryHtml.includes(esc(t('audit.checks.guests.vm_restart_attempts.summary.result', retryVm.summary_params))));
  const oomVm = {...vm, check_id: 'guests.vm_oom_kills',
    affected: [{type: 'qemu', vmid: 200, classification: 'warning', reason_key: 'lxcOomKilled'}]};
  const oomHtml = render(locale, [oomVm], 'complete', 'diagnostic').html;
  assert(oomHtml.includes('VM 200') && oomHtml.includes(esc(t('audit.presentation.reasons.lxcOomKilled'))));
  assert(oomHtml.includes(esc(t('audit.checks.guests.vm_oom_kills.summary.result', oomVm.summary_params))));
  for (const [check, key] of [['vm_previous_shutdown', 'vmMissingShutdown'], ['vm_tls', 'vmTlsSoon']]) {
    const row = {type: 'qemu', vmid: 200, classification: 'warning', reason_key: key};
    if (check === 'vm_tls') row.tls_date = '2027-01-03';
    const sample = {...vm, check_id: 'guests.' + check, affected: [row]};
    const html = render(locale, [sample], 'complete', 'diagnostic').html;
    assert(html.includes('VM 200') && html.includes(esc(t('audit.presentation.reasons.' + key, {date: row.tls_date}))));
    assert(html.includes(esc(t('audit.checks.guests.' + check + '.summary.result', sample.summary_params))));
  }
  const lxc = [
    ['lxc_kernel_images', 'lxcKernelImage', 'warning'],
    ['lxc_privileged_docker', 'lxcPrivilegedDocker', 'observation'],
    ['lxc_failed_services', 'lxcServiceFailed', 'warning'],
    ['lxc_restart_attempts', 'lxcRestartAttempts', 'warning'],
    ['lxc_oom_kills', 'lxcOomKilled', 'warning'],
    ['lxc_partial_packages', 'lxcPartialPackages', 'warning'],
    ['lxc_release_support', 'lxcSupportSoon', 'warning'],
  ].map(([check, reason, classification]) => ({
    ...finding('guests.' + check, 'warn', classification === 'observation' ? 'INFO' : 'WARNING'),
    classification, summary_key: 'result', summary_params: {selected: '101', found: 1, unread: 0},
    affected: [{type: 'lxc', vmid: 101, classification, reason_key: reason,
               ...(check === 'lxc_release_support' ? { release: 'Debian 12', support_end: '2026-07-11' } : {})}],
  }));
  const guest = render(locale, lxc, 'complete', 'diagnostic');
  assert(guest.html.includes(action));
  for (const item of lxc) {
    assert(guest.html.includes(esc(t('audit.presentation.reasons.' + item.affected[0].reason_key,
      { release: 'Debian 12', date: '2026-07-11' }))));
    assert(guest.html.includes(esc(t('audit.checks.' + item.check_id + '.summary.result', item.summary_params))));
  }
  const ssh = {...finding('guests.lxc_ssh_root', 'observation', 'INFO'),
    summary_key: 'result', summary_params: {selected: '101, 102, 103', found: 1, unread: 0, restricted: '102', disabled: '103', absent: '—'},
    affected: [{type: 'lxc', vmid: 101, classification: 'observation', reason_key: 'lxcSshRootYes'}]};
  const sshPanel = render(locale, [ssh], 'complete', 'diagnostic').html;
  assert(sshPanel.includes(esc(t('audit.presentation.reasons.lxcSshRootYes'))));
  assert(sshPanel.includes(esc(t('audit.checks.guests.lxc_ssh_root.summary.result', ssh.summary_params))));
  const vmRoot = {...ssh, check_id:'guests.vm_ssh_root', affected:[{...ssh.affected[0], type:'qemu'}]};
  assert(t('audit.vm.sshRootOpt', {id:'101'}).includes('101'));
  for (const profile of ['full', 'diagnostic', 'guests']) {
    const policy = render(locale, [vmRoot], 'complete', profile).html;
    assert(policy.includes(esc(t('audit.checks.guests.vm_ssh_root.summary.result', vmRoot.summary_params))));
    assert(policy.includes('PermitRootLogin'));
    assert(!policy.includes(esc(t('audit.noActionNeeded'))));
    const partial = render(locale, [{...vmRoot, classification:'unverified', incomplete:true,
      summary_params:{...vmRoot.summary_params, unread:1}, affected:[...vmRoot.affected,
        {type:'qemu', vmid:104, classification:'unverified', reason_key:'lxcSshUnknown'}]}], 'partial', profile).html;
    for (const key of ['lxcSshUnknown', 'lxcSshRootYes']) assert(partial.includes(esc(t('audit.presentation.reasons.'+key))));
    assert(!partial.includes(esc(t('audit.couldNotEvaluate'))));
    assert(!partial.includes('audit.checks.guests.vm_ssh_root'));
  }
  const failures = {...finding('guests.lxc_ssh_failures', 'unknown', 'INFO', true),
    summary_key: 'result', summary_params: {
      selected: '101, 102, 103, 104, 105', found: 1, counts: '101 (2/53), 102 (0/12), 103 (0/200)', unread: 3},
    affected: [
      {type: 'lxc', vmid: 101, classification: 'observation', reason_key: 'lxcSshFailures'},
      {type: 'lxc', vmid: 103, classification: 'unverified', reason_key: 'lxcSshLimited'},
      {type: 'lxc', vmid: 104, classification: 'unverified', reason_key: 'lxcSshNoEntries'},
      {type: 'lxc', vmid: 105, classification: 'unverified', reason_key: 'lxcSshJournalUnknown'},
    ]};
  const failurePanel = render(locale, [failures], 'complete', 'diagnostic').html;
  const failureSummary = t('audit.checks.guests.lxc_ssh_failures.summary.result', failures.summary_params);
  assert(!failureSummary.includes('{'));
  assert(failureSummary.includes(failures.summary_params.counts));
  assert(failurePanel.includes(esc(failureSummary)));
  assert(failurePanel.includes(esc(t('audit.checks.guests.lxc_ssh_failures.rationale'))));
  for (const row of failures.affected) {
    assert(failurePanel.includes(esc(t('audit.presentation.reasons.' + row.reason_key))));
  }
  assert(!failurePanel.includes('audit.presentation.reasons.lxcSsh'));
  assert(!failurePanel.includes('audit.checks.guests.lxc_ssh_failures'));
  // An empty journal cannot be presented as a sample with zero failures.
  const noEntries = {...finding('guests.lxc_ssh_failures', 'unknown', 'INFO', true),
    summary_key: 'result', summary_params: {selected: '104', found: '—', counts: '—', unread: 1},
    affected: failures.affected.filter(row => row.vmid === 104)};
  const emptyJournal = render(locale, [noEntries], 'complete', 'diagnostic').html;
  assert(emptyJournal.includes(esc(t('audit.checks.guests.lxc_ssh_failures.summary.result', noEntries.summary_params))));
  assert(emptyJournal.includes(esc(t('audit.presentation.reasons.lxcSshNoEntries'))));
  assert(!emptyJournal.includes(esc(t('audit.presentation.reasons.lxcSshFailures'))));
  // VM results use the same journal states, but the opt-in and summary identify the VM.
  const vmCheck = 'guests.vm_ssh_failures';
  const vmJournal = {...failures, check_id: vmCheck,
    affected: failures.affected.map(row => ({...row, type: 'qemu'}))};
  const journalPanel = render(locale, [vmJournal], 'partial', 'diagnostic').html;
  assert(journalPanel.includes(esc(t('audit.unverifiedChecks', {checks: t('audit.checks.' + vmCheck + '.title')}))));
  assert(t('audit.vm.sshFailuresOpt', {id: '101'}).includes('101'));
  const journalSummary = t('audit.checks.' + vmCheck + '.summary.result', vmJournal.summary_params);
  assert(journalSummary.includes(vmJournal.summary_params.counts) && !journalSummary.includes('{'));
  assert(journalPanel.includes(esc(journalSummary)));
  assert(journalPanel.includes(esc(t('audit.checks.' + vmCheck + '.rationale'))));
  assert(!journalPanel.includes('audit.checks.' + vmCheck) && !journalPanel.includes('LXC 101'));
  for (const row of vmJournal.affected) {
    assert(journalPanel.includes('VM ' + row.vmid));
    assert(journalPanel.includes(esc(t('audit.presentation.reasons.' + row.reason_key))));
  }
  const vmNoEntries = {...noEntries, check_id: vmCheck, affected: vmJournal.affected.filter(row => row.vmid === 104)};
  const vmNoData = render(locale, [vmNoEntries], 'partial', 'diagnostic').html;
  assert(vmNoData.includes(esc(t('audit.checks.' + vmCheck + '.summary.result', vmNoEntries.summary_params))));
  assert(vmNoData.includes(esc(t('audit.presentation.reasons.lxcSshNoEntries'))));
  assert(!vmNoData.includes(esc(t('audit.presentation.reasons.lxcSshFailures'))));
  // The totals remain meaningful when only part of the selection could be read.
  for (const [result, partial, missing] of [[failures, failurePanel, emptyJournal], [vmJournal, journalPanel, vmNoData]]) {
    assert(!partial.includes(esc(t('audit.couldNotEvaluate'))));
    assert(missing.includes(esc(t('audit.couldNotEvaluate'))));
    const limited = {...result,
      summary_params: {selected: '103', found: 0, counts: '103 (0/200)', unread: 1},
      affected: result.affected.filter(row => row.vmid === 103)};
    const sample = render(locale, [limited], 'partial', 'diagnostic').html;
    assert(sample.includes('0/200') && sample.includes(esc(t('audit.presentation.reasons.lxcSshLimited'))));
    assert(!sample.includes(esc(t('audit.couldNotEvaluate'))) && !sample.includes(esc(t('audit.noActionNeeded'))));
    const observed = {...result, classification: 'observation', incomplete: false,
      summary_params: {selected: '101', found: 1, counts: '101 (2/53)', unread: 0},
      affected: [result.affected[0]]};
    const detail = render(locale, [observed], 'complete', 'diagnostic').html;
    assert(detail.includes(esc(t('audit.presentation.reasons.lxcSshFailures'))));
    assert(!detail.includes(esc(t('audit.noActionNeeded'))));
    const clean = {...observed, classification: 'conformant', affected: [],
      summary_params: {selected: '101', found: 0, counts: '101 (0/53)', unread: 0}};
    assert(render(locale, [clean], 'complete', 'diagnostic').html.includes(esc(t('audit.noActionNeeded'))));
  }
  const tcp = {...finding('guests.lxc_wildcard_tcp', 'observation', 'INFO'),
    summary_key: 'result', summary_params: {selected: '101, 102', found: 1, unread: 0, none: '102'},
    affected: [{type: 'lxc', vmid: 101, classification: 'observation', reason_key: 'lxcTcpWildcard'}]};
  const tcpPanel = render(locale, [tcp], 'complete', 'diagnostic').html;
  assert(tcpPanel.includes(esc(t('audit.presentation.reasons.lxcTcpWildcard'))));
  assert(tcpPanel.includes(esc(t('audit.checks.guests.lxc_wildcard_tcp.summary.result', tcp.summary_params))));
  const empty = {...finding('guests.lxc_empty_passwords', 'observation', 'INFO'),
    summary_key: 'result', summary_params: {selected: '101, 102', found: 1, unread: 0, none: '102'},
    affected: [{type: 'lxc', vmid: 101, classification: 'observation', reason_key: 'lxcEmptyPassword'}]};
  const emptyPanel = render(locale, [empty], 'complete', 'diagnostic').html;
  assert(emptyPanel.includes(esc(t('audit.presentation.reasons.lxcEmptyPassword'))));
  assert(emptyPanel.includes(esc(t('audit.checks.guests.lxc_empty_passwords.summary.result', empty.summary_params))));
  const vmEmpty = {...empty, check_id: 'guests.vm_empty_passwords',
    affected: [{...empty.affected[0], type: 'qemu'}]};
  const vmEmptyPanel = render(locale, [vmEmpty], 'complete', 'diagnostic').html;
  assert(vmEmptyPanel.includes('VM 101') && vmEmptyPanel.includes(esc(t('audit.presentation.reasons.lxcEmptyPassword'))));
  assert(vmEmptyPanel.includes(esc(t('audit.checks.guests.vm_empty_passwords.summary.result', vmEmpty.summary_params))));
  assert(t('audit.lxc.accessOpt', {id:'101'}).includes('101'));
  for (const [prefix, template] of [['vm', vmEmpty], ['lxc', empty]]) {
    for (const [suffix, reason_key] of [['root_keys', 'rootKeys'], ['sudo_tags', 'sudoTag']]) {
      const check_id = 'guests.' + prefix + '_' + suffix;
      const item = {...template, check_id, affected: [{...template.affected[0], reason_key}]};
      const panel = render(locale, [item], 'complete', 'diagnostic').html;
      assert(panel.includes(esc(t('audit.presentation.reasons.' + reason_key))));
      assert(panel.includes(esc(t('audit.checks.' + check_id + '.summary.result', item.summary_params))));
      assert(!panel.includes('audit.presentation.reasons.' + reason_key));
    }
  }
  const nft = {...finding('guests.lxc_nft_input', 'observation', 'INFO'),
    summary_key: 'result', summary_params: {selected: '101, 102', found: 1, unread: 0, present: '102'},
    affected: [{type: 'lxc', vmid: 101, classification: 'observation', reason_key: 'lxcNftEmpty'}]};
  const nftPanel = render(locale, [nft], 'complete', 'diagnostic').html;
  assert(nftPanel.includes(esc(t('audit.presentation.reasons.lxcNftEmpty'))));
  assert(nftPanel.includes(esc(t('audit.checks.guests.lxc_nft_input.summary.result', nft.summary_params))));
  const stored = {...finding('guests.lxc_lynis_report', 'warning', 'WARNING'),
    summary_key: 'result', summary_params: {selected: '101', reports: '101 (64/3/2)', found: 1, unread: 0},
    affected: [{type: 'lxc', vmid: 101, classification: 'warning', reason_key: 'lxcLynisWarnings'}]};
  const vmStored = {...stored, check_id: 'guests.vm_lynis_report',
    affected: [{...stored.affected[0], type: 'qemu'}]};
  const vmPanel = render(locale, [vmStored], 'complete', 'diagnostic').html;
  assert(vmPanel.includes(esc(t('audit.checks.guests.vm_lynis_report.summary.result', stored.summary_params))));
  assert(vmPanel.includes('VM 101') && vmPanel.includes(esc(t('audit.presentation.reasons.lxcLynisWarnings'))));
  assert(t('audit.vm.lynisOpt', {id: '101'}).includes('101'));
  const storedPanel = render(locale, [stored], 'complete', 'diagnostic').html;
  assert(storedPanel.includes(esc(t('audit.presentation.reasons.lxcLynisWarnings'))));
  assert(storedPanel.includes(esc(t('audit.checks.guests.lxc_lynis_report.summary.result', stored.summary_params))));
  const service = {...finding('guests.lxc_fail2ban', 'observation', 'INFO'),
    summary_key: 'result', summary_params: {selected: '101, 102, 103', found: 1, unread: 0, running: '102', absent: '103'},
    affected: [{type: 'lxc', vmid: 101, classification: 'observation', reason_key: 'lxcFail2banInactive'}]};
  const panel = render(locale, [service], 'complete', 'diagnostic').html;
  assert(panel.includes(esc(t('audit.presentation.reasons.lxcFail2banInactive'))));
  assert(panel.includes(esc(t('audit.checks.guests.lxc_fail2ban.summary.result', service.summary_params))));
  const counts = {...service, summary_key: 'counts',
    summary_params: {...service.summary_params, running: '102 (2/3)'}};
  const text = t('audit.checks.guests.lxc_fail2ban.summary.counts', counts.summary_params);
  assert(text.includes('102 (2/3)'));
  assert(render(locale, [counts], 'complete', 'diagnostic').html.includes(esc(text)));
  assert(html.includes(`aria-label="${t('audit.results')}"`));
  assert(html.includes(esc(t('audit.unverifiedChecks', {checks: [
    t('audit.checks.hardware.disk_service_life.title'), t('audit.checks.security.lynis_warnings.title'),
  ].join(' · ')}))));
  assert.equal((html.match(/h-6 gap-1.5 whitespace-nowrap px-2.5 py-0 text-xs/g) || []).length, 3);
  assert(guest.html.includes('Debian 12') && guest.html.includes('2026-07-11'));
  assert(html.includes('flex max-w-full flex-wrap items-center gap-2'));
  assert(!render(locale, [], 'complete').html.includes('role="alert"'));
  assert(!render(locale, []).html.includes(`aria-label="${t('audit.severityGroup')}"`));
  const partial = render(locale, [finding('backup.guest_coverage', 'warn', 'CRITICAL', true)]);
  assert(partial.html.includes(esc(t('audit.unverifiedChecks',
    {checks: t('audit.checks.backup.guest_coverage.title')}))));
}
console.log('Audit summary: nine locales, uniform counters, labelled groups and partial/complete states passed.');

// Changes in selected guests are supplemental, outside the finding and risk counts.
const comparisonCode = ts.transpileModule(fs.readFileSync(path.join(app, 'components/audit-comparison.tsx'), 'utf8'), {
  compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.ReactJSX, target: ts.ScriptTarget.ES2020},
}).outputText;
for (const locale of ['en', 'es', 'de', 'fr', 'it', 'pt', 'ru', 'sk', 'sv']) {
  const {t} = render(locale, []);
  const comparison = {from: 'a', to: 'b', lxc_changes: {101: ['session', 'storage']},
    lxc_keys: {101: {added: ['mp0'], removed: ['dev1'], modified: ['memory', 'net0', 'net1'],
      firewallOff: ['net0'], firewallOn: ['net1']}, 102: {added: ['hidden']}}};
  const activity = {
    101: {kills: 0, started: '2026-01-01 10:11:12 UTC', task: 'vzreboot', tls: {date: '2027-01-03', state: 'soon'}},
    102: {kills: 1, tls: null}, 103: null, 104: {kills: 3, started: '2026-02-01 10:11:12 UTC', task: 'vzstart'},
    105: {kills: 0, started: '2026-01-01 11:12:13 UTC', journal_no_stop: true},
    106: {kills: 0, journal_no_stop: 'false'},
  };
  const compiledModule = {exports: {}};
  const state = [comparison, {}, false, false, false, null];
  const mocks = {
    react: {...React, useState: () => [state.shift(), () => {}], useCallback: cb => cb, useEffect: () => {}},
    './ui/badge': {Badge: ({children}) => React.createElement('span', null, children)},
    './ui/button': {}, '../lib/api-config': {},
    '../lib/access': {useAccess: () => ({mode: 'password', capabilities: {admin: false}})},
    '../lib/i18n/provider': {useT: () => t, useI18n: () => ({language: locale})},
  };
  new Function('require', 'module', 'exports', comparisonCode)(
    name => mocks[name] || appRequire(name), compiledModule, compiledModule.exports);
  const html = renderToStaticMarkup(React.createElement(compiledModule.exports.AuditComparison, {
    activity, runId: 'b', isBaseline: false, onBaselineSet: () => {},
  }));
  assert(html.includes(esc(t('audit.activity.started', {date: activity[101].started}))));
  assert.equal(html.split(esc(t('audit.activity.journalNoStop'))).length, 2);
  for (const key of ['vzstart', 'vzreboot', 'session', 'storage', 'noTls', 'unread', 'changed',
    'added', 'removed', 'modified', 'firewallOff', 'firewallOn']) {
    assert(html.includes(esc(t('audit.activity.' + key))));
  }
  assert(html.includes(esc(t('audit.activity.oom', {count: '0'}))));
  assert(html.includes(esc(t('audit.activity.soon', {date: '2027-01-03'}))));
  assert(!html.includes('audit.activity.'));
  for (const key of ['mp0', 'dev1', 'memory, net0, net1']) assert(html.includes(key));
  assert(!html.includes('>hidden<'));
  assert(!html.includes(esc(t('audit.comparison.noChange'))));
  assert(!html.includes('aria-expanded='));
  assert(html.includes(esc(t('audit.activity.changed')) + ' · 1'));
  const renderDelta = (delta, runId = 'b') => {
    state.push(delta, {}, false, false, false, null);
    return renderToStaticMarkup(React.createElement(compiledModule.exports.AuditComparison, {
      activity, runId, isBaseline: false, onBaselineSet: () => {},
    }));
  };
  const vmDiff = {from: 'a', to: 'b', vm_keys: {200: {modified: ['scsi0']}, 201: null}};
  const vmHtml = renderDelta(vmDiff);
  assert(vmHtml.includes('VM 200') && vmHtml.includes('scsi0') && vmHtml.includes('VM 201'));
  assert(!vmHtml.includes(esc(t('audit.comparison.noChange'))));
  assert(!renderDelta(vmDiff, 'other').includes('scsi0'));
  assert(!renderDelta({...vmDiff, from: 'b'}).includes('VM 201'));
  assert(!renderDelta({...vmDiff, vm_keys: {201: null}}).includes(esc(t('audit.comparison.noChange'))));
  const oom = {from: 'a', to: 'b', lxc_oom_increases: {104: 2}};
  const label = esc(t('audit.activity.oomIncrease', {count: '2'}));
  const htmlWithIncrease = renderDelta(oom);
  assert(htmlWithIncrease.includes(label));
  assert(htmlWithIncrease.includes(esc(t('audit.activity.oom', {count: '3'}))));
  assert(!htmlWithIncrease.includes('audit.activity.'));
  assert(!htmlWithIncrease.includes(esc(t('audit.comparison.noChange'))));
  assert(!renderDelta(oom, 'other').includes(label));
  assert(!renderDelta({...oom, from: 'b'}).includes(label));
  const both = renderDelta({...oom, lxc_changes: {104: ['resources']}});
  assert(both.includes(esc(t('audit.activity.changed')) + ' · 1'));
  assert(both.includes(esc(t('audit.activity.resources'))) && both.includes(label));
  const delta = {from:'a', to:'b', backup_exclusions:[
    {type:'lxc', vmid:101, volume:'mp1'}, {type:'qemu', vmid:102, volume:'scsi1'}]};
  const backups = renderDelta(delta);
  assert(backups.includes(esc(t('audit.comparison.exclusions'))));
  assert(backups.includes('LXC 101 · mp1') && backups.includes('VM 102 · scsi1'));
  assert(!backups.includes(esc(t('audit.comparison.noChange'))));
  assert(!renderDelta(delta, 'other').includes('mp1'));
  assert(renderDelta({...delta, backup_exclusions:[]}).includes(esc(t('audit.comparison.noChange'))));

}
