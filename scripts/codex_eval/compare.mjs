// Compare two completed batches without sending anything to the model.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';

const paths = process.argv.slice(2);
if (paths.length !== 2) throw Error('Usage: node compare.mjs BEFORE_DIR AFTER_DIR');
const [before, after] = paths.map(dir => JSON.parse(readFileSync(join(dir, 'results.json'), 'utf8')));
for (const k of ['version', 'model', 'effort', 'spec', 'ids', 'repeats']) {
  if (JSON.stringify(before[k]) !== JSON.stringify(after[k])) throw Error('Incompatible ' + k);
}
const score = (data, id) => {
  const rows = data.rows.filter(r => r.id === id);
  const byTrial = new Map(rows.map(r => [r.trial, r]));
  if (byTrial.size !== rows.length || rows.some(r => !Number.isInteger(r.trial)
      || r.trial < 1 || r.trial > data.repeats || !['pass','fail','error'].includes(r.status))) {
    throw Error('Invalid trial records for ' + id);
  }
  const passed = rows.filter(r => r.status === 'pass').length;
  const failed = rows.filter(r => r.status === 'fail').length;
  const missing = data.repeats - passed - failed;
  const reasons = [...new Set(rows.flatMap(r => r.failed ?? [r.error]))];
  if (rows.length < data.repeats) reasons.push('pending');
  const input = new Set(rows.map(r => r.input));
  if (input.size > 1) throw Error('Input changed within ' + id);
  return { passed, failed, missing, reasons, input: [...input][0] };
};

const overall = () => ({ passed: 0, stable: 0, missing: 0 });
const left = overall(), right = overall();
const { repeats, ids } = before;
const add = (sum, row) => {
  sum.passed += row.passed;
  sum.stable += Number(row.passed === repeats);
  sum.missing += row.missing;
};
const compact = row => [row.passed + '/' + repeats, ...row.reasons].join(' ');
console.log('| case | before | after | change |\n|---|---|---|---|');
let regressions = 0;
for (const id of ids) {
  const a = score(before, id), b = score(after, id);
  if (a.input && b.input && a.input !== b.input) throw Error('Input changed for ' + id);
  add(left, a);
  add(right, b);
  const change = a.missing || b.missing ? 'incomplete' : a.passed === b.passed ? '='
    : a.passed > b.passed ? 'regression' : 'improved';
  if (change === 'regression') regressions++;
  console.log('|', id, '|', compact(a), '|', compact(b), '|', change, '|');
}
for (const [label, sum] of [['before', left], ['after', right]]) {
  console.log(label, 'trials', sum.passed + '/' + ids.length * repeats, 'stable',
    sum.stable + '/' + ids.length, 'unscored', sum.missing);
}
process.exitCode = left.missing || right.missing ? 2 : regressions ? 1 : 0;
