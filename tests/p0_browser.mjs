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
  {env: {...process.env, PYTHONPATH: process.cwd(), ...(process.env.P0_LANDING ? {P0_LANDING_FIXTURE:"1"} : {})},
   stdio: ["ignore", "pipe", "inherit"]});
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
    if (message.method === "Runtime.exceptionThrown") {
      console.error(message.params.exceptionDetails.exception?.description || message.params.exceptionDetails.text);
    }
  });
  const cdp = (method, params = {}) => new Promise((resolve, reject) => {
    const id = ++next;
    calls.set(id, [resolve, reject]);
    socket.send(JSON.stringify({id, method, params}));
  });
  const js = async (expression) => {
    const {result, exceptionDetails} = await cdp("Runtime.evaluate", {expression, returnByValue: true, awaitPromise: true});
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
  await cdp("Runtime.enable");
  if (process.env.P0_LANDING) {
    const root = new URL("/",url).href;
    await cdp("Page.navigate", {url:root});
    await wait("document.querySelector('.landing-primary') && document.fonts.status === 'loaded'");
    for (const [width, height] of [[1280,800],[1440,900],[1920,1080]]) {
      await cdp("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor:1, mobile:false});
      const {rows, overflow, action} = await js(`(() => {
        const primary = document.querySelector(".landing-primary");
        const bounds = primary.getBoundingClientRect();
        return {
          rows: [...document.querySelectorAll(".landing-results tbody tr")].filter(
            (row) => row.getBoundingClientRect().bottom <= innerHeight).length,
          overflow: document.documentElement.scrollWidth > innerWidth + 1,
          action: primary.contains(document.elementFromPoint(bounds.left + bounds.width/2, bounds.top + bounds.height/2)),
        };
      })()`);
      assert(!overflow && action, JSON.stringify({width, rows, overflow, action}));
      if (width === 1440) {
        assert(rows >= 8, "visible evidence rows: " + rows);
        console.log(rows + " fully visible evidence rows at 1440×900");
        if (process.env.P0_SCREENSHOT) {
          const image = await cdp("Page.captureScreenshot");
          await writeFile(process.env.P0_SCREENSHOT, Buffer.from(image.data,"base64"));
        }
      }
    }
    assert(!await js("document.querySelector('.landing-results').innerText.includes('github.com/')"));
    await js("document.querySelector('.landing-repository summary').click()");
    assert(await js("document.querySelector('.landing-results').innerText.includes('github.com/fixture/')"));
    await js("document.querySelector('.landing-repository summary').click()");
    assert.equal(await js("document.querySelector('.landing-primary').textContent"), "Start review");
    await js("document.querySelector('.landing-primary').click()");
    await wait("document.querySelector('[data-review-target]')");
    await js("document.querySelector('.breadcrumb a').click()");
    await wait("document.querySelector('.landing-primary')?.textContent === 'Resume review'");
    await js(`(() => {
      const form = document.querySelector(".landing-filters");
      form.elements.q.value = "retry";
      form.elements.status.value = "unreviewed";
      form.elements.sort.value = "recent";
      form.requestSubmit();
    })()`);
    await wait("new URL(location.href).searchParams.get('sort') === 'recent' && document.querySelector('.landing-results tbody tr')");
    assert(await js("document.querySelector('.landing-results tbody tr').innerText.includes('PR #27')"));
    await js("document.querySelector('[rel=next]').click()");
    await wait("new URL(location.href).searchParams.has('after') && document.querySelector('.landing-results tbody tr')");
    assert.equal(await js("document.querySelectorAll('.landing-results tbody tr').length"), 6);
    const secondPage = await js("location.search");
    const sidebarSaved = js(`new Promise((resolve) => {
      const fetchLayout = window.fetch;
      window.fetch = (...args) => fetchLayout(...args).then((response) => {
        if (args[0] === "/review/layout") resolve(response.ok);
        return response;
      });
      document.querySelector("[data-landing-sidebar] > summary").click();
    })`);
    assert(await sidebarSaved);
    const rowCell = await js(`(() => {
      const {top, left, height, width} = document.querySelector(".landing-results tbody td:last-child").getBoundingClientRect();
      return {x:left + width/2, y:top + height/2};
    })()`);
    await cdp("Input.dispatchMouseEvent", {type:"mousePressed", button:"left", clickCount:1, ...rowCell});
    await cdp("Input.dispatchMouseEvent", {type:"mouseReleased", button:"left", clickCount:1, ...rowCell});
    await wait("document.querySelector('[data-review-target]')");
    await js("document.querySelector('.breadcrumb a').click()");
    await wait("document.querySelector('.landing-results tbody tr')");
    assert.equal(await js("location.search"), secondPage);
    assert.equal(await js("document.querySelector('.landing-filters').elements.q.value"), "retry");
    assert.equal(await js("document.querySelector('[data-landing-sidebar]').open"), false);
    await js("document.querySelector('[rel=prev]').click()");
    await wait("new URL(location.href).searchParams.has('before') && document.querySelector('.landing-results tbody tr')");
    assert(await js("document.querySelector('.landing-results tbody tr').innerText.includes('PR #27')"));
    await js("document.querySelector('[aria-label=\"Remove filter retry\"]').click()");
    await wait("new URL(location.href).searchParams.get('q') === '' && document.querySelector('.landing-filters')");
    assert.equal(await js("document.querySelector('.landing-filters').elements.status.value"), "unreviewed");
    assert.equal(await js("document.querySelector('.landing-filters').elements.sort.value"), "recent");
    await js(`(() => {
      document.querySelector(".landing-advanced summary").click();
      const form = document.querySelector(".landing-filters");
      form.elements.scope.value = "all";
      form.elements.sort.value = "repository";
      form.requestSubmit();
    })()`);
    await wait("new URL(location.href).searchParams.get('sort') === 'repository' && document.querySelector('.landing-results')");
    assert(await js("document.querySelector('.landing-results tbody tr').innerText.includes('api-gateway')"));
    assert(await js("document.querySelector('[aria-label=\"Remove filter All collected evidence\"]') !== null"));
    await js("document.querySelector('[data-landing-sidebar] > summary').click()");
    await js("document.querySelector('a[href=\"/?view=coverage\"]').click()");
    await wait("document.querySelector('h1')?.textContent === 'Review coverage'");
    assert(await js("document.querySelector('.landing-overview progress').max === 36 && !document.querySelector('.landing-results')"));
    assert.equal(await js("document.querySelectorAll('.landing-overview progress').length"), 1);
    await cdp("Page.navigate", {url:new URL("/?filter=1&kind=change",root).href});
    await wait("document.querySelector('.landing-filters')?.elements.kind.value === 'change'");
    assert(!await js("[...document.querySelectorAll('.landing-results th')].some((cell) => cell.textContent === 'Evidence')"));
    assert(!await js("document.querySelector('[aria-label=\"Remove filter Changes\"]')"));
    console.log("Chrome passed desktop landing layout, review entry, repository disclosure, sorting, filters, pagination, and sidebar persistence.");
  } else {
  await cdp("Page.navigate", {url});
  await wait("document.querySelector('[data-shortcut-help]') && typeof reviewWorkspace !== 'undefined'");
  const baseTarget = await js("document.querySelector('[data-review-target]').dataset.reviewTarget");
  for (const [width, height] of [[1280,800],[1440,900],[1920,1080],[768,900],[390,844]]) {
    await cdp("Emulation.setDeviceMetricsOverride", {width, height, deviceScaleFactor:1, mobile:false});
    await delay(100);
    assert(await js("document.documentElement.scrollWidth <= innerWidth + 1"), "horizontal overflow at " + width);
    const layout = await js(`(() => {
      const get = (s) => document.querySelector(s);
      const evidence = get(".review-evidence");
      const editor = get(".review-editor");
      const footer = get(".review-actions");
      const confirm = get('button[value="continue"]');
      const reachable = (element) => {
        const {left, top, width, height} = element.getBoundingClientRect();
        return element.contains(document.elementFromPoint(left + width / 2, top + height / 2));
      };
      const vertical = (column) => [column, ...column.querySelectorAll("*")]
        .filter((element) => /^(auto|scroll)$/.test(getComputedStyle(element).overflowY)
          && element.getBoundingClientRect().height > 0 && element.scrollHeight > element.clientHeight + 1)
        .map((element) => element.className || element.tagName);
      evidence.scrollTop = 450;
      editor.scrollTop = 0;
      const top = get(".category-toolbar").getBoundingClientRect().bottom;
      const bottom = editor.getBoundingClientRect().bottom;
      const rows = [...editor.querySelectorAll("[data-category-option]")].filter((row) => {
        const bounds = row.getBoundingClientRect();
        return bounds.top >= top - 1 && bounds.bottom <= bottom && reachable(row.querySelector("input"))
          && reachable(row.querySelector("summary"));
      }).length;
      const columns = [get(".review-queue"), evidence, get(".review-annotation")];
      return {scrollAreas: columns.map(vertical), evidenceScroll: evidence.scrollTop,
        confirm: reachable(confirm), overlap: bottom > footer.getBoundingClientRect().top + 1, rows};
    })()`);
    assert(layout.scrollAreas.every((areas) => areas.length <= 1), JSON.stringify({width, layout}));
    assert(layout.evidenceScroll > 0 && layout.confirm && !layout.overlap, JSON.stringify({width, layout}));
    if (width === 1440) {
      assert(layout.rows >= 8, "visible category rows: " + layout.rows);
      console.log(layout.rows + " fully visible category rows at 1440×900");
    }
  }
  await cdp("Emulation.setDeviceMetricsOverride", {width:1440,height:900,deviceScaleFactor:1,mobile:false});
  await delay(150);
  assert(await js("!document.querySelector('.review-queue').hidden && !matchMedia('(max-width: 900px)').matches"),
    JSON.stringify(await js("[innerWidth, matchMedia('(max-width: 900px)').matches, document.querySelector('.review-queue').hidden, document.querySelector('[data-review-layout]').dataset.reviewLayout]")));
  assert(await js("document.body.innerText.includes('Why this discussion qualified')"));
  assert.equal(await js("document.querySelectorAll('[data-category-option]').length"), 150);
  assert(await js("document.querySelector('[data-selected-categories]').hidden"));
  const definition = 'document.querySelector("[data-category-option] .category-definition")';
  assert.equal(await js(definition + ".open"), false);
  const evidenceOffset = await js("document.querySelector('.review-evidence').scrollTop");
  await js(definition + ".querySelector('summary').click()");
  assert.equal(await js(definition + ".open"), true);
  assert.equal(await js("document.querySelector('.review-evidence').scrollTop"), evidenceOffset);
  assert(await js("document.querySelector('[data-selected-categories]').hidden"));
  await js(definition + ".querySelector('summary').click()");
  const navWidth = () => js("document.querySelector('.review-queue').getBoundingClientRect().width");
  const originalWidth = await navWidth();
  await js("document.querySelector('[data-queue-size]').focus()");
  await cdp("Input.dispatchKeyEvent", {type:"keyDown",key:"End",code:"End",windowsVirtualKeyCode:35});
  await cdp("Input.dispatchKeyEvent", {type:"keyUp",key:"End",code:"End",windowsVirtualKeyCode:35});
  await wait("document.querySelector('.review-queue').getBoundingClientRect().width > " + originalWidth);
  await js("document.querySelector('[data-pin-category=backwards-compatibility]').click()");
  await js("document.querySelector('[data-category-shortcuts]').closest('details').open = true");
  await wait("document.querySelector('[data-pinned-categories]').textContent.includes('Backwards compatibility')");
  await js("document.querySelector('[data-category-shortcuts]').closest('details').open = false");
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
  await js(`(() => {
    const editor = document.querySelector(".review-editor");
    editor.scrollTop = 650;
    document.querySelector("[data-toggle-queue]").click();
    document.querySelector("[data-toggle-hints]").click();
  })()`);
  assert(await js("document.querySelector('.review-queue').hidden && document.querySelector('#review-hint').hidden"));
  assert.equal(await js("document.querySelector('[data-review-target]').dataset.reviewTarget"), baseTarget);
  assert(await js(`["[data-category-search]", "[data-selected-categories] button", 'button[value="continue"]'].every((s) => {
    const element = document.querySelector(s);
    const {left, top, width, height} = element.getBoundingClientRect();
    return element.contains(document.elementFromPoint(left + width / 2, top + height / 2));
  })`), "search, chips and confirm stay reachable while scrolling");
  assert(await js("document.querySelector('[data-save-status]').textContent.includes('unsaved')"));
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
  const savedTarget = await js("document.querySelector('[data-review-target]').dataset.reviewTarget");
  const started = await js("performance.timeOrigin");
  await js("localStorage.clear()");
  await cdp("Page.reload");
  await wait("performance.timeOrigin !== " + started + " && document.querySelector('[data-review-target]')");
  assert.equal(await js("document.querySelector('[data-review-target]').dataset.reviewTarget"), savedTarget);
  await wait("document.querySelector('.review-queue').hidden && document.querySelector('#review-hint').hidden");
  await js("document.querySelector('[data-toggle-queue]').click()");
  assert.equal(await navWidth(), 360);
  await js("document.querySelector('[data-toggle-hints]').click()");
  if (process.env.P0_SCREENSHOT) {
    await js(`(() => {
      const width = document.querySelector("[data-queue-size]");
      width.value = ${originalWidth};
      width.dispatchEvent(new Event("input"));
    })()`);
    const image = await cdp("Page.captureScreenshot");
    await writeFile(process.env.P0_SCREENSHOT, Buffer.from(image.data, "base64"));
  }
  console.log("Chrome passed desktop/mobile layout, panel preferences, draft guard, keyboard focus, network failure/retry, and target advance.");
  }
} finally {
  socket?.close();
  fixture.kill("SIGTERM");
  chrome.kill("SIGTERM");
  await Promise.race([once(chrome,"exit"),delay(1500)]);
  await rm(work,{recursive:true,force:true});
}
