/*
 * Copyright (c) 2026 Cisco Systems, Inc. and its affiliates
 * SPDX-License-Identifier: Apache-2.0
 */

const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

function launcher({ env = {}, isPackaged = false, installed = false, platform = 'darwin' } = {}) {
  const child = new EventEmitter();
  child.stdout = new EventEmitter();
  child.stderr = new EventEmitter();
  let command;
  const context = vm.createContext({
    __dirname,
    process: { env, platform },
    require: (name) => {
      if (name === 'electron') {
        return { app: { isPackaged, requestSingleInstanceLock: () => false, quit() {} } };
      }
      if (name === 'child_process') {
        return { spawn: (...args) => { command = args; return child; } };
      }
      if (name === 'fs') return { existsSync: () => installed };
      return require(name);
    }
  });
  vm.runInContext(fs.readFileSync(path.join(__dirname, 'main.js'), 'utf8'), context);
  vm.runInContext('startDaemon()', context);
  return { command, child, context };
}

test('checkout launches the installed backend virtual environment', () => {
  const { command } = launcher({ installed: true });
  assert.equal(command[0], path.join(__dirname, '../backend/.venv/bin/scope-lite'));
  assert.deepEqual(Array.from(command[1]), ['run']);
});

test('explicit executable takes precedence over checkout discovery', () => {
  const { command } = launcher({
    installed: true,
    env: { SCOPE_LITE_BIN: '/custom/bin/scope-lite' }
  });
  assert.equal(command[0], '/custom/bin/scope-lite');
});

test('Windows checkout uses the Scripts executable', () => {
  const { command } = launcher({ installed: true, platform: 'win32' });
  assert.equal(command[0], path.join(__dirname, '../backend/.venv/Scripts/scope-lite.exe'));
});

for (const options of [{ installed: false }, { installed: true, isPackaged: true }]) {
  test(`uses PATH when ${options.isPackaged ? 'packaged' : 'no checkout installation exists'}`, () => {
    assert.equal(launcher(options).command[0], 'scope-lite');
  });
}

test('missing executable reports backend setup and override instructions', () => {
  const { child, context } = launcher();
  child.emit('error', Object.assign(new Error('spawn scope-lite ENOENT'), { code: 'ENOENT' }));
  const log = vm.runInContext('logTail', context);
  assert.match(log, /uv sync --package ioc-scope-lite/);
  assert.match(log, /uv run --package ioc-scope-lite scope-lite init/);
  assert.match(log, /SCOPE_LITE_BIN/);
  assert.equal(vm.runInContext('daemon', context), null);
});
