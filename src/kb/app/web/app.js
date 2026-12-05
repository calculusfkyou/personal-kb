"use strict";
// 筆記、差異、回答、錯誤一律經過 textContent 顯示：視窗裡的 JS 能呼叫存檔，內容不能變成程式碼。

const state = { lm: false, loaded: null, busy: false, file: null, model: "", preview: null, vault: "", vaultLocked: false };
const home = {}; // 首頁上之後要更新的元素

// 每一頁一個 build 函式，收到自己的 <section>；新增頁面只要改這裡和寫一個函式
const PAGES = [
  ["home", "首頁", buildHome],
  ["notes", "筆記", buildNotes],
  ["search", "搜尋", buildSearch],
  ["import", "匯入", buildImport],
  ["lint", "健檢", buildLint],
  ["index", "索引", buildIndex],
  ["help", "使用說明", buildHelp, "hidden"], // 不在左邊列表，從右上角的「?」打開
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
  checkLm(); // 用過模型之後 LM Studio 可能剛把它載入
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
  // loaded 是 null：查不到載入狀態（不是 LM Studio），只顯示已連線
  const idle = state.lm && state.loaded && !state.loaded.includes(state.model);
  light.className = !state.lm ? "off" : idle ? "idle" : "on";
  light.textContent = !state.lm ? "LM Studio Server 沒開"
    : !state.loaded ? "LM Studio 已連線"
    : idle ? "已連線・模型未載入" : "已連線・模型已載入";
  light.title = !state.lm ? "請在 LM Studio 的 Developer 頁面開啟 Server"
    : idle ? "用到時 LM Studio 會自動載入，第一次會慢一點；如果一直失敗，請在 LM Studio 手動載入這個模型" : "";
  document.getElementById("busy").hidden = !state.busy;
}

/** 主畫面上方的訊息列，各頁都能用。 */
function flash(text, isError = true) {
  const box = document.getElementById("flash");
  box.replaceChildren(
    el("span", text, { className: isError ? "error" : "" }),
    el("button", "關閉", { className: "plain", onclick: () => { box.hidden = true; } }),
  );
  box.hidden = false;
}

function errorText(text) {
  return el("p", text, { className: "error" });
}

// 筆記頁不列的檔案（見 notes.is_note），照舊用 Obsidian 打開
const OBSIDIAN_ONLY = ["style.md", "index.md", "log.md"];

function noteLink(page, text = page) {
  if (OBSIDIAN_ONLY.includes(page)) {
    return el("button", text, { className: "link", title: "用 Obsidian 打開", onclick: () => openInObsidian(page) });
  }
  return el("button", text, { className: "link", title: "在筆記頁打開", onclick: () => openNote(page) });
}

async function openInObsidian(page) {
  const r = await api("open_note", page);
  if (!r.ok) flash(r.error);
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
  const select = el("select", null, { id: "model", onchange: () => { state.model = select.value; sync(); checkLm(); } });
  const label = el("label", "模型：");
  label.append(select);
  const header = el("header");
  header.append(
    el("span", "處理中…", { id: "busy", hidden: true }), ...vaultControls(flash), label, el("span", null, { id: "light" }),
    el("button", "?", { id: "help", title: "使用說明", onclick: () => go({ page: "help" }) }),
  );

  const nav = el("nav");
  const main = el("main");
  main.append(el("p", null, { id: "flash", hidden: true }));
  for (const [id, title, build, hidden] of PAGES) {
    const section = el("section", null, { id: "page-" + id, hidden: true });
    build(section, title);
    main.append(section);
    if (hidden) continue;
    nav.append(el("button", title, {
      id: "nav-" + id,
      onclick: () => go({ page: id }),
    }));
  }
  document.body.replaceChildren(nav, header, main);
}

/** 右上角的 vault 名稱和「換 vault…」。對話框由 Python 端打開，頁面不傳路徑。 */
function vaultControls(report) {
  const name = el("span", "vault：" + state.vault.split("/").pop(), { title: state.vault });
  const button = el("button", "換 vault…", { disabled: state.vaultLocked, onclick: () => switchVault(report) });
  return state.vaultLocked ? [name, button, el("span", "目前由 KB_VAULT 指定", { className: "muted" })] : [name, button];
}

async function switchVault(report) {
  const r = await api("choose_vault");
  if (!r.ok) return report(r.error);
  if (r.changed) location.reload(); // 沒存的預覽在 Python 端已經丟掉，整頁重新載入新的 vault
}

// ---- 上一頁／下一頁：記錄看過的頁面和筆記 ----

const visits = { stack: [], pos: -1 };

/** 記下新的一頁；之前按過上一頁的話，後面那段「下一頁」就丟掉。 */
function remember(entry) {
  const cur = visits.stack[visits.pos];
  if (!cur || cur.page !== entry.page || cur.note !== entry.note) {
    visits.stack = visits.stack.slice(0, visits.pos + 1);
    visits.stack.push(entry);
    visits.pos++;
  }
}

function go(entry) {
  remember(entry);
  render(entry);
}

/** d = -1 上一頁、1 下一頁。標題列的 ‹ ›、滑鼠側鍵（都在 main.py）和 ⌘[ ⌘] 呼叫這裡。 */
function step(d) {
  const entry = visits.stack[visits.pos + d];
  if (!entry) return;
  visits.pos += d;
  render(entry);
}

document.addEventListener("keydown", (e) => {
  if (e.metaKey && (e.key === "[" || e.key === "]")) {
    e.preventDefault();
    step(e.key === "[" ? -1 : 1);
  }
});

function render(entry) {
  if (entry.note) return openNote(entry.note, false);
  show(entry.page);
  if (entry.page === "home") refresh();
  if (entry.page === "notes") { // 每次打開都重新列，才看得到剛存的筆記；右邊回到還沒選筆記的樣子
    loadNoteList();
    notesPage.view.replaceChildren(el("p", "從左邊選一篇筆記。", { className: "muted" }));
  }
}

function show(id) {
  for (const [p] of PAGES) {
    document.getElementById("page-" + p).hidden = p !== id;
    document.getElementById("nav-" + p)?.classList.toggle("current", p === id);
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
    const done = el("p", "已匯入：");
    done.append(noteLink("imported/" + r.name));
    out.replaceChildren(
      done,
      el("p", "現在「問問題」和「搜尋」都查得到這份檔案的內容。你的筆記沒有被改動。"),
      el("p", r.index, { className: "muted" }),
    );
    refresh();
  };
  const row = el("div", null, { className: "row" });
  row.append(action("選擇檔案…", go, "lm"), LM_HINT());
  section.append(el("h1", title), el("p", "把 PDF、Word 等檔案轉成文字存進 imported/（原檔不動），之後問問題和搜尋都查得到它。不會改動你的筆記。", { className: "muted" }), row, out);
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
    out.replaceChildren(el("p", r.message));
    refresh();
  };
  const row = el("div", null, { className: "row" });
  row.append(action("更新索引", go, "lm"), LM_HINT());
  section.append(el("h1", title), row, out);
}

// ---- 筆記頁：只能看，不能改 ----

const notesPage = {};
// 清單只有筆記、imported/、inbox/（Python 端已經篩過）；筆記用 vault 裡的相對路徑當名稱
const NOTE_GROUPS = [
  ["", "筆記"],
  ["imported/", "匯入的檔案"],
  ["inbox/", "原始輸入（inbox）"],
];
// 和 notes.in_folder 一樣不分大小寫
const groupOf = (page) => NOTE_GROUPS.find(([prefix]) => prefix && page.toLowerCase().startsWith(prefix))?.[0] ?? "";

function buildNotes(section, title) {
  notesPage.list = el("div", null, { className: "note-list" });
  notesPage.view = el("article", null, { className: "note-view" });
  notesPage.view.append(el("p", "從左邊選一篇筆記。", { className: "muted" }));
  const cols = el("div", null, { className: "notes" });
  cols.append(notesPage.list, notesPage.view);
  section.append(el("h1", title), cols);
}

async function loadNoteList() {
  const r = await api("list_notes");
  if (!r.ok) return notesPage.list.replaceChildren(errorText(r.error));
  const groups = [];
  for (const [prefix, name] of NOTE_GROUPS) {
    const pages = r.pages.filter((p) => groupOf(p) === prefix);
    if (!pages.length) continue;
    const group = el("details", null, { open: prefix !== "inbox/" }); // inbox 通常很多篇，先收起來
    group.append(
      el("summary", `${name}（${pages.length}）`),
      list(pages, (p) => el("button", p.slice(prefix.length).replace(/\.md$/, ""), {
        className: "link", title: p, onclick: () => openNote(p),
      })),
    );
    groups.push(group);
  }
  notesPage.list.replaceChildren(...(groups.length ? groups : [el("p", "還沒有筆記。", { className: "muted" })]));
}

/** 連結已經在 Python 端解析好：link 是路徑就能點，null 是找不到的筆記，"" 是一般文字。 */
async function openNote(page, record = true) {
  if (record) remember({ page: "notes", note: page });
  if (document.getElementById("page-notes").hidden) { // 從別頁點進來：清單可能是舊的；在筆記頁裡點連結就不重列，保留展開的群組
    show("notes");
    loadNoteList();
  }
  const token = notesPage.token = (notesPage.token || 0) + 1;
  const r = await api("read_note", page);
  if (token !== notesPage.token) return; // 連點兩篇時，只顯示最後點的那篇
  if (!r.ok) return notesPage.view.replaceChildren(errorText(r.error));
  const body = el("div", null, { className: "note-body" });
  for (const part of r.parts) {
    if (part.link) body.append(el("button", part.text, { className: "link", title: part.link, onclick: () => openNote(part.link) }));
    else if (part.link === null) body.append(el("span", part.text, { className: "broken", title: "找不到這篇筆記" }));
    else body.append(document.createTextNode(part.text));
  }
  const obsidian = el("button", "在 Obsidian 打開", { onclick: () => openInObsidian(page) });
  const head = el("div", null, { className: "row" });
  head.append(el("h2", page), obsidian);
  notesPage.view.replaceChildren(head, ...(r.summary ? [el("p", r.summary, { className: "muted" })] : []), body);
  document.querySelector("main").scrollTop = 0; // 捲動的是 main，不是筆記本身
}

// ---- 使用說明（右上角的 ?） ----

const HELP = [
  ["開始之前", [
    "先打開 LM Studio，在 Developer 頁面開啟 Server。右上角的燈號每 5 秒更新一次：",
    "● 綠色「已連線・模型已載入」：可以直接用。",
    "● 黃色「已連線・模型未載入」：用到時 LM Studio 會自動載入，第一次會慢一點。一直失敗的話，請在 LM Studio 手動載入模型。",
    "● 紅色「LM Studio Server 沒開」：需要模型的按鈕會變灰。只在 LM Studio 裡載入模型還不夠，要在 Developer 頁面把 Server 打開，幾秒內燈號就會變。",
  ]],
  ["記下來", [
    "在首頁輸入一句話，按「記下來」。AI 會列出要改哪些筆記：綠色是新增的內容，紅色是刪掉的內容。",
    "確認沒問題再按「存檔」，不要就按「取消」。按存檔之前，不會寫入任何檔案。",
    "和既有筆記都無關的日常小事（今天做了什麼、去了哪裡、天氣、心情），AI 會記進 vault 最上層的「日記」，段落標題是當天的日期。",
    "AI 有時還是會判斷一句話不用記。想記下來的話，直接說要記在哪一篇，例如：記在日記：今天整天下雨。",
    "存檔後，你原本說的話會留在 inbox/，AI 寫的每一行後面都有「來源」連結指回去。",
  ]],
  ["附檔", [
    "按「附檔」選一個檔案，再按「記下來」，AI 會把檔案的重點整理進筆記。檔案很長時只會讀前面一部分。",
    "AI 會照你打的那句話決定怎麼處理附檔，例如「記下這份會議紀錄」。不打字直接按記下來，就是請它整理重點；打一個問題（例如「我可以寫日記嗎」）它通常不會記。",
  ]],
  ["問問題", [
    "輸入問題，按「問問題」。AI 只根據你的筆記回答，筆記裡沒有就會說找不到。",
    "答案下面的「出處」是它參考了哪幾篇筆記，點了可以直接看。",
  ]],
  ["筆記", [
    "vault 裡所有的 .md 都算筆記，放在哪個資料夾都可以；只有 inbox/、imported/（大小寫不同也一樣，例如 Inbox/）、. 開頭的資料夾（例如 .obsidian、.trash），和最上層的 index.md、log.md、style.md 不算。",
    "AI 可以修改所有筆記；新建的筆記會放在相關筆記的資料夾，沒有相關的就放在 vault 最上層。",
    "左邊列出所有筆記，點一篇就會顯示內容。這裡只能看，不能改。",
    "內文裡的連結可以點，會跳到那一篇；要編輯的話，按「在 Obsidian 打開」。",
  ]],
  ["其他頁面", [
    "搜尋：只找出相關的筆記，不讓 AI 回答。",
    "匯入：把 PDF、Word 等檔案轉成文字存進 imported/，之後問問題和搜尋都查得到。不會改動你的筆記。",
    "健檢：找出沒有被連結的筆記、壞掉的連結、缺少摘要的筆記；勾選 LLM 檢查還會找互相矛盾的內容。",
    "索引：在 Obsidian 手動改過筆記之後，按「更新索引」，問問題和搜尋才找得到新的內容。用「記下來」存檔時會自動更新。",
  ]],
  ["上一頁／下一頁", [
    "視窗左上角紅黃綠按鈕右邊的 ‹ ›、滑鼠的側鍵，或 ⌘[ ⌘]，都可以回到上一頁或前往下一頁。看過的筆記也算一頁。",
  ]],
  ["模型", [
    "右上角可以換模型。比較大的模型通常比較會判斷，但比較慢。",
  ]],
];

function buildHelp(section, title) {
  section.append(el("h1", title));
  for (const [heading, lines] of HELP) {
    section.append(el("h3", heading), ...lines.map((line) => el("p", line, { className: "help" })));
  }
  section.append(
    el("h3", "筆記放在哪裡"),
    el("p", "你的筆記在：" + state.vault, { className: "help" }),
    el("p", "都是一般的 Markdown 檔案，可以用 Obsidian 或任何文字編輯器打開。", { className: "help" }),
    el("p", "按右上角的「換 vault…」可以選另一個資料夾，例如你原本的 Obsidian vault；空的資料夾也可以。終端機的 kb 指令也會跟著用這個 vault。用 KB_VAULT 指定 vault 時不能在這裡換。", { className: "help" }),
  );
}

/** 模型選單：所有頁面共用；清單是空的（LM Studio 沒開）時只放預設模型。 */
function renderModels(s) {
  const models = s.models.includes(s.default_model) ? s.models : [s.default_model, ...s.models];
  if (!models.includes(state.model)) state.model = s.default_model;
  const select = document.getElementById("model");
  select.replaceChildren(...models.map((m) => el("option", m, { value: m })));
  select.value = state.model;
}

/** 只更新燈號和模型選單，不重畫總覽（會蓋掉剛做完的矛盾檢查）。 */
let checking = false; // LM Studio 卡住時，上一次還沒回來就不再送
async function checkLm() {
  if (state.busy || checking) return;
  checking = true;
  const s = await api("lm_status").finally(() => { checking = false; });
  if (!s.ok || state.busy) return;
  state.lm = s.lm;
  state.loaded = s.loaded;
  renderModels(s);
  sync();
}

async function refresh() {
  const s = await api("status");
  if (!s.ok) return flash(s.error);
  state.lm = s.lm;
  state.loaded = s.loaded;
  renderModels(s);
  renderOverview(s);
  sync();
}

async function start() {
  const s = await api("status");
  if (!s.ok) { // 例如設定的 vault 被搬走：仍然可以換一個
    const box = el("div", null, { id: "loading" });
    const message = errorText(s.error);
    state.vaultLocked = Boolean(s.vault_locked);
    const row = el("div", null, { className: "row" });
    if (!state.vaultLocked) row.append(el("button", "換 vault…", { onclick: () => switchVault((e) => { message.textContent = e; }) }));
    box.append(message, row);
    document.getElementById("loading").replaceWith(box);
    return;
  }
  state.vault = s.vault;
  state.vaultLocked = s.vault_locked;
  buildShell();
  state.lm = s.lm;
  state.loaded = s.loaded;
  renderModels(s);
  renderOverview(s);
  go({ page: "home" });
  sync();
  // LM Studio 可能在 App 開著時才打開、載入或卸載模型；視窗的 focus 事件不一定會觸發，所以也定時查
  window.addEventListener("focus", checkLm);
  setInterval(checkLm, 5000);
  // 在 Obsidian 手動改過筆記：切回視窗時和每 30 秒檢查一次，有改動就自動更新索引
  window.addEventListener("focus", autoIndex);
  setInterval(autoIndex, 30000);
  autoIndex();
}

async function autoIndex() {
  if (!state.lm || state.busy) return;
  const r = await api("auto_index");
  if (!r.ok || !r.message) return;
  flash(r.message, false);
  if (!document.getElementById("page-home").hidden) refresh();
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
    el("button", "附檔", { onclick: attach }),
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
      el("span", "附檔：" + path.split("/").pop(), { title: path }),
      el("button", "移除", { className: "plain", onclick: () => setFile(null) }),
    );
  }
  sync();
}

/** 顯示結果；換掉或關掉結果時，沒存的預覽一併取消。 */
function showResult(...nodes) {
  dropPreview();
  home.result.replaceChildren(el("button", "關閉", { className: "action plain close", onclick: closeResult }), ...nodes);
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
  // 只附檔、沒打字：AI 是照這句話決定要不要記，所以替使用者補一句
  const request = home.input.value.trim() || (state.file ? "幫我整理這個附檔的重點" : "");
  if (!request) return showResult(el("p", "請先輸入要記下的內容。"));
  showResult(el("p", "處理中…", { className: "muted" }));
  const r = await busy("preview_note", request, state.file, state.model);
  if (!r.ok) return showResult(errorText(r.error));
  if (!r.id) return showResult(el("p", r.message, { className: "answer" }));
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
  flash(r.message, false);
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
