// The last and next automatic LXC update checks read in the Monitor's language,
// relative to now, so the browser's locale and time zone do not leak in.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const ts = require('typescript');

const source = fs.readFileSync(path.join(__dirname, '../AppImage/lib/lxc-update-schedule.ts'), 'utf8');
const loaded = { exports: {} };
new Function('module', 'exports', ts.transpileModule(source, { compilerOptions: {
  module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020,
} }).outputText)(loaded, loaded.exports);
const { describeLastCheck, describeNextCheck } = loaded.exports;

const t = key => `<${key}>`;
const now = Date.parse('2026-12-17T18:00:00Z');
const at = minutes => new Date(now + minutes * 60000).toISOString();

assert.equal(describeLastCheck(null, t, 'es', now), '<settings.lxcUpdateDetection.never>');
assert.equal(describeLastCheck(at(-160), t, 'es', now), 'hace 3 horas');
assert.equal(describeLastCheck(at(-20), t, 'en', now), '20 minutes ago');
assert.equal(describeLastCheck(at(-3 * 1440), t, 'de', now), 'vor 3 Tagen');
assert.equal(describeNextCheck(at(4 * 60), t, 'es', now), 'dentro de 4 horas');
assert.equal(describeNextCheck(at(1440), t, 'en', now), 'tomorrow');
// A check already due runs on the collector's next cycle.
assert.equal(describeNextCheck(at(-1), t, 'en', now), '<settings.lxcUpdateDetection.soon>');
assert.equal(describeNextCheck(null, t, 'en', now), '<settings.lxcUpdateDetection.soon>');
console.log('lxc check times: ok');
