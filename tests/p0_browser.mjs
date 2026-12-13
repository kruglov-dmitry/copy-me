import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {mkdtemp, writeFile, rm} from "node:fs/promises";
import {once} from "node:events";
import {join} from "node:path";
import {tmpdir} from "node:os";
import {fileURLToPath} from "node:url";
import {setTimeout as delay} from "node:timers/promises";

const work = await mkdtemp(join(tmpdir(), "copy-me-p0-chrome-"));
const fixture = spawn(process.env.PYTHON || ".venv/bin/python", [fileURLToPath(new URL("./p0_browser_fixture.py", import.meta.url))],
  {env: {...process.env, PYTHONPATH: process.cwd()}, stdio: ["ignore", "pipe", "inherit"]});
const chrome = spawn(process.env.CHROME_BIN || "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  ["--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
   "--disable-background-networking", "--disable-component-update", "--remote-debugging-port=0", "--user-data-dir=" + work, "about:blank"],
  {stdio: ["ignore", "ignore", "pipe"]});
let socket;
try {
  const [chunk] = await once(fixture.stdout, "data", {signal: AbortSignal.timeout(10000)});
  const url = chunk.toString().trim();
  let chromeLog = "";
  let port;
  for await (const chunk of chrome.stderr) {
    chromeLog += chunk.toString();
    port = /DevTools listening on ws:\/\/127\.0\.0\.1:(\d+)/.exec(chromeLog)?.[1];
    if (port) break;
  }
  assert(port, chromeLog);
  const [page] = await (await fetch("http://127.0.0.1:" + port + "/json/list")).json();
  socket = new WebSocket(page.webSocketDebuggerUrl);
  await once(socket, "open");
  let next = 0;
  const calls = new Map();
  socket.addEventListener("message", ({data}) => {
    const message = JSON.parse(data);
    if (message.id) {
      const [resolve, reject] = calls.get(message.id);
      calls.delete(message.id);
      if (message.error) reject(message.error);
      else resolve(message.result);
    }
    if (message.method === "Fetch.requestPaused") {
      void cdp("Fetch.failRequest", {requestId: message.params.requestId, errorReason: "InternetDisconnected"});
    }
  });
  const cdp = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++next;
    calls.set(id, [resolve, reject]);
    socket.send(JSON.stringify({id, method, params}));
  });
  const js = async (expression) => {
    const {result, exceptionDetails} = await cdp("Runtime.evaluate", {expression, returnByValue: true});
    assert(!exceptionDetails, result.description);
    return result.value;
  };
  const wait = async (expression) => {
    for (let i = 0; i < 80; i++) {
      if (await js(expression)) return;
      await delay(50);
    }
    assert.fail("Timed out: " + expression);
  };
  await cdp("Page.navigate", {url});
  await wait("document.querySelector('[data-shortcut-help]') && typeof reviewWorkspace !== 'undefined'");
  const baseTarget = await js("document.querySelector('[data-review-target]').dataset.reviewTarget");
  for (const [width, height] of [[1280,800],[1440,900],[768,900],[390,844]]) {
    await cdp("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor:1, mobile:false});
    await delay(100);
    assert(await js("document.documentElement.scrollWidth <= innerWidth + 1"), "horizontal overflow at " + width);
    if (width > 900) {
      const before = await js("document.querySelector('.review-actions').getBoundingClientRect().bottom");
      await js("document.querySelector('.review-evidence').scrollTop=450");
      const after = await js("document.querySelector('.review-actions').getBoundingClientRect().bottom");
      assert(before <= height + 1 && after <= height + 1, "offscreen actions at " + width + " (" + before + ", " + after + ")");
    }
  }
  await cdp("Emulation.setDeviceMetricsOverride", {width:1440,height:900,deviceScaleFactor:1,mobile:false});
  assert(await js("document.body.innerText.includes('Why this discussion qualified')"));
  assert.equal(await js("document.querySelectorAll('[data-category-option]').length"), 150);
  await js("document.querySelector('[data-pin-category=backwards-compatibility]').click()");
  await wait("document.querySelector('[data-pinned-categories]').textContent.includes('Backwards compatibility')");
  await js("const categorySearch = document.querySelector('[data-category-search]'); categorySearch.value = 'Synthetic definition 121'; categorySearch.dispatchEvent(new Event('input',{bubbles:true}))");
  assert(await js("document.querySelector('[data-category-name=\"Fixture category 121\"]').hidden === false"));
  await js("categorySearch.focus()");
  await cdp("Input.dispatchKeyEvent", {type:"keyDown",key:"Enter",code:"Enter",windowsVirtualKeyCode:13});
  await cdp("Input.dispatchKeyEvent", {type:"keyUp",key:"Enter",code:"Enter",windowsVirtualKeyCode:13});
  await delay(100);
  assert.equal(await js("document.querySelector('[data-review-target]').dataset.reviewTarget"), baseTarget);
  assert.equal(await js("document.querySelector('[data-save-status]').textContent"), "");
  await js("categorySearch.blur(); categorySearch.value=''; categorySearch.dispatchEvent(new Event('input',{bubbles:true}))");
  await js("document.querySelector('[data-open-diff]').click()");
  assert(await js("document.querySelector('#review-related-diff').open"));
  const keys = (key) => js("document.dispatchEvent(new KeyboardEvent('keydown',{key:" + JSON.stringify(key) + ",bubbles:true}))");
  await keys("1");
  assert(await js("document.querySelector('[data-selected-categories] button')"));
  await keys("j");
  assert(await js("document.querySelector('[data-draft-guard]').open"));
  await js("document.querySelector('[data-draft-guard] button[value=stay]').click()");
  await wait("!document.querySelector('[data-draft-guard]').open");
  await js("document.querySelector('[data-shortcut-help]').focus()");
  await keys("?");
  assert(await js("document.querySelector('[data-shortcuts]').open"));
  await js("document.querySelector('[data-shortcuts] button').click()");
  await wait("document.activeElement.matches('[data-shortcut-help]')");
  assert.equal(await js("document.querySelector('[data-review-target]').dataset.reviewTarget"), baseTarget);
  await keys("n");
  assert.equal(await js("document.activeElement.name"), "note");
  await js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'x',bubbles:true}))");
  assert.equal(await js("document.querySelector('[data-review-target]').dataset.reviewTarget"), baseTarget);
  await cdp("Fetch.enable", {patterns:[{urlPattern:"*/changes/*",requestStage:"Request"}]});
  await js("document.querySelector('button[form=review-categories][value=continue]').click()");
  await wait("document.querySelector('[data-save-status]').textContent.includes('Save failed')");
  assert(await js("document.querySelector('[data-selected-categories] button')"));
  await cdp("Fetch.disable");
  await js("document.querySelector('[data-retry-review]').click()");
  await wait("document.querySelector('[data-review-target]')?.dataset.reviewTarget !== " + JSON.stringify(baseTarget)
             + " && document.querySelector('[data-save-status]')?.textContent.includes('Saved')");
  if (process.env.P0_SCREENSHOT) {
    const image = await cdp("Page.captureScreenshot");
    await writeFile(process.env.P0_SCREENSHOT, Buffer.from(image.data, "base64"));
  }
  const savedTarget = await js("document.querySelector('[data-review-target]').dataset.reviewTarget");
  const started = await js("performance.timeOrigin");
  await cdp("Page.reload");
  await wait("performance.timeOrigin !== " + started + " && document.querySelector('[data-review-target]')");
  assert.equal(await js("document.querySelector('[data-review-target]').dataset.reviewTarget"), savedTarget);
  console.log("Chrome passed desktop/mobile layout, draft guard, keyboard focus, network failure/retry, and target advance.");
} finally {
  socket?.close();
  fixture.kill("SIGTERM");
  chrome.kill("SIGTERM");
  await Promise.race([once(chrome,"exit"),delay(1500)]);
  await rm(work,{recursive:true,force:true});
}
