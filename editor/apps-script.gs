/**
 * GAMMA.LABS deck <-> Google Drive bridge (Google Apps Script web app).
 *
 * Deploy: script.google.com > New project > paste this file > Deploy > New deployment >
 *         type "Web app", Execute as "Me", Who has access "Anyone" > Deploy > Authorize.
 * The editor needs no code. Only the site build's "token" action needs KEY: keep the filled-in copy private.
 *
 * Actions:
 *   list   ?folder=<id>   folders and media files in a Drive folder (default: ROOT_ID)
 *   deck                  the saved deck (gamma-deck.json in ROOT_ID), or null
 *   save   POST {deck}    save the deck; starts the site build if GH_TOKEN is set
 *   token  ?key=KEY       a short-lived Drive token, used by the site's build to download clips
 */
const ROOT_ID = '1P2X8hiObujzDT9kkAiUk8MZRdqdD_-VZ';   // Gamma_Content
const KEY = '__KEY__';
const DECK_FILE = 'gamma-deck.json';
const REPO = 'rotm-mor/gamma-deck';

function doGet(e) { return route_(e.parameter || {}, {}); }
function doPost(e) {
  let body = {};
  try { body = JSON.parse((e.postData && e.postData.contents) || '{}'); } catch (_) {}
  return route_(Object.assign({}, e.parameter || {}, body), body);
}

function route_(p, body) {
  try {
    switch (p.action) {
      case 'ping': return out_({ ok: true, root: ROOT_ID });
      case 'list': return out_(list_(inside_(p.folder || ROOT_ID)));
      case 'deck': return out_({ deck: readDeck_() });
      case 'save': writeDeck_(body.deck); return out_({ ok: true, build: dispatch_() });
      case 'token':
        if (p.key !== KEY) return out_({ error: 'unauthorized' });
        return out_({ token: ScriptApp.getOAuthToken() });
    }
    return out_({ error: 'unknown action' });
  } catch (err) {
    return out_({ error: String(err && err.message || err) });
  }
}

function out_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}

function api_(path, params) {
  const q = Object.keys(params || {}).filter(k => params[k] !== undefined && params[k] !== '')
    .map(k => k + '=' + encodeURIComponent(params[k])).join('&');
  const r = UrlFetchApp.fetch('https://www.googleapis.com/drive/v3/' + path + (q ? '?' + q : ''), {
    headers: { Authorization: 'Bearer ' + ScriptApp.getOAuthToken() }, muteHttpExceptions: true });
  const j = JSON.parse(r.getContentText());
  if (j.error) throw new Error(j.error.message);
  return j;
}

/** Only folders inside ROOT_ID can be listed. */
function inside_(folder) {
  let id = folder;
  for (let i = 0; i < 12 && id; i++) {
    if (id === ROOT_ID) return folder;
    id = (api_('files/' + id, { fields: 'parents' }).parents || [])[0];
  }
  throw new Error('folder is outside Gamma_Content');
}

function list_(folder) {
  let items = [], token;
  do {
    const j = api_('files', {
      q: "'" + folder + "' in parents and trashed = false",
      fields: 'nextPageToken,files(id,name,mimeType,size,thumbnailLink,videoMediaMetadata,imageMediaMetadata)',
      orderBy: 'folder,name', pageSize: 1000, pageToken: token });
    items = items.concat(j.files || []);
    token = j.nextPageToken;
  } while (token);
  const meta = api_('files/' + folder, { fields: 'id,name,parents' });
  return {
    folder: { id: meta.id, name: meta.name, parent: folder === ROOT_ID ? null : (meta.parents || [])[0] || null },
    dirs: items.filter(f => f.mimeType === 'application/vnd.google-apps.folder').map(f => ({ id: f.id, name: f.name })),
    files: items.filter(f => /^(video|image)\//.test(f.mimeType)).map(f => {
      const v = f.videoMediaMetadata || {}, im = f.imageMediaMetadata || {};
      return { id: f.id, name: f.name, type: f.mimeType.split('/')[0], size: +f.size || 0,
               thumb: f.thumbnailLink ? f.thumbnailLink.replace(/=s\d+$/, '') : '',
               w: v.width || im.width || 0, h: v.height || im.height || 0,
               duration: v.durationMillis ? Math.round(v.durationMillis / 100) / 10 : 0 };
    })
  };
}

function deckFile_() {
  const it = DriveApp.getFolderById(ROOT_ID).getFilesByName(DECK_FILE);
  return it.hasNext() ? it.next() : null;
}
function readDeck_() {
  const f = deckFile_();
  return f ? JSON.parse(f.getBlob().getDataAsString('UTF-8')) : null;
}
function writeDeck_(deck) {
  if (!Array.isArray(deck)) throw new Error('deck must be a list');
  const json = JSON.stringify(deck, null, 2), f = deckFile_();
  if (f) f.setContent(json); else DriveApp.getFolderById(ROOT_ID).createFile(DECK_FILE, json, 'application/json');
}

/** Optional: put a GitHub token in Project Settings > Script properties as GH_TOKEN to build the site at once. */
function dispatch_() {
  const t = PropertiesService.getScriptProperties().getProperty('GH_TOKEN');
  if (!t) return 'scheduled';
  const r = UrlFetchApp.fetch('https://api.github.com/repos/' + REPO + '/dispatches', {
    method: 'post', contentType: 'application/json', muteHttpExceptions: true,
    headers: { Authorization: 'Bearer ' + t, Accept: 'application/vnd.github+json' },
    payload: JSON.stringify({ event_type: 'deck' }) });
  return r.getResponseCode() === 204 ? 'started' : 'scheduled';
}
