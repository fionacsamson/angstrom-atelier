#!/usr/bin/env node
import { spawn, spawnSync } from 'node:child_process';
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const win = process.platform === 'win32';
let python = process.env.ANGSTROM_PYTHON || path.join(root, '.venv', win ? 'Scripts/python.exe' : 'bin/python');
function run(command, args) {
  const result = spawnSync(command, args, { cwd: root, stdio: 'inherit', env: process.env });
  if (result.error || result.status !== 0) { console.error(result.error?.message || `${command} exited with ${result.status}`); process.exit(result.status || 1); }
}
if (!existsSync(python) && !process.env.ANGSTROM_PYTHON) {
  console.log('Creating the local Python environment (Python 3.13 required)…');
  run(win ? 'python' : 'python3', ['-m', 'venv', '.venv']);

}
if (!existsSync(path.join(root, 'node_modules'))) run(win ? 'npm.cmd' : 'npm', ['ci']);
const localData = process.env.ANGSTROM_DATA_DIR || path.join(root, '.atelier');
mkdirSync(localData, { recursive: true });
const requirementsHash = createHash('sha256').update(python).update(readFileSync(path.join(root, 'requirements-local.lock.txt'))).digest('hex');
const requirementsStamp = path.join(localData, 'requirements.sha256');
if (!existsSync(requirementsStamp) || readFileSync(requirementsStamp, 'utf8') !== requirementsHash) {
  run(python, ['-m', 'pip', 'install', '-r', 'requirements-local.lock.txt']);
  writeFileSync(requirementsStamp, requirementsHash);
}
const env = { ...process.env, ANGSTROM_DATA_DIR: localData, PYTHONUNBUFFERED: '1' };
console.log('Ångström Atelier — interface http://127.0.0.1:5173 · local API http://127.0.0.1:8765');
console.log(`Local artifacts: ${localData}`);
const children = [
  spawn(python, ['-m', 'uvicorn', 'backend.api:app', '--host', '127.0.0.1', '--port', '8765', '--no-access-log'], { cwd: root, env, stdio: 'inherit' }),
  spawn(process.execPath, ['scripts/run-framework.mjs', 'dev', '--hostname', '127.0.0.1', '--port', '5173', '--strictPort'], { cwd: root, env, stdio: 'inherit' }),
];
let stopping = false;
function stop(code = 0) { if (stopping) return; stopping = true; children.forEach(child => child.kill('SIGTERM')); const timer = setTimeout(() => { children.forEach(child => child.kill('SIGKILL')); process.exit(code); }, 4000); timer.unref(); }
children.forEach(child => { child.on('error', error => { console.error(error.message); stop(1); }); child.on('exit', code => { if (!stopping) stop(code || 0); }); });
process.on('SIGINT', () => stop()); process.on('SIGTERM', () => stop());
