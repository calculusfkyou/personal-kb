"use strict";
// 筆記、差異、回答、錯誤一律經過 textContent 顯示：視窗裡的 JS 能呼叫存檔，內容不能變成程式碼。

const state = { lm: false, busy: false, file: null, model: "", preview: null };
const home = {}; // 首頁上之後要更新的元素

// 每一頁一個 build 函式，收到自己的 <section>；新增頁面只要改這裡和寫一個函式
const PAGES = [
  ["home", "首頁", buildHome],
  ["search", "搜尋", buildSearch],
  ["import", "匯入", buildImport],
  ["lint", "健檢", buildLint],
  ["index", "索引", buildIndex],
  ["eval", "評估", buildEval],
];

// ---- 共用的小工具 ----

/** 建立元素；text 一律用 textContent。attrs 只放程式自己寫的屬性（className、onclick⋯⋯）。 */
function el(tag, text, attrs) {
  const node = document.createElement(tag);
  if (text != null) node.textContent = text;
  if (attrs) Object.assign(node, attrs);
  return node;
}

/** 呼叫 Python；後端不會丟例外，這裡只防 pywebview 本身出錯。 */
async function api(method, ...args) {
  let r;
  try {
    r = await window.pywebview.api[method](...args);
  } catch (err) {
    r = { ok: false, error: "發生未預期的錯誤：" + err };
  }
  if (!r.ok && String(r.error).startsWith("連不上 LM Studio")) { // LM Studio 中途關掉：燈號和按鈕跟著變
    state.lm = false;
    sync();
  }
  return r;
}

/** 需要等待的呼叫：顯示「處理中…」，期間停用所有動作按鈕。 */
async function busy(method, ...args) {
  state.busy = true;
  sync();
  const r = await api(method, ...args);
  state.busy = false;
  sync();
  return r;
}

/** 會寫檔或呼叫模型的按鈕。needs："lm" 要連上 LM Studio；"nofile" 有附檔時不能按。 */
function action(text, onclick, ...needs) {
  const b = el("button", text, { className: "action", onclick });
  for (const n of needs) b.dataset[n] = "1";
  return b;
}

/** 依目前狀態更新按鈕、連線燈號和提示。 */
function sync() {
  for (const b of document.querySelectorAll("button.action")) {
    b.disabled = state.busy || Boolean(b.dataset.lm && !state.lm) || Boolean(b.dataset.nofile && state.file);
  }
  for (const h of document.querySelectorAll(".lm-hint")) h.hidden = state.lm;
  const light = document.getElementById("light");
  if (!light) return;
  light.className = state.lm ? "on" : "off";
  light.textContent = state.lm ? "LM Studio 已連線" : "LM Studio 未連線";
  document.getElementById("busy").hidden = !state.busy;
}

/** 主畫面上方的訊息列，各頁都能用。 */
function flash(text, isError = true) {
  const box = document.getElementById("flash");
  box.replaceChildren(
    el("span", text, { className: isError ? "error" : "" }),
    el("button", "✕", { className: "plain", title: "關閉", onclick: () => { box.hidden = true; } }),
  );
  box.hidden = false;
}

function errorText(text) {
  return el("p", text, { className: "error" });
}

function noteLink(page, text = page) {
  return el("button", text, {
    className: "link",
    title: "用 Obsidian 打開",
    onclick: async () => {
      const r = await api("open_note", page);
      if (!r.ok) flash(r.error);
    },
  });
}

function list(items, render) {
  const ul = el("ul");
  for (const item of items) {
    const li = el("li");
    li.append(render(item));
    ul.append(li);
  }
  return ul;
}

// ---- 外框 ----

function buildShell() {
  const select = el("select", null, { id: "model", onchange: () => { state.model = select.value; } });
  const label = el("label", "模型：");
  label.append(select);
  const header = el("header");
  header.append(el("span", "處理中…", { id: "busy", hidden: true }), label, el("span", null, { id: "light" }));

  const nav = el("nav");
  const main = el("main");
  main.append(el("p", null, { id: "flash", hidden: true }));
  for (const [id, title, build] of PAGES) {
    const section = el("section", null, { id: "page-" + id, hidden: true });
    build(section, title);
    main.append(section);
    nav.append(el("button", title, {
      id: "nav-" + id,
      onclick: () => { show(id); if (id === "home") refresh(); },
    }));
  }
  document.body.replaceChildren(nav, header, main);
}

function show(id) {
  for (const [p] of PAGES) {
    document.getElementById("page-" + p).hidden = p !== id;
    document.getElementById("nav-" + p).classList.toggle("current", p === id);
  }
}

// ---- 其他頁面 ----

const LM_HINT = () => el("span", "請先在 LM Studio 開啟 Server", { className: "lm-hint" });

function buildSearch(section, title) {
  const q = el("input", null, { type: "text", placeholder: "輸入問題…" });
  const k = el("input", null, { type: "number", min: 1, max: 20, value: 5, className: "k" });
  const out = el("div");
  const go = async () => {
    const question = q.value.trim();
    if (!question) return out.replaceChildren(el("p", "請先輸入問題。"));
    out.replaceChildren(el("p", "處理中…", { className: "muted" }));
    const r = await busy("search", question, Math.min(20, Math.max(1, Math.floor(Number(k.value)) || 5)));
    if (!r.ok) return out.replaceChildren(errorText(r.error));
    if (!r.top.length) return out.replaceChildren(el("p", "沒有找到相關的段落。"));
    const nodes = [list(r.top, (d) => noteLink(d.path, `${d.path}（${d.title}）`))];
    if (r.extra.length) nodes.push(el("h3", "順著連結帶進來的筆記"), list(r.extra, (d) => noteLink(d.path, `${d.path}（${d.title}）`)));
    out.replaceChildren(...nodes);
  };
  q.onkeydown = (e) => { if (e.key === "Enter" && !state.busy && state.lm) go(); };
  const row = el("div", null, { className: "row" });
  row.append(q, el("label", "筆數："), k, action("搜尋", go, "lm"), LM_HINT());
  section.append(el("h1", title), row, out);
}

function buildImport(section, title) {
  const out = el("div");
  const go = async () => {
    const f = await api("choose_file");
    if (!f.ok) return out.replaceChildren(errorText(f.error));
    if (!f.path) return;
    out.replaceChildren(el("p", "處理中…", { className: "muted" }));
    const r = await busy("import_file", f.path);
    if (!r.ok) return out.replaceChildren(errorText(r.error));
    out.replaceChildren(el("p", `已匯入：imported/${r.name}`), el("p", r.index, { className: "muted" }));
    refresh();
  };
  const row = el("div", null, { className: "row" });
  row.append(action("選擇檔案…", go, "lm"), LM_HINT());
  section.append(el("h1", title), el("p", "把檔案轉成 Markdown 放進 imported/，再自動更新索引。", { className: "muted" }), row, out);
}

function buildLint(section, title) {
  const box = el("input", null, { type: "checkbox", id: "lint-llm" });
  const label = el("label");
  label.append(box, " 加上 LLM 檢查（比較慢）");
  const out = el("div");
  const go = async () => {
    out.replaceChildren(el("p", "處理中…", { className: "muted" }));
    const r = await busy("lint", box.checked, state.model);
    if (!r.ok) return out.replaceChildren(errorText(r.error));
    const nodes = [];
    if (r.notice) nodes.push(el("p", r.notice, { className: "notice" }));
    nodes.push(el("h3", `健檢：${r.issues.length} 個問題`));
    nodes.push(r.issues.length ? list(r.issues, (i) => document.createTextNode(i)) : el("p", "沒有發現問題。", { className: "muted" }));
    out.replaceChildren(...nodes);
  };
  // 勾了 LLM 檢查才需要模型；沒勾的程式檢查在 LM Studio 沒開時也能用
  const run = action("開始健檢", go);
  const gate = () => { run.dataset.lm = box.checked ? "1" : ""; sync(); };
  box.onchange = gate;
  const row = el("div", null, { className: "row" });
  row.append(label, run, LM_HINT());
  section.append(el("h1", title), row, out);
}

function buildIndex(section, title) {
  const out = el("div");
  const go = async () => {
    out.replaceChildren(el("p", "處理中…", { className: "muted" }));
    const r = await busy("update_index");
    if (!r.ok) return out.replaceChildren(errorText(r.error));
    out.replaceChildren(el("p", `共 ${r.total} 個段落：新增 ${r.new}、刪除 ${r.stale}`));
    refresh();
  };
  const row = el("div", null, { className: "row" });
  row.append(action("更新索引", go, "lm"), LM_HINT());
  section.append(el("h1", title), row, out);
}

function buildEval(section, title) {
  let path = null;
  const chip = el("span", "使用預設題目檔 eval/questions.yaml", { className: "file" });
  const box = el("input", null, { type: "checkbox" });
  const label = el("label");
  label.append(box, " 也檢查回答");
  const out = el("div");
  const pick = async () => {
    const f = await api("choose_file");
    if (!f.ok) return flash(f.error);
    if (!f.path) return;
    path = f.path;
    chip.textContent = path.split("/").pop();
    chip.title = path;
  };
  const go = async () => {
    out.replaceChildren(el("p", "處理中…", { className: "muted" }));
    const r = await busy("evaluate", path, box.checked, state.model);
    if (!r.ok) return out.replaceChildren(errorText(r.error));
    out.replaceChildren(...r.lines.map((line) => el("div", line)));
  };
  const row = el("div", null, { className: "row" });
  row.append(el("button", "選題目檔…", { onclick: pick }), chip, label, action("開始評估", go, "lm"), LM_HINT());
  section.append(el("h1", title), row, out);
}

/** 模型選單：所有頁面共用；清單是空的（LM Studio 沒開）時只放預設模型。 */
function renderModels(s) {
  const models = s.models.includes(s.default_model) ? s.models : [s.default_model, ...s.models];
  if (!models.includes(state.model)) state.model = s.default_model;
  const select = document.getElementById("model");
  select.replaceChildren(...models.map((m) => el("option", m, { value: m })));
  select.value = state.model;
}

async function refresh() {
  const s = await api("status");
  if (!s.ok) return flash(s.error);
  state.lm = s.lm;
  renderModels(s);
  renderOverview(s);
  sync();
}

async function start() {
  const s = await api("status");
  if (!s.ok) {
    document.getElementById("loading").replaceWith(errorText(s.error));
    return;
  }
  buildShell();
  state.lm = s.lm;
  renderModels(s);
  renderOverview(s);
  show("home");
  sync();
  // 切回視窗時重新檢查 LM Studio；只更新燈號和模型，不重畫總覽（會蓋掉剛做完的矛盾檢查）
  window.addEventListener("focus", async () => {
    if (state.busy) return;
    const s = await api("status");
    if (!s.ok) return;
    state.lm = s.lm;
    renderModels(s);
    sync();
  });
}

// ---- 首頁 ----

function buildHome(section) {
  home.input = el("textarea", null, { rows: 3, placeholder: "說點什麼，或問一個問題…" });
  home.fileChip = el("span", null, { className: "file", hidden: true });
  home.result = el("div", null, { className: "result", hidden: true });
  home.overview = el("div", null, { className: "overview" });
  const row = el("div", null, { className: "row" });
  row.append(
    action("記下來", note, "lm"),
    action("問問題", askQuestion, "lm", "nofile"),
    el("button", "📎 附檔", { onclick: attach }),
    home.fileChip,
    el("span", "請先在 LM Studio 開啟 Server", { className: "lm-hint" }),
  );
  section.append(home.input, row, home.result, home.overview);
}

async function attach() {
  const r = await api("choose_file");
  if (!r.ok) return flash(r.error);
  if (r.path) setFile(r.path);
}

function setFile(path) {
  state.file = path;
  home.fileChip.hidden = !path;
  home.fileChip.replaceChildren();
  if (path) {
    home.fileChip.append(
      el("span", "📎 " + path.split("/").pop(), { title: path }),
      el("button", "✕", { className: "plain", title: "移除附檔", onclick: () => setFile(null) }),
    );
  }
  sync();
}

/** 顯示結果；換掉或關掉結果時，沒存的預覽一併取消。 */
function showResult(...nodes) {
  dropPreview();
  home.result.replaceChildren(el("button", "✕", { className: "action plain close", title: "關閉", onclick: closeResult }), ...nodes);
  home.result.hidden = false;
  sync();
}

function closeResult() {
  dropPreview();
  home.result.hidden = true;
  home.result.replaceChildren();
}

function dropPreview() {
  if (state.preview) api("cancel_note", state.preview);
  state.preview = null;
}

function diffView(diff) {
  const pre = el("pre", null, { className: "diff" });
  for (const line of diff.split("\n")) {
    const cls = /^(--- a\/|\+\+\+ b\/|=== )/.test(line) ? "file"
      : line.startsWith("@@") ? "hunk"
      : line.startsWith("+") ? "add"
      : line.startsWith("-") ? "del" : "";
    pre.append(el("span", line + "\n", { className: cls }));
  }
  return pre;
}

async function note() {
  const request = home.input.value.trim();
  if (!request) return showResult(el("p", "請先輸入要記下的內容。"));
  showResult(el("p", "處理中…", { className: "muted" }));
  const r = await busy("preview_note", request, state.file, state.model);
  if (!r.ok) return showResult(errorText(r.error));
  if (!r.id) return showResult(el("p", r.message));
  const buttons = el("div", null, { className: "row" });
  buttons.append(action("存檔", save), action("取消", closeResult));
  showResult(
    diffView(r.diff),
    el("p", "總覽：" + Object.entries(r.kinds).map(([page, kind]) => `${kind} ${page}`).join("、")),
    ...r.notices.map((n) => el("p", n, { className: "notice" })),
    buttons,
  );
  state.preview = r.id; // 存檔時只送出這個代號，要寫的內容留在 Python 端
}

async function save() {
  const id = state.preview;
  state.preview = null; // 後端收到後就丟掉這份預覽，失敗也要重新按記下來
  showResult(el("p", "處理中…", { className: "muted" }));
  const r = await busy("save_note", id);
  if (!r.ok) return showResult(errorText(r.error));
  home.input.value = "";
  setFile(null);
  showResult(el("p", "已存檔。"), el("p", r.index, { className: "muted" }));
  refresh();
}

async function askQuestion() {
  const question = home.input.value.trim();
  if (!question) return showResult(el("p", "請先輸入問題。"));
  showResult(el("p", "處理中…", { className: "muted" }));
  const r = await busy("ask", question, state.model);
  if (!r.ok) return showResult(errorText(r.error));
  const nodes = [el("p", r.answer, { className: "answer" })];
  if (r.sources.length) nodes.push(el("h3", "出處"), list(r.sources, (p) => noteLink(p)));
  showResult(...nodes);
}

// ---- 首頁的總覽 ----

function renderOverview(s) {
  const notes = el("div", `${s.notes} 篇筆記`, { className: "card" });
  const index = el("div", null, { className: "card" });
  index.append(el("span", `索引：${s.pending} 篇待更新`), action("更新索引", updateIndex, "lm"));
  home.lint = lintCard(s.issues, null, false);
  const cards = el("div", null, { className: "cards" });
  cards.append(notes, index, home.lint);

  const recent = s.recent.length
    ? list(s.recent, (c) => {
      const text = `${shortStamp(c.stamp)} ${c.kind} ${c.page}`;
      return c.kind === "刪除" ? el("span", text) : noteLink(c.page, text); // 刪除的已移到 .trash/
    })
    : el("p", "還沒有變動紀錄。", { className: "muted" });
  home.overview.replaceChildren(cards, el("h3", "最近的變動"), recent);
}

function lintCard(issues, notice, open) {
  const details = el("details", null, { open });
  details.append(el("summary", `健檢：${issues.length} 個問題`));
  if (notice) details.append(el("p", notice, { className: "notice" }));
  if (issues.length) details.append(list(issues, (i) => document.createTextNode(i)));
  const card = el("div", null, { className: "card" });
  card.append(details, action("檢查矛盾", checkContradictions, "lm"));
  return card;
}

async function updateIndex() {
  const r = await busy("update_index");
  if (!r.ok) return flash(r.error);
  flash(`索引已更新：共 ${r.total} 個段落，新增 ${r.new}、刪除 ${r.stale}`, false);
  refresh();
}

async function checkContradictions() {
  const r = await busy("lint", true, state.model);
  if (!r.ok) return flash(r.error);
  const card = lintCard(r.issues, r.notice, true);
  home.lint.replaceWith(card);
  home.lint = card;
  sync();
}

/** log.md 的「2025-11-09-140312」顯示成「11/09 14:03」。 */
function shortStamp(stamp) {
  const m = /^\d{4}-(\d\d)-(\d\d)-(\d\d)(\d\d)/.exec(stamp);
  return m ? `${m[1]}/${m[2]} ${m[3]}:${m[4]}` : stamp;
}

// 拖檔案進視窗時 WKWebView 預設會打開那個檔案、換掉整個 app 頁面
for (const type of ["dragover", "drop"]) document.addEventListener(type, (e) => e.preventDefault());

if (window.pywebview && window.pywebview.api && window.pywebview.api.status) start();
else window.addEventListener("pywebviewready", start, { once: true });
