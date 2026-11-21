// 独立后台串接本次剩余验收；前台仅启动，不等待浏览器或SSH退出。
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');
const root = 'D:/lab/行为识别/标注网站/.slim/worktrees/display-proxy-5x4-cbc0d227';
const temp = 'C:/Users/33800/AppData/Local/Temp/opencode';
const evidence = path.join(root, 'deploy/acceptance/evidence/display-aspect-20261121-a1');
const server = 'jinghan@101.200.137.83';
const remote = '/data/mouse-annotation/candidates/display-aspect-20261121-a1';
const key = 'C:/Users/33800/.ssh/id_ed25519_trackserver';
const statusPath = path.join(evidence, 'background-status.json');
const browserScript = path.join(root, 'deploy/acceptance/check_display_aspect_browser.cjs');
const state = { status: 'running', stage: 'starting', started_at: new Date().toISOString() };
function save() { fs.writeFileSync(statusPath, JSON.stringify(state, null, 2)); }
function run(stage, command, args) {
  state.stage = stage; state.updated_at = new Date().toISOString(); save();
  console.log(stage);
  const result = spawnSync(command, args, { stdio: 'inherit', timeout: 120000, windowsHide: true });
  if (result.error || result.status !== 0) throw new Error(stage + ' did not complete');
}
try {
  run('browser-before', process.execPath, [browserScript, 'before', path.join(temp, 'display-aspect-account.json'), path.join(temp, 'display-aspect-api-results.json'), evidence]);
  run('rename-existing-isolated-records', 'C:/Windows/System32/OpenSSH/ssh.exe', ['-i', key, server,
    '/opt/mouse-annotation/releases/cbc0d227c11a8e4e8a6459859112e3b8b9ab0b17/backend/.venv/bin/python -B ' + remote + '/check_display_aspect.py rename']);
  run('fetch-rename-result', 'C:/Windows/System32/OpenSSH/scp.exe', ['-i', key, server + ':' + remote + '/rename-results.json', path.join(evidence, 'rename-results.json')]);
  run('browser-after', process.execPath, [browserScript, 'after', path.join(temp, 'display-aspect-account.json'), path.join(temp, 'display-aspect-api-results.json'), evidence]);
  run('save-browser-receipts-to-isolation', 'C:/Windows/System32/OpenSSH/scp.exe', ['-i', key, path.join(evidence, 'before-browser.json'), path.join(evidence, 'after-browser.json'), server + ':' + remote + '/']);
  state.status = 'completed'; state.stage = 'done'; state.finished_at = new Date().toISOString(); save();
  console.log('ISOLATED_ACCEPTANCE_COMPLETED');
} catch (error) {
  state.status = 'failed'; state.error = error.message; state.finished_at = new Date().toISOString(); save();
  console.error(error.message); process.exitCode = 1;
}
