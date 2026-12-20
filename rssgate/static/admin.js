/* RSSgate admin panel logic. */
const $ = id => document.getElementById(id);
const esc = s => (s || '').replace(/[&<>"]/g, c =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
// hrefs from feeds: http(s) only - a feed can carry javascript: links
const escUrl = s => /^https?:\/\//i.test(s || '') ? esc(s) : '#';

async function api(path, opts = {}) {
  const res = await fetch(path, { headers: { 'content-type': 'application/json' }, ...opts });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || res.statusText);
  return data;
}

// ------------------------------------------------------------------ feeds
let ALLCATS = [];
let ALLFEEDS = [];
// X always means HOME (never history-back); replace() so /admin never
// lingers in the back stack (edge-swipe ghost, v0.37.1 lineage).
document.getElementById('admin-close').addEventListener('click', e => {
  e.preventDefault();
  location.replace('/');
});

const chk = (root, sel, fb) => root.querySelector(sel) || { checked: !!fb };
const catChip = v => `<span class="chip user cat" data-name="${esc(v)}">${esc(v)} <b>×</b></span>`;

// Fallback counts and bot-check warnings are Auto's business: once the user
// picks a source by hand they're moot in admin (posts keep their card label)
const isAuto = f => (f.content_source || 'auto') === 'auto';
// Auto content-source state, in words (mirrors db.STREAK_LIMIT = 3)
function autoState(f) {
  if ((f.content_source || 'auto') !== 'auto') return null;
  const hhmm = t => t ? new Date(t).toLocaleString([], { hour: '2-digit',
    minute: '2-digit', month: 'short', day: 'numeric' }) : '';
  const n = f.challenge_streak || 0;
  if (n >= 3 && f.page_probe_at)
    return { level: 'skip', text: `Auto: using feed text \u2014 site shows a bot check (next page probe ${hhmm(f.page_probe_at)})` };
  if (n > 0)
    return { level: 'warn', text: `Auto: ${n} bot check${n === 1 ? '' : 's'} in a row (switches to feed text at 3)` };
  return null;
}
function applyFeedFilter() {
  const q = $('feed-q').value.trim().toLowerCase();
  $('feed-table').querySelectorAll('tbody tr[data-id]').forEach(tr => {
    tr.hidden = !!q && !tr.dataset.search.includes(q);
  });
}
$('feed-q').addEventListener('input', applyFeedFilter);
async function renderFeeds() {
  const feeds = await api('/api/feeds');
  ALLCATS = (await api('/api/categories')).map(c => c.name);
  ALLFEEDS = feeds;
  $('all-cats').innerHTML = ALLCATS.map(c => `<option>${esc(c)}</option>`).join('');
  const tbody = $('feed-table').querySelector('tbody');
  tbody.innerHTML = feeds.map(f => `
    <tr data-id="${f.id}" data-was-llm="${f.summarize === 0 ? 0 : 1}"
        data-search="${esc([f.custom_title, f.title, f.url, f.categories]
                            .filter(Boolean).join(' ').toLowerCase())}"
        class="${f.enabled ? '' : 'off'}">
      <td class="grip" data-act="grip" title="drag to reorder (the reader sees this order)">&#9776;</td>
      <td><span class="fname-cell" data-role="fname">
          <a href="${escUrl(f.url)}" target="_blank">${esc(f.custom_title || f.title || f.url)}</a>
          ${f.custom_title ? ' <b class="hint" title="renamed">(you)</b>' : ''}
          <button class="btn ghost sm" data-act="rename" title="rename feed">&#9998;</button>
        </span>
          <div class="hint">${esc(f.last_status || '')}</div>
          ${f.content_source && f.content_source !== 'auto'
            ? `<span class="src-pill">${f.content_source === 'feed' ? 'feed text only' : 'article page only'}</span>` : ''}
          ${f.excerpt_count && isAuto(f)
            ? `<span class="excerpt-pill" title="the article page couldn't be used, so these posts show the feed's own excerpt; pages are retried after 6h, 24h and 3 days">${f.excerpt_count} from feed excerpt${f.upgrade_pending ? ` \u00b7 ${f.upgrade_pending} awaiting page retry` : ''}</span>` : ''}
          ${autoState(f)
            ? `<span class="challenge-pill" title="the site answers automated requests with a bot check instead of the article">${esc(autoState(f).text)}</span>`
            : f.challenge_at && isAuto(f)
              ? `<span class="challenge-pill" title="the site has answered automated requests with a bot check before">browser-check site</span>` : ''}
          ${f.backoff_until && f.backoff_until > new Date().toISOString().slice(0, 19) + 'Z'
            ? `<span class="paused-pill" title="the site refused our requests (403/429); polling and digests for this feed wait until then">paused by site until ${esc(f.backoff_until.slice(11, 16))} UTC</span>`
            : ''}</td>
      <td class="cats">
        <div class="catchips" data-role="cats">${(f.categories || []).map(catChip).join('')}</div>
        <select data-role="catadd"><option value="">+ category…</option></select>

      </td>
      <td style="text-align:center; white-space:nowrap">
        <label style="display:inline; margin:0"><input type="checkbox" data-role="enabled" style="width:auto"
          ${f.enabled === 0 ? '' : 'checked'} title="Feed enabled (unchecked = skipped by polling & digests)"> On</label>
        ${f.hidden_count ? `<div class="auto-cat">${f.hidden_count} hidden</div>` : ''}
      </td>
      <td class="hint">${esc((f.last_fetched_at || '').replace('T', ' ').replace('Z', '')) || 'never'}</td>
      <td style="white-space:nowrap">
        <button class="btn ghost" data-act="cfg" title="LLM, ads, images, refresh, delete">&#9881;</button>
      </td>
    </tr>
`).join('');
  $('feed-q').hidden = feeds.length <= 8;   // filter earns its space
  applyFeedFilter();
  // (inline cfg rows replaced by the cog modal)

  tbody.querySelectorAll('tr[data-id]').forEach(tr => {
    const id = tr.dataset.id;
    const chips = tr.querySelector('[data-role=cats]');
    const dd = tr.querySelector('[data-role=catadd]');
    dd.innerHTML = '<option value="">+ category…</option>'
      + ALLCATS.map(c => `<option>${esc(c)}</option>`).join('')
      + '<option value="__new">✚ create new…</option>';
    async function saveCats() {          // chips ARE the state: autosave
      const cell = chips.closest('td');
      cell.classList.add('saving');
      try {
        await api(`/api/feeds/${id}`, { method: 'PUT', body: JSON.stringify({
          categories: [...chips.querySelectorAll('.chip')].map(c => c.dataset.name),
        }) });
        cell.classList.remove('saving'); cell.classList.add('saved');
        setTimeout(() => cell.classList.remove('saved'), 1200);
      } catch (e) {
        cell.classList.remove('saving'); cell.classList.add('save-fail');
        setTimeout(() => cell.classList.remove('save-fail'), 2500);
        alert('Category save failed: ' + e.message);
        renderFeeds();
      }
    }
    tr.querySelectorAll('input[type=checkbox][data-role]').forEach(box => {
      box.addEventListener('change', async () => {
        if (box.dataset.role !== 'enabled') return;
        const field = 'enabled';
        const was = false;
        const cell = box.closest('td');
        cell.classList.add('saving');
        try {
          await api(`/api/feeds/${id}`, { method: 'PUT',
            body: JSON.stringify({ [field]: box.checked }) });
          tr.classList.toggle('off', !box.checked);
          cell.classList.remove('saving'); cell.classList.add('saved');
          setTimeout(() => cell.classList.remove('saved'), 1200);
          if (field === 'summarize' && was !== box.checked)
            await maybeRedigest(id);
        } catch (e) {
          cell.classList.remove('saving'); cell.classList.add('save-fail');
          setTimeout(() => cell.classList.remove('save-fail'), 2500);
          alert('Save failed: ' + e.message); renderFeeds();
        }
      });
    });
    dd.addEventListener('change', async () => {
      let v = dd.value;
      if (!v) return;
      if (v === '__new') { v = (prompt('New category name:') || '').trim(); dd.value = ''; }
      if (!v) return;
      if ([...chips.querySelectorAll('.chip')].some(c =>
            c.dataset.name.toLowerCase() === v.toLowerCase())) return;
      chips.insertAdjacentHTML('beforeend', catChip(v));
      if (!ALLCATS.some(c => c.toLowerCase() === v.toLowerCase())) ALLCATS.push(v);
      await saveCats();
    });
    chips.addEventListener('click', async e => {
      if (e.target.closest('b')) { e.target.closest('.chip').remove(); await saveCats(); }
    });

    tr.querySelectorAll('button').forEach(btn => btn.addEventListener('click', async () => {
      if (btn.dataset.act === 'cfg') { openFeedCfg(id); return; }
      if (btn.dataset.act === 'rename') { startFeedRename(tr, id); return; }
      if (btn.dataset.act === 'del' && confirm('Delete this feed and its articles?'))
        await api(`/api/feeds/${id}`, { method: 'DELETE' });
      if (btn.dataset.act === 'refresh') {
        btn.textContent = '…';
        await api(`/api/feeds/${id}/refresh`, { method: 'POST' });
      }
      renderFeeds(); renderCategories();
    }));
  });
}

// ---- drag reorder: pointer events on the grip (mouse AND touch; HTML5
// draggable is mouse-only and untestable per-step). Rows re-order live in
// the DOM; the FULL id list posts once on drop (same full-list endpoint
// the ▲▼ buttons used). A 5px threshold keeps grip clicks inert and never
// fights the row's buttons.
let dragRow = null;
$('feed-table').querySelector('tbody').addEventListener('pointerdown', e => {
  const grip = e.target.closest('[data-act=grip]');
  if (!grip) return;
  const tr = grip.closest('tr[data-id]');
  if (!tr) return;
  e.preventDefault();                       // no text selection while dragging
  dragRow = { tr, y0: e.clientY, moved: false };
  tr.classList.add('drag-src');
  window.addEventListener('pointermove', dragMove);
  window.addEventListener('pointerup', dragEnd);
});
function dragMove(e) {
  if (!dragRow) return;
  if (!dragRow.moved && Math.abs(e.clientY - dragRow.y0) < 5) return;
  dragRow.moved = true;
  const tbody = $('feed-table').querySelector('tbody');
  const others = [...tbody.querySelectorAll('tr[data-id]')]
    .filter(r => r !== dragRow.tr);
  const ref = others.find(r => {
    const b = r.getBoundingClientRect();
    return e.clientY < b.top + b.height / 2;
  }) || null;
  if (tbody.children.length &&
      (dragRow.tr.parentElement !== tbody || dragRow.tr.nextElementSibling !== ref))
    tbody.insertBefore(dragRow.tr, ref);
}
async function dragEnd() {
  window.removeEventListener('pointermove', dragMove);
  window.removeEventListener('pointerup', dragEnd);
  if (!dragRow) return;
  const d = dragRow; dragRow = null;
  d.tr.classList.remove('drag-src');
  if (!d.moved) return;                     // a click on the grip is nothing
  const ids = [...$('feed-table').querySelectorAll('tr[data-id]')]
    .map(r => +r.dataset.id);
  try {
    await api('/api/feeds/reorder', { method: 'POST',
      body: JSON.stringify({ ids }) });
  } catch (e) { alert('Reorder failed: ' + e.message); }
  renderFeeds();
}

// ---- add feed: probe the URL, find a real feed if we can, ask before page mode
async function addFeed(url, type, cats) {
  await api('/api/feeds', { method: 'POST',
    body: JSON.stringify({ url, type, categories: cats, refresh: true }) });
  $('new-url').value = ''; $('new-cats').value = '';
  $('add-suggest').hidden = true;
  renderFeeds();
}

function suggestBox(html) {
  const box = $('add-suggest');
  box.innerHTML = html; box.hidden = false;
  return box;
}

$('add-feed-btn').addEventListener('click', async () => {
  const url = $('new-url').value.trim();
  if (!url) return;
  const cats = $('new-cats').value.split(',').map(s => s.trim()).filter(Boolean);
  const btn = $('add-feed-btn');
  const forced = $('new-type').value;   // explicit type skips the probe
  if (forced === 'feed' || forced === 'page') {
    btn.disabled = true; btn.textContent = 'adding\u2026';
    await addFeed(url, forced, cats);
    btn.disabled = false; btn.textContent = 'Add feed';
    return;
  }
  btn.disabled = true; btn.textContent = 'probing\u2026';
  try {
    const p = await api('/api/feeds/probe', { method: 'POST', body: JSON.stringify({ url }) });
    btn.disabled = false; btn.textContent = 'Add feed';
    if (p.type === 'feed') {
      suggestBox('<span>That URL is itself a feed \u2713 adding it.</span>');
      await addFeed(url, 'auto', cats); return;
    }
    if (p.type === 'error') throw new Error(p.error || 'could not fetch URL');
    if (p.candidates.length) {
      const box = suggestBox(`<span>No feed at that URL \u2014 but I found one nearby:</span>
        <select id="sugg">${p.candidates.map((c, i) =>
          `<option value="${i}">${esc(c.title || c.url)}</option>`).join('')}</select>
        <button class="btn" id="sugg-add">Add this feed</button>
        <button class="btn ghost" id="sugg-page">Add original URL as bare page</button>
        <button class="btn ghost" id="sugg-no">Cancel</button>`);
      box.querySelector('#sugg-add').onclick = () =>
        addFeed(p.candidates[+box.querySelector('#sugg').value].url, 'feed', cats);
      box.querySelector('#sugg-page').onclick = () => addFeed(url, 'page', cats);
      box.querySelector('#sugg-no').onclick = () => box.hidden = true;
      return;
    }
    const box = suggestBox(`<span>No feed found at <b>${esc(p.page_title || url)}</b>. We could add it as a
      <b>bare page</b> \u2014 the LLM discovers its articles each poll (slower, costs tokens).</span>
      <button class="btn" id="pg-add">Add as bare page</button>
      <button class="btn ghost" id="pg-no">Cancel</button>`);
    box.querySelector('#pg-add').onclick = () => addFeed(url, 'page', cats);
    box.querySelector('#pg-no').onclick = () => box.hidden = true;
  } catch (e) {
    btn.disabled = false; btn.textContent = 'Add feed';
    const box = suggestBox(`<span class="hint">Probe failed: ${esc(e.message)}</span>
      <button class="btn ghost" id="pg-add">Add as bare page anyway</button>
      <button class="btn ghost" id="pg-no">Cancel</button>`);
    box.querySelector('#pg-add').onclick = () => addFeed(url, 'page', cats);
    box.querySelector('#pg-no').onclick = () => box.hidden = true;
  }
});

// ------------------------------------------------------------------ categories
async function renderCategories() {
  const cats = await api('/api/categories');
  $('category-list').innerHTML = cats.length
    ? cats.map(c => `<li><span class="cname">${esc(c.name)}</span>
        <b class="hint">\u00d7${c.count}</b>
        <button class="btn ghost sm" title="rename everywhere"
          data-rename="${esc(c.name)}">&#9998;</button>
        <button title="remove from all feeds"
          data-name="${esc(c.name)}">\u00d7</button></li>`).join('')
    : '<li class="hint">no categories yet \u2014 assign some to feeds above</li>';
  $('category-list').querySelectorAll('button[data-name]').forEach(b =>
    b.addEventListener('click', async () => {
      await api('/api/categories/' + encodeURIComponent(b.dataset.name),
                { method: 'DELETE' });
      renderFeeds(); renderCategories();
    }));
  $('category-list').querySelectorAll('button[data-rename]').forEach(b =>
    b.addEventListener('click', e => startCatRename(e, b.dataset.rename)));
}

function startCatRename(e, old) {
  const li = e.target.closest('li');
  const q = old.replace(/"/g, '&quot;');
  li.innerHTML = `<input class="cat-edit" value="${q}" list="all-cats">
    <button class="btn sm" data-ok title="rename">&#10003;</button>
    <button class="btn ghost sm" data-cancel title="cancel">&#10005;</button>
    <span class="hint">Enter saves, Esc cancels \u2014 pick an existing name to merge</span>`;
  const inp = li.querySelector('input');
  inp.focus(); inp.select();
  const commit = async () => {
    const to = inp.value.trim().toLowerCase();
    if (to && to !== old)
      await api('/api/categories/rename',
                { method: 'POST', body: JSON.stringify({ from: old, to }) });
    renderCategories(); renderFeeds();
  };
  li.querySelector('[data-ok]').onclick = commit;
  li.querySelector('[data-cancel]').onclick = () => renderCategories();
  inp.onkeydown = ev => {
    if (ev.key === 'Enter') commit();
    if (ev.key === 'Escape') renderCategories();
  };
}



// ------------------------------------------------------------------ config
async function loadConfig() {
  const cfg = await api('/api/config');
  $('cfg-provider').value = cfg.llm.provider;
  $('cfg-base-url').value = cfg.llm.base_url || '';
  $('cfg-api-key').placeholder = cfg.llm.api_key_set ? '(unchanged)' : 'not set';
  const savedModel = cfg.llm.model || '';
  $('cfg-model-discover').value = cfg.llm.model_discover || '';
  $('cfg-extra-body').value = JSON.stringify(cfg.llm.extra_body ?? {}, null, 1);
  $('cfg-feed-min').value = cfg.polling.feed_interval_minutes;
  $('cfg-page-min').value = cfg.polling.page_interval_minutes;
  $('cfg-order').value = (cfg.ui && cfg.ui.order) || 'newest';
  const maint = cfg.maintenance || {};
  $('cfg-retention').value = String(maint.retention_months ?? 0);
  $('cfg-imgcap').value = maint.images_max_mb ?? 0;
  $('cfg-imgperpost').value = maint.images_per_post ?? 4;
  $('cfg-hidepend').checked = (cfg.ui || {}).hide_untranscribed !== false;
  // default OFF: the share sheet carries the raw image unless the reader
  // asked for the caption (targets that expect a picture-only share)
  $('cfg-share-title').checked = (cfg.ui || {}).share_title === true;
  $('cfg-readdelay').value = (cfg.ui || {}).read_delay ?? 5;
  $('cfg-sharewidth').value = (cfg.ui || {}).snapshot_width ?? 800;
  $('cfg-theme').value = (cfg.ui || {}).theme || 'auto';
  $('cfg-pulse').value = (cfg.ui || {}).pulse_minutes ?? 1;
  const fc = cfg.fetch || {};
  $('cfg-ua').value = fc.user_agent || '';
  $('cfg-hostgap').value = fc.per_host_interval ?? 3;
  $('cfg-backoff').value = fc.block_backoff_minutes ?? 60;
  $('cfg-streamwidth').value = (cfg.ui || {}).stream_width ?? 800;
  renderFailures();
  $('cfg-length').value = cfg.summarizer.length;
  $('cfg-max-chars').value = cfg.summarizer.max_input_chars;
  $('cfg-concurrency').value = cfg.summarizer.concurrency ?? 2;
  $('cfg-prompt').value = cfg.summarizer.system_prompt;
  const paintModels = (models, note = '') => {
    const available = Array.isArray(models) ? models : [];
    const names = available.slice();
    if (savedModel && !available.includes(savedModel)) names.unshift(savedModel);
    const sel = $('cfg-model');
    sel.innerHTML = [''].concat(names).map(x => {
      const stale = x && !available.includes(x);
      const label = x ? x + (stale ? ' (saved; unavailable)' : '') : 'auto';
      return `<option value="${esc(x)}"${x === savedModel ? ' selected' : ''}>${esc(label)}</option>`;
    }).join('');
    sel.value = savedModel;
    sel.title = note;
  };
  paintModels([]);
  try {
    const m = await api('/api/models');
    paintModels(m.models, m.error || '');
  } catch {
    paintModels([], 'model list unavailable');
  }
}

// Display & sharing widths: autosave (single-key ui patch)
function uiWidthSave(input, key, lo, hi) {
  input.addEventListener('change', async () => {
    const label = input.closest('label');
    const v = Math.max(lo, Math.min(hi, +input.value || (lo + hi) / 2));
    input.value = v;
    label.classList.add('cfg-saving');
    try {
      await api('/api/config', { method: 'PUT',
        body: JSON.stringify({ ui: { [key]: v } }) });
      label.classList.remove('cfg-saving');
      label.classList.add('cfg-ok');
      setTimeout(() => label.classList.remove('cfg-ok'), 1200);
    } catch (e) {
      label.classList.remove('cfg-saving');
      label.classList.add('cfg-bad');
      setTimeout(() => label.classList.remove('cfg-bad'), 2500);
      alert('Save failed: ' + e.message);
      loadConfig();
    }
  });
}
uiWidthSave($('cfg-sharewidth'), 'snapshot_width', 360, 1440);
uiWidthSave($('cfg-streamwidth'), 'stream_width', 480, 1600);
function cfgUiFlash(input, key, val) { putConfig(input, { ui: { [key]: val } }); }
function cfgFetchFlash(input, key, val) { putConfig(input, { fetch: { [key]: val } }); }
$('cfg-ua').addEventListener('change', e =>
  cfgFetchFlash(e.target, 'user_agent', e.target.value.trim()));
$('ua-mine-btn').addEventListener('click', () => {
  $('cfg-ua').value = navigator.userAgent;
  cfgFetchFlash($('cfg-ua'), 'user_agent', navigator.userAgent);
});
$('ua-default-btn').addEventListener('click', () => {
  $('cfg-ua').value = '';
  cfgFetchFlash($('cfg-ua'), 'user_agent', '');
});
$('cfg-hostgap').addEventListener('change', e => {
  const v = Math.max(0, Math.min(60, +e.target.value || 0));
  e.target.value = v; cfgFetchFlash(e.target, 'per_host_interval', v);
});
$('cfg-backoff').addEventListener('change', e => {
  const v = Math.max(1, Math.min(1440, Math.round(+e.target.value || 60)));
  e.target.value = v; cfgFetchFlash(e.target, 'block_backoff_minutes', v);
});
$('cfg-readdelay').addEventListener('change', e => {
  const v = Math.max(0, Math.min(60, Math.round(+e.target.value || 0)));
  e.target.value = v;
  cfgUiFlash(e.target, 'read_delay', v);
});
$('cfg-hidepend').addEventListener('change', async e => {
  const label = e.target.closest('label');
  label.classList.add('cfg-saving');
  try {
    await api('/api/config', { method: 'PUT', body: JSON.stringify({
      ui: { hide_untranscribed: e.target.checked } }) });
    label.classList.remove('cfg-saving'); label.classList.add('cfg-ok');
    setTimeout(() => label.classList.remove('cfg-ok'), 1200);
  } catch (err) {
    label.classList.remove('cfg-saving'); label.classList.add('cfg-bad');
    setTimeout(() => label.classList.remove('cfg-bad'), 2500);
    alert('Save failed: ' + err.message); loadConfig();
  }
});
(function () {                       // images-per-post autosave (maintenance key)
  const input = $('cfg-imgperpost');
  input.addEventListener('change', async () => {
    const label = input.closest('label');
    const v = Math.max(1, Math.min(8, +input.value || 4));
    input.value = v;
    label.classList.add('cfg-saving');
    try {
      await api('/api/config', { method: 'PUT',
        body: JSON.stringify({ maintenance: { images_per_post: v } }) });
      label.classList.remove('cfg-saving'); label.classList.add('cfg-ok');
      setTimeout(() => label.classList.remove('cfg-ok'), 1200);
    } catch (e) {
      label.classList.remove('cfg-saving'); label.classList.add('cfg-bad');
      setTimeout(() => label.classList.remove('cfg-bad'), 2500);
      alert('Save failed: ' + e.message); loadConfig();
    }
  });
})();

// ---- Status panel ---------------------------------------------------------
async function loadStatus() {
  const box = document.getElementById('status-grid');
  if (!box) return;
  try {
    const s = await api('/api/status');
    const hhmm = t => t ? new Date(t).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'}) : '';
    const q = s.llm_down_since ? `${s.pending} held`
      : s.processing ? `${s.processing} working` : (s.pending ? `${s.pending} queued` : 'idle');
    // ONE ordered list, split into two BALANCED rows automatically (4+4
    // today; an odd count puts the extra cell in the top row). When adding a
    // status item, add it here in reading order - never hand-build rows, or
    // they drift lopsided again (they were 5+3). test_status_rows_balanced.
    const cells = [
      ['RSSgate', `v${s.version}`],
      ['Uptime', s.uptime_min < 60 ? `${s.uptime_min}m` : `${Math.floor(s.uptime_min/60)}h ${s.uptime_min%60}m`],
      ['Feeds', `${s.feeds_enabled}/${s.feeds} enabled`],
      ['Queue', q],
      ['AI backend', s.llm_down_since ? `offline since ${hhmm(s.llm_down_since)}` : 'online', 'llm'],
      ['Digest errors', String(s.errors || 0)],
      ['Database', `${s.db_mb} MB`],
      ['Image cache', `${s.cache_mb} MB`],
    ];
    const half = Math.ceil(cells.length / 2);
    const cell = ([k, v, role]) =>
      `<div class="status-cell"${role ? ` data-role="${role}"` : ''}><b>${esc(v)}</b><span>${k}</span></div>`;
    box.innerHTML = cells.slice(0, half).map(cell).join('')
      + '<div class="grid-break"></div>' + cells.slice(half).map(cell).join('');
    $('status-note').textContent = s.llm_down_since
      ? `AI backend unreachable since ${hhmm(s.llm_down_since)}; posts are held, not failed. Next check ${hhmm(s.llm_next_try)}. (${s.llm_down_reason || ''})`
      : 'updated ' + new Date().toLocaleTimeString();
    box.classList.toggle('llm-down', !!s.llm_down_since);
  } catch { /* server busy; keep last */ }
}
// manual refreshes spin their glyph (same language as the viewer's refresh
// button) for at least 400ms so a fast LAN reply is still visibly "done"
async function withSpin(btn, work, dim) {
  btn.classList.add('spinning');
  if (dim) dim.classList.add('loading');
  const t0 = performance.now();
  try { await work(); }
  finally {
    const left = Math.max(0, 400 - (performance.now() - t0));
    setTimeout(() => {
      btn.classList.remove('spinning');
      if (dim) dim.classList.remove('loading');
    }, left);
  }
}
$('status-refresh').addEventListener('click', e =>
  withSpin(e.currentTarget, loadStatus, $('status-grid')));
setInterval(loadStatus, 30000);
loadStatus();
setTimeout(loadStatus, 2000);

// settings section nav: click = authoritative jump + instant active;
// observer only re-highlights on genuine user scrolling, and the bottom
// of the page always activates the last section (short pages can never
// scroll the last panels to the top band - clicked must look clicked).
(function () {
  const nav = document.querySelector('.sec-nav');
  if (!nav) return;
  const links = [...nav.querySelectorAll('a')];
  const map = new Map(links.map(a => [a.getAttribute('href').slice(1), a]));
  let lockUntil = 0;
  function setActive(id) {
    links.forEach(a => a.classList.toggle('active',
      a.getAttribute('href') === '#' + id));
  }
  links.forEach(a => a.addEventListener('click', e => {
    const id = a.getAttribute('href').slice(1);
    const sec = document.getElementById(id);
    if (!sec) return;
    e.preventDefault();
    lockUntil = Date.now() + 900;
    setActive(id);
    history.replaceState(null, '', '#' + id);
    sec.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }));
  // geometry spy: the section whose top you have passed lights up; the
  // bottom of the page always lights the last one. Visual only - never
  // moves the page.
  const secs = [...document.querySelectorAll('section.panel[id]')];
  let ticking = false;
  function spy() {
    ticking = false;
    if (Date.now() < lockUntil) return;
    if (innerHeight + scrollY >= document.documentElement.scrollHeight - 4) {
      setActive(secs[secs.length - 1].id);
      return;
    }
    let cur = secs[0];
    for (const s of secs)
      if (s.getBoundingClientRect().top <= 130) cur = s; else break;
    setActive(cur.id);
  }
  window.addEventListener('scroll', () => {
    if (!ticking) { ticking = true; requestAnimationFrame(spy); }
  }, { passive: true });
  window.addEventListener('resize', spy, { passive: true });
  spy();
})();

// ---- global settings autosave: ONE path for every config field ----------
// putConfig sends a single-field patch and flashes the field's label;
// autosave(id, toPatch) wires a field. toPatch returns the patch, undefined
// to skip, or throws an Error with a user-facing message.
async function putConfig(el, patch) {
  const label = el.closest('label') || el;
  label.classList.add('cfg-saving');
  try {
    await api('/api/config', { method: 'PUT', body: JSON.stringify(patch) });
    label.classList.remove('cfg-saving'); label.classList.add('cfg-ok');
    setTimeout(() => label.classList.remove('cfg-ok'), 1200);
    return true;
  } catch (err) {
    label.classList.remove('cfg-saving'); label.classList.add('cfg-bad');
    setTimeout(() => label.classList.remove('cfg-bad'), 2500);
    alert('Save failed: ' + err.message); loadConfig();
    return false;
  }
}
function autosave(id, toPatch) {
  const el = $(id);
  el.addEventListener('change', () => {
    let patch;
    try { patch = toPatch(el); }
    catch (err) { alert(err.message); loadConfig(); return; }
    if (patch !== undefined) putConfig(el, patch);
  });
}
const num = (el, lo, hi, dflt) => {
  const v = Math.max(lo, Math.min(hi, Math.round(+el.value || dflt)));
  el.value = v; return v;
};
// colour scheme: save, then repaint this page immediately so the choice is
// visible without a reload (the document attribute is normally server-rendered)
autosave('cfg-pulse', el => ({ ui: { pulse_minutes: num(el, 0, 120, 1) } }));
autosave('cfg-theme', el => ({ ui: { theme: el.value } }));
$('cfg-theme').addEventListener('change', e =>
  document.documentElement.dataset.theme = e.target.value === 'auto' ? '' : e.target.value);
autosave('cfg-share-title', el => ({ ui: { share_title: el.checked } }));
autosave('cfg-provider', el => ({ llm: { provider: el.value } }));
autosave('cfg-base-url', el => ({ llm: { base_url: el.value.trim() } }));
autosave('cfg-model', el => ({ llm: { model: el.value } }));
autosave('cfg-model-discover', el => ({ llm: { model_discover: el.value.trim() } }));
autosave('cfg-api-key', el => {
  const key = el.value.trim();
  if (!key) return undefined;                 // empty = keep the stored key
  el.value = ''; el.placeholder = '(unchanged)';
  return { llm: { api_key: key } };
});
autosave('cfg-extra-body', el => {
  const raw = el.value.trim() || '{}';
  try { return { llm: { extra_body: JSON.parse(raw) } }; }
  catch { throw new Error('Extra request body must be valid JSON'); }
});
autosave('cfg-feed-min', el => ({ polling: { feed_interval_minutes: num(el, 5, 10080, 30) } }));
autosave('cfg-page-min', el => ({ polling: { page_interval_minutes: num(el, 15, 10080, 180) } }));
autosave('cfg-order', el => ({ ui: { order: el.value } }));
autosave('cfg-retention', el => ({ maintenance: { retention_months: +el.value } }));
autosave('cfg-imgcap', el => ({ maintenance: { images_max_mb: num(el, 0, 1000000, 0) } }));
autosave('cfg-length', el => ({ summarizer: { length: el.value } }));
autosave('cfg-max-chars', el => ({ summarizer: { max_input_chars: num(el, 2000, 200000, 24000) } }));
autosave('cfg-concurrency', el => ({ summarizer: { concurrency: +el.value } }));
autosave('cfg-prompt', el => ({ summarizer: { system_prompt: el.value } }));

$('llm-test-btn').addEventListener('click', async () => {
  $('llm-test-result').textContent = 'testing…';
  try {
    const r = await api('/api/llm/test', { method: 'POST' });
    $('llm-test-result').textContent = `✓ ${r.model || '(model)'} replied: ${r.reply}`;
  } catch (e) { $('llm-test-result').textContent = '✗ ' + e.message; }
});

$('poll-now-btn').addEventListener('click', async () => {
  $('save-result').textContent = 'polling…';
  await api('/api/poll', { method: 'POST' });
  setTimeout(() => { renderFeeds(); }, 5000);
});

// ------------------------------------------------------------------ work queue
const WQ_ICON = { ready: '\u2713', error: '\u2717', processing: '\u25f3' };
function fmtSec(ms) { return ms >= 1000 ? (ms / 1000).toFixed(1) + 's' : ms + 'ms'; }
function ago(ts) {
  if (!ts) return '\u2013';
  const s = (Date.now() - new Date(ts).getTime()) / 1000;
  if (s < 90) return 'just now';
  if (s < 5400) return (s / 60 | 0) + ' min ago';
  return (s / 3600 | 0) + ' h ago';
}

async function renderWorkqueue() {
  const wq = await api('/api/workqueue');
  // server-built sentence: what runs, what waits, what a site paused, and
  // whether some feed has never produced a digested post at all
  $('wq-summary').textContent = wq.summary
    || `${wq.working} summarizing \u00b7 ${wq.queue_ahead} queued ahead`;
  // why each feed's posts are waiting, in plain words
  const now = new Date().toISOString().slice(0, 19) + 'Z';
  const hm = t => new Date(t).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
  const why = w => !w.enabled ? 'feed is turned off: these wait until you turn it on'
    : w.backoff_until && w.backoff_until > now ? `paused by the site until ${hm(w.backoff_until)}`
    : wq.llm_down_since ? 'AI backend offline: resumes on its own'
    : 'waiting their turn (no pause in effect)';
  $('wq-waiting').innerHTML = (wq.waiting || []).map(w =>
    `<li><b>${esc(w.feed_title)}</b> \u00b7 ${w.n} post${w.n === 1 ? '' : 's'}
       <span class="hint">\u2014 ${esc(why(w))}${w.oldest ? `, oldest from ${ago(w.oldest)}` : ''}</span></li>`
  ).join('') || '<li class="hint">nothing waiting</li>';
  $('wq-next').innerHTML = (wq.up_next || []).map(u =>
    `<li><a href="${escUrl(u.link)}" target="_blank" rel="noopener">${esc(u.title)}</a>
       <span class="hint">${esc(u.feed_title)}</span></li>`
  ).join('') || (wq.queue_ahead
    ? '<li class="hint">nothing can run right now (see the reasons on the left)</li>'
    : '<li class="hint">queue is empty</li>');
  $('wq-current').innerHTML = wq.current.length
    ? wq.current.map(c => `<div class="wq-item">\u23f3 <b>${esc(c.title)}</b>
        <span class="hint">${esc(c.feed_title)} \u00b7 running ${ago(c.started_at).replace(' ago', '')}</span></div>`).join('')
    : `<div class="hint">idle \u2014 nothing being summarized right now${
        wq.never_summarized ? ` \u00b7 ${wq.never_summarized} enabled feed${
            wq.never_summarized === 1 ? '' : 's'} still ${
            wq.never_summarized === 1 ? 'has' : 'have'} no digested posts`
          : ''}</div>`;
  $('wq-table').querySelector('tbody').innerHTML = wq.recent.map(r => `<tr>
      <td title="${r.status}">${WQ_ICON[r.status] || '?'}</td>
      <td>${esc(r.title)}</td><td class="hint">${esc(r.feed_title)}</td>
      <td class="hint">${ago(r.summarized_at)}</td>
      <td>${r.llm_ms ? fmtSec(r.llm_ms) : '\u2013'}</td>
      <td>${r.tokens_in + r.tokens_out ? (r.tokens_in + r.tokens_out).toLocaleString() : '\u2013'}</td>
    </tr>`).join('') ||
    '<tr><td colspan="6" class="hint">nothing processed yet</td></tr>';
}

// ------------------------------------------------------------------ usage
async function renderUsage() {
  const u = await api('/api/usage');
  const n = x => x.toLocaleString();
  $('usage-today').textContent = n(u.today);
  $('usage-month').textContent = n(u.month);
  $('usage-all').textContent = n(u.all_time);
}

async function renderLlmStats() {
  const s = await api('/api/llm/stats').catch(() => null);
  if (!s) return;
  const n = x => (x ?? 0).toLocaleString();
  $('st-queue').textContent = n(s.queue);
  $('st-peak').textContent = n(s.queue_peak);
  $('st-avg').textContent = s.avg_seconds ? s.avg_seconds + 's' : '–';
  $('st-range').textContent = s.avg_seconds ? `${s.min_seconds}s–${s.max_seconds}s` : '–';
  $('st-drain').textContent = s.queue ? (s.est_drain_minutes < 60
      ? s.est_drain_minutes.toFixed(0) + ' min' : (s.est_drain_minutes / 60).toFixed(1) + ' h')
    : 'clear';
  $('st-cache').textContent = n(s.cache_hits);
  $('st-calls').textContent = n(s.calls_today);
  $('st-errors').textContent = n(s.errors);
  $('st-last').textContent = 'last LLM call: ' + (s.last_call_ts || 'never');
}

// initial renders are async and change page height: re-apply a deep-link
// (#sec-*) once they land, or the jump targets a stale position
Promise.allSettled([renderFeeds(), renderCategories(), loadConfig(),
                    renderUsage(), renderLlmStats(), renderWorkqueue()])
  .then(() => {
    const t = location.hash && document.getElementById(location.hash.slice(1));
    if (t) t.scrollIntoView({ block: 'start' });
  });
setInterval(() => { renderUsage(); renderLlmStats(); }, 15000);
setInterval(renderWorkqueue, 5000);

// ------------------------------------------------------------------ maintenance
function fmtMaint(r) {
  if (!r || !r.ts) return 'never run';
  const bits = [];
  if (r.deleted_articles) bits.push(`${r.deleted_articles} articles deleted`);
  if (r.orphans_removed) bits.push(`${r.orphans_removed} orphan files (${r.orphans_freed_mb} MB)`);
  if (r.cache_trimmed) bits.push(`cache trimmed ${r.cache_trimmed} files (${r.cache_trimmed_mb} MB)`);
  bits.push(`cache now ${r.cache_mb} MB`);
  return `${r.ts.slice(0, 16).replace('T', ' ')} — ` + (r.ok ? bits.join(', ') : 'failed: ' + r.error);
}
(async () => {
  try {
    const r = await api('/api/maintenance');
    $('maint-result').textContent = fmtMaint(r.report);
  } catch { /* endpoint down */ }
})();
$('maint-run-btn').addEventListener('click', async () => {
  $('maint-result').textContent = 'running…';
  try {
    const r = await api('/api/maintenance/run', { method: 'POST' });
    $('maint-result').textContent = fmtMaint(r);
  } catch (e) { $('maint-result').textContent = '✗ ' + e.message; }
});

// ---- per-feed advanced config panel --------------------------------------
const DLEN = { default: 'Feed default', terse: 'Terse (one sentence, <=20 words)',
               normal: 'Normal (~150 words)', detailed: 'Detailed (300-500 words)' };
async function openFeedCfg(id) {
  const veil = $('cfg-modal'), body = $('cfg-modal-body');
  const feed = ALLFEEDS.find(f => String(f.id) === id) || {};
  $('cfg-modal-title').textContent =
    feed.custom_title || feed.title || feed.url || 'Feed settings';
  const cats = await api(`/api/feeds/${id}/categories`);
  const dlen = feed.digest_length || 'default';
  body.dataset.wasPrompt = feed.system_prompt || '';
  body.dataset.wasDlen = dlen; body.dataset.wasLlm =
    (feed.summarize === 0 ? '0' : '1');
  body.innerHTML = `
    <p class="hint"><span class="type-tag">${esc(feed.type || 'feed')}</span>
       ${feed.article_count || 0} posts \u00b7
       ${feed.ready_count || 0} digested \u00b7
       ${feed.unread || 0} unread${feed.excerpt_count && isAuto(feed) ?
        ` \u00b7 <b class="warn">${feed.excerpt_count} fell back to the feed's excerpt</b>` : ''}${feed.hidden_count ?
        ` \u00b7 <b>${feed.hidden_count} hidden by filters</b>` : ''}
       \u00b7 images:${esc(feed.images_mode || 'auto')}</p>
    <div class="cfg-grid">
      <label>Content source
        <select data-role="csrc">
          ${[['auto', 'Auto - article page, fall back to the feed\'s text'],
             ['feed', 'Feed text only - never fetch article pages'],
             ['page', 'Article page only - never fall back']].map(([v, t]) =>
            `<option value="${v}"${(feed.content_source || 'auto') === v ? ' selected' : ''}>${t}</option>`).join('')}
        </select>
        ${autoState(feed) ? `<b class="warn">${esc(autoState(feed).text)}</b><br>` : ''}
        <small>${feed.challenge_at && isAuto(feed)
          ? '<b class="warn">\u26a0 This site answers with a browser check (often Cloudflare \u201cJust a moment\u201d): article pages that the browser fallback can\'t get past are shown from the feed\u2019s text and retried later. If that keeps happening, \u201cFeed text only\u201d saves the attempts.</b>'
          : '(feed text only suits sites that block readers or feeds that already carry full articles; long feed text still gets an LLM digest)'}</small></label>
      <label class="snap-pick"><input type="checkbox" data-role="llm"
        ${feed.summarize === 0 ? '' : 'checked'} style="width:auto">
        Use LLM digest <small>(unchecked = show raw extracted text, zero tokens)</small></label>
      <label class="snap-pick"><input type="checkbox" data-role="spons"
        ${feed.hide_sponsored ? 'checked' : ''} style="width:auto">
        Hide sponsored posts <small>(checked = filtered before the LLM, zero
        tokens; already-ingested items move to hidden)</small></label>
      <label>Images
        <select data-role="imgmode" class="imgmode">
          ${['auto','hero','off'].map(m =>
            `<option${(feed.images_mode || 'auto') === m ? ' selected' : ''}>${m}</option>`).join('')}
        </select> <small>(auto = hero + gallery, hero = hero only, off = none)</small></label>
      <label>Digest length
        <select data-role="dlen">${Object.entries(DLEN).map(([v, t]) =>
          `<option value="${v}"${v === dlen ? ' selected' : ''}>${t}</option>`).join('')}</select>
      </label>
      <label class="snap-pick"><input type="checkbox" data-role="syncdel"
        ${feed.sync_deletes ? 'checked' : ''} style="width:auto">
        Prune entries that vanish from the source <small>(snapshot feeds:
        trending lists, breaking-news pages; never prunes on an empty/failed fetch)</small></label>
      <label>Max input chars <small>(0 = global cap; lower = faster, e.g. 6000)</small>
        <input type="number" min="0" step="1000" data-role="micap" value="${feed.max_input_chars || 0}" style="width:110px;margin-left:8px">
      </label>
      <label class="sp-label">Custom system prompt <small>(optional — replaces the
        global digest prompt for this feed only; <code>{length}</code> available)</small>
        <textarea data-role="sprompt" rows="4" spellcheck="false"
          placeholder="(empty = use the global prompt)">${esc(feed.system_prompt || '')}</textarea>
      </label>
      <div class="cat-allow">
        <h4>Post categories <small>checked = allowed; unchecked are hidden BEFORE the LLM (zero tokens). New categories arrive checked.</small></h4>
        ${cats.length ? cats.map(c => `<label class="cat-pick">
            <input type="checkbox" data-cat="${esc(c.name)}" ${c.allowed ? 'checked' : ''}>
            ${esc(c.name)} <small>${c.count} article${c.count === 1 ? '' : 's'}</small></label>`).join('')
          : '<span class="hint">no categories seen on this feed yet</span>'}
      </div>
    </div>
    <div class="row">
      <button class="btn" data-act="cfg-done">Done</button>
      <button class="btn ghost" data-act="cfg-refresh" title="fetch this feed now">&#x21bb; Refresh now</button>
      ${feed.backoff_level ? '<button class="btn ghost" data-act="cfg-unpause" title="clear the site-block pause and try again now">Resume now</button>' : ''}
      <button class="btn ghost danger" data-act="cfg-del">&#10005; Delete feed</button>
      <span class="cfg-status hint">changes save as you make them</span>
    </div>`;
  veil.hidden = false;
  const q = s => body.querySelector(s);
  // autosave: each control persists its OWN field on change (textarea on
  // blur), flashing its label like the Display panel. Settings that change
  // what a digest IS (prompt, length, LLM on/off) offer a re-process.
  const FIELD = {
    dlen:    () => ({ digest_length: q('[data-role=dlen]').value }),
    sprompt: () => ({ system_prompt: q('[data-role=sprompt]').value }),
    micap:   () => ({ max_input_chars: Math.max(0, +q('[data-role=micap]').value || 0) }),
    syncdel: () => ({ sync_deletes: q('[data-role=syncdel]').checked }),
    llm:     () => ({ summarize: q('[data-role=llm]').checked }),
    spons:   () => ({ hide_sponsored: q('[data-role=spons]').checked }),
    imgmode: () => ({ images_mode: q('[data-role=imgmode]').value }),
    csrc:    () => ({ content_source: q('[data-role=csrc]').value }),
    cat:     () => ({ category_block: [...body.querySelectorAll(
                 '.cat-pick input:not(:checked)')].map(i => i.dataset.cat) }),
  };
  // onchange PROPERTY, not addEventListener: #cfg-modal-body persists across
  // opens, so a listener per open re-PUT feed B's edits to every feed opened
  // before it (each closure kept its own id).
  body.onchange = async e => {
    const el = e.target;
    const role = el.dataset.role || (el.dataset.cat !== undefined ? 'cat' : '');
    if (!FIELD[role]) return;
    const label = el.closest('label') || el;
    const st = q('.cfg-status');
    label.classList.add('cfg-saving');
    try {
      await api(`/api/feeds/${id}`, { method: 'PUT',
                                      body: JSON.stringify(FIELD[role]()) });
      label.classList.remove('cfg-saving'); label.classList.add('cfg-ok');
      setTimeout(() => label.classList.remove('cfg-ok'), 1200);
      st.textContent = 'saved \u2713';
    } catch (err) {
      label.classList.remove('cfg-saving'); label.classList.add('cfg-bad');
      setTimeout(() => label.classList.remove('cfg-bad'), 2500);
      st.textContent = 'save failed: ' + err.message;
      return;
    }
    let redo = false;
    if (role === 'sprompt' && el.value !== body.dataset.wasPrompt) {
      body.dataset.wasPrompt = el.value; redo = true; }
    if (role === 'dlen' && el.value !== body.dataset.wasDlen) {
      body.dataset.wasDlen = el.value; redo = true; }
    if (role === 'llm' && (el.checked ? '1' : '0') !== body.dataset.wasLlm) {
      body.dataset.wasLlm = el.checked ? '1' : '0'; redo = true; }
    await renderFeeds();
    if (redo) await maybeRedigest(id);
  };
  q('[data-act=cfg-done]').addEventListener('click', () => { veil.hidden = true; });
  const up = q('[data-act=cfg-unpause]');
  if (up) up.addEventListener('click', async () => {
    await api(`/api/feeds/${id}`, { method: 'PUT',
                                    body: JSON.stringify({ unpause: true }) });
    up.remove(); q('.cfg-status').textContent = 'resumed \u2713';
    renderFeeds();
  });
  q('[data-act=cfg-refresh]').addEventListener('click', async () => {
    const st = q('.cfg-status');
    st.textContent = 'refreshing\u2026';
    try { await api(`/api/feeds/${id}/refresh`, { method: 'POST' });
          st.textContent = 'refresh requested \u2713'; renderFeeds(); }
    catch (e) { st.textContent = 'refresh failed: ' + e.message; }
  });
  q('[data-act=cfg-del]').addEventListener('click', async () => {
    if (!confirm('Delete this feed and its articles?')) return;
    await api(`/api/feeds/${id}`, { method: 'DELETE' });
    veil.hidden = true; renderFeeds();
  });
}
document.addEventListener('DOMContentLoaded', () => {
  const veil = $('cfg-modal');
  veil.addEventListener('click', e => {
    if (e.target.id === 'cfg-modal') veil.hidden = true;
  });
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') veil.hidden = true;
  });
});
function renderFeedsKeepingOpen() { return renderFeeds(); }

// ---- re-process confirmation ----------------------------------------------
function maybeRedigest(id) {
  const f = ALLFEEDS.find(x => String(x.id) === String(id));
  const n = (f && f.ready_count) || 0;
  if (!n) return Promise.resolve(false);          // nothing to redo, stay quiet
  return confirmRedigest(id, f.title || f.url, n);
}
function confirmRedigest(id, title, n) {
  return new Promise(resolve => {
    const veil = $('rd-modal');
    $('rd-text').innerHTML = `Re-process <b>${esc(title)}</b>? Its
      <b>${n}</b> stored digest${n === 1 ? '' : 's'} will be regenerated with the
      new settings (LLM tokens will be used for LLM feeds).`;
    veil.hidden = false;
    const done = async (yes) => {
      veil.hidden = true;
      $('rd-yes').onclick = $('rd-no').onclick = null;
      if (yes) {
        const r = await api(`/api/feeds/${id}/redigest`, { method: 'POST' });
        toast(`re-queued ${r.requeued} article${r.requeued === 1 ? '' : 's'} \u2192 queue`);
      }
      resolve(yes);
    };
    $('rd-yes').onclick = () => done(true);
    $('rd-no').onclick = () => done(false);
  });
}

function toast(msg) {
  let t = document.getElementById('toast');
  if (!t) {
    t = document.createElement('div');
    t.id = 'toast';
    document.body.appendChild(t);
  }
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toast._h);
  toast._h = setTimeout(() => t.classList.remove('show'), 3200);
}

// ---- inline feed rename ---------------------------------------------------
function startFeedRename(tr, id) {
  const cell = tr.querySelector('[data-role=fname]');
  const f = ALLFEEDS.find(x => String(x.id) === String(id)) || {};
  const cur = f.custom_title || f.title || f.url;
  const q = esc(cur);
  cell.innerHTML = `<input class="feed-rename" value="${q}" size="28">
    <button class="btn sm" data-ok title="save">&#10003;</button>
    <button class="btn ghost sm" data-cancel title="cancel">&#10005;</button>
    ${f.custom_title ? '<button class="btn ghost sm" data-revert title="back to feed name">revert</button>' : ''}`;
  const inp = cell.querySelector('input');
  inp.focus(); inp.select();
  const commit = async (val) => {
    await api(`/api/feeds/${id}`, { method: 'PUT',
      body: JSON.stringify({ custom_title: val }) });
    renderFeeds();
  };
  cell.querySelector('[data-ok]').onclick = () => commit(inp.value.trim());
  cell.querySelector('[data-cancel]').onclick = () => renderFeeds();
  const rv = cell.querySelector('[data-revert]');
  if (rv) rv.onclick = () => commit('');
  inp.onkeydown = ev => {
    if (ev.key === 'Enter') commit(inp.value.trim());
    if (ev.key === 'Escape') renderFeeds();
  };
}

// ---- transcription failures -----------------------------------------------
async function renderFailures() {
  const rows = await api('/api/feed-errors?limit=30');
  $('failure-list').innerHTML = rows.length
    ? rows.map(r => `<li><b class="hint">${esc(r.feed_title)}</b>
        <a href="${escUrl(r.link)}" target="_blank">${esc(r.title || r.link)}</a>
        <span class="att" title="transcription attempts">\u00d7${r.attempts}</span>
        ${r.error_msg ? `<code>${esc(r.error_msg)}</code>` : '<span class="hint">(reason not stored - enable troubleshooting)</span>'}
        <button class="btn ghost sm" data-retry="${r.id}" title="try again (resets attempts)">\u21bb retry</button>
        <button class="btn ghost sm" data-drop="${r.id}" title="hide for good">drop</button></li>`).join('')
    : '<li class="hint">no failed articles \u2713</li>';
  $('failure-list').querySelectorAll('[data-retry]').forEach(b =>
    b.addEventListener('click', async () => {
      await api(`/api/articles/${b.dataset.retry}/retry`, { method: 'POST' });
      renderFailures();
    }));
  $('failure-list').querySelectorAll('[data-drop]').forEach(b =>
    b.addEventListener('click', async () => {
      await api(`/api/articles/${b.dataset.drop}/drop`, { method: 'POST' });
      renderFailures();
    }));
}
$('fail-refresh').addEventListener('click', e =>
  withSpin(e.currentTarget, renderFailures, $('failure-list')));
$('fail-retry-btn').addEventListener('click', async () => {
  const r = await (await fetch('/api/articles/retry-failed',
    { method: 'POST' })).json();
  $('fail-retry-result').textContent =
    `${r.requeued} post${r.requeued === 1 ? '' : 's'} back in the queue`;
  renderFailures();
});
$('fail-clear-btn').addEventListener('click', async () => {
  if (!confirm('Delete ALL failed posts? Their cached images go too.'))
    return;
  const r = await (await fetch('/api/articles/clear-failed',
    { method: 'POST' })).json();
  $('fail-clear-result').textContent =
    `cleared ${r.deleted} post` + (r.deleted === 1 ? '' : 's')
    + `, released ${r.images_released} image`
    + (r.images_released === 1 ? '' : 's');
  renderFailures();
  if (window.refreshPips) window.refreshPips();
});
