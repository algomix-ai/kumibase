'use strict';

const $ = selector => document.querySelector(selector);
const API = '/api/kumibase/';
const view = $('#view'), dialog = $('dialog');
let workspace, role, page, noticeTimer, revision = 0;
// Mirrors kumibase/store.py LOCKED_* and kumibase/intake.py LLM_CONFIDENCE.
const LOCKED_STATUSES = ['確認済', '承認済'];
const LOCKED_RETURNABLE = 'のレコードは編集できません。修正が必要な場合は差し戻し後に編集してください。';
const LOCKED_FINAL = 'のレコードは確定済みのため編集できません。修正が必要な場合は、正しい内容で新しいレコードを作成してください。';
const LOCKED_STATUS = 'のレコードは、この状態では編集できません。';
const LLM_CONFIDENCE = 0.6;
const DRAFTS = '下書き抽出';

function el(tag, cls, ...children) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  node.append(...children.filter(item => item != null));
  return node;
}

const paths = {
  home: 'M3 10l9-7 9 7v10H3z M9 20v-7h6v7',
  apps: 'M3 3h7v7H3z M14 3h7v7h-7z M3 14h7v7H3z M14 14h7v7h-7z',
  records: 'M4 4h16v16H4z M4 9h16 M4 14h16 M10 9v11',
  approvals: 'M8 5H5v16h14V5h-3 M9 3h6v4H9z M8 13l3 3 5-5',
  deals: 'M3 7h18v13H3z M9 7V4h6v3 M3 12q9 4 18 0 M12 12v3',
  customers: 'M15 21v-2a6 5 0 0 0-12 0v2 M9 4a3.5 3.5 0 1 1-.01 0 M16 5q6 3 0 6 M17 14q5 1 4 7',
  ai: 'M10 5Q9 13 2 14q7 1 8 8 1-7 8-8-7-1-8-9z M18 2q0 4-4 4 4 0 4 4 0-4 4-4-4 0-4-4z',
  menu: 'M3 5h18 M3 12h18 M3 19h18', next: 'M9 6l6 6-6 6',
  add: 'M5 12h14 M12 5v14', close: 'M6 6l12 12 M18 6L6 18',
  reset: 'M4 11a8 8 0 1 1 1 5 M4 5v6h6', user: 'M12 3a4 4 0 1 1-.01 0 M4 21a8 7 0 0 1 16 0',
  search: 'M10 3a7 7 0 1 1-.01 0 M15 15l6 6', down: 'M4 16v4h16v-4 M12 3v12 M7 10l5 5 5-5',
  form: 'M5 3h14v18H5z M9 8h6 M9 12h6 M9 16h3', check: 'M4 12l5 5L20 6',
};
function icon(key) {
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg'), path = document.createElementNS(ns, 'path');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  path.setAttribute('d', paths[key]);
  svg.append(path);
  return svg;
}
function tile(key, color = key) { return el('span', 'tile ' + color, icon(key)); }
function appTile(slug) {
  return tile(['approvals', 'customers', 'deals'].includes(slug) ? slug : 'records');
}
function btn(label, fn, cls = '', symbol) {
  const b = el('button', cls, symbol && icon(symbol), label);
  b.type = 'button';
  b.onclick = async () => {
    b.disabled = true;
    try { await fn(); } catch (err) { notify(err.message, true); }
    finally { b.disabled = false; }
  };
  return b;
}
function link(label, href, newTab = false) {
  const a = el('a', '', label);
  a.href = href;
  if (newTab) { a.target = '_blank'; a.rel = 'noopener noreferrer'; }
  return a;
}
function input(placeholder, type = 'text', value = '') {
  const control = el(type === 'textarea' ? 'textarea' : 'input');
  if (type !== 'textarea') control.type = type;
  control.placeholder = placeholder;
  control.value = value;
  return control;
}
function select(options, value) {
  const s = el('select');
  for (const item of options) s.add(Array.isArray(item) ? new Option(item[1], item[0]) : new Option(item, item));
  if (value != null) s.value = value;
  return s;
}
function form(label, fn, ...contents) {
  const submit = el('button', 'primary', label);
  const node = el('form', 'stack', ...contents, el('div', 'row end', submit));
  node.onsubmit = async event => {
    event.preventDefault();
    submit.disabled = true;
    try { await fn(); } catch (err) { notify(err.message, true); }
    finally { submit.disabled = false; }
  };
  return node;
}
function notify(message, bad = false) {
  const note = $('#notice');
  (dialog?.open ? dialog : document.body).append(note);
  note.textContent = message;
  note.className = bad ? 'bad' : '';
  note.hidden = false;
  clearTimeout(noticeTimer);
  noticeTimer = setTimeout(() => note.hidden = true, 4000);
}
// What a number field accepts, once halfWidth() has undone Japanese input: １２．５ and −3.
const NUMBER = /^-?(\d+(\.\d*)?|\.\d+)(e[-+]?\d+)?$/i;
function halfWidth(text) {
  return text.replace(/[！-～]/g, c => String.fromCharCode(c.charCodeAt(0) - 0xFEE0)).replaceAll('−', '-').trim();
}
// Reduces a decimal literal to its significant digits and exponent: 1.50 and 15e-1 are equal.
function decimal(text) {
  const [, sign, whole, fraction = '', exponent = 0] = /^(-?)(\d*)\.?(\d*)(?:e([-+]?\d+))?$/i.exec(text);
  const digits = (whole + fraction).replace(/^0+/, ''), kept = digits.replace(/0+$/, '');
  return kept ? sign + kept + 'e' + (Number(exponent) - fraction.length + digits.length - kept.length) : '0';
}
function isExact(text) {
  const value = Number(text);
  return Number.isFinite(value) && decimal(text) === decimal(JSON.stringify(value));
}
// Returns what JSON.stringify sends as exactly this number, or undefined if nothing does.
function exactNumber(text) {
  const value = Number(text);
  if (/^-?\d+$/.test(text) && !Number.isSafeInteger(value) && JSON.rawJSON) return JSON.rawJSON(String(BigInt(text)));
  return isExact(text) ? value : undefined;
}
async function api(route, data, method = data ? 'POST' : 'GET') {
  const response = await fetch(API + route, {
    method, headers: {'Content-Type': 'application/json'},
    body: data ? JSON.stringify(role ? {...data, role} : data) : undefined,
  });
  // An integer that a JavaScript number would round is kept as its digits, in a string.
  const result = JSON.parse(await response.text(), (key, value, context) =>
    typeof value === 'number' && context?.source && !isExact(context.source) ? context.source : value);
  if (!response.ok) throw Error(result.error || '通信に失敗しました');
  return result;
}

function modal(title, drawer = false) {
  const close = btn('閉じる', () => dialog.close(), 'icon', 'close');
  close.setAttribute('aria-label', '閉じる');
  const body = el('div', 'stack modal-body');
  document.body.append($('#notice'));
  dialog.className = drawer ? 'drawer' : '';
  const heading = el('h2', '', title);
  heading.id = 'dialog-title';
  dialog.replaceChildren(el('header', 'row between', heading, close), body);
  dialog.showModal();
  dialog.scrollTop = 0;
  return body;
}
function badge(status) {
  const tone = new Map([['確認済','mint'], ['承認済','mint'], ['差し戻し','red'], ['申請中','gold']]);
  return el('span', 'badge ' + (tone.get(status) || ''), status);
}
function display(f, value) {
  if (value == null || value === '') return '—';
  if (typeof value === 'boolean') return value ? 'はい' : 'いいえ';
  if (Array.isArray(value)) return value.join('、');
  if (f.type === 'currency' || (f.type === 'formula' && ['tax','total'].includes(f.key))) {
    // Group only the integer digits: toLocaleString() on the whole value rounds its decimals.
    const text = String(value);
    return '¥' + (text.includes('e+') ? value.toLocaleString('ja-JP') : text.replace(/\d+/, n => BigInt(n).toLocaleString('ja-JP')));
  }
  return String(value);
}

// type=email and type=url refuse or rewrite values that kumibase/models.py accepts, such as
// 経理@example.jp, and one such field would block saving all others. Use text inputs with
// patterns that refuse only what the server refuses too.
const ADDRESSES = {
  email: ['[^@]+@[^@]+[.][^@]+', '例　name@example.jp'],
  url: ['.*[Hh][Tt][Tt][Pp][Ss]?://.+', '例　https://example.jp/'],
};
const INEXACT = 'この数値は桁数が多く、正確に保存できません。桁数を減らして入力してください。';
const NOT_NUMBER = '数値を入力してください。使えるのは数字、マイナス記号、小数点、指数（e）です。桁区切りのカンマは使えません。';

// Controls normalise what they are given: a one-line input drops line breaks, a textarea
// rewrites CRLF, a multiple select reorders. So values() leaves out each stored value whose
// control was not changed, and the server keeps it as it is.
// changes() also leaves out untouched fields that have no stored value.
// Pass a record's own lookup_display as labels: the target listing may hold shortened text.
async function editor(spec, data = {}, draft, labels = {}) {
  const fields = el('div', 'fields'), readers = [];
  const targets = new Map();
  for (const f of spec.fields) {
    const stored = Object.hasOwn(data, f.key), v = stored ? data[f.key] : null;
    const numeric = ['currency','number'].includes(f.type), address = ADDRESSES[f.type];
    if (f.type === 'status') continue;
    if (f.type === 'formula') {
      fields.append(el('label', '', f.label + ' ・ 自動計算', el('output', '', v == null ? '保存時に計算' : display(f, v))));
      continue;
    }
    let control;
    if (f.type === 'lookup') {
      if (!targets.has(f.lookup_app)) targets.set(f.lookup_app, await api('apps/' + f.lookup_app + '/records'));
      const choices = targets.get(f.lookup_app).map(r => [r.id, (r.id === v && labels[f.key]) || r.data[f.lookup_field] || '#' + r.id]);
      control = select([['', '選択してください'], ...choices], v);
    } else if (f.type === 'multiselect') {
      control = select(f.options);
      control.multiple = true;
      for (const opt of control.options) opt.selected = (v || []).includes(opt.value);
    } else if (f.type === 'select') {
      control = select([['','選択してください'], ...f.options], v);
    } else if (f.type === 'checkbox') {
      control = input('', 'checkbox');
      control.checked = !!v;
    } else {
      const multiline = f.type === 'text' && /[\r\n]/.test(v ?? '');
      control = input('', multiline ? 'textarea' : numeric || address ? 'text' : f.type, v ?? '');
      if (address) {
        [control.pattern, control.title] = address;
        control.inputMode = f.type;
        control.autocapitalize = 'none';
      }
      if (numeric) {
        // Not type=number: its arrow keys, wheel and spinner round the value before it can be checked.
        // The decimal keypad of iOS, the only system with this property, has no minus key.
        if (!CSS.supports('-webkit-touch-callout', 'none')) control.inputMode = 'decimal';
        control.oninput = () => control.setCustomValidity('');
      }
    }
    control.required = f.required && f.type !== 'checkbox';
    const box = el('label', control.type === 'textarea' ? 'wide' : '', f.label + (f.required ? ' *' : ''), control);
    if (draft && Object.hasOwn(draft.field_confidence, f.key)) {
      // Scores are source markers, not probabilities, so never show them as percentages.
      const source = draft.field_confidence[f.key] === LLM_CONFIDENCE ? 'LLM候補' : 'ルール抽出';
      box.append(el('small', 'evidence', source + ' ・ 根拠: ' + draft.evidence_snippets[f.key]));
    }
    fields.append(box);
    const text = () => numeric ? halfWidth(control.value) : address ? control.value.trim() : control.value;
    const refuse = message => {
      control.setCustomValidity(message);
      control.reportValidity();
      throw Error(f.label + '：' + message);
    };
    const read = () => {
      if (control.multiple) return Array.from(control.selectedOptions, o => o.value);
      if (f.type === 'checkbox') return control.checked;
      // The browser's own check for required fields lets spaces through.
      if (numeric && control.value && (text() ? !NUMBER.test(text()) : f.required)) refuse(NOT_NUMBER);
      if (text() === '') return null;
      if (f.type === 'lookup') return Number(control.value);
      if (numeric) {
        const value = exactNumber(text());
        return value === undefined ? refuse(INEXACT) : value;
      }
      // A textarea reports every line break as LF. Restore the stored kind unless it was mixed.
      const breaks = new Set(control.type === 'textarea' && v ? v.match(/\r\n|\r|\n/g) : []);
      return breaks.size === 1 ? control.value.replaceAll('\n', [...breaks][0]) : text();
    };
    // Compares numbers by their digits: as JavaScript numbers, different ones can be equal.
    const state = () => {
      if (!numeric || text() === '') return JSON.stringify(read());
      return NUMBER.test(text()) ? decimal(text()) : JSON.stringify(text());
    };
    const initial = state();
    readers.push({key: f.key, stored, read, changed: () => state() !== initial});
  }
  const collect = keep => Object.fromEntries(readers.filter(keep).map(r => [r.key, r.read()]));
  return {fields, values: () => collect(r => !r.stored || r.changed()), changes: () => collect(r => r.changed())};
}

async function publicForm() {
  const route = 'public-forms/' + location.pathname.split('/').pop();
  const spec = await api(route);
  const edit = await editor(spec);
  const trap = input('Website');
  trap.name = 'website';
  trap.hidden = true;
  trap.autocomplete = 'off';
  $('#public').replaceChildren(el('h1', '', spec.name), el('p', '', '* は必須項目です。'),
    form('送信する', async () => {
      const receipt = await api(route, {data: edit.values(), honeypot: trap.value});
      $('#public').replaceChildren(el('h1', '', '送信を受け付けました'), el('p', '', '受付 ID　' + receipt.receipt_id));
    }, trap, edit.fields));
}

function persona(fn) {
  const control = select(workspace.roles, role);
  control.onchange = () => { role = control.value; fn?.(); };
  return el('label', 'persona row', icon('user'), '操作ロール', control);
}
function go(destination) {
  document.body.classList.remove('nav-open');
  if (location.hash.slice(1) === destination) return refresh();
  location.hash = destination;
}
const openApp = slug => go('app/' + slug);
function navigation(spec) {
  const summary = workspace.summary;
  const nav = (key, label, mark, count) => {
    const b = btn(label, () => go(key), key === page ? 'active' : '');
    b.prepend(mark);
    if (count != null) b.append(el('span', 'counter', String(count)));
    return b;
  };
  $('nav').replaceChildren(nav('', 'ホーム', icon('home')),
    nav('inbox', DRAFTS, icon('ai'), summary.pending_drafts),
    el('div', 'nav-title', 'アプリ一覧'),
    ...workspace.apps.map(({spec, count}) => nav('app/' + spec.slug, spec.name, appTile(spec.slug), count)),
    btn('アプリを作成', builder, 'dashed', 'add'));
  const menu = btn('メニュー', () => {
    const small = matchMedia('(max-width:940px)').matches;
    document.body.classList.toggle(small ? 'nav-open' : 'nav-closed');
  }, 'icon menu', 'menu');
  menu.setAttribute('aria-label', 'メニュー');
  $('#top').replaceChildren(menu, el('span', 'crumb', 'ワークスペース'), icon('next'),
    el('strong', '', spec?.name || (page === 'inbox' ? DRAFTS : 'ホーム')), persona());
  const foot = $('#foot');
  foot.replaceChildren(el('strong', 'connection', workspace.demo ? 'デモ環境' : 'ローカル環境'));
  if (workspace.demo) foot.append(btn('デモをリセット', async () => {
    if (!confirm('デモ内のすべての変更を消去し、サンプルを復元しますか？')) return;
    await api('demo/reset', {});
    go('');
  }, 'plain', 'reset'));
  if (workspace.hosted) foot.append(el('div','row',link('プライバシー','/kumibase/privacy'),
    link('利用条件','/kumibase/terms'), link('サポート','/kumibase/support')));
}

function heading(title, action) {
  return el('div', 'row between heading', el('h1', '', title), action);
}
function overview() {
  const summary = workspace.summary;
  const stats = [['apps','アプリ',summary.apps],['records','レコード',summary.records],
    ['approvals','承認待ち', summary.pending_approvals],['ai',DRAFTS,summary.pending_drafts]];
  const cards = workspace.apps.map(({spec, count, pending}) => {
    const card = btn('', () => openApp(spec.slug), 'card app');
    card.append(el('div','row',appTile(spec.slug),el('h3','',spec.name),icon('next')),
      el('div','row',el('strong','',String(count)), '件のレコード', pending ? el('span','badge gold', '承認待ち ' + pending) : null));
    return card;
  });
  view.replaceChildren(heading('ワークスペース', btn('アプリを作成', builder, 'primary', 'add')),
    el('div', 'stats', ...stats.map(([key,label,n]) =>
      el('div', 'card stat', tile(key), el('div','',label,el('b','',n.toLocaleString()))))),
    el('h2','section-title','アプリ一覧',el('small','',String(cards.length))),
    el('div','cards',...cards, btn('新しいアプリを作成', builder, 'dashed create', 'add')));
  if (cards.length) return recent();
}
async function recent() {
  const block = el('div','card recent');
  view.append(el('div', 'row between section-title', el('h2','','確認が必要な下書き'),
    btn('すべて見る', () => go('inbox'), 'plain', 'next')), block);
  const drafts = await api('drafts');
  if (!drafts.length) block.append(el('p','empty','確認待ちの下書きはありません。'));
  for (const d of drafts.slice(-3).reverse()) {
    const spec = findSpec(d.app_slug);
    const item = btn('', () => go('inbox'), 'task');
    item.append(tile('ai'), el('strong','', d.extracted_data.title || d.raw_text.slice(0,40)),
      el('span','muted',spec?.name || d.app_slug),el('span','badge violet','確認待ち'),icon('next'));
    block.append(item);
  }
}
function findSpec(slug) { return workspace.apps.find(a => a.spec.slug === slug)?.spec; }
async function refresh() {
  const turn = ++revision;
  const state = await api('workspace');
  if (turn !== revision) return;
  workspace = state;
  if (!state.roles.includes(role)) role = state.roles[0];
  page = location.hash.slice(1);
  const spec = page.startsWith('app/') && findSpec(page.slice(4));
  if (!spec && page !== 'inbox') page = '';
  navigation(spec);
  if (spec) await records(spec);
  else if (page === 'inbox') await inbox();
  else await overview();
}

function table(headers, rows) {
  const body = el('tbody');
  for (const {values, open} of rows) {
    const row = el('tr');
    values.forEach((v, i) => {
      const cell = el('td', '', v);
      cell.dataset.label = headers[i];
      row.append(cell);
    });
    if (open) {
      row.tabIndex = 0;
      row.onclick = open;
      row.onkeydown = event => { if (event.key === 'Enter') open(); };
    }
    body.append(row);
  }
  return el('div','table-wrap card',el('table','',
    el('thead','',el('tr','',...headers.map(h => el('th','',h)))), body));
}

async function records(spec) {
  const path = 'apps/' + spec.slug;
  const search = input('レコードを検索', 'search');
  const pills = el('div','row pills'), results = el('section');
  const exportCsv = (name, encoding) => link(name, API + path + '/export.csv?encoding=' + encoding);
  view.replaceChildren(heading(spec.name, btn('新規レコード', async () => {
    const body = modal('新規レコード');
    const edit = await editor(spec);
    body.append(form('登録する', async () => {
      const created = await api(path + '/records', {data: edit.values()});
      dialog.close();
      await refresh();
      await detail(spec, created.id);
    }, edit.fields));
  }, 'primary','add')),
  el('div','row tools',el('label','search',icon('search'),search),
    btn('外部フォーム管理', () => manageForms(spec), '', 'form'),
    el('div','row exports',icon('down'),'CSV', exportCsv('UTF-8 BOM','utf-8-sig'),exportCsv('Shift-JIS (CP932)','cp932'))),
  pills, results);
  const fields = spec.fields.filter(f => f.type !== 'status');
  const headers = [...(spec.workflow ? ['状態'] : []), ...fields.map(f => f.label)];
  const entries = await api(path + '/records');
  let status = '';
  function show() {
    const term = search.value.trim().toLocaleLowerCase();
    const rows = [];
    for (const record of entries) {
      if (status && status !== record.status) continue;
      const values = fields.map(f => display(f, record.lookup_display[f.key] ?? record.data[f.key]));
      if (term && ![...values, ...Object.values(record.data), record.status].some(v => String(v).toLocaleLowerCase().includes(term))) continue;
      if (spec.workflow) values.unshift(badge(record.status));
      rows.push({values, open: () => detail(spec, record.id).catch(e => notify(e.message,true))});
    }
    results.replaceChildren(rows.length ? table(headers, rows) : el('p','card empty','該当するレコードはありません。'),
      el('p','muted',rows.length + ' 件を表示'));
  }
  if (spec.workflow) {
    for (const option of ['', ...spec.workflow.statuses]) {
      const pill = btn(option || 'すべて', () => {
        status = option;
        for (const node of pills.children) node.classList.toggle('active', node === pill);
        show();
      }, option ? '' : 'active');
      pills.append(pill);
    }
  }
  search.oninput = show;
  show();
}

function manageForms(spec) {
  const body = modal('外部フォーム管理');
  const route = 'apps/' + spec.slug + '/public-forms';
  const url = input('発行済みの URL を貼り付け');
  const actions = el('div','row');
  const prefix = location.origin + (workspace.hosted && location.pathname.startsWith('/kumibase') ? '/kumibase' : '') + '/f/';
  function update() {
    actions.replaceChildren();
    if (!url.value.startsWith(prefix) || !/^[\w-]+$/.test(url.value.slice(prefix.length))) return;
    const token = url.value.slice(prefix.length);
    actions.append(link('開く ↗',url.value,true), btn('コピー', async () => {
      url.select();
      await navigator.clipboard.writeText(url.value);
      notify('リンクをコピーしました');
    }), btn('リンクを失効', async () => {
      await api(route + '/revoke', {token});
      url.value = '';
      update();
      notify('失効しました');
    }, 'danger'));
  }
  url.oninput = update;
  body.append(el('p','','外部から入力のみ受け付けます。リンクは発行時だけ表示されます。失効時には保存した URL を貼り付けてください。'),
    btn('リンクを発行', async () => {
      const result = await api(route, {});
      url.value = prefix + result.token;
      update();
    }, 'primary'), url, actions);
}

async function detail(spec, id, tab = 'コメント') {
  const body = modal(spec.name + '　#' + id, true);
  const path = 'apps/' + spec.slug + '/records/' + id;
  const {record, comments, audit, history_omitted: omitted} = await api(path);
  async function save(suffix, data, method) {
    await api(path + suffix, data, method);
    await refresh();
    await detail(spec, id);
  }
  if (spec.workflow) {
    const comment = input('コメント（差し戻し時は必須）');
    const actions = el('div','row');
    const names = new Map([['申請中','申請する'],['確認済','確認済にする'],['承認済','承認する'],['差し戻し','差し戻す']]);
    function transitions() {
      actions.replaceChildren();
      const edges = spec.workflow.transitions.filter(t => t.from_status === record.status);
      for (const edge of edges.filter(t => t.roles.includes(role))) {
        const target = edge.to_status;
        actions.append(btn(names.get(target) || target + ' に変更', async () => {
          if ((target === '差し戻し' || edge.require_comment) && !comment.value.trim()) {
            comment.focus();
            throw Error('コメントを入力してください');
          }
          await save('/transition', {to_status: target, comment: comment.value});
        }, target === '差し戻し' ? 'danger' : 'primary'));
      }
      comment.hidden = !actions.childElementCount;
      if (comment.hidden) actions.append(edges.length ? '現在のロールで可能な操作はありません。' : 'この申請は完了しました。');
    }
    transitions();
    body.append(el('section','workflow stack',el('div','row between',badge(record.status),persona(() => {
      transitions();
      $('#top select').value = role;
    })), comment, actions));
  }
  const edit = await editor(spec, record.data, undefined, record.lookup_display);
  const docs = el('div','row prints','A4');
  for (const [kind,label] of Object.entries({quote:'見積書',invoice:'請求書',approval:'稟議書',generic:'帳票印刷'})) {
    docs.append(link(label + ' ↗', API + path + '/document?kind=' + kind, true));
  }
  const tabs = el('div','row pills'), log = el('div','stack');
  function history(selected) {
    const discussion = selected === 'コメント';
    tabs.replaceChildren(...['コメント','監査ログ'].map(t => btn(t, () => history(t), t === selected ? 'active' : '')));
    log.replaceChildren();
    const older = discussion ? omitted.comments : omitted.audit;
    if (older) log.append(el('p', 'hint', '容量の都合により、古い' + selected + older.toLocaleString() + '件を省略しています。'));
    for (const item of discussion ? comments : audit) {
      const stamp = new Date(item.created_at).toLocaleString('ja-JP');
      const text = discussion ? item.body : [item.action, item.from_status, item.to_status, item.comment].filter(Boolean).join(' ・ ');
      log.append(el('article','entry',el('small','muted', item.actor + '　' + stamp),el('div','',text)));
    }
    if (discussion) {
      const message = input('コメントを入力', 'textarea');
      message.required = true;
      log.append(form('投稿する', () => save('/comments', {body: message.value}), message));
    }
  }
  history(tab);
  const changes = form('変更を保存', () => save('', {data: edit.changes()}, 'PATCH'), edit.fields);
  if (spec.workflow && LOCKED_STATUSES.includes(record.status)) {
    // The server rejects these edits too; keep the drawer read-only to match.
    for (const control of changes.elements) control.disabled = true;
    changes.onsubmit = event => event.preventDefault();
    const targets = spec.workflow.transitions.filter(t => t.from_status === record.status).map(t => t.to_status);
    const reason = targets.includes('差し戻し') ? LOCKED_RETURNABLE : targets.length ? LOCKED_STATUS : LOCKED_FINAL;
    changes.prepend(el('p', 'hint locked', record.status + reason));
  }
  body.append(changes, docs, tabs, log);
}

const templates = new Map([
  ['工事日報管理','現場名、作業日、担当者、作業人数、作業内容(textarea)'],
  ['備品貸出管理','備品名、利用者、貸出日、返却期限、返却済(checkbox)'],
  ['採用選考管理','応募職種、候補者、面接日、評価、担当者'],
]);
const sampleCSV = '\uFEFFレコード番号,作成者,件名,金額,納期,ステータス\n1,見本,店舗ロゴ制作,85000,2026/12/20,申請中\n2,見本,内覧会パネル,32000,2026/12/24,承認済';

async function encodeFile(file) {
  const bytes = new Uint8Array(await file.arrayBuffer());
  let raw = '';
  for (let i = 0; i < bytes.length; i += 8192) raw += String.fromCharCode(...bytes.subarray(i, i + 8192));
  return btoa(raw);
}
function builder() {
  document.body.classList.remove('nav-open');
  const body = modal('アプリを作成');
  const tabs = el('div','row pills'), controls = el('div','stack'), preview = el('div','stack');
  body.append(tabs, controls, preview);
  function switchMode(csv) {
    tabs.replaceChildren(btn('自然文から作成', () => switchMode(false), csv ? '' : 'active','ai'),
      btn('CSV / kintone から移行', () => switchMode(true), csv ? 'active' : '','records'));
    preview.replaceChildren();
    const text = input(csv ? 'CSV を貼り付け' : '例　案件管理に担当者、訪問日を追加 / Inventory with fields: warehouse', 'textarea');
    const file = input('', 'file');
    file.accept = '.csv';
    file.onchange = () => { text.value = ''; preview.replaceChildren(); };
    text.oninput = () => { file.value = ''; preview.replaceChildren(); };
    const chips = el('div','row chips');
    function fill(value) {
      text.value = value;
      text.oninput();
    }
    if (csv) {
      chips.append(btn('kintone サンプル CSV で試す', () => fill(sampleCSV)));
    } else {
      for (const [title, fields] of templates) chips.append(btn(title, () => fill(title + '　項目：' + fields)));
    }
    controls.replaceChildren(chips);
    if (workspace.hosted) controls.append(el('small','hint','共有デモでは合成データのみ使用してください。実ファイルの取り込みはローカル版で利用できます。'));
    else if (csv) controls.append(file);
    controls.append(text,
      btn('プレビュー', async () => {
        let spec, source;
        preview.replaceChildren();
        if (csv) {
          source = file.files.length ? {csv_base64: await encodeFile(file.files[0])} : {csv: text.value};
          const result = await api('csv/preview', source);
          spec = result.spec;
          const report = result.report;
          preview.append(el('p','hint',report.encoding + ' ・ ' + report.row_count + ' 行　除外列　' + (report.skipped_columns.join('、') || 'なし')),
            ...(report.warnings || []).map(w => el('small','hint',w)),
            table(spec.fields.map(f => f.label), result.sample.map(r => ({values: spec.fields.map(f => display(f, r[f.key]))}))));
        } else {
          spec = await api('compile', {prompt: text.value});
          const preset = text.value.split('　')[0];
          if (templates.has(preset)) spec.name = preset;
        }
        const name = input('アプリ名', 'text', spec.name);
        name.required = true;
        const base = spec.slug;
        let i = 2;
        while (findSpec(spec.slug)) spec.slug = base + '-' + i++;
        const fields = el('div','row chips', ...spec.fields.map(f => el('span','badge',f.label + ' ・ ' + f.type)));
        const flow = spec.workflow ? el('details', '', el('summary', '', '承認フロー ・ 初期状態「' + spec.workflow.initial_status + '」'),
          ...spec.workflow.transitions.map(t => el('p', 'muted', t.from_status + ' → ' + t.to_status + '　' + t.roles.join(' / '),
            t.require_comment || t.to_status === '差し戻し' ? '（コメント必須）' : ''))) : el('small', 'muted', '承認フローなし');
        preview.append(form(csv ? '移行して作成' : 'この内容で作成', async () => {
          spec.name = name.value;
          const created = csv ? await api('csv/import', {...source, name: spec.name, slug: spec.slug}) : await api('apps', {spec});
          dialog.close();
          go('app/' + created.slug);
        }, el('label','','アプリ名', name), fields, flow));
        preview.scrollIntoView({block:'nearest'});
      },'primary'));
  }
  switchMode(false);
}

async function inbox() {
  if (!workspace.apps.length) {
    view.replaceChildren(heading(DRAFTS,btn('アプリを作成',builder,'primary','add')),el('p','','まず登録先のアプリを作成してください。'));
    return;
  }
  const target = select(workspace.apps.map(({spec}) => [spec.slug,spec.name]), findSpec('deals')?.slug);
  const raw = input('メール、チャット、見積の原文を貼り付け', 'textarea');
  raw.required = true;
  const sample = btn('サンプルメールを試す', () => {
    raw.value = '件名：春の展示会チラシ制作\n顧客名：架空デザイン合同会社\nいつもお世話になっております。下記の内容でお見積りをお願いします。\n金額：18万円\n納期：2027年2月15日\n備考：A4両面、500部を希望します。';
  });
  const queue = el('div','stack');
  view.replaceChildren(heading('下書き承認トレイ'), el('section','card panel',
    el('p','hint','既定ではオフラインのルール抽出（「金額：」などのラベルや書式）で下書きを作成します。' +
      'オプションの LLM は運用者が設定した場合のみ使用します。登録前に必ず内容を確認してください。'),
    form('下書きを作成', async () => {
      await api('apps/' + target.value + '/intake', {raw_text: raw.value});
      await refresh();
    }, el('div','row between',el('label','','登録先アプリ',target),sample),raw)),
    el('h2','section-title','確認待ち'),queue);
  const drafts = await api('drafts');
  if (!drafts.length) queue.append(el('p','empty','すべて確認済みです。'));
  for (const draft of drafts.reverse()) {
    const spec = findSpec(draft.app_slug);
    if (!spec) continue;
    const edit = await editor(spec, draft.extracted_data, draft);
    const route = 'drafts/' + draft.id;
    const review = form('承認して本登録', async () => {
      await api(route + '/approve', {data: edit.values()});
      await refresh();
      notify('登録しました');
    }, el('div','row',appTile(spec.slug), el('h3','',spec.name),badge(draft.source_label)),
    el('details','',el('summary','','原文を確認'),el('p','raw',draft.raw_text)),
    ...draft.warnings.map(w => el('small','hint',w)),edit.fields);
    review.lastChild.prepend(btn('却下', async () => {
      await api(route + '/reject', {});
      await refresh();
    },'danger'));
    queue.append(el('article','card panel',review));
  }
}

if ($('#public')) {
  publicForm().catch(err => $('#public').textContent = err.message);
} else {
  $('#shade').onclick = () => document.body.classList.remove('nav-open');
  window.onhashchange = () => {
    clearTimeout(noticeTimer);
    const note = $('#notice');
    note.hidden = true;
    note.textContent = '';
    dialog.close();
    refresh().catch(err => notify(err.message, true));
  };
  window.onhashchange();
}
