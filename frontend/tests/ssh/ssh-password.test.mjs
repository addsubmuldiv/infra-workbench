import {i18nMock} from '../i18n-mock.mjs';
import {test} from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import ts from 'typescript';
import * as sshLogins from '../../src/features/hosts/sshLogins.ts';

function harness(t, {fail = false, clipboard = {}, ClipboardItem} = {}) {
  const values = [], effects = [], deps = [], calls = [];
  let slot = 0, tree, closed = 0, updated = 0, saved = true;
  const react = {
    createElement: (type, props, ...children) => ({type, props: {...props, children}}),
    useRef: initial => values[slot++] ??= {current: initial},
    useState: initial => {
      const i = slot++;
      if (!(i in values)) values[i] = typeof initial === 'function' ? initial() : initial;
      return [values[i], value => {values[i] = typeof value === 'function' ? value(values[i]) : value}];
    },
    useEffect: (fn, next) => {
      const i = slot++;
      if (!deps[i] || next.some((value, j) => value !== deps[i][j])) {effects.push(fn); deps[i] = next}
    },
  };
  const fetch = globalThis.fetch;
  globalThis.fetch = async (url, options = {}) => {
    calls.push({url, ...options});
    if (fail && options.method === 'POST') return {ok: false, json: async () => ({detail: '验证失败'})};
    if (url.endsWith('/reveal')) return {ok: true, json: async () => ({
      hostname: '192.0.2.10', port: 2222, user: 'root', password: ' fake:%@ $ ',
    })};
    if (options.method === 'DELETE') saved = false;
    return {ok: true, json: async () => ({
      accounts: [{id: 'original', user: 'root', can_remember: true, password_saved: saved},
        {id: 'personal', user: 'alice', can_remember: true, password_saved: false}],
      default_account_id: 'original', interactive_account_id: null,
    })};
  };
  t.after(() => {globalThis.fetch = fetch});
  const source = fs.readFileSync(new URL('../../src/features/hosts/SSHAccountsDialog.tsx', import.meta.url), 'utf8');
  const js = ts.transpileModule(source, {
    compilerOptions: {module: ts.ModuleKind.CommonJS, jsx: ts.JsxEmit.React, esModuleInterop: true},
  }).outputText;
  const exports = {};
  const window = new EventTarget(), timers = new Map();
  window.setTimeout = (fn, ms) => timers.set(ms, fn);
  new Function('require', 'exports', 'window', 'document', 'navigator', 'ClipboardItem', js)(
    name => i18nMock(name) ?? (name === 'react' ? react : name === './sshLogins' ? sshLogins : {}),
    exports, window, new EventTarget(), {clipboard}, ClipboardItem);
  const host = {id: 'example', target: 'example'};
  const render = () => {
    slot = 0;
    tree = exports.SSHAccountsDialog({host, close: () => closed++, updated: async () => updated++});
    for (const effect of effects.splice(0)) effect();
  };
  const nodes = node => !node || typeof node !== 'object' ? []
    : [node, ...(node.props?.children ?? []).flat(Infinity).flatMap(child => nodes(child))];
  const find = predicate => nodes(tree).find(predicate);
  const settle = () => new Promise(resolve => setImmediate(resolve));
  return {
    render, find, calls, get closed() {return closed}, get updated() {return updated},
    async ready() {render(); await settle(); render()},
    click(label) {find(node => node.type === 'button' && (node.props.children.includes(label) || node.props['aria-label'] === label)).props.onClick(); render()},
    blur() {window.dispatchEvent(new Event('blur')); render()},
    expire(ms) {timers.get(ms)(); render()},
    change(type, value) {find(node => node.type === type).props.onChange({target: {value}}); render()},
    async submit() {find(node => node.type === 'form').props.onSubmit({preventDefault(){}}); await settle(); render()},
    settle,
  };
}

test('saved password is fetched explicitly, hidden on blur or timeout and never shown after a late response', async t => {
  const h = harness(t);
  await h.ready();
  const shown = () => h.find(node => node.type === 'code')?.props.children[0];
  assert.equal(h.calls.length, 1);
  assert.equal(shown(), undefined);
  assert.equal(h.find(node => node.props?.['aria-label'] === '显示密码 · alice'), undefined);
  for (const hide of [() => h.click('隐藏密码 · root'), () => h.blur(), () => h.expire(15000)]) {
    h.click('显示密码 · root');
    await h.settle(); h.render();
    assert.equal(shown(), ' fake:%@ $ ');
    hide();
    assert.equal(shown(), undefined);
  }
  h.click('显示密码 · root');
  h.blur();
  await h.settle(); h.render();
  assert.equal(shown(), undefined);
});

test('copy uses the resolved address and port, preserves the password, and does not reveal it', async t => {
  const writes = [];
  const h = harness(t, {
    ClipboardItem: class {constructor(data) {this.data = data}},
    clipboard: {async write([item]) {writes.push(await (await item.data['text/plain']).text())}},
  });
  await h.ready();
  for (const label of ['复制密码', '复制连接信息（含密码）']) {
    h.click(label);
    await h.settle(); h.render();
    const call = h.calls.at(-1);
    assert.equal(call.url, '/api/hosts/example/ssh-accounts/original/reveal');
    assert.equal(call.method, 'POST');
    assert.equal(call.cache, 'no-store');
    assert.equal(h.find(node => node.type === 'code'), undefined);
    assert.ok(h.find(node => node.props?.role === 'status'));
  }
  assert.deepEqual(writes, [' fake:%@ $ ', '地址: 192.0.2.10\n端口: 2222\n账号: root\n密码:  fake:%@ $ ']);
});

test('clipboard errors do not display the password or report success', async t => {
  const h = harness(t, {clipboard: {async writeText(value) {throw new Error(value)}}});
  await h.ready();
  h.click('复制密码');
  await h.settle(); h.render();
  assert.deepEqual(h.find(node => node.props?.role === 'alert').props.children, ['复制失败，请检查剪贴板权限。']);
  assert.equal(h.find(node => node.props?.role === 'status'), undefined);
});

test('password update validates the selected account and clears the input', async t => {
  const h = harness(t);
  await h.ready();
  h.click('改密码');
  h.change('input', 'example-password');
  await h.submit();
  const post = h.calls.find(call => call.method === 'POST');
  assert.equal(post.url, '/api/hosts/example/ssh-password?ssh_account_id=original');
  assert.equal(JSON.parse(post.body).password, 'example-password');
  assert.equal(post.headers['X-IWB'], '1');
  assert.equal(h.find(node => node.type === 'input'), undefined);
  assert.equal(h.updated, 1);
});

test('failed verification keeps the password form open for correction', async t => {
  const h = harness(t, {fail: true});
  await h.ready();
  h.click('改密码');
  h.change('input', 'example-wrong-password');
  await h.submit();
  assert.equal(h.find(node => node.type === 'input').props.value, 'example-wrong-password');
  assert.ok(h.find(node => node.props?.role === 'alert'));
});

test('forgetting a password affects only the selected login and refreshes the list', async t => {
  const h = harness(t);
  await h.ready();
  h.click('清除密码');
  await h.submit();
  const deletion = h.calls.find(call => call.method === 'DELETE');
  assert.equal(deletion.url, '/api/hosts/example/ssh-password?ssh_account_id=original');
  assert.equal(h.updated, 1);
});

test('machine and window account preferences apply only after Save', async t => {
  const h = harness(t);
  await h.ready();
  h.change('select', 'personal');
  assert.equal(h.calls.length, 1);
  h.click('保存');
  await h.settle();
  const save = h.calls.find(call => call.method === 'PUT');
  assert.deepEqual(JSON.parse(save.body), {default_account_id: 'personal', interactive_account_id: null});
  assert.equal(h.closed, 1);
});
