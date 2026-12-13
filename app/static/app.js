const $ = (selector) => document.querySelector(selector);
const $$ = (selector) => Array.from(document.querySelectorAll(selector));

const state = {
  items: [],
  total: 0,
  idx: -1,
  filter: 'new',
  sort: 'added',
  q: '',
  boot: null,
  draft: {},
  playing: false,
  artistPage: 0,
  artistQ: '',
  artistOnly: 'all',
  artistData: null,
  lastRunning: '',
};

const FILTER_LABEL = {
  new: 'new videos',
  added: 'added videos',
  owned: 'videos you already have',
  hidden: 'hidden videos',
  all: 'videos',
};

/* ------------------------------------------------------------------ utils */

async function api(path, options = {}) {
  const response = await fetch(path, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!response.ok) {
    let detail = response.statusText;
    try { detail = (await response.json()).detail || detail; } catch (e) {}
    throw new Error(detail);
  }
  return response.json();
}

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text !== undefined) node.textContent = text;
  return node;
}

function esc(value) {
  return String(value ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

let toastTimer;
function toast(message, isError = false) {
  const node = $('#toast');
  node.textContent = message;
  node.className = 'on' + (isError ? ' err' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { node.className = ''; }, isError ? 6000 : 2600);
}

function fmtDuration(seconds) {
  if (!seconds) return '';
  const s = Math.round(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const sec = String(s % 60).padStart(2, '0');
  return h ? `${h}:${String(m).padStart(2, '0')}:${sec}` : `${m}:${sec}`;
}

function relTime(iso) {
  if (!iso) return '';
  const then = new Date(iso).getTime();
  if (!then) return '';
  const diff = (Date.now() - then) / 1000;
  if (diff < 90) return 'just now';
  if (diff < 3600) return `${Math.round(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)}h ago`;
  if (diff < 86400 * 14) return `${Math.round(diff / 86400)}d ago`;
  return fmtDate(iso);
}

function fmtDate(iso) {
  if (!iso) return '';
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}

/* --------------------------------------------------------------- bootstrap */

async function loadBoot() {
  state.boot = await api('/api/bootstrap');
  state.draft = { ...state.boot.settings };
  const stats = state.boot.stats;
  const metube = state.boot.settings.metube_url;
  const metubeLink = $('#meTube');
  if (metube) {
    metubeLink.href = metube;
    metubeLink.style.display = '';
  } else {
    metubeLink.style.display = 'none';
  }
  $('#summary').textContent =
    `${stats.new} new · ${stats.artists} artists · ${stats.channels} channels`;
}

function summaryForEmpty() {
  const stats = state.boot?.stats || {};
  if (!stats.artists) {
    return ['No artists indexed yet', 'The first library scan is running. This page will fill in on its own.'];
  }
  if (!stats.channels) {
    return ['Finding artist channels', `${stats.artists} artists in the library, ${stats.artists_unresolved} still to look up. This happens in batches of a few dozen every 10 minutes.`];
  }
  return ['Nothing here yet', 'Run “Sync now” to look for new uploads, or wait for the scheduled poll.'];
}

/* -------------------------------------------------------------------- list */

async function loadItems() {
  const params = new URLSearchParams({
    state: state.filter, sort: state.sort, q: state.q, limit: '500',
  });
  const data = await api(`/api/items?${params}`);
  state.items = data.items;
  state.total = data.total;
  state.idx = data.items.length ? 0 : -1;
  state.playing = false;
  renderList();
  renderPlayer();
}

function renderList() {
  const list = $('#list');
  list.replaceChildren();

  $('#count').textContent = state.total
    ? `${state.total.toLocaleString()} ${FILTER_LABEL[state.filter]}` +
      (state.items.length < state.total ? ` · showing first ${state.items.length}` : '')
    : '';
  $('#bulkBtn').style.display =
    state.filter === 'new' && state.items.length > 1 ? '' : 'none';

  if (!state.items.length) {
    const [title, text] = summaryForEmpty();
    const box = el('div', 'empty');
    box.append(el('b', '', title), document.createTextNode(text));
    list.append(box);
    return;
  }

  state.items.forEach((item, index) => {
    const row = el('article', 'item' + (index === state.idx ? ' active' : ''));
    row.dataset.idx = index;

    const thumb = el('div', 'thumb');
    const img = el('img');
    img.loading = 'lazy';
    img.src = item.thumb;
    img.alt = '';
    thumb.append(img);
    if (item.duration) thumb.append(el('span', 'dur', fmtDuration(item.duration)));

    const meta = el('div', 'meta');
    meta.append(el('div', 't', item.title || item.video_id));
    meta.append(el('div', 'sub', item.artist || item.channel || 'Unknown artist'));
    const when = item.discovered_at
      ? `added ${relTime(item.discovered_at)}`
      : '';
    meta.append(el('div', 'sub dim', when));
    if (item.state !== 'new') {
      const labels = { owned: 'IN LIBRARY', added: 'ADDED', filtered: 'FILTERED', dismissed: 'HIDDEN' };
      meta.append(el('span', `badge ${item.state}`, labels[item.state] || item.state));
    }

    const actions = el('div', 'rowactions');
    if (item.state === 'new') {
      const add = el('button', 'iconbtn add', '+');
      add.title = 'Add to YouTube playlist';
      add.onclick = (event) => { event.stopPropagation(); addItem(item.video_id); };
      const del = el('button', 'iconbtn del', '×');
      del.title = 'Not interested';
      del.onclick = (event) => { event.stopPropagation(); dismissItem(item.video_id); };
      actions.append(add, del);
    } else if (item.state === 'dismissed' || item.state === 'filtered') {
      const undo = el('button', 'iconbtn', '↺');
      undo.title = 'Restore';
      undo.onclick = (event) => { event.stopPropagation(); restoreItem(item.video_id); };
      actions.append(undo);
    }

    row.append(thumb, meta, actions);
    row.onclick = () => selectItem(index);
    list.append(row);
  });

  const active = list.querySelector('.item.active');
  if (active) active.scrollIntoView({ block: 'nearest' });
}

function renderPlayer() {
  const item = state.items[state.idx];
  const wrap = $('#playerwrap');
  const addBtn = $('#pAdd');
  const dismissBtn = $('#pDismiss');
  const open = $('#pOpen');
  const note = $('#pnote');

  if (!item) {
    wrap.innerHTML = '<div class="placeholder"><span><b>Nothing playing yet</b>Pick a video from the playlist, or run a sync.</span></div>';
    $('#ptitle').textContent = 'Playlist Scout';
    $('#pmeta').textContent = 'New music videos from the artists in your library';
    addBtn.disabled = true;
    dismissBtn.disabled = true;
    open.style.display = 'none';
    note.textContent = '';
    return;
  }

  if (state.playing) {
    if (wrap.dataset.current !== item.video_id) {
      wrap.dataset.current = item.video_id;
      wrap.innerHTML = `<iframe src="https://www.youtube-nocookie.com/embed/${encodeURIComponent(item.video_id)}?autoplay=1&rel=0" allow="autoplay; encrypted-media; picture-in-picture" allowfullscreen></iframe>`;
    }
  } else {
    wrap.dataset.current = '';
    const box = el('div', 'placeholder');
    const inner = el('span');
    inner.append(el('b', '', 'Ready when you are'));
    inner.append(document.createTextNode('Click a video in the list, or press j, to start playing.'));
    box.append(inner);
    wrap.replaceChildren(box);
  }

  $('#ptitle').textContent = item.title || item.video_id;
  const bits = [];
  if (item.artist) bits.push(item.artist);
  if (item.published_at) bits.push(`published ${fmtDate(item.published_at)}`);
  if (item.duration) bits.push(fmtDuration(item.duration));
  bits.push(`${state.idx + 1} of ${state.items.length}`);
  $('#pmeta').textContent = bits.join('  ·  ');

  addBtn.disabled = item.state !== 'new';
  addBtn.textContent = item.state === 'added' ? 'Added ✓'
    : item.state === 'owned' ? 'Already in library'
    : 'Add to YouTube playlist';
  dismissBtn.disabled = !['new', 'added'].includes(item.state);
  open.style.display = '';
  open.href = `https://www.youtube.com/watch?v=${item.video_id}`;

  note.className = 'pnote';
  if (item.owned_path) {
    note.className = 'pnote';
    note.textContent = item.owned_path;
  } else if (item.note) {
    note.textContent = item.note;
    if (item.state === 'filtered') note.className = 'pnote warn';
  } else {
    note.textContent = '';
  }
}

function selectItem(index, play = true) {
  if (index < 0 || index >= state.items.length) return;
  state.idx = index;
  state.playing = play;
  $$('.item').forEach((node) => {
    node.classList.toggle('active', Number(node.dataset.idx) === index);
  });
  renderPlayer();
  const active = document.querySelector('.item.active');
  if (active) active.scrollIntoView({ block: 'nearest' });
  if (play && window.innerWidth <= 1050) {
    const player = document.querySelector('.playerwrap');
    const top = player.getBoundingClientRect().top;
    if (top < 0) player.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
}

/* ----------------------------------------------------------------- actions */

async function addItem(videoId) {
  const item = state.items.find((entry) => entry.video_id === videoId);
  try {
    await api(`/api/items/${videoId}/add`, { method: 'POST' });
    toast(`Added${item ? ` “${item.title.slice(0, 40)}”` : ''} to your playlist`);
    advanceAfter(videoId);
  } catch (error) {
    toast(error.message, true);
  }
}

async function dismissItem(videoId) {
  try {
    await api(`/api/items/${videoId}/dismiss`, { method: 'POST' });
    advanceAfter(videoId);
  } catch (error) {
    toast(error.message, true);
  }
}

async function restoreItem(videoId) {
  try {
    await api(`/api/items/${videoId}/restore`, { method: 'POST' });
    advanceAfter(videoId);
  } catch (error) {
    toast(error.message, true);
  }
}

async function advanceAfter(videoId) {
  const index = state.items.findIndex((entry) => entry.video_id === videoId);
  if (index === -1) return loadItems();
  if (state.filter === 'new' || state.filter === 'added') {
    state.items.splice(index, 1);
    state.total = Math.max(0, state.total - 1);
    state.idx = Math.min(index, state.items.length - 1);
    state.playing = state.idx >= 0;
    if (state.idx >= 0) {
      renderList();
      renderPlayer();
    } else {
      await loadItems();
    }
    loadBoot().catch(() => {});
  } else {
    await loadItems();
  }
}

async function bulkAdd() {
  const ids = state.items.filter((item) => item.state === 'new').slice(0, 20)
    .map((item) => item.video_id);
  if (!ids.length) return;
  if (!confirm(`Add ${ids.length} videos to your YouTube playlist?`)) return;
  try {
    const result = await api('/api/items/bulk_add', {
      method: 'POST', body: JSON.stringify({ video_ids: ids }),
    });
    toast(`Added ${result.added}, failed ${result.failed}${result.errors.length ? ' — ' + result.errors[0] : ''}`,
      result.failed > 0);
    await loadItems();
    await loadBoot();
  } catch (error) {
    toast(error.message, true);
  }
}

/* ------------------------------------------------------------------- jobs */

async function pollJobs() {
  try {
    const data = await api('/api/jobs');
    const running = data.jobs.filter((job) => job.state === 'running');
    const bar = $('#jobbar');
    if (running.length) {
      const job = running[0];
      const pct = job.total ? Math.round((job.done / job.total) * 100) : 0;
      bar.className = 'jobbar on';
      $('#joblabel').textContent =
        `${state.boot?.labels?.[job.name] || job.name}${job.message ? ' — ' + job.message : ''}`;
      $('#jobfill').style.width = `${pct}%`;
      $('#jobpct').textContent = job.total ? `${job.done}/${job.total}` : '';
    } else {
      bar.className = 'jobbar';
    }
    const signature = running.map((job) => job.name).sort().join(',');
    if (state.lastRunning && !signature) {
      await loadItems();
      await loadBoot();
    }
    state.lastRunning = signature;
  } catch (error) {}
  setTimeout(pollJobs, 2500);
}

async function runJob(name) {
  try {
    await api(`/api/jobs/${name}`, { method: 'POST' });
    toast('Started');
  } catch (error) {
    toast(error.message, true);
  }
}

/* --------------------------------------------------------------- settings */

const TABS = ['general', 'youtube', 'filters', 'artists'];
let currentTab = 'general';

function openSettings(tab = 'general') {
  $('#modal').classList.add('on');
  switchTab(tab);
}

function closeSettings() {
  $('#modal').classList.remove('on');
}

function switchTab(tab) {
  currentTab = tab;
  $$('#tabs button').forEach((button) => {
    button.classList.toggle('active', button.dataset.tab === tab);
  });
  $('#saveBtn').style.display = tab === 'artists' ? 'none' : '';
  if (tab === 'artists') loadArtists();
  else renderForm(tab);
}

function field(key, label, help, options = {}) {
  const value = state.draft[key] ?? '';
  const type = options.type || 'text';
  const secretSaved = value === '***';
  const shown = secretSaved && type === 'password' ? '' : value;
  const attrs = [
    `data-key="${key}"`,
    `type="${type}"`,
    options.min !== undefined ? `min="${options.min}"` : '',
    options.step !== undefined ? `step="${options.step}"` : '',
  ].join(' ');
  const helpText = help ? `<div class="help">${help}</div>` : '';
  return `<div class="field">
    <label>${esc(label)}</label>
    <input ${attrs} value="${esc(shown)}"
      placeholder="${esc(secretSaved ? 'saved — leave empty to keep' : (options.placeholder || ''))}">
    ${helpText}
  </div>`;
}

function renderForm(tab) {
  const stats = state.boot?.stats || {};
  const body = $('#modalBody');

  if (tab === 'general') {
    body.innerHTML = `
      <div class="grid2">
        ${field('metube_url', 'MeTube URL', 'Only used for a convenience link. Optional.')}
        ${field('poll_interval_hours', 'Check channels every (hours)', 'How often RSS feeds are polled for new uploads.', { type: 'number', min: 1 })}
      </div>
      <div class="grid2">
        ${field('playlist_sync_hours', 'Sync YouTube playlists every (hours)', 'Used to detect what you already own.', { type: 'number', min: 1 })}
        ${field('library_scan_hours', 'Rescan music library every (hours)', 'Picks up newly added artists.', { type: 'number', min: 1 })}
      </div>
      <div class="grid2">
        ${field('resolve_batch', 'Artists resolved per batch', 'Channel lookups run in small batches to stay polite.', { type: 'number', min: 1 })}
      </div>
      <div class="field">
        <label>Indexed folders</label>
        <div class="help">
          Music: <code>${esc(state.boot?.paths?.music || '')}</code><br>
          Videos: <code>${esc(state.boot?.paths?.videos || '')}</code><br>
          ${stats.local_files || 0} local video files indexed, ${stats.artists || 0} artists.
        </div>
      </div>
      <div class="field">
        <label>Maintenance</label>
        <div style="display:flex;gap:8px;flex-wrap:wrap">
          <button class="btn small" data-job="sync_all">Full sync</button>
          <button class="btn small" data-job="scan_library">Rescan library</button>
          <button class="btn small" data-job="scan_videos">Reindex video folder</button>
          <button class="btn small" data-job="sync_playlists">Sync playlists</button>
          <button class="btn small" data-job="poll_feeds">Poll channels</button>
          <button class="btn small" data-job="resolve_channels">Resolve channels</button>
        </div>
        <div class="help">Jobs also run automatically on the schedule above.</div>
      </div>`;
  }

  if (tab === 'youtube') {
    const oauth = state.boot?.oauth || {};
    const playlists = stats.playlists || [];
    const currentRedirect = `${location.origin}/oauth/callback`;
    const storedRedirect = oauth.redirect || "";
    const redirectShown = storedRedirect || currentRedirect;
    const mismatch = storedRedirect && storedRedirect !== currentRedirect;
    body.innerHTML = `
      <div class="status">
        <span class="dot ${oauth.connected ? 'ok' : 'bad'}"></span>
        <span style="flex:1">${oauth.connected
          ? `Connected${oauth.account ? ' as <b>' + esc(oauth.account) + '</b>' : ''}`
          : 'Not connected — adding to a playlist needs a one-time Google consent'}</span>
        ${oauth.connected
          ? '<button class="btn small" id="disconnect">Disconnect</button>'
          : '<button class="btn small primary" id="connect">Connect YouTube</button>'}
      </div>
      ${oauth.error ? `<div class="status"><span class="dot bad"></span>
        <span style="flex:1">${esc(oauth.error)}</span></div>` : ''}
      ${mismatch ? `<div class="status"><span class="dot bad"></span>
        <span style="flex:1">The saved redirect URI is <code>${esc(storedRedirect)}</code>
        but you are browsing from <code>${esc(currentRedirect)}</code>. Google requires
        them to match exactly.</span></div>` : ''}
      <div class="status" id="ownership"><span class="dot"></span>
        <span style="flex:1">Checking the connected account…</span></div>
      <div class="field">
        <label>Redirect URI — register exactly this in Google Cloud</label>
        <div class="help"><code style="color:#f1f1f1">${esc(redirectShown)}</code><br>
        If Google answers “redirect_uri_mismatch”, this exact string is not on the
        client. If it answers “access_denied”, add your Google account as a test
        user on the OAuth consent screen.</div>
      </div>
      ${field('oauth_client_id', 'OAuth client ID', 'From Google Cloud Console → Credentials → OAuth client (Web application).')}
      ${field('oauth_client_secret', 'OAuth client secret', '', { type: 'password' })}
      ${field('oauth_redirect', 'Redirect URI', 'Leave empty to use the address you are browsing from. Register exactly this URI in Google Cloud.', { placeholder: `${location.origin}/oauth/callback` })}
      <div class="grid2">
        ${field('target_playlist', 'Playlist to add to', 'Videos you accept are inserted here for MeTube to download.')}
        ${field('owned_playlists', 'Playlists that mean “already downloaded”', 'Comma separated playlist ids.')}
      </div>
      ${field('sync_playlists', 'Playlists to read', 'Comma separated ids; these are checked for duplicates.')}
      <div class="grid2">
        ${field('completed_playlist', 'Move to when downloaded', 'Accepted videos are inserted here and removed from the playlist above once a matching file exists in your video folder.')}
        ${field('promote_hours', 'Check finished downloads every (hours)', '0 disables the automatic check.', { type: 'number', min: 0 })}
      </div>
      <div class="check">
        <input type="checkbox" data-key="auto_move" ${String(state.draft.auto_move) === '1' ? 'checked' : ''}>
        <label>Move completed videos automatically</label>
      </div>
      <div class="field">
        <label>Manual move</label>
        <button class="btn small" data-job="promote">Move downloaded now</button>
        <div class="help">Only videos that already have a file in your video folder are moved.</div>
      </div>
      <div class="field">
        <label>Known playlists</label>
        ${playlists.length ? playlists.map((playlist) => `
          <div class="playlistrow">
            <code>${esc(playlist.playlist)}</code>
            <span>${esc(playlist.title || '')}</span>
            <span class="tag">${playlist.count || 0} videos</span>
            ${playlist.error ? `<span style="color:#ff9a9a">${esc(playlist.error)}</span>` : ''}
            <span style="margin-left:auto;color:#666">${playlist.synced_at ? relTime(playlist.synced_at) : 'never'}</span>
          </div>`).join('') : '<div class="help">Nothing synced yet.</div>'}
      </div>`;
    if (oauth.connected) checkOwnership();
  }

  if (tab === 'filters') {
    body.innerHTML = `
      <div class="grid2">
        ${field('min_duration', 'Minimum duration (seconds)', 'Anything shorter is treated as a short.', { type: 'number', min: 0 })}
        ${field('max_duration', 'Maximum duration (seconds)', 'Anything longer is treated as a mix or livestream.', { type: 'number', min: 0 })}
      </div>
      <div class="grid2">
        ${field('max_age_days', 'Only look back (days)', 'Feeds return the last 15 uploads per channel; this hides the older backlog. 0 = no limit.', { type: 'number', min: 0 })}
        ${field('resolve_threshold', 'Channel match threshold', '0.66 works well; raise it if wrong channels appear.', { type: 'number', min: 0, max: 1, step: 0.01 })}
      </div>
      <div class="check">
        <input type="checkbox" data-key="exclude_shorts" ${String(state.draft.exclude_shorts) === '1' ? 'checked' : ''}>
        <label>Discard Shorts (#shorts)</label>
      </div>
      <div class="field">
        <label>Must contain (regex)</label>
        <input type="text" data-key="require_patterns" spellcheck="false" autocomplete="off"
          value="${esc(state.draft.require_patterns || '')}" placeholder="e.g. video|official">
        <div class="help">Only titles matching this are offered. Case-insensitive, matched
        against the whole title including the artist name. Leave empty for no requirement.</div>
      </div>
      <div class="field">
        <label>Exclude titles matching (regex)</label>
        <textarea data-key="exclude_patterns" rows="3">${esc(state.draft.exclude_patterns || '')}</textarea>
        <div class="help">Case-insensitive. Matches are hidden under the “Hidden” tab, not deleted.</div>
      </div>
      <div class="grid2">
        ${field('channels_per_artist', 'Channels per artist', 'Official, VEVO and Topic channels are all polled.', { type: 'number', min: 1 })}
      </div>
      <div class="field">
        <label>Cleanup</label>
        <button class="btn small" id="restoreHidden">Re-check filtered videos</button>
        <div class="help">Changing a filter above does this automatically; this button is for
        re-running it by hand. Manually dismissed videos stay dismissed.</div>
      </div>`;
    $('#restoreHidden').onclick = async () => {
      await api('/api/items/restore_all', { method: 'POST' });
      toast('Re-checking filtered videos');
      await loadItems();
    };
  }

  body.querySelectorAll('[data-job]').forEach((button) => {
    button.onclick = () => runJob(button.dataset.job);
  });
  const disconnect = $('#disconnect');
  if (disconnect) {
    disconnect.onclick = async () => {
      await api('/oauth/disconnect', { method: 'POST' });
      toast('Disconnected');
      await loadBoot();
      renderForm('youtube');
    };
  }
  const connect = $('#connect');
  if (connect) connect.onclick = connectYouTube;
}

function collectDraft() {
  $$('#modalBody [data-key]').forEach((input) => {
    if (input.type === 'checkbox') {
      state.draft[input.dataset.key] = input.checked ? '1' : '0';
    } else {
      state.draft[input.dataset.key] = input.value;
    }
  });
}

async function persistSettings() {
  collectDraft();
  const payload = {};
  const secretKeys = ['oauth_client_secret'];
  Object.entries(state.draft).forEach(([key, value]) => {
    if (value === '***') return;
    if (secretKeys.includes(key) && !value) return;
    payload[key] = value;
  });
  await api('/api/settings', { method: 'POST', body: JSON.stringify(payload) });
  await loadBoot();
}

async function saveSettings() {
  try {
    await persistSettings();
    $('#saveMsg').textContent = 'Saved';
    setTimeout(() => { $('#saveMsg').textContent = ''; }, 2000);
    renderForm(currentTab);
  } catch (error) {
    toast(error.message, true);
  }
}

async function checkOwnership() {
  const box = $('#ownership');
  if (!box) return;
  try {
    const data = await api('/api/youtube/check');
    if (!data.connected) {
      box.innerHTML = `<span class="dot bad"></span><span style="flex:1">Not connected</span>`;
      return;
    }
    if (data.error) {
      box.innerHTML = `<span class="dot bad"></span><span style="flex:1">Could not read the account: ${esc(data.error)}</span>`;
      return;
    }
    if (data.owned) {
      box.innerHTML = `<span class="dot ok"></span><span style="flex:1">Target playlist
        <code>${esc(data.target)}</code> is owned by this account, so Accept works.</span>`;
    } else if (data.target_owner && data.target_owner.channel_id
               && data.target_owner.channel_id !== data.account_id) {
      box.innerHTML = `<span class="dot bad"></span><span style="flex:1">Target playlist
        <code>${esc(data.target)}</code> belongs to the channel
        <b>${esc(data.target_owner.channel_title)}</b>
        ${data.target_owner.channel_handle ? `<code>${esc(data.target_owner.channel_handle)}</code>` : ""}
        (<code>${esc(data.target_owner.channel_id)}</code>), but you are connected as
        <b>${esc(data.account)}</b>
        ${data.account_handle ? `<code>${esc(data.account_handle)}</code>` : ""}
        (<code>${esc(data.account_id)}</code>) — a different channel with the same name. Reconnect and pick the <i>other</i> entry in Google's
        account chooser.</span>`;
    } else {
      box.innerHTML = `<span class="dot bad"></span><span style="flex:1">Target playlist
        <code>${esc(data.target)}</code> is <b>not</b> among the ${data.count} playlists of
        <b>${esc(data.account || 'this account')}</b>, so Accept returns 403. Connect the
        account (or brand channel) that owns it, or point this at one of those playlists.</span>`;
    }
  } catch (error) {
    box.innerHTML = `<span class="dot bad"></span><span style="flex:1">${esc(error.message)}</span>`;
  }
}

async function connectYouTube() {
  const idField = $('#modalBody [data-key="oauth_client_id"]');
  const secretField = $('#modalBody [data-key="oauth_client_secret"]');
  const savedSecret = state.boot?.settings?.oauth_client_secret;
  if (!idField || !idField.value.trim()) {
    toast('Paste the client ID first', true);
    return;
  }
  if (!(secretField && secretField.value.trim()) && !savedSecret) {
    toast('Paste the client secret first', true);
    return;
  }
  try {
    await persistSettings();
  } catch (error) {
    toast(error.message, true);
    return;
  }
  location.href = '/oauth/start';
}

/* ---------------------------------------------------------------- artists */

async function loadArtists() {
  const params = new URLSearchParams({
    q: state.artistQ, only: state.artistOnly,
    limit: '60', offset: String(state.artistPage * 60),
  });
  const data = await api(`/api/artists?${params}`);
  state.artistData = data;
  renderArtists();
}

function renderArtists() {
  const data = state.artistData || { artists: [], total: 0 };
  const body = $('#modalBody');
  body.innerHTML = `
    <div class="field" style="margin-bottom:14px">
      <label>Add an artist that is not in your library</label>
      <div class="inlineform">
        <input id="newArtistName" placeholder="Artist name">
        <input id="newArtistChannel" placeholder="Channel URL, @handle or UC… id">
        <button class="btn small primary" id="addArtistBtn">Add</button>
      </div>
      <div class="help">The name is used for matching against your library; the
      channel is polled like any artist found on disk. Adding without a channel
      keeps it queued for automatic lookup.</div>
    </div>
    <div style="display:flex;gap:8px;margin-bottom:12px;flex-wrap:wrap">
      <input id="artistSearch" placeholder="Filter artists" value="${esc(state.artistQ)}"
        style="flex:1;min-width:180px;background:#111;border:1px solid #333;border-radius:8px;padding:7px 10px">
      <select id="artistOnly" style="background:#111;border:1px solid #333;border-radius:8px;padding:7px 10px">
        ${[['noisy', 'Most new videos'], ['all', 'All'], ['unresolved', 'No channel yet'], ['resolved', 'Resolved'], ['ignored', 'Ignored']]
          .map(([value, label]) => `<option value="${value}" ${state.artistOnly === value ? 'selected' : ''}>${label}</option>`).join('')}
      </select>
    </div>
    <div id="artistList"></div>
    <div class="pager">
      <button class="btn small" id="prevPage" ${state.artistPage === 0 ? 'disabled' : ''}>← Prev</button>
      <span>${data.total ? `${state.artistPage * 60 + 1}–${Math.min((state.artistPage + 1) * 60, data.total)} of ${data.total}` : '0'}</span>
      <button class="btn small" id="nextPage" ${(state.artistPage + 1) * 60 >= data.total ? 'disabled' : ''}>Next →</button>
    </div>`;

  const list = $('#artistList');
  if (!data.artists.length) {
    list.innerHTML = '<div class="empty">No artists match.</div>';
  }
  data.artists.forEach((artist) => {
    const row = el('div', 'artistrow');
    const left = el('div');
    left.append(el('div', 'name', artist.name + (artist.ignored ? '  (ignored)' : '')));
    const chans = el('div', 'chan');
    if (!artist.channels.length) {
      const text = artist.notes ? artist.notes
        : artist.resolved_at ? 'no channel found' : 'not looked up yet';
      chans.append(el('span', 'c', text));
    }
    artist.channels.forEach((channel) => {
      const chip = el('span', 'c' + (channel.enabled ? '' : ' off'));
      const dot = document.createElement('a');
      dot.href = `https://www.youtube.com/channel/${channel.channel_id}`;
      dot.target = '_blank';
      dot.rel = 'noopener noreferrer';
      dot.title = 'Open this channel on YouTube';
      dot.textContent = channel.title || channel.channel_id;
      dot.onclick = (event) => event.stopPropagation();
      const meta = el('span', '', `${channel.kind} ${Math.round(channel.score * 100)}% · ${channel.videos}${channel.new_videos ? ` · ${channel.new_videos} new` : ''}`);
      const remove = el('span', 'x', '✕');
      remove.title = 'Remove channel';
      remove.onclick = async () => {
        if (!confirm(`Remove ${channel.title || channel.channel_id}?`)) return;
        await api(`/api/channels/${channel.id}`, { method: 'DELETE' });
        await loadArtists();
      };
      const toggle = el('span', '', '');
      chip.onclick = async () => {
        await api(`/api/channels/${channel.id}/toggle`, { method: 'POST' });
        await loadArtists();
      };
      chip.title = 'Click to enable/disable';
      chip.append(dot, meta, remove);
      chans.append(chip);
    });
    left.append(chans);

    const acts = el('div', 'acts');
    const resolve = el('button', 'btn small', 'Look up');
    resolve.onclick = async () => {
      resolve.disabled = true;
      resolve.textContent = '…';
      try {
        const result = await api(`/api/artists/${artist.id}/resolve`, { method: 'POST' });
        toast(`${result.channels} channel(s) found`);
        await loadArtists();
      } catch (error) {
        toast(error.message, true);
        resolve.disabled = false;
        resolve.textContent = 'Look up';
      }
    };
    const add = el('button', 'btn small', '+ channel');
    add.onclick = async () => {
      const value = prompt('Channel URL, @handle or UC… id');
      if (!value) return;
      try {
        await api(`/api/artists/${artist.id}/channels`, {
          method: 'POST', body: JSON.stringify({ value }),
        });
        await loadArtists();
      } catch (error) {
        toast(error.message, true);
      }
    };
    const ignore = el('button', 'btn small', artist.ignored ? 'Unignore' : 'Ignore');
    ignore.onclick = async () => {
      await api(`/api/artists/${artist.id}/ignore`, {
        method: 'POST', body: JSON.stringify({ ignored: !artist.ignored }),
      });
      await loadArtists();
    };
    if (artist.manual) {
      const remove = el('button', 'btn small danger', 'Remove');
      remove.onclick = async () => {
        if (!confirm(`Remove ${artist.name} and its channels?`)) return;
        await api(`/api/artists/${artist.id}`, { method: 'DELETE' });
        await loadArtists();
      };
      acts.append(resolve, add, remove);
    } else {
      acts.append(resolve, add, ignore);
    }
    row.append(left, acts);
    list.append(row);
  });

  $('#addArtistBtn').onclick = async () => {
    const name = $('#newArtistName').value.trim();
    const channel = $('#newArtistChannel').value.trim();
    if (!name) { toast('Give the artist a name', true); return; }
    try {
      const result = await api('/api/artists', {
        method: 'POST', body: JSON.stringify({ name, channel }),
      });
      toast(result.channel_id
        ? `${name} added — checking the channel now`
        : `${name} added`);
      $('#newArtistName').value = '';
      $('#newArtistChannel').value = '';
      await loadArtists();
    } catch (error) {
      toast(error.message, true);
    }
  };

  $('#artistSearch').oninput = (event) => {
    state.artistQ = event.target.value;
    state.artistPage = 0;
    clearTimeout(window.__artistTimer);
    window.__artistTimer = setTimeout(loadArtists, 300);
  };
  $('#artistOnly').onchange = (event) => {
    state.artistOnly = event.target.value;
    state.artistPage = 0;
    loadArtists();
  };
  $('#prevPage').onclick = () => { state.artistPage -= 1; loadArtists(); };
  $('#nextPage').onclick = () => { state.artistPage += 1; loadArtists(); };
}

/* ------------------------------------------------------------------- wiring */

function wire() {
  $$('#chips .chip').forEach((chip) => {
    chip.onclick = () => {
      $$('#chips .chip').forEach((other) => other.classList.remove('active'));
      chip.classList.add('active');
      state.filter = chip.dataset.filter;
      loadItems();
    };
  });

  $('#sort').onchange = (event) => {
    state.sort = event.target.value;
    loadItems();
  };

  let searchTimer;
  $('#search').oninput = (event) => {
    state.q = event.target.value.trim();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(loadItems, 300);
  };

  $('#syncBtn').onclick = () => runJob('sync_all');
  $('#bulkBtn').onclick = bulkAdd;
  $('#settingsBtn').onclick = () => openSettings('general');
  $('#modalClose').onclick = closeSettings;
  $('#modalClose2').onclick = closeSettings;
  $('#saveBtn').onclick = saveSettings;
  $('#modal').onclick = (event) => { if (event.target.id === 'modal') closeSettings(); };

  $$('#tabs button').forEach((button) => {
    button.onclick = () => {
      if (currentTab !== 'artists') collectDraft();
      switchTab(button.dataset.tab);
    };
  });

  $('#modalBody').addEventListener('keydown', (event) => {
    if (event.key === 'Enter' && event.target.tagName === 'INPUT') {
      event.preventDefault();
      saveSettings();
    }
  });

  $('#pAdd').onclick = () => {
    const item = state.items[state.idx];
    if (item) addItem(item.video_id);
  };
  $('#pDismiss').onclick = () => {
    const item = state.items[state.idx];
    if (item) dismissItem(item.video_id);
  };
  $('#swapBtn').onclick = () => $('#main').classList.toggle('swapped');

  document.addEventListener('keydown', (event) => {
    const tag = document.activeElement?.tagName;
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(tag)) {
      if (event.key === 'Escape') document.activeElement.blur();
      return;
    }
    if ($('#modal').classList.contains('on')) return;
    if (event.key === 'j' || event.key === 'ArrowDown') {
      event.preventDefault(); selectItem(Math.min(state.idx + 1, state.items.length - 1));
    } else if (event.key === 'k' || event.key === 'ArrowUp') {
      event.preventDefault(); selectItem(Math.max(state.idx - 1, 0));
    } else if (event.key === 'a') {
      const item = state.items[state.idx];
      if (item && item.state === 'new') addItem(item.video_id);
    } else if (event.key === 'x') {
      const item = state.items[state.idx];
      if (item) dismissItem(item.video_id);
    } else if (event.key === '/') {
      event.preventDefault(); $('#search').focus();
    }
  });
}

async function init() {
  wire();
  try {
    await loadBoot();
    await loadItems();
  } catch (error) {
    toast(error.message, true);
  }
  pollJobs();

  const params = new URLSearchParams(location.search);
  const oauth = params.get('oauth');
  if (oauth) {
    const messages = {
      connected: 'YouTube connected',
      missing_client: 'Add an OAuth client id and secret first',
      exchange_failed: 'Google rejected the connection — check the client secret and redirect URI',
      state_mismatch: 'That connection attempt expired — try again',
      access_denied: 'Google blocked the consent screen — add your account as a test user, then retry',
      redirect_uri_mismatch: 'Google says the redirect URI does not match the one registered',
    };
    toast(messages[oauth] || oauth, !['connected'].includes(oauth));
    if (oauth !== 'connected') openSettings('youtube');
    if (oauth === 'connected') loadBoot();
    history.replaceState({}, '', '/');
  }

  const settingsTab = params.get('settings');
  if (settingsTab && TABS.includes(settingsTab)) openSettings(settingsTab);
}

init();
