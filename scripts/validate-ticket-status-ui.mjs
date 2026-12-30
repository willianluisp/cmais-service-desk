/** Exercise the real Django views against pytest's disposable live server.
 * All non-localhost requests are blocked; never connect to a real deployment.
 */
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {readFile, writeFile, mkdir} from 'node:fs/promises';
import path from 'node:path';
import {fileURLToPath} from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const base = process.env.STATUS_UI_URL;
assert.ok(/^http:\/\/localhost:\d+$/.test(base), 'Only disposable localhost server allowed');
const output = path.join(root, '.tmp/ticket-status-ui');
const profile = path.join(output, `browser-${Date.now()}`);
await mkdir(profile, {recursive: true});
const browser = spawn(process.env.EDGE_EXECUTABLE || 'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe', [
  '--headless=new', '--disable-gpu', '--no-first-run', '--disable-background-networking',
  '--disable-component-update', '--disable-extensions', '--remote-debugging-port=0',
  `--user-data-dir=${profile}`, 'about:blank',
], {windowsHide: true, stdio: 'ignore'});
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
let socket;
let sequence = 0;
const pending = new Map();
const errors = [];
const ticket = process.env.STATUS_UI_TICKET;
const call = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++sequence;
  const timer = setTimeout(() => {pending.delete(id); reject(new Error(`CDP timeout: ${method}`));}, 15000);
  pending.set(id, {resolve: value => {clearTimeout(timer); resolve(value);}, reject});
  socket.send(JSON.stringify({id, method, params}));
});
async function evaluate(expression) {
  const result = await call('Runtime.evaluate', {expression, returnByValue: true, awaitPromise: true});
  if (result.exceptionDetails) throw new Error(result.exceptionDetails.text + JSON.stringify(result.exceptionDetails.exception));
  return result.result.value;
}
async function until(expression) {
  for (let i = 0; i < 150; i++) {if (await evaluate(expression)) return; await delay(60);}
  throw new Error(`Condition not reached: ${expression}`);
}
async function navigate(url) {
  await call('Page.navigate', {url: base + url});
  await until(`document.readyState === 'complete' && location.pathname === ${JSON.stringify(url)}`);
}
const set = (selector, value) => evaluate(`(() => {const e=document.querySelector(${JSON.stringify(selector)}); e.value=${JSON.stringify(value)}; e.dispatchEvent(new Event('input',{bubbles:true}));})()`);
const click = selector => evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
async function screenshot(name) {
  const previousScroll = await evaluate('window.scrollY');
  await evaluate('window.scrollTo(0,0)');
  await delay(100);
  const {data} = await call('Page.captureScreenshot', {format: 'png', captureBeyondViewport: true});
  await writeFile(path.join(output, name + '.png'), Buffer.from(data, 'base64'));
  await evaluate(`window.scrollTo(0,${previousScroll})`);
}
try {
  let port;
  for (let i = 0; i < 100; i++) {
    try {port = (await readFile(path.join(profile, 'DevToolsActivePort'), 'utf8')).split('\n')[0]; break;}
    catch {await delay(100);}
  }
  assert.ok(port, 'Edge did not start');
  const target = await (await fetch(`http://127.0.0.1:${port}/json/new?about:blank`, {method: 'PUT'})).json();
  socket = new WebSocket(target.webSocketDebuggerUrl);
  await new Promise((resolve, reject) => {socket.onopen = resolve; socket.onerror = reject;});
  socket.onmessage = ({data}) => {
    const message = JSON.parse(data);
    if (message.id) {
      const item = pending.get(message.id); pending.delete(message.id);
      if (message.error) item?.reject(new Error(JSON.stringify(message.error))); else item?.resolve(message.result);
    } else if (message.method === 'Runtime.exceptionThrown') errors.push(JSON.stringify(message.params.exceptionDetails));
    else if (message.method === 'Page.javascriptDialogOpening') call('Page.handleJavaScriptDialog', {accept: true}).catch(error => errors.push(String(error)));
    else if (message.method === 'Fetch.requestPaused') (async () => {
      const {requestId, request} = message.params;
      const url = new URL(request.url);
      if (url.origin !== base) return call('Fetch.failRequest', {requestId, errorReason: 'BlockedByClient'});
      if (url.pathname.includes('/sincronizar/')) {
        return call('Fetch.fulfillRequest', {requestId, responseCode:503,
          responseHeaders:[{name:'Content-Type',value:'text/html'}, {name:'X-Planner-Feedback',value:'error'}],
          body:Buffer.from('<p>Consulta temporariamente indisponível. Tente novamente.</p>').toString('base64')});
      }
      if (!url.pathname.startsWith('/static/')) return call('Fetch.continueRequest', {requestId});
      const directory = path.join(root, 'static');
      const filename = path.resolve(directory, url.pathname.slice('/static/'.length));
      if (!filename.startsWith(directory + path.sep)) return call('Fetch.failRequest', {requestId, errorReason: 'BlockedByClient'});
      const body = await readFile(filename);
      const mime = {'.js':'text/javascript', '.css':'text/css', '.svg':'image/svg+xml', '.png':'image/png', '.ico':'image/x-icon'}[path.extname(filename)] || 'application/octet-stream';
      return call('Fetch.fulfillRequest', {requestId, responseCode:200, responseHeaders:[{name:'Content-Type', value:mime}], body:body.toString('base64')});
    })().catch(error => errors.push(String(error)));
  };
  await call('Page.enable'); await call('Runtime.enable'); await call('Network.enable');
  await call('Fetch.enable', {patterns:[{urlPattern:'*'}]});
  await call('Network.setCookie', {name:process.env.STATUS_UI_COOKIE_NAME, value:process.env.STATUS_UI_SESSION, url:base, httpOnly:true, sameSite:'Lax'});
  await call('Emulation.setDeviceMetricsOverride', {width:1440, height:1100, deviceScaleFactor:1, mobile:false});
  if (process.env.STATUS_UI_BOARD) {
    await navigate('/chamados/quadro/');
    const list = "#cards-ABERTO";
    assert.equal(await evaluate("document.querySelectorAll('#cards-ABERTO .board-card').length"), 10);
    await click(list + ' [data-more]');
    await until("document.querySelectorAll('#cards-ABERTO .board-card').length === 12");
    assert.equal(await evaluate("document.querySelectorAll('[data-more]').length"), 0);
    await click('[aria-controls="cards-ABERTO"]');
    assert.ok(await evaluate("document.querySelector('#cards-ABERTO').hidden && !document.querySelector('#cards-RESOLVIDO').hidden"));
    await click('[aria-controls="cards-ABERTO"]');
    assert.equal(await evaluate("document.querySelectorAll('#cards-ABERTO .board-card').length"), 12);
    await navigate('/chamados/');
    await click('.advanced-filters summary');
    assert.ok(await evaluate("document.querySelector('#id_sector').disabled"));
    const choose = (index) => evaluate(`(() => {
      const company = document.querySelector('#id_company');
      company.selectedIndex = ${index};
      company.dispatchEvent(new Event('change', {bubbles:true}));
      return [...document.querySelector('#id_sector').options].map(o => o.text);
    })()`);
    assert.deepEqual(await choose(1), ["Todos", "Financeiro"]);
    await evaluate("document.querySelector('#id_sector').selectedIndex = 1");
    assert.deepEqual(await choose(2), ["Todos", "Comercial"]);
    assert.equal(await evaluate("document.querySelector('#id_sector').value"), "");
    await call('Emulation.setDeviceMetricsOverride', {width:320, height:900, deviceScaleFactor:1, mobile:true});
    assert.ok(await evaluate("document.documentElement.scrollWidth <= innerWidth"));
    await navigate('/chamados/' + ticket + '/');
    await click('.board-checklist input[type=checkbox]');
    await click('.board-checklist button');
    await until("document.querySelector('progress')?.value === 99");
    assert.equal(await evaluate("document.querySelector('.timeline-mark').textContent"), 'Marcado: Tarefa de teste');
    assert.ok(await evaluate("document.documentElement.scrollWidth <= innerWidth"));
    await screenshot('history-320');
  } else {
  await navigate('/chamados/' + ticket + '/');
  for (const width of [1440, 390, 320]) {
    await call('Emulation.setDeviceMetricsOverride', {width, height:900, deviceScaleFactor:1, mobile:width < 600});
    await delay(100);
    const layout = await evaluate(`(() => {
      const button = document.querySelector('#planner-status button');
      const status = document.querySelector('#ticket-status-label');
      const b = button.getBoundingClientRect(), s = status.getBoundingClientRect();
      return {height:b.height, left:b.left, right:b.right, gap:b.top-s.bottom,
        primary:button.classList.contains('button-primary'),
        icon:button.querySelector('use').getAttribute('href'),
        overflow:document.documentElement.scrollWidth > innerWidth};
    })()`);
    assert.ok(layout.height >= 44 && layout.left >= 0 && layout.right <= width);
    assert.ok(layout.gap < 55, 'Refresh must remain near status');
    assert.ok(layout.primary && layout.icon.endsWith('#refresh'));
    assert.equal(layout.overflow, false, 'Page must fit narrow screens');
    await screenshot('detail-' + width);
  }
  await click('#planner-status button');
  await until(`document.querySelector('#planner-feedback').textContent.includes('temporariamente indisponível')`);
  await until(`!document.querySelector('#planner-status button').disabled`);
  assert.ok(await evaluate(`document.querySelector('#ticket-status-label').textContent.length > 0`));
  // Paleta dos status: ponto na cor base, texto no tom escuro (contraste AA).
  const palette = {ABERTO:['rgb(100, 116, 139)','rgb(71, 85, 105)','Em aberto'],
    EM_ATENDIMENTO:['rgb(59, 130, 246)','rgb(29, 78, 216)','Em andamento'],
    AGUARDANDO_SOLICITANTE:['rgb(234, 179, 8)','rgb(133, 77, 14)','Aguardando'],
    RESOLVIDO:['rgb(34, 197, 94)','rgb(21, 128, 61)','Finalizada']};
  const colorsOf = selector => evaluate(`[...document.querySelectorAll(${JSON.stringify(selector)})].map(e =>
    [e.dataset.status, getComputedStyle(e, '::before').backgroundColor, getComputedStyle(e).color, e.textContent.trim()])`);
  await call('Emulation.setDeviceMetricsOverride', {width:1440, height:1100, deviceScaleFactor:1, mobile:false});
  for (const [status, dot, ink, label] of await colorsOf('#ticket-status-label, .ticket-progress-status')) {
    assert.deepEqual([dot, ink], palette[status].slice(0, 2), 'Detail status colors');
    assert.equal(label, 'Aguardando');
  }
  assert.ok(await evaluate(`document.querySelector('.ticket-progress-message').textContent.includes('aguardando uma atualização')`));
  await navigate('/chamados/');
  const badges = await colorsOf('.ticket-table .ticket-status');
  assert.equal(badges.length, 4);
  for (const [status, dot, ink, label] of badges) assert.deepEqual([dot, ink, label], palette[status], 'List badge ' + status);
  const counters = await evaluate(`[...document.querySelectorAll('.ticket-stats a')].map(e => [e.dataset.status, getComputedStyle(e).boxShadow, e.textContent.trim()])`);
  assert.ok(counters.every(([status, shadow]) => shadow.includes(palette[status][0])), 'Counter colors');
  assert.deepEqual(counters.map(([, , text]) => text), ['1Em aberto', '1Em andamento', '1Aguardando', '1Finalizada']);
  await screenshot('list-1440');
  await navigate('/');
  const stats = await evaluate(`[...document.querySelectorAll('.stat[data-status]')].map(e => [e.dataset.status, getComputedStyle(e.querySelector('.stat-icon')).color, e.textContent.trim()])`);
  assert.deepEqual(stats.map(([status, ink]) => ink), stats.map(([status]) => palette[status][1]));
  assert.equal(await evaluate('document.documentElement.scrollWidth > innerWidth'), false);
  await screenshot('home-1440');
  for (const width of [390, 320]) {
    await call('Emulation.setDeviceMetricsOverride', {width, height:900, deviceScaleFactor:1, mobile:true});
    for (const page of ['/', '/chamados/']) {
      await navigate(page);
      assert.equal(await evaluate('document.documentElement.scrollWidth > innerWidth'), false, 'Fits ' + page + ' at ' + width);
      await screenshot((page === '/' ? 'home-' : 'list-') + width);
    }
  }
  }
  assert.equal(errors.length, 0, JSON.stringify(errors));
  console.log(process.env.STATUS_UI_BOARD ? 'Board UI passed.' : 'Status UI passed.');
} finally {
  socket?.close(); browser.kill();
}
