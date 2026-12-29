import { createHash, randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { createServer } from 'node:http';
import { pipeline } from 'node:stream/promises';
import { pathToFileURL } from 'node:url';
import { buildChatMediaPayload, InteropError, MessageMergeIndex, normalizeHistoryPage } from 'emobile-interop';
import { createNodeClient } from 'emobile-interop/node-runtime';

const BUFFER_SIZE = 512;
const SOURCE_LOOKUP_PAGES = 5;
const MEDIA_SEND_LIMIT = 128;
const MEDIA_SEND_LIFETIME_MS = 15 * 60 * 1000;
const MAX_MEDIA_BYTES = 20 * 1024 * 1024;
const MAX_THUMBNAIL_BYTES = 128 * 1024;
const PEER_RECEIPT_LIMIT = 10_000;
const PEER_RECEIPT_BATCH_SIZE = 20;
const PEER_RECEIPT_TIMEOUT_MS = 4_000;
const NOTIFICATION_TARGET_TYPES = new Set([101, 102, 103, 111, 112]);
const packageEntry = import.meta.resolve('emobile-interop');
const defaultWireProfile = new URL('../wire-profile.local.json', packageEntry);
const { messageTypes } = JSON.parse(await readFile(new URL('../message-types.local.json', packageEntry), 'utf8'));
const NOTIFICATION_TEXT_TYPES = new Set([
  messageTypes.cntf, messageTypes.ntf, messageTypes.dntf, messageTypes.intf, messageTypes.cmdNtf, messageTypes.notice,
]);
const MESSAGE_LABELS = new Map([
  [messageTypes.voice, '语音消息'],
  [messageTypes.cntf, '会话通知'],
  [messageTypes.ntf, '消息通知'],
  [messageTypes.dntf, '群通知'],
  [messageTypes.intf, '应用通知'],
  [messageTypes.cmdNtf, '系统通知'],
  [messageTypes.deleted, '消息已删除'],
  [messageTypes.notice, '公告'],
  [messageTypes.revote, '投票通知'],
  [messageTypes.rich, '富文本消息'],
  [messageTypes.link, '链接消息'],
  [messageTypes.personCard, '名片'],
  [messageTypes.news, '图文消息'],
  [messageTypes.share, '分享消息'],
  [messageTypes.vote, '投票'],
  [messageTypes.voteNtf, '投票通知'],
  [messageTypes.syncQuitGroup, '退群通知'],
  [messageTypes.custom, '自定义消息'],
  [messageTypes.shake, '窗口抖动'],
  [messageTypes.voip, '音视频通话消息'],
  [messageTypes.conop, '会话操作通知'],
  [messageTypes.groupop, '群操作通知'],
  [messageTypes.cmd, '系统通知'],
  [messageTypes.gncmd, '系统通知'],
  [messageTypes.close, '客户端通知'],
  [messageTypes.xiaoe, '小 e 消息'],
  [messageTypes.unite, '合并转发消息'],
  [messageTypes.noShake, '窗口抖动通知'],
  [messageTypes.extension, '扩展消息'],
  [messageTypes.emoji, '表情消息'],
  [messageTypes.action, '操作通知'],
  [messageTypes.transport, '客户端通知'],
  [messageTypes.official, '公众号消息'],
]);
const MEDIA_ADVANCEABLE_PHASES = new Set(['queued', 'started', 'upload-unknown']);
const HISTORY_ROW_ERRORS = new Set([
  'INVALID_APPLICATION_JSON', 'INVALID_HISTORY_RECORD', 'INVALID_HISTORY_PAYLOAD',
  'INVALID_HISTORY_EXTRA', 'INVALID_HISTORY_SENDER',
]);
const HISTORY_ENTITIES = { lt: '<', gt: '>', nbsp: ' ', amp: '&', quot: '"', apos: "'" };
const RECEIPT_MESSAGE_TYPES = new Set([messageTypes.img, messageTypes.file]);
const CARD_MARKUP = /<!--[\s\S]*?-->|<(?:[^<>"']|"[^"]*"|'[^']*')*>/gu;
const CARD_LINK = /(?:[a-z][a-z\d+.-]*:)?\/\/[^\s<>"']+|\/[a-z\d._~%/-]+\?[^\s<>"']+/giu;
const CARD_LINK_SUFFIX = /^[/?&#;=][^\s<>"']*/u;

function receiptId(value) {
  if (Number.isSafeInteger(value)) value = String(value);
  return typeof value === 'string' && /^[^,\s]{1,128}$/u.test(value) ? value : null;
}

function receiptMessageIds(message) {
  return [...new Set([receiptId(message.payload?.msgid), receiptId(message.extra?.msg_id)].filter(Boolean))];
}

function decodeCardEntities(value) {
  return value.replace(/&(lt|gt|nbsp|amp|quot|apos|colon|sol|#\d{1,7}|#x[0-9a-f]{1,6});/giu, (entity, body) => {
    const key = body.toLowerCase();
    if (key === 'colon') return ':';
    if (key === 'sol') return '/';
    if (!key.startsWith('#')) return HISTORY_ENTITIES[key];
    const point = key.startsWith('#x') ? Number.parseInt(key.slice(2), 16) : Number(key.slice(1));
    return point <= 0x10ffff ? String.fromCodePoint(point) : entity;
  });
}

function notificationText(value, maximum, navigation = []) {
  if (typeof value !== 'string') return '';
  let text = decodeCardEntities(value.replace(CARD_MARKUP, ' ')).replace(CARD_MARKUP, ' ');
  for (const url of navigation) {
    const [before, ...after] = text.split(url);
    // Keep query parameters out even when the supplied navigation field is a base path.
    text = [before, ...after.map(part => part.replace(CARD_LINK_SUFFIX, ''))].join(' ');
  }
  return text.replace(CARD_LINK, ' ').trim().slice(0, maximum);
}

function receiptMessage(message) {
  return message.kind === 'text' || (message.kind === 'business' && RECEIPT_MESSAGE_TYPES.has(message.objectName));
}

function notificationLinks(extra) {
  return [extra?.linkurl_pc, extra?.linkurl]
    .filter(url => typeof url === 'string' && url.trim())
    .map(url => decodeCardEntities(url.trim()))
    .sort((left, right) => right.length - left.length);
}

const NOTICE_RECORD_ID = /^\d{1,20}$/u;
const WORKFLOW_DETAIL = /^\/workflow\/request\/ViewRequest(?:ForwardSPA)?\.jsp$/iu;
const DOCUMENT_DETAIL = /^\/docs\/docs\/DocDsp\.jsp$/iu;
const WORKFLOW_VIEW = /^\/sp\/workflow\/flowpage\/view\/\d{1,20}$/u;

function noticeRecordParams(params, allowed, required) {
  const keys = new Set();
  for (const [name, value] of params) {
    const key = name.toLowerCase();
    if (!allowed.includes(key) || keys.has(key) || !NOTICE_RECORD_ID.test(value)) return false;
    keys.add(key);
  }
  return required === undefined || keys.has(required);
}

function isNoticeRecordLink(url) {
  if (!url.hash) {
    if (WORKFLOW_DETAIL.test(url.pathname)) return noticeRecordParams(url.searchParams, ['requestid', 'isovertime'], 'requestid');
    if (DOCUMENT_DETAIL.test(url.pathname)) return noticeRecordParams(url.searchParams, ['docid'], 'docid');
    return WORKFLOW_VIEW.test(url.pathname) && url.search === '';
  }
  if (url.pathname !== '/' && url.pathname !== '/spa/workflow/static4form/index.html') return false;
  const [view, query, ...trailing] = url.hash.slice(1).split('?');
  return view === '/main/workflow/req' && trailing.length === 0
    && noticeRecordParams(url.searchParams, ['_rdm'])
    && noticeRecordParams(new URLSearchParams(query), ['requestid', 'isovertime'], 'requestid');
}

function notificationLink(extras, origin) {
  if (!origin) return '';
  for (const field of ['linkurl_pc', 'linkurl']) {
    for (const extra of extras) {
      if (typeof extra?.[field] !== 'string' || extra[field].length > 1024) continue;
      const value = decodeCardEntities(extra[field].trim());
      if (!/^(?:https?:\/\/[^/?#]+|\/(?!\/))/iu.test(value) || /[\u0000-\u0020\u007f\\]/u.test(value)) continue;
      let url;
      try { url = new URL(value, origin); }
      catch { continue; }
      if (url.origin === origin && !url.username && !url.password && isNoticeRecordLink(url)) return url.href;
    }
  }
  return '';
}

function projectCard(message, isNotification) {
  const share = message.kind === 'business' && message.objectName === messageTypes.share;
  const notificationTextType = message.kind === 'text'
    || (message.kind === 'business' && NOTIFICATION_TEXT_TYPES.has(message.objectName));
  if (!share && !(isNotification && notificationTextType)) return null;
  const { content, extra } = message;
  const navigation = notificationLinks(extra);
  const text = notificationText(content, 2048, navigation);
  const description = notificationText(extra?.desc, 2048, navigation);
  if (!share && !text && !description) return null;
  const title = share ? text.slice(0, 1024) || '协同通知' : text || MESSAGE_LABELS.get(message.objectName) || '系统消息';
  const label = notificationText(extra?.sharetypename, 80, navigation);
  return { title, ...(description && { description }), ...(label && { label }) };
}

function nativeNotificationPreview(row, origin) {
  const { objectName, content, msgcontent } = row;
  const textType = objectName === messageTypes.text;
  if (row.isPrivate || String(row.show_in_pc) === '0') return {};
  // The native chat list uses the envelope content, with msgcontent as its older preview field.
  let body = content;
  if (!textType && typeof body === 'string' && /^\s*[\[{]/u.test(body)) {
    try { body = JSON.parse(body); }
    catch { return {}; }
  }
  const types = [objectName, body?.objectName].filter(Boolean);
  if (body?.isPrivate || types.some(type => type !== messageTypes.text && type !== messageTypes.share && !NOTIFICATION_TEXT_TYPES.has(type))) {
    return {};
  }
  const extras = [];
  for (let extra of [body?.extra, row.extra]) {
    if (typeof extra === 'string' && extra) {
      try { extra = JSON.parse(extra); }
      catch { return {}; }
    }
    if (extra?.isPrivate || String(extra?.show_in_pc) === '0') return {};
    if (extra) extras.push(extra);
  }
  extras.push(row);
  const nav = extras.flatMap(notificationLinks).sort((left, right) => right.length - left.length);
  const link = notificationLink(extras, origin);
  if (!row.fromServer || textType) {
    const main = typeof body === 'string' ? body : body?.content;
    const preview = notificationText(main, 512, nav)
      || extras.map(extra => notificationText(extra.desc, 512, nav)).find(Boolean);
    if (preview) return { preview, link };
  }
  const legacy = typeof msgcontent === 'string' && !/^\s*[\[{]/u.test(msgcontent) ? msgcontent : '';
  return { preview: notificationText(legacy, 512, nav), link };
}

function sliceCodePoints(value, maximum) {
  return Array.from(value.toWellFormed()).slice(0, maximum).join('');
}

function plainChatText(value, maximum) {
  if (typeof value !== 'string') return '';
  return sliceCodePoints(value.replace(/\s+/gu, ' ').trim(), maximum);
}

function isSerializedJsonContainer(text) {
  if (!/^\s*[\[{]/u.test(text)) return false;
  try {
    const parsed = JSON.parse(text);
    return Boolean(parsed && typeof parsed === 'object');
  } catch {
    return false;
  }
}

function safeSummaryText(value, maximum) {
  if (typeof value !== 'string') return '';
  const normalized = value.replace(/\s+/gu, ' ').trim();
  if (!normalized || isSerializedJsonContainer(normalized)) return '';
  return sliceCodePoints(normalized, maximum);
}

function nativeChatVisibility(row) {
  if (!row || row.isPrivate || String(row.show_in_pc) === '0') return { allowed: false, summary: '' };
  const { objectName, content, msgcontent } = row;
  if ([messageTypes.status, messageTypes.clear, messageTypes.system].includes(objectName)) {
    return { allowed: false, summary: '' };
  }
  const textType = objectName === messageTypes.text;
  let body = content;
  if (typeof body === 'string' && /^\s*[\[{]/u.test(body)) {
    try {
      const parsed = JSON.parse(body);
      if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
        if (!textType || 'content' in parsed || 'objectName' in parsed || 'isPrivate' in parsed
          || 'show_in_pc' in parsed || 'extra' in parsed) {
          body = parsed;
        }
      } else if (!textType) {
        body = null;
      }
    } catch {
      if (!textType) body = null;
    }
  }
  if (body && typeof body === 'object' && (body.isPrivate || String(body.show_in_pc) === '0')) {
    return { allowed: false, summary: '' };
  }
  const innerType = body && typeof body === 'object' && typeof body.objectName === 'string' ? body.objectName : '';
  if ([messageTypes.status, messageTypes.clear, messageTypes.system].includes(innerType)) {
    return { allowed: false, summary: '' };
  }
  const extras = [];
  for (let extra of [body && typeof body === 'object' ? body.extra : undefined, row.extra]) {
    if (extra === undefined || extra === null) continue;
    if (typeof extra === 'string') {
      const trimmed = extra.trim();
      if (!trimmed) continue;
      try { extra = JSON.parse(trimmed); }
      catch { return { allowed: false, summary: '' }; }
    }
    if (!extra || typeof extra !== 'object' || Array.isArray(extra)) {
      return { allowed: false, summary: '' };
    }
    if (extra.isPrivate || String(extra.show_in_pc) === '0') return { allowed: false, summary: '' };
    extras.push(extra);
  }
  const type = innerType || objectName;
  if (type === messageTypes.img) return { allowed: true, summary: '[图片]' };
  if (type === messageTypes.file) {
    const name = body && typeof body === 'object' && typeof body.name === 'string' ? plainChatText(body.name, 80) : '';
    return { allowed: true, summary: name ? `[文件] ${name}` : '[文件]' };
  }
  if (type === messageTypes.withdraw || (typeof type === 'string' && type.indexOf(messageTypes.withdraw) > 0)) {
    return { allowed: true, summary: '撤回了一条消息' };
  }
  if (type === messageTypes.lbs) {
    const place = body && typeof body === 'object' && typeof body.poi === 'string' ? plainChatText(body.poi, 80) : '';
    return { allowed: true, summary: place ? `[位置] ${place}` : '[位置]' };
  }
  if (type === messageTypes.share) {
    const title = plainChatText(notificationText(
      (body && typeof body === 'object' && (body.title || body.content))
      || extras.map(extra => extra.desc || extra.sharetypename).find(Boolean)
      || row.sharetypename,
      160,
    ), 120);
    return { allowed: true, summary: title || '分享消息' };
  }
  if (type === messageTypes.text || !type) {
    const main = typeof body === 'string'
      ? (textType || !/^\s*[\[{]/u.test(body) ? body : '')
      : body && typeof body === 'object' && typeof body.content === 'string'
        ? body.content
        : '';
    const text = plainChatText(main, 120);
    if (text) return { allowed: true, summary: text };
  }
  if (type && MESSAGE_LABELS.has(type)) return { allowed: true, summary: MESSAGE_LABELS.get(type) };
  return { allowed: true, summary: safeSummaryText(msgcontent, 120) };
}

function nativeTargetType(value) {
  if (typeof value === 'string' && /^\d+$/u.test(value)) value = Number(value);
  return Number.isSafeInteger(value) && value >= 0 ? value : null;
}

function displayableMessage(message) {
  return message.conversationId && ['text', 'business', 'unsupported-private'].includes(message.kind)
    && ![messageTypes.status, messageTypes.clear, messageTypes.system].includes(message.objectName)
    && !(message.objectName !== messageTypes.lbs && String(message.extra?.show_in_pc) === '0');
}

function messageText(message, attachment) {
  if (message.kind === 'text') return typeof message.content === 'string' ? message.content : '文本消息';
  if (attachment || message.kind === 'unsupported-private') return null;
  const { objectName, payload } = message;
  if (objectName === messageTypes.withdraw || objectName?.indexOf(messageTypes.withdraw) > 0) return '撤回了一条消息';
  if (objectName === messageTypes.lbs) {
    // Match the original client's desktop visibility flag.
    if (message.extra.show_in_pc == 0) return '位置消息';
    const { poi, latitude, longitude } = payload;
    const place = typeof poi === 'string' && poi ? poi : '位置消息';
    return Number.isFinite(latitude) && Number.isFinite(longitude)
      ? `${place}（${latitude}, ${longitude}）` : place;
  }
  return MESSAGE_LABELS.get(objectName) ?? '旧端消息';
}

function projectContent(message, attachment, isNotification, origin) {
  const card = projectCard(message, isNotification);
  const text = card?.title ?? (isNotification && message.kind === 'text' ? '系统消息' : messageText(message, attachment));
  const link = isNotification && card ? notificationLink([message.extra], origin) : '';
  return { text, ...(card && { card }), ...(isNotification && { notificationLink: link }) };
}

function notificationEvent({ item, notificationContent }) {
  return { ...item, ...notificationContent, isNotification: true, sourceKey: undefined, senderIsPeer: false, recipientReadState: undefined };
}

function historyRecord(record) {
  let payload = record?.opBody;
  if (typeof payload === 'string') {
    try { payload = JSON.parse(payload); }
    catch {
      // Match the SDK's second parse path, without decoding entities in already-valid JSON.
      const decoded = payload.replace(/&(lt|gt|nbsp|amp|quot|apos);/g, (_, key) => HISTORY_ENTITIES[key]);
      try { payload = JSON.parse(decoded); }
      catch { return record; }
    }
  }
  // Native live decoding treats an empty extra exactly like an omitted extra.
  return payload?.extra === '' ? { ...record, opBody: { ...payload, extra: {} } } : record;
}

function projectHistory(raw, context) {
  try {
    return { ...normalizeHistoryPage(raw, context), omitted: 0, emptyExtras: 0 };
  } catch (error) {
    if (!(error instanceof InteropError) || !HISTORY_ROW_ERRORS.has(error.code)) throw error;
  }
  const page = normalizeHistoryPage({ ...raw, history: [] }, context);
  const items = [];
  let omitted = 0;
  let emptyExtras = 0;
  for (const record of raw.history) {
    const normalized = historyRecord(record);
    if (normalized !== record) emptyExtras += 1;
    try {
      items.push(...normalizeHistoryPage({ ...raw, history: [normalized] }, context).items);
    } catch (error) {
      if (!(error instanceof InteropError) || !HISTORY_ROW_ERRORS.has(error.code)) throw error;
      omitted += 1;
    }
  }
  return { ...page, items, omitted, emptyExtras, hasMoreHint: raw.history.length >= context.pageSize };
}

class Connection {
  phase = 'starting';
  generation = randomUUID();
  sequence = 0;
  events = [];
  waiters = new Set();
  targets = new Map();
  unread = new Map();
  unreadVersion = 0;
  peerReads = new Map();
  notificationMerges = new Map();
  senderNames = new Map();
  groupSenderAvatars = new Map();
  avatarRequests = new Map();
  replyTargets = new Map();
  sourceMessages = new Map();
  pairedSends = new Map();
  mediaSends = new Map();
  attachments = new Map();
  disposed = false;
  challenge = null;
  proof = null;
  nativeGroupMuteOff = false;
  busy = null;
  unlisten = null;
  unstatus = null;
  anonymous = 0;

  constructor(config, site, expiresAt, onExpire, connection) {
    this.config = config;
    this.notificationOrigin = config.sdk?.baseUrl ? new URL(config.sdk.baseUrl).origin : '';
    this.site = site;
    this.onExpire = onExpire;
    this.connection = connection ?? randomUUID();
    this.extend(expiresAt);
  }

  extend(expiresAt) {
    if (expiresAt <= (this.expiresAt ?? 0)) return;
    this.expiresAt = expiresAt;
    clearTimeout(this.expiry);
    this.expiry = setTimeout(this.onExpire, Math.min(2_147_483_647, Math.max(0, expiresAt - Date.now())));
  }

  state() {
    return {
      phase: this.phase, code: this.code ?? null,
      connection: this.connection, generation: this.generation, sequence: this.sequence,
    };
  }

  wake() {
    for (const resume of this.waiters) resume();
  }

  stopEvents() {
    this.unlisten?.();
    this.unstatus?.();
    this.unlisten = this.unstatus = null;
    this.proof = null;
    this.events = [];
    this.unread.clear();
    this.unreadVersion = 0;
    this.peerReads.clear();
    this.notificationMerges.clear();
    this.senderNames.clear();
    this.groupSenderAvatars.clear();
    this.avatarRequests.clear();
    this.replyTargets.clear();
    this.sourceMessages.clear();
    this.pairedSends.clear();
    this.mediaSends.clear();
    this.attachments.clear();
    this.wake();
  }

  expire() {
    this.disposed = true;
    this.phase = 'idle';
    this.challenge = null;
    this.targets.clear();
    this.stopEvents();
    clearTimeout(this.expiry);
    const release = () => {
      this.nativeGroupMuteOff = false;
      if (!this.client) return;
      if (['ready', 'connecting'].includes(this.client.status.messages.state)) this.client.disconnect();
      this.client.forgetSession();
      this.client = null;
    };
    if (this.busy) void this.busy.then(release);
    else release();
  }

  job(stage, work) {
    if (this.busy || this.disposed) return this.state();
    this.phase = stage;
    this.code = null;
    const task = (async () => {
      try {
        const result = await work();
        console.info('im stage=%s source=emobile result=%s code=%s', stage, 'ok', '-');
        return result;
      } catch (error) {
        const code = error instanceof InteropError ? error.code : 'EMOBILE_CONNECTOR_FAILED';
        if (!this.disposed) {
          this.phase = code === 'EMOBILE_IDENTITY_UNVERIFIED' ? 'identity_unverified' : 'failed';
          this.code = code;
          this.stopEvents();
          if (this.client?.status.messages.state === 'ready') this.client.disconnect();
        }
        console.info('im stage=%s source=emobile result=%s code=%s', stage, 'failed', code);
        return this.state();
      } finally {
        this.busy = null;
        this.wake();
      }
    })();
    this.busy = task;
    return task;
  }

  start() {
    return this.job('starting', async () => {
      const { sdk, runtime } = this.config;
      let wireProfile = sdk.wireProfile;
      if (!wireProfile) {
        try { wireProfile = JSON.parse(await readFile(defaultWireProfile, 'utf8')); }
        catch { throw new InteropError('WIRE_PROFILE_REQUIRED'); }
      }
      this.wireProfile = wireProfile;
      const base = new URL(sdk.baseUrl).href.replace(/\/$/, '');
      const prefix = (sdk.apiPrefix ?? wireProfile.apiPrefix ?? '/emp').replace(/\/$/, '');
      const initEndpoint = base + prefix + '/api/passport/getinit';
      const fetch = async (url, options) => {
        const response = await (runtime?.fetch ?? globalThis.fetch)(url, options);
        if (!this.site.canSendGroup && ['authenticating', 'reconnecting'].includes(this.phase)
          && options.method === 'GET' && url.split('?')[0] === initEndpoint && response.ok) {
          // The native client defaults the missing flag to zero only inside a valid msg_info.
          const data = await response.clone().json();
          const info = data?.msg_info;
          this.nativeGroupMuteOff = data?.errcode === 0 && info != null && typeof info === 'object'
            && !Array.isArray(info) && [undefined, 0, '0'].includes(info.group_chat_disabled);
        }
        return response;
      };
      this.client = await createNodeClient({ ...sdk, wireProfile }, { ...runtime, fetch });
      const policy = await this.client.bootstrap();
      if (this.disposed) return this.state();
      if (policy.customLoginRequired) throw new InteropError('CUSTOM_LOGIN_REQUIRED');
      this.captchaRequired = policy.captchaRequired;
      this.phase = policy.captchaRequired ? 'captcha' : 'password';
      return this.state();
    });
  }

  captcha() {
    if (!this.captchaRequired || !['captcha', 'failed'].includes(this.phase) || this.client.status.http.sessionPresent) {
      return this.state();
    }
    return this.job('captcha', async () => {
      this.challenge = null;
      const { bytes, mimeType } = await this.client.captcha({ refresh: true });
      if (this.disposed) return this.state();
      this.challenge = randomUUID();
      return { ...this.state(), challenge: this.challenge, image: 'data:' + mimeType + ';base64,' + Buffer.from(bytes).toString('base64') };
    });
  }

  login(parameters) {
    if (!['password', 'captcha'].includes(this.phase) || this.busy) return this.state();
    if (this.captchaRequired && (!this.challenge || parameters.challenge !== this.challenge)) {
      throw new InteropError('EMOBILE_CAPTCHA_EXPIRED');
    }
    this.challenge = null;
    return this.job('authenticating', async () => {
      this.nativeGroupMuteOff = false;
      const { username, password, answer, tenantId, directoryUserId } = parameters;
      await this.client.loginPassword({ username, password, captchaText: answer });
      if (this.disposed) return this.state();
      this.owner = { username, tenantId, directoryUserId };
      await this.client.prepareMessages();
      return this.bind();
    });
  }

  reconnect() {
    if (!this.client || !this.owner || !['closed', 'failed'].includes(this.phase)) return this.state();
    return this.job('reconnecting', async () => {
      this.stopEvents();
      await this.client.refreshMessaging();
      return this.bind();
    });
  }

  async bind() {
    if (this.disposed) return this.state();
    const prepared = this.client.messageIdentity();
    if (prepared.phase !== 'prepared' || !prepared.messageUserId
      || !await this.site.matchesOwner(this.client, prepared.messageUserId, this.owner)) {
      throw new InteropError('EMOBILE_IDENTITY_UNVERIFIED');
    }
    if (this.disposed) return this.state();
    this.generation = randomUUID();
    this.targets.clear();
    this.sequence = 0;
    this.merge = new MessageMergeIndex({ sourceKey: 'emobile', accountKey: prepared.messageUserId });
    this.unlisten = this.client.onMessage((message) => {
      if (this.phase !== 'ready' || !this.bound() || message.accountId !== this.proof.messageUserId) return;
      if (message.kind === 'receipt' || message.kind === 'message-error') {
        this.logMediaMatch(message, message.kind);
        return;
      }
      if (message.objectName === messageTypes.status) {
        this.recordPeerReceipt(message);
        return;
      }
      if (message.objectName === messageTypes.system || message.objectName === messageTypes.clear) return;
      this.receiveMessage(message);
    });
    this.unstatus = this.client.messages.onStatus(({ state, code }) => {
      if (!['ready', 'verified'].includes(this.phase) || !['closed', 'failed'].includes(state)) return;
      this.phase = state;
      this.code = code;
      this.stopEvents();
    });
    await this.client.connect();
    if (this.disposed) return this.state();
    this.proof = prepared;
    if (!this.bound()) throw new InteropError('EMOBILE_IDENTITY_UNVERIFIED');
    this.phase = 'verified';
    return this.state();
  }

  bound() {
    const identity = this.client.messageIdentity();
    return this.proof && identity.phase === 'bound' && identity.bindingVerified
      && identity.generation === this.proof.generation && identity.messageUserId === this.proof.messageUserId;
  }

  activate(generation) {
    if (this.generation === generation && this.phase === 'verified') {
      if (!this.bound()) throw new InteropError('EMOBILE_IDENTITY_UNVERIFIED');
      this.phase = 'ready';
    }
    return this.state();
  }

  requireReady() {
    if (this.disposed || this.phase !== 'ready' || !this.bound()) throw new InteropError('EMOBILE_NOT_CONNECTED');
  }

  targetKey(targetId, isGroup) {
    return JSON.stringify([isGroup, targetId]);
  }

  appendEvent(event) {
    this.events.push(event);
    if (this.events.length > BUFFER_SIZE) this.events.shift();
    this.wake();
  }

  receiveMessage(message) {
    if (!message.conversationId) return;
    const incomingDirect = message.direction === 'incoming' && !message.isGroup;
    const directNotification = !message.isGroup && this.targets.get(this.targetKey(message.conversationId, false))?.isNotification;
    const notificationPair = !message.isGroup && !directNotification ? this.visiblePair(message.conversationId, true) : undefined;
    const notification = directNotification || notificationPair !== undefined;
    const notificationRoute = incomingDirect && !message.isSync && message.legacy?.to === this.proof.messageUserId
      && message.senderId === message.conversationId;
    if ((incomingDirect || notification) && !notificationRoute) return;
    const sentPair = message.direction === 'outgoing' && !message.isGroup
      ? message.idAliases.map((id) => this.pairedSends.get(JSON.stringify([message.conversationId, id]))).find(Boolean)
      : undefined;
    const pair = sentPair ?? notificationPair ?? (incomingDirect && !notification ? this.visiblePair(message.conversationId) : undefined);
    const item = this.project(pair ? { ...message, conversationId: pair } : message);
    if (!item) return;
    const key = this.targetKey(item.targetId, item.isGroup);
    if (!this.targets.has(key)) {
      this.targets.set(key, {
        targetId: item.targetId, isGroup: item.isGroup, title: item.isGroup ? '旧群聊' : '旧联系人',
        personKey: null, timestamp: null, unresolved: true,
      });
    }
    const sequence = ++this.sequence;
    if (message.direction === 'incoming' && !message.offline) this.recordUnread(key, item, sequence);
    const applicationRoute = notificationRoute && (notification || item.targetId === message.senderId)
      && String(message.extra?.show_in_pc) !== '0';
    const notificationContent = applicationRoute && !notification
      ? projectContent(message, item.attachment, true, this.notificationOrigin) : undefined;
    this.appendEvent({ sequence, item, notificationRoute: applicationRoute, notificationContent });
  }

  peerReadEntry(peer, id) {
    const key = JSON.stringify([peer, id]);
    const entry = this.peerReads.get(key) ?? { read: false, targets: new Set() };
    this.peerReads.delete(key);
    this.peerReads.set(key, entry);
    if (this.peerReads.size > PEER_RECEIPT_LIMIT) this.peerReads.delete(this.peerReads.keys().next().value);
    return entry;
  }

  rememberPeerReadTargets(peer, targetId, ids) {
    let read = false;
    for (const id of ids) {
      const entry = this.peerReadEntry(peer, id);
      entry.targets.add(targetId);
      read ||= entry.read;
    }
    return read;
  }

  recordPeerReceipt(message) {
    const peer = message.senderId;
    if (this.config.readReceipts?.enabled !== true || message.kind !== 'business' || message.type !== 'chat'
      || message.isGroup || message.isSync || message.direction !== 'incoming'
      || !peer || peer !== message.conversationId || message.legacy?.to !== this.proof.messageUserId) return;
    this.recordPeerReadIds(peer, message.content);
  }

  recordPeerReadIds(peer, content) {
    if (typeof content !== 'string' || content.length > 64 * 1024) return;
    this.applyPeerReadIds(peer, new Set(content.split(',').map(id => receiptId(id.trim())).filter(Boolean)));
  }

  applyPeerReadIds(peer, ids) {
    const targets = new Map();
    for (const id of ids) {
      const entry = this.peerReadEntry(peer, id);
      if (entry.read) continue;
      entry.read = true;
      for (const targetId of entry.targets) {
        const target = this.targets.get(this.targetKey(targetId, false));
        if (!target || target.isNotification || this.directPeerId(targetId) !== peer) continue;
        const aliases = targets.get(targetId) ?? [];
        aliases.push(id);
        targets.set(targetId, aliases);
      }
    }
    if (!targets.size) return;
    const peerReceipts = [...targets].map(([targetId, aliases]) => ({ targetId, aliases }));
    this.appendEvent({ sequence: ++this.sequence, peerReceipts });
    console.info('im stage=peer_receipt source=emobile result=matched conversations=%d', targets.size);
  }

  readReceiptPeer(message) {
    if (this.config.readReceipts?.enabled !== true || message.isGroup || message.direction !== 'outgoing'
      || message.senderId !== this.proof.messageUserId
      || !receiptMessage(message)
      || this.targets.get(this.targetKey(message.conversationId, false))?.isNotification) return null;
    const peer = this.directPeerId(message.conversationId);
    return peer === this.proof.messageUserId ? null : peer;
  }

  async queryPeerReadStates(target, messages, generation, signal) {
    const { enabled, namespace } = this.config.readReceipts ?? {};
    if (enabled !== true || typeof namespace !== 'string' || !namespace || signal.aborted) return null;
    this.requireReady();
    if (generation !== this.generation) throw new InteropError('EMOBILE_CONNECTION_CHANGED');
    const peer = this.directPeerId(target.targetId);
    if (!peer) return null;
    const ids = new Set();
    for (const message of messages) {
      if (this.readReceiptPeer(message) !== peer) continue;
      const nativeIds = receiptMessageIds(message);
      if (!this.rememberPeerReadTargets(peer, target.targetId, nativeIds)) {
        for (const id of nativeIds) ids.add(id);
      }
    }
    if (!ids.size) return null;
    const aliases = [...ids];
    const states = new Map();
    for (let start = 0; start < aliases.length; start += PEER_RECEIPT_BATCH_SIZE) {
      const batch = aliases.slice(start, start + PEER_RECEIPT_BATCH_SIZE);
      let reply;
      try {
        reply = await this.client.messages.query(namespace, { msgids: batch.join(',') },
          { timeoutMs: PEER_RECEIPT_TIMEOUT_MS });
      } catch (error) {
        if (!(error instanceof InteropError)) throw error;
        console.info('im stage=peer_read_query source=emobile result=unavailable code=%s', error.code);
      }
      this.requireReady();
      if (generation !== this.generation || signal.aborted) throw new InteropError('EMOBILE_CONNECTION_CHANGED');
      if (!reply || typeof reply !== 'object' || Array.isArray(reply)) continue;
      for (const id of batch) {
        const record = Object.hasOwn(reply, id) ? reply[id] : null;
        const read = Array.isArray(record?.read) && record.read.some(value => receiptId(value) === peer);
        const unread = Array.isArray(record?.unread) && record.unread.some(value => receiptId(value) === peer);
        if (read || unread) states.set(id, read && unread ? 'conflict' : read ? 'read' : 'unread');
      }
    }
    console.info('im stage=peer_read_query source=emobile result=projected requested=%d records=%d', ids.size, states.size);
    return states;
  }

  unreadEntry(key) {
    let entry = this.unread.get(key);
    if (!entry) {
      entry = { base: 0, baseLoaded: false, keys: new Map() };
      this.unread.set(key, entry);
    }
    return entry;
  }

  unreadState() {
    const unread = {};
    for (const [key, entry] of this.unread) {
      const count = entry.base + entry.keys.size;
      if (count > 0) unread[key] = count;
    }
    return { unread, unreadVersion: this.unreadVersion };
  }

  recordUnread(key, item, sequence) {
    const entry = this.unreadEntry(key);
    const before = entry.keys.size;
    let arrival = entry.keys.get(item.key) ?? sequence;
    for (const mergedKey of item.mergedKeys) {
      arrival = Math.min(arrival, entry.keys.get(mergedKey) ?? sequence);
      entry.keys.delete(mergedKey);
    }
    const seenEarlier = this.events.some(({ sequence: earlier, item: previous }) => earlier < arrival
      && previous && !previous.outgoing && (previous.key === item.key || item.mergedKeys.includes(previous.key)));
    if (seenEarlier) entry.keys.delete(item.key);
    else entry.keys.set(item.key, arrival);
    if (entry.keys.size !== before) this.unreadVersion += 1;
  }

  markRead(key, sequence) {
    const entry = this.unreadEntry(key);
    const before = entry.base + entry.keys.size;
    entry.base = 0;
    entry.baseLoaded = true;
    for (const [messageKey, arrival] of entry.keys) {
      if (arrival <= sequence) entry.keys.delete(messageKey);
    }
    const cleared = before - entry.keys.size;
    if (cleared > 0) {
      this.unreadVersion += 1;
      this.wake();
      console.info('im stage=mark_read source=emobile result=read cleared=%d', cleared);
    }
    return this.unreadState();
  }

  directPeerId(targetId) {
    if (!targetId.includes(',')) return targetId;
    const pair = /^(\d+),(\d+)$/u.exec(targetId);
    if (!pair) return null;
    const self = String(this.proof.messageUserId);
    if (pair[1] === self) return pair[2];
    return pair[2] === self ? pair[1] : null;
  }

  notificationSourceId(targetId) {
    if (!targetId.includes(',')) return targetId;
    const pair = /^([^,\s]+),([^,\s]+)$/u.exec(targetId);
    const self = this.proof.messageUserId;
    if (!pair || pair[1] === pair[2]) return null;
    return pair[1] === self ? pair[2] : pair[2] === self ? pair[1] : null;
  }

  visiblePair(peer, application = false) {
    if (!peer) return undefined;
    let pair;
    for (const { targetId, isGroup, isNotification } of this.targets.values()) {
      if (isGroup || (isNotification === true) !== application || !targetId.includes(',')) continue;
      const source = application ? this.notificationSourceId(targetId) : this.directPeerId(targetId);
      if (source !== peer) continue;
      if (pair) return application ? pair : undefined;
      pair = targetId;
    }
    return pair;
  }

  nativeConversations({ conversations }) {
    const exact = new Map();
    const byPeer = new Map();
    for (const row of Array.isArray(conversations) ? conversations : []) {
      const targetType = nativeTargetType(row?.targettype);
      if (targetType === null || String(row.isdel) === '1') continue;
      const { targetid, unreadcount } = row;
      if (typeof targetid !== 'string' && !Number.isSafeInteger(targetid)) continue;
      const count = typeof unreadcount === 'string' && /^\d+$/.test(unreadcount) ? Number(unreadcount) : unreadcount;
      const entry = {
        row, targetType, unread: Number.isSafeInteger(count) && count >= 0 ? count : undefined,
        summary: notificationText(row.sharetypename, 80),
      };
      const nativeId = String(targetid);
      exact.set(this.targetKey(nativeId, targetType === 1), entry);
      if (targetType === 0 && nativeId.includes(',')) {
        const peer = this.directPeerId(nativeId);
        if (peer) {
          const peerKey = this.targetKey(peer, false);
          if (!byPeer.has(peerKey)) byPeer.set(peerKey, entry);
        }
      }
    }
    return { exact, byPeer };
  }

  remember(items, snapshotSequence, nativeRows) {
    let projected = 0;
    let changed = false;
    const remembered = [];
    for (const { targetId: rawTargetId, isGroup, title, personKey, timestamp, unread, isNotification, targetType, summary } of items) {
      const rawKey = this.targetKey(rawTargetId, isGroup);
      const native = nativeRows?.exact.get(rawKey);
      const rawPrevious = this.targets.get(rawKey);
      const sourceId = isGroup ? null : this.notificationSourceId(rawTargetId);
      const canonical = sourceId ? this.targets.get(this.targetKey(sourceId, false)) : undefined;
      const knownPair = sourceId && !rawPrevious?.isNotification && !canonical?.isNotification && this.visiblePair(sourceId, true);
      const notification = !isGroup && (isNotification === true || rawPrevious?.isNotification
        || canonical?.isNotification || knownPair || NOTIFICATION_TARGET_TYPES.has(native?.targetType));
      if (notification && !sourceId) continue;
      if (!notification && !isGroup && !this.directPeerId(rawTargetId)) continue;
      // Keep one workspace route for an app, including any live items buffered before it was recognized.
      let targetId = rawTargetId;
      if (notification && !rawPrevious?.isNotification) {
        const buffered = canonical && sourceId !== rawTargetId && this.events.some(({ item, notificationRoute }) =>
          notificationRoute && item.targetId === sourceId && item.senderId === sourceId);
        if (knownPair) targetId = knownPair;
        else if (canonical?.isNotification || canonical?.unresolved || buffered) targetId = sourceId;
      }
      const key = this.targetKey(targetId, isGroup);
      const previous = this.targets.get(key);
      const nativeType = native?.targetType ?? previous?.nativeType;
      const declaredType = nativeTargetType(targetType);
      const historyType = nativeType === 111 && previous?.nativeType === 111 && previous.targetType === 0 ? 0 : nativeType;
      const preview = notification && native && (timestamp ?? 0) >= (previous?.timestamp ?? 0)
        ? nativeNotificationPreview(native.row, this.notificationOrigin)
        : { preview: previous?.notificationPreview, link: previous?.notificationLink };
      let chatSummary;
      if (!notification) {
        const peerAlias = !isGroup && !native
          ? nativeRows?.byPeer.get(this.targetKey(this.directPeerId(rawTargetId), false))
          : undefined;
        const summaryNative = native ?? peerAlias;
        const chatMeta = summaryNative ? nativeChatVisibility(summaryNative.row) : { allowed: true, summary: '' };
        const freshChatSummary = chatMeta.allowed ? (safeSummaryText(summary, 120) || chatMeta.summary) : '';
        if ((timestamp ?? 0) >= (previous?.timestamp ?? 0)) {
          if (!chatMeta.allowed) chatSummary = '';
          else if (freshChatSummary) chatSummary = freshChatSummary;
          else if (previous?.summary !== undefined) chatSummary = previous.summary;
        } else if (previous?.summary !== undefined) {
          chatSummary = previous.summary;
        } else if (freshChatSummary) {
          chatSummary = freshChatSummary;
        }
      }
      const item = notification ? {
        targetId, isGroup, title: previous?.isNotification && isNotification !== true && !native ? previous.title : title,
        timestamp: Math.max(timestamp ?? 0, previous?.timestamp ?? 0) || null,
        isNotification: true, summary: notificationText(summary, 160) || native?.summary || previous?.summary || '',
        notificationPreview: preview.preview ?? '', notificationLink: preview.link ?? '',
        targetType: historyType ?? (declaredType === 1 ? null : declaredType) ?? previous?.targetType ?? 0,
      } : {
        targetId, isGroup, title, personKey,
        timestamp: Math.max(timestamp ?? 0, previous?.timestamp ?? 0) || null,
        ...(chatSummary !== undefined && { summary: chatSummary }),
      };
      const avatarContactId = isGroup || notification ? null : this.directPeerId(targetId);
      if (avatarContactId) {
        item.avatarGeneration = this.generation;
        item.peerKey = createHash('sha256').update(`peer\0${this.generation}\0${avatarContactId}`).digest('hex').slice(0, 24);
        item.peerKeyGeneration = this.generation;
        item.isSelf = avatarContactId === String(this.proof.messageUserId);
      }
      this.targets.set(key, { ...item, avatarContactId, ...(notification && { nativeType }) });
      const nativeCount = notification || native?.targetType === Number(isGroup) ? native?.unread : undefined;
      const count = Number.isSafeInteger(unread) && unread >= 0 ? unread : nativeCount;
      if (snapshotSequence !== undefined && count !== undefined) {
        projected += 1;
        const entry = this.unreadEntry(key);
        if (!entry.baseLoaded) {
          // Preserve arrivals after the request started. The count has no upstream cursor.
          let beforeSnapshot = 0;
          for (const arrival of entry.keys.values()) {
            if (arrival <= snapshotSequence) beforeSnapshot += 1;
          }
          entry.base = Math.max(0, count - beforeSnapshot);
          entry.baseLoaded = true;
          changed ||= entry.base > 0;
        }
      }
      remembered.push(item);
    }
    if (snapshotSequence !== undefined) {
      console.info('im stage=unread_baseline source=emobile result=read projected=%d', projected);
    }
    if (changed) {
      this.unreadVersion += 1;
      this.wake();
    }
    return remembered;
  }

  notificationMergedKeys(key, keys) {
    if (!keys.length) return this.notificationMerges.get(key) ?? keys;
    // The SDK reports absorbed keys once. Keep those hints while the corresponding live events can be replayed.
    const merged = new Set(this.notificationMerges.get(key));
    for (const absorbed of keys) {
      merged.add(absorbed);
      for (const previous of this.notificationMerges.get(absorbed) ?? []) merged.add(previous);
      this.notificationMerges.delete(absorbed);
    }
    for (const event of this.events) {
      if (event.notificationRoute && merged.has(event.item.key)) event.notificationRoute = false;
    }
    this.notificationMerges.delete(key);
    this.notificationMerges.set(key, [...merged]);
    if (this.notificationMerges.size > BUFFER_SIZE) this.notificationMerges.delete(this.notificationMerges.keys().next().value);
    return this.notificationMerges.get(key);
  }

  project(message, history, readStates) {
    if (!displayableMessage(message)) return null;
    const { conversationId: targetId, isGroup, senderId } = message;
    const target = this.targets.get(this.targetKey(targetId, isGroup));
    const isNotification = target?.isNotification === true;
    if (isNotification && (message.direction !== 'incoming' || senderId !== this.notificationSourceId(targetId)
      || String(message.extra?.show_in_pc) === '0')) return null;
    // A direct sender may resolve to an application. Keep its raw text in the connector until the route is known.
    const unresolvedIncoming = !isGroup && message.direction === 'incoming' && (!target || target.unresolved);
    const item = this.merge.observe(message);
    const opaque = (key) => createHash('sha256').update(this.generation).update(key).digest('hex');
    const time = message.sendTime == null ? null : this.site.messageTime(message.sendTime);
    const key = item.key ? opaque(item.key) : 'unkeyed:' + ++this.anonymous;
    const mergedKeys = item.mergedKeys.map(opaque);
    const outgoing = message.direction === 'outgoing';
    const sourceKey = !isNotification && !unresolvedIncoming && message.kind === 'text' && item.key
      && typeof message.content === 'string' && message.content.trim() && senderId
      && this.rememberSourceMessage(key, message, history);
    this.replyTargets.set(key, this.targetKey(targetId, isGroup));
    if (this.replyTargets.size > 10_000) this.replyTargets.delete(this.replyTargets.keys().next().value);
    const senderAvatar = isGroup && senderId && message.kind !== 'unsupported-private'
      ? this.rememberGroupSenderAvatar(targetId, senderId) : null;
    const attachment = this.projectAttachment(message, opaque(key));
    const peer = this.readReceiptPeer(message);
    const senderIsPeer = !isNotification && !isGroup && !outgoing && senderId === this.directPeerId(targetId);
    const ownReadState = senderIsPeer && message.offline === false && receiptMessage(message) ? 'unread' : undefined;
    const ids = peer ? receiptMessageIds(message) : [];
    const queried = new Set(ids.map(id => readStates?.get(id)).filter(Boolean));
    const queriedState = queried.size === 1 && !queried.has('conflict') ? queried.values().next().value : undefined;
    const knownRead = peer && this.rememberPeerReadTargets(peer, targetId, ids);
    const peerReadState = knownRead ? 'read' : queriedState;
    if (peer && peerReadState === 'read') this.applyPeerReadIds(peer, ids);
    const content = projectContent(message, attachment, isNotification, this.notificationOrigin);
    if (unresolvedIncoming && message.kind === 'text') content.text = projectCard(message, true)?.title ?? '旧端消息';
    const aliases = message.idAliases ?? [];
    return {
      key,
      originalId: message.logicalId ?? message.id,
      aliases: ids.length ? [...new Set([...aliases, ...ids])] : aliases,
      mergedKeys: isNotification || (unresolvedIncoming && senderId === targetId)
        ? this.notificationMergedKeys(key, mergedKeys) : mergedKeys,
      targetId, isGroup, senderId, outgoing,
      senderIsPeer,
      timestamp: time ?? null, receivedAt: Date.now(),
      ...content,
      kind: message.kind === 'unsupported-private' ? 'private' : message.objectName ?? message.kind,
      ...(sourceKey && { sourceKey }),
      ...(senderAvatar && { senderAvatar }),
      ...(attachment && { attachment }),
      ...(isNotification && { isNotification }),
      ...(peerReadState && { peerReadState }),
      ...(ownReadState && { recipientReadState: ownReadState }),
    };
  }

  rememberSourceMessage(key, message, history) {
    if (!message.idAliases?.length) return null;
    const aliases = [...message.idAliases].sort();
    const target = this.targetKey(message.conversationId, message.isGroup);
    // The SDK's timeline merge key alone does not bind the actual sender.
    const sourceKey = createHash('sha256')
      .update(JSON.stringify([key, target, message.senderId, aliases])).digest('hex');
    const previous = this.sourceMessages.get(sourceKey);
    this.sourceMessages.delete(sourceKey);
    this.sourceMessages.set(sourceKey, {
      key, target, senderId: message.senderId, aliases,
      history: history ?? previous?.history,
    });
    if (this.sourceMessages.size > 10_000) {
      this.sourceMessages.delete(this.sourceMessages.keys().next().value);
    }
    return sourceKey;
  }

  async readSource({ messageKey, generation }, signal) {
    const source = this.sourceMessages.get(messageKey);
    const target = source && this.targets.get(source.target);
    if (generation !== this.generation || !target || target.isNotification) {
      throw new InteropError('EMOBILE_SOURCE_NOT_FOUND');
    }
    const { targetId, isGroup } = target;
    const historyTargetId = isGroup ? targetId : this.directPeerId(targetId);
    if (!historyTargetId) throw new InteropError('EMOBILE_SOURCE_NOT_FOUND');
    const sourceVisible = () => {
      const current = this.targets.get(source.target);
      return generation === this.generation && !signal.aborted && current && !current.isNotification;
    };
    if (target.unresolved && !isGroup) {
      const person = await this.site.target(this.client, { targetId: historyTargetId, isGroup }, this.owner.tenantId);
      this.requireReady();
      if (!sourceVisible() || person?.targetId !== historyTargetId || person.isGroup || person.isNotification) {
        throw new InteropError('EMOBILE_SOURCE_NOT_FOUND');
      }
    }
    const options = { targetId: historyTargetId, isGroup, pageSize: 20 };
    let cursor = source.history?.cursor;
    for (let pageNumber = 0; pageNumber < SOURCE_LOOKUP_PAGES; pageNumber += 1) {
      if (cursor !== undefined) options.lastTime = cursor;
      const raw = await this.client.history(options);
      this.requireReady();
      if (!sourceVisible()) throw new InteropError('EMOBILE_SOURCE_NOT_FOUND');
      const page = projectHistory(raw, {
        ...options, selfUserId: this.proof.messageUserId,
        profile: { textType: messageTypes.text, ...this.wireProfile },
      });
      const matches = page.items.filter(item => item.idAliases?.some(alias => source.aliases.includes(alias)));
      if (matches.length > 0) {
        const [message] = matches;
        if (matches.length !== 1 || message.senderId !== source.senderId || message.kind !== 'text'
          || typeof message.content !== 'string' || !message.content.trim()) {
          throw new InteropError('EMOBILE_SOURCE_NOT_FOUND');
        }
        console.info('im stage=source_read source=emobile result=read');
        return { messageKey: source.key, text: message.content };
      }
      cursor = historyCursor(page.nextCursor, cursor);
      if (cursor === null) break;
    }
    throw new InteropError('EMOBILE_SOURCE_NOT_FOUND');
  }

  rememberGroupSenderAvatar(groupId, senderId) {
    const targetId = 'group-sender:' + createHash('sha256')
      .update(JSON.stringify([this.generation, groupId, senderId])).digest('hex');
    this.groupSenderAvatars.delete(targetId);
    this.groupSenderAvatars.set(targetId, { groupId, senderId });
    if (this.groupSenderAvatars.size > 10_000) {
      this.groupSenderAvatars.delete(this.groupSenderAvatars.keys().next().value);
    }
    return { targetId, generation: this.generation };
  }

  projectAttachment(message, reference) {
    if (message.kind !== 'business') return null;
    const { conversationId, isGroup, extra, payload } = message;
    let attachment, body;
    if (message.objectName === messageTypes.img) {
      const { imgUrl, thumbnailId } = extra;
      const imgUri = payload.imgUri;
      const content = typeof message.content === 'string' && message.content.length <= MAX_THUMBNAIL_BYTES * 2
        ? message.content : undefined;
      const hasOriginal = Boolean(imgUrl || imgUri);
      const hasThumbnail = Boolean(content || thumbnailId);
      body = { imgUri, content, extra: { imgUrl, thumbnailId } };
      attachment = { kind: 'image', hasOriginal, hasThumbnail };
    } else if (message.objectName === messageTypes.file) {
      const name = [extra.file_name, message.content].find(value => typeof value === 'string' && value.trim());
      const size = Number.isSafeInteger(extra.fileSize) && extra.fileSize >= 0 ? extra.fileSize : null;
      body = { extra: { fileid: extra.fileid, file_name: name } };
      attachment = { kind: 'file', name, size };
    } else return null;
    const variants = attachment.kind === 'image'
      ? { thumbnail: attachment.hasThumbnail, original: attachment.hasOriginal }
      : { thumbnail: false, original: Boolean(body.extra.fileid) };
    if (!variants.thumbnail && !variants.original) return attachment;
    if (isGroup) {
      // Messages with the same merge key can carry different group media.
      const original = variants.original ? [body.extra.fileid, body.extra.imgUrl, body.imgUri] : null;
      const thumbnail = variants.thumbnail ? [body.extra.thumbnailId, body.content] : null;
      reference = createHash('sha256').update(JSON.stringify([reference, original, thumbnail])).digest('hex');
    }
    attachment.reference = reference;
    this.attachments.delete(reference);
    this.attachments.set(reference, {
      kind: attachment.kind,
      message: { ...body, isGroup, conversationId },
      variants,
    });
    if (this.attachments.size > BUFFER_SIZE) this.attachments.delete(this.attachments.keys().next().value);
    return attachment;
  }

  readableAttachment({ reference, variant }) {
    this.requireReady();
    const attachment = this.attachments.get(reference);
    if (!attachment || !this.targets.has(this.targetKey(attachment.message.conversationId, attachment.message.isGroup))) {
      throw new InteropError('EMOBILE_ATTACHMENT_NOT_VISIBLE');
    }
    if ((variant !== 'thumbnail' && variant !== 'original') || !attachment.variants[variant]) {
      throw new InteropError('ATTACHMENT_VARIANT_UNAVAILABLE');
    }
    return attachment;
  }

  async streamAttachment(request, response, signal) {
    const { variant } = request;
    const generation = this.generation;
    const attachment = this.readableAttachment(request);
    const allowed = () => {
      if (this.generation !== generation) throw new InteropError('EMOBILE_CONNECTION_CHANGED');
      if (signal.aborted) throw new InteropError('EMOBILE_REQUEST_CANCELLED');
      this.readableAttachment(request);
    };
    const file = await this.client.getChatAttachment({
      message: attachment.message, kind: attachment.kind, variant,
      ...(attachment.message.isGroup && { groupId: attachment.message.conversationId }),
      ...(variant === 'thumbnail' && { maxBytes: MAX_THUMBNAIL_BYTES }),
    });
    allowed();
    let mime = file.mimeType;
    if (attachment.kind === 'file' && (mime === 'application/pdf' || mime === 'application/octet-stream')) {
      const signature = Buffer.from(file.bytes.subarray(0, 5)).toString('latin1');
      mime = signature === '%PDF-' ? 'application/pdf' : 'application/octet-stream';
    }
    response.setHeader('Content-Type', mime);
    response.setHeader('Content-Length', file.bytes.length);
    response.setHeader('X-EMobile-Generation', generation);
    if (file.fileName) response.setHeader('X-EMobile-Filename', encodeURIComponent(file.fileName));
    const chunkSize = 64 * 1024;
    await pipeline(async function* () {
      for (let offset = 0; offset < file.bytes.length; offset += chunkSize) {
        allowed();
        yield file.bytes.subarray(offset, offset + chunkSize);
      }
    }, response, { signal });
    console.info('im stage=media_read source=emobile result=complete variant=%s', variant);
  }

  async nameGroupSenders(items) {
    return Promise.all(items.map(async (item) => {
      if (!item.isGroup || item.outgoing || !item.senderId) return item;
      let name = this.senderNames.get(item.senderId);
      if (!name) {
        name = this.site.target(this.client, { targetId: item.senderId, isGroup: false }, this.owner.tenantId)
          .then((person) => person?.title ? { senderName: person.title, senderKey: person.personKey } : null)
          .catch((error) => {
            if (!(error instanceof InteropError)) throw error;
            console.info('im stage=%s source=emobile result=failed code=%s', 'group_sender_name', error.code);
            return null;
          });
        this.senderNames.set(item.senderId, name);
      }
      const person = await name;
      return person ? { ...item, ...person } : item;
    }));
  }

  sendTarget({ targetId, isGroup, generation, replyKey }) {
    const key = this.targetKey(targetId, isGroup);
    const target = this.targets.get(key);
    if (!target) throw new InteropError('EMOBILE_TARGET_NOT_VISIBLE');
    if (target.isNotification) throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
    if (generation !== this.generation) throw new InteropError('EMOBILE_CONNECTION_CHANGED');
    if (replyKey && this.replyTargets.get(replyKey) !== key) {
      throw new InteropError('EMOBILE_REPLY_UNVERIFIED');
    }
    const peer = isGroup ? targetId : this.directPeerId(targetId);
    if (peer === null) throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
    return peer;
  }

  rememberSend(targetId, peer, messageId, isGroup) {
    if (!isGroup && this.config.readReceipts?.enabled === true && receiptId(messageId)) {
      this.rememberPeerReadTargets(peer, targetId, [messageId]);
    }
    if (peer === targetId) return;
    this.pairedSends.set(JSON.stringify([peer, messageId]), targetId);
    if (this.pairedSends.size > 10_000) this.pairedSends.delete(this.pairedSends.keys().next().value);
  }

  logMediaMatch(message, result) {
    const peer = result === 'archived' && !message.isGroup
      ? this.directPeerId(message.conversationId) : message.conversationId;
    for (const action of this.mediaSends.values()) {
      if (action.generation !== this.generation || action.peer !== peer || action.isGroup !== message.isGroup) continue;
      const caption = action.text;
      if (caption?.messageId && message.idAliases.includes(caption.messageId)) {
        if (!caption.loggedResults.has(result)) {
          caption.loggedResults.add(result);
          console.info('im stage=media_caption source=emobile result=%s', result);
        }
        return;
      }
      if (result === 'receipt' && action.files.some(part => part.phase === 'queued' && part.messageId === message.id)) {
        console.info('im stage=media_receipt source=emobile result=matched');
        return;
      }
    }
  }

  messageExtra(messageId, recipients) {
    return {
      senderid: this.proof.messageUserId, msg_id: messageId, receiverids: recipients,
      countids: '', bubblecolor: '', issetted: '',
    };
  }

  sendText(parameters) {
    if (parameters.isGroup) return this.client.sendText(parameters);
    // Keep the API's compact UUID stable when writing its native form.
    const id = parameters.messageId?.replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/u, '$1-$2-$3-$4-$5') ?? randomUUID();
    return this.client.sendText({
      ...parameters, messageId: id, extra: { ...this.messageExtra(id, parameters.targetId), msg_at_userid: [] },
    });
  }

  checkMediaSend(action, signal) {
    this.requireReady();
    if (action.generation !== this.generation || action.expiresAt <= Date.now()) {
      throw new InteropError('EMOBILE_MEDIA_PROGRESS_LOST');
    }
    if (signal.aborted) throw new InteropError('EMOBILE_REQUEST_CANCELLED');
    const peer = this.sendTarget(action);
    if (peer !== action.peer) throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
  }

  async mediaRecipients(action, files, signal, withText = false) {
    const { peer, isGroup } = action;
    if (isGroup) {
      if (action.text && !this.site.canSendGroup) throw new InteropError('EMOBILE_GROUP_MEDIA_TEXT_UNAVAILABLE');
      const canSend = this.site.canSendGroup
        ? await this.site.canSendGroup(this.client, peer, this.owner.tenantId) : this.nativeGroupMuteOff;
      if (canSend !== true) throw new InteropError('EMOBILE_FILE_SHARE_UNVERIFIED');
      const group = await this.client.directory('group', { groupid: peer });
      this.checkMediaSend(action, signal);
      if (group.groupid !== peer || group.status !== 1 || !Array.isArray(group.memberlist)) {
        throw new InteropError('EMOBILE_FILE_SHARE_UNVERIFIED');
      }
      const ids = group.memberlist.map(member => member?.base_user_id);
      if (!ids.includes(this.proof.messageUserId) || ids.some(id => typeof id !== 'string' || !id.trim() || id.includes(','))) {
        throw new InteropError('EMOBILE_FILE_SHARE_UNVERIFIED');
      }
      return [...new Set(ids)].sort().join(',');
    }
    const person = await this.site.target(this.client, { targetId: peer, isGroup: false }, this.owner.tenantId);
    if (person?.targetId !== peer || person.isGroup || person.isNotification) {
      throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
    }
    if (this.site.canShareDirectFiles && await this.site.canShareDirectFiles(this.client, this.owner, peer, files) !== true) {
      throw new InteropError('EMOBILE_FILE_SHARE_UNVERIFIED');
    }
    if (withText && this.site.nativeDirectTextAllowed?.(this.owner, peer) !== true) {
      await this.client.directory('chatRight', { id: peer });
    }
    this.checkMediaSend(action, signal);
    return peer;
  }

  sweepExpiredMediaSends() {
    for (const [id, pending] of this.mediaSends) {
      if (pending.expiresAt <= Date.now()) this.mediaSends.delete(id);
    }
  }

  async prepareMedia(request, signal) {
    const { targetId, isGroup, generation, replyKey, text, files } = request;
    if (files.some(file => file.contentType.startsWith('image/')
      && (!file.inlineThumbnail || (this.config.chatImageThumbnailMode ?? 'inline') !== 'inline'))) {
      throw new InteropError('EMOBILE_IMAGE_CONTRACT_UNAVAILABLE');
    }
    const action = {
      targetId, isGroup, generation, replyKey, peer: this.sendTarget(request),
      expiresAt: Math.min(this.expiresAt, Date.now() + MEDIA_SEND_LIFETIME_MS),
      text: text && {
        phase: 'ready', digest: createHash('sha256').update(text).digest('hex'), loggedResults: new Set(),
      },
      files: files.map(file => ({ phase: 'ready', file })),
    };
    await this.mediaRecipients(action, files, signal);
    this.sweepExpiredMediaSends();
    if (this.mediaSends.size >= MEDIA_SEND_LIMIT) throw new InteropError('EMOBILE_MEDIA_ACTION_LIMIT');
    const actionId = randomUUID();
    this.mediaSends.set(actionId, action);
    return { actionId };
  }

  mediaAction({ actionId, generation }, signal) {
    const action = this.mediaSends.get(actionId);
    if (!action || action.generation !== generation) throw new InteropError('EMOBILE_MEDIA_PROGRESS_LOST');
    this.checkMediaSend(action, signal);
    return action;
  }

  queueMediaPart(action, part, send) {
    if (part.phase === 'queued') return { messageId: part.messageId };
    if (part.phase === 'started') throw new InteropError('EMOBILE_MEDIA_PART_UNCONFIRMED');
    const uuid = randomUUID();
    part.messageId = action.isGroup && !part.file ? uuid.replaceAll('-', '') : uuid;
    part.phase = 'started';
    let messageId;
    try {
      ({ messageId } = send(part.messageId));
    } catch {
      throw new InteropError('EMOBILE_MEDIA_UNCONFIRMED');
    }
    this.rememberSend(action.targetId, action.peer, messageId, action.isGroup);
    part.phase = 'queued';
    console.info('im stage=%s source=emobile result=queued', part === action.text ? 'media_caption' : 'media_submit');
    return { messageId };
  }

  async submitMediaText(request, signal) {
    const action = this.mediaAction(request, signal);
    const part = action.text;
    if (!part || part.digest !== createHash('sha256').update(request.text).digest('hex')) {
      throw new InteropError('EMOBILE_MEDIA_ACTION_CHANGED');
    }
    if (part.phase === 'ready') await this.mediaRecipients(action, action.files.map(item => item.file), signal, true);
    const result = this.queueMediaPart(action, part, messageId =>
      this.sendText({ targetId: action.peer, isGroup: action.isGroup, text: request.text, messageId }));
    return { ...result, text: request.text };
  }

  async uploadMediaPart(request, stream, signal) {
    const action = this.mediaAction(request, signal);
    const part = action.files[request.index];
    if (!part || (action.text && !MEDIA_ADVANCEABLE_PHASES.has(action.text.phase))
      || action.files.slice(0, request.index).some(item => !MEDIA_ADVANCEABLE_PHASES.has(item.phase))) {
      throw new InteropError('EMOBILE_MEDIA_ACTION_CHANGED');
    }
    const { file } = part;
    const chunks = [];
    const expectedBytes = file.size + (file.inlineThumbnail?.size ?? 0);
    let size = 0;
    for await (const chunk of stream) {
      size += chunk.length;
      if (size > expectedBytes || size > MAX_MEDIA_BYTES + MAX_THUMBNAIL_BYTES) {
        throw new InteropError('EMOBILE_MEDIA_TOO_LARGE');
      }
      chunks.push(chunk);
    }
    const bytes = Buffer.concat(chunks, size);
    const original = bytes.subarray(0, file.size);
    const thumbnail = bytes.subarray(file.size);
    if (size !== expectedBytes || createHash('sha256').update(original).digest('hex') !== file.digest
      || (file.inlineThumbnail && createHash('sha256').update(thumbnail).digest('hex') !== file.inlineThumbnail.digest)) {
      throw new InteropError('EMOBILE_MEDIA_ACTION_CHANGED');
    }
    this.checkMediaSend(action, signal);
    if (part.phase === 'ready') {
      const recipients = await this.mediaRecipients(action, [file], signal);
      if (part.phase === 'ready') {
        const media = new File([original], file.name, { type: file.contentType });
        part.phase = 'uploading';
        let uploaded;
        try {
          const kind = file.contentType.startsWith('image/') ? 'image' : 'file';
          uploaded = await this.client.uploadMedia({
            media, type: kind, open: false,
            parameters: { from: kind, targetid: action.peer, touserids: recipients, togroupids: action.isGroup ? action.peer : '' },
          });
        } catch {
          part.phase = 'upload-unknown';
          throw new InteropError('EMOBILE_MEDIA_UNCONFIRMED');
        }
        try {
          part.payload = file.contentType.startsWith('image/')
            ? buildChatMediaPayload({
              kind: 'image', objectName: messageTypes.img, mediaId: uploaded.media_id,
              inlineThumbnail: thumbnail.toString('base64'),
            })
            : buildChatMediaPayload({
              kind: 'file', objectName: messageTypes.file, mediaId: uploaded.media_id,
              fileName: file.name, fileType: file.contentType, fileSize: file.size,
            });
        } catch (error) {
          part.phase = 'upload-unknown';
          if (error instanceof InteropError) throw new InteropError('EMOBILE_MEDIA_UNCONFIRMED');
          throw error;
        }
        part.recipients = recipients;
        part.commitRef = randomUUID();
        part.phase = 'uploaded';
        console.info('im stage=media_upload source=emobile result=uploaded');
      }
    }
    this.checkMediaSend(action, signal);
    if (part.phase === 'started' || part.phase === 'upload-unknown') {
      throw new InteropError('EMOBILE_MEDIA_PART_UNCONFIRMED');
    }
    if (part.phase !== 'uploaded' && part.phase !== 'queued') {
      throw new InteropError('EMOBILE_MEDIA_UNCONFIRMED');
    }
    return { commitRef: part.commitRef };
  }

  async submitMediaFile(request, signal) {
    const action = this.mediaAction(request, signal);
    const part = action.files[request.index];
    if (!part || !['uploaded', 'started', 'queued'].includes(part.phase)
      || request.commitRef !== part.commitRef) {
      throw new InteropError('EMOBILE_MEDIA_UNCONFIRMED');
    }
    const { file } = part;
    if (part.phase === 'uploaded') {
      try {
        const recipients = await this.mediaRecipients(action, [file], signal);
        if (recipients !== part.recipients) throw new InteropError('EMOBILE_FILE_SHARE_UNVERIFIED');
      } catch (error) {
        if (!(error instanceof InteropError) || part.phase !== 'uploaded'
          || error.code === 'EMOBILE_MEDIA_PROGRESS_LOST') throw error;
        console.info('im stage=media_submit source=emobile result=denied code=%s', error.code);
        throw new InteropError('EMOBILE_MEDIA_UPLOADED_NOT_SENT');
      }
    }
    return this.queueMediaPart(action, part, messageId => {
      const { payload } = part;
      delete part.payload;
      const extra = {
        ...JSON.parse(payload.extra), ...this.messageExtra(messageId, part.recipients), msg_at_userid: '',
      };
      return this.client.sendApplicationMessage({
        targetId: action.peer, isGroup: action.isGroup, messageId,
        payload: { ...payload, extra: JSON.stringify(extra) },
      });
    });
  }

  async read(op, request, signal) {
    this.requireReady();
    const generation = this.generation;
    let result;
    if (op === 'events') {
      this.sweepExpiredMediaSends();
      const gap = () => request.generation !== this.generation
        || request.sequence > this.sequence
        || request.sequence < this.sequence - this.events.length;
      if (!gap() && request.sequence === this.sequence
        && (request.unreadVersion === undefined || request.unreadVersion === this.unreadVersion)) {
        await new Promise(resolve => {
          const finish = () => {
            clearTimeout(timer);
            signal.removeEventListener('abort', finish);
            this.waiters.delete(finish);
            resolve();
          };
          const timer = setTimeout(finish, 15_000);
          this.waiters.add(finish);
          signal.addEventListener('abort', finish, { once: true });
        });
      }
      const hasGap = gap();
      const sequence = this.sequence;
      const unread = this.unreadState();
      const batch = hasGap || this.phase !== 'ready' ? [] : this.events
        .filter(event => event.sequence > request.sequence);
      const messages = batch.filter(event => event.item);
      const items = await this.nameGroupSenders(messages.map(event => event.item));
      if (generation !== this.generation || this.phase !== 'ready') {
        return { ...this.state(), gap: true, events: [], unread: {}, unreadVersion: 0 };
      }
      const events = items.flatMap((item, index) => {
        if (!this.targets.get(this.targetKey(item.targetId, item.isGroup))?.isNotification) return [item];
        return messages[index].notificationRoute
          ? [notificationEvent({ ...messages[index], item })] : [];
      });
      const peerReceipts = batch.flatMap(event => event.peerReceipts ?? []);
      return { ...this.state(), sequence, gap: hasGap, events, peerReceipts, ...unread };
    }
    if (op === 'prepareMedia') {
      result = await this.prepareMedia(request, signal);
    } else if (op === 'submitMediaText') {
      result = await this.submitMediaText(request, signal);
    } else if (op === 'submitMediaFile') {
      result = await this.submitMediaFile(request, signal);
    } else if (op === 'readSource') {
      result = await this.readSource(request, signal);
    } else if (op === 'avatar') {
      const { targetId } = request;
      const target = this.targets.get(this.targetKey(targetId, false));
      const groupSender = this.groupSenderAvatars.get(targetId);
      const directContactId = target?.avatarGeneration === generation ? target.avatarContactId : null;
      const groupContactId = groupSender && this.targets.has(this.targetKey(groupSender.groupId, true))
        ? groupSender.senderId : null;
      const avatarContactId = directContactId ?? groupContactId;
      if (request.generation !== generation || !avatarContactId) {
        throw new InteropError('EMOBILE_TARGET_NOT_VISIBLE');
      }
      let pending = this.avatarRequests.get(avatarContactId);
      if (!pending) {
        pending = this.client.getContactAvatar({ id: avatarContactId }).finally(() => {
          if (this.avatarRequests.get(avatarContactId) === pending) this.avatarRequests.delete(avatarContactId);
        });
        this.avatarRequests.set(avatarContactId, pending);
      }
      const image = await pending;
      this.requireReady();
      if (generation !== this.generation) throw new InteropError('EMOBILE_CONNECTION_CHANGED');
      console.info('im stage=avatar source=emobile result=%s target=%s',
        image ? 'read' : 'absent', directContactId ? 'direct' : 'group_sender');
      result = { avatar: image && { mimeType: image.mimeType, data: Buffer.from(image.bytes).toString('base64') } };
    } else if (op === 'markRead') {
      if (request.generation !== generation) throw new InteropError('EMOBILE_CONNECTION_CHANGED');
      const key = this.targetKey(request.targetId, request.isGroup);
      if (!this.targets.has(key)) throw new InteropError('EMOBILE_TARGET_NOT_VISIBLE');
      if (request.sequence > this.sequence) throw new InteropError('EMOBILE_INPUT_INVALID');
      result = this.markRead(key, request.sequence);
    } else if (op === 'conversations') {
      const snapshotSequence = this.sequence;
      const raw = request.cursor === undefined ? await this.client.conversations()
        : await this.client.conversationPage({ lasttime: request.cursor });
      this.requireReady();
      if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
      const nativeRows = this.nativeConversations(raw);
      const page = await this.site.conversations(this.client, raw, this.owner.tenantId);
      this.requireReady();
      if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
      result = {
        items: this.remember(page.items, snapshotSequence, nativeRows),
        nextCursor: advancing(page.nextCursor, request.cursor),
        ...this.unreadState(),
      };
    } else if (op === 'search') {
      const raw = await this.client.directory('searchUsersAndGroups', { keyword: request.query });
      const items = await this.site.contacts(this.client, raw, this.owner.tenantId);
      this.requireReady();
      if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
      result = { items: this.remember(items) };
    } else if (op === 'peer') {
      const { personKey } = request;
      const known = [...this.targets.values()].filter(target => !target.isGroup && !target.isNotification
        && target.personKey === personKey);
      const peers = new Set(known.map(target => this.directPeerId(target.targetId)));
      const [canonicalPeer] = peers;
      const peer = peers.size === 1 && canonicalPeer
        ? known.find(target => target.targetId === canonicalPeer)
          ?? known.reduce((latest, target) => (target.timestamp ?? 0) > (latest.timestamp ?? 0) ? target : latest)
        : null;
      const lookup = !known.length && this.site.resolvePerson
        ? await this.site.resolvePerson(this.client, personKey, this.owner.tenantId) : null;
      const resolved = peer ?? lookup?.target ?? (!known.length && !lookup
        ? await this.site.target(this.client, { targetId: personKey, isGroup: false }, this.owner.tenantId) : null);
      this.requireReady();
      if (generation !== this.generation) throw new InteropError('EMOBILE_CONNECTION_CHANGED');
      const application = resolved && this.targets.get(this.targetKey(resolved.targetId, false))?.isNotification;
      result = resolved && !resolved.isGroup && !resolved.isNotification && !application && resolved.personKey === personKey
        ? { items: this.remember([resolved]) } : { items: [], newOnly: lookup?.newOnly === true };
    } else if (op === 'history' || op === 'routeHistory' || op === 'send' || op === 'authorizeSend' || op === 'resolve') {
      const { targetId, isGroup } = request;
      const key = this.targetKey(targetId, isGroup);
      let target = this.targets.get(key);
      if (!target) throw new InteropError('EMOBILE_TARGET_NOT_VISIBLE');
      if (op === 'send' || op === 'authorizeSend') {
        const sendTargetId = this.sendTarget(request);
        if (op === 'send') {
          const { text, messageId } = request;
          result = { ...this.sendText({ targetId: sendTargetId, isGroup, text, messageId }), text };
          this.rememberSend(targetId, sendTargetId, result.messageId, isGroup);
          console.info('im stage=send source=emobile result=queued code=-');
        } else {
          if (isGroup) {
            if (await this.site.canSendGroup?.(this.client, targetId, this.owner.tenantId) !== true) {
              throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
            }
          } else {
            const peer = await this.site.target(this.client, { targetId: sendTargetId, isGroup }, this.owner.tenantId);
            if (peer?.targetId !== sendTargetId || peer.isGroup || peer.isNotification) {
              throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
            }
            const nativeTextAllowed = this.site.nativeDirectTextAllowed?.(this.owner, sendTargetId) === true;
            if (!nativeTextAllowed) await this.client.directory('chatRight', { id: sendTargetId });
          }
          this.requireReady();
          if (generation !== this.generation) throw new InteropError('EMOBILE_CONNECTION_CHANGED');
          console.info('im stage=authorize_send source=emobile result=accepted target=%s',
            isGroup ? 'group' : sendTargetId === targetId ? 'direct' : 'pair');
          result = {};
        }
      } else if (op === 'resolve') {
        const projected = target.unresolved
          ? await this.site.target(this.client, { targetId, isGroup }, this.owner.tenantId) : target;
        this.requireReady();
        if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
        if (projected?.isNotification && (projected.targetId !== targetId || projected.isGroup !== isGroup)) {
          throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
        }
        result = { items: projected ? this.remember([{ ...projected, targetId, isGroup }]) : [] };
      } else {
        if (target.isNotification && op !== 'history') throw new InteropError('EMOBILE_TARGET_UNVERIFIED');
        const historyTargetId = !isGroup
          ? target.isNotification ? this.notificationSourceId(targetId) : this.directPeerId(targetId) : targetId;
        if (historyTargetId === null) throw new InteropError('EMOBILE_TARGET_NOT_VISIBLE');
        const requireHistoryRoute = () => {
          this.requireReady();
          if (generation !== this.generation) throw new InteropError('EMOBILE_NOT_CONNECTED');
          const current = this.targets.get(key);
          if (!current || current.isNotification !== target.isNotification || current.targetType !== target.targetType) {
            throw new InteropError('EMOBILE_TARGET_ROUTE_CHANGED');
          }
        };
        const options = { targetId: historyTargetId, isGroup, pageSize: 20 };
        if (request.cursor !== undefined) options.lastTime = request.cursor;
        const history = target.isNotification && target.targetType !== 0
          ? await this.client.messages.query(this.wireProfile.historyNamespace, {
            targetId: historyTargetId, targetType: target.targetType, fromUserId: this.proof.messageUserId,
            lastTime: options.lastTime ?? 2 * Date.now(), pageSize: options.pageSize, isEM7: true,
          })
          : await this.client.history(options);
        requireHistoryRoute();
        const historyContext = {
          ...options, selfUserId: this.proof.messageUserId,
          profile: { textType: messageTypes.text, ...this.wireProfile },
        };
        let nativePage = projectHistory(history, historyContext);
        // Native app rows can use either historical route. Keep the chosen type with its continuation cursor.
        if (target.isNotification && target.nativeType === 111 && target.targetType === 111 && historyTargetId.startsWith('a_')
          && request.cursor === undefined && history.history.length === 0) {
          let ordinary;
          try { ordinary = await this.client.history(options); }
          catch (error) {
            if (!(error instanceof InteropError)) throw error;
            console.info('im stage=notification_history_route source=emobile result=unavailable code=%s', error.code);
          }
          requireHistoryRoute();
          if (Array.isArray(ordinary?.history) && ordinary.history.length > 0) {
            const candidate = projectHistory(ordinary, historyContext);
            if (candidate.items.some(item => item.senderId === historyTargetId && item.direction === 'incoming'
              && item.kind !== 'unsupported-private' && String(item.extra?.show_in_pc) !== '0' && displayableMessage(item))) {
              target = { ...this.targets.get(key), targetType: 0 };
              this.targets.set(key, target);
              nativePage = candidate;
            }
          }
        }
        for (const message of nativePage.items) {
          if (message.kind === 'text' && message.direction === 'outgoing') this.logMediaMatch(message, 'archived');
        }
        const page = historyTargetId === targetId ? nativePage
          : { ...nativePage, items: nativePage.items.map(item => ({ ...item, conversationId: targetId })) };
        const facts = !target.isNotification && request.cursor === undefined && page.omitted === 0
          ? await this.site.historyFacts(this.client, { targetId, isGroup }, page) : null;
        let readStates = null;
        if (op === 'history' && !isGroup && !target.isNotification && this.config.readReceipts?.enabled === true) {
          requireHistoryRoute();
          for (const message of page.items) {
            if (message.direction !== 'incoming' || message.senderId !== historyTargetId) continue;
            if (message.objectName === messageTypes.status && message.kind === 'business') {
              this.recordPeerReadIds(historyTargetId, message.content);
            } else if (receiptMessage(message)) {
              this.recordPeerReadIds(historyTargetId, message.extra?.countids);
            }
          }
          readStates = await this.queryPeerReadStates(target, page.items, generation, signal);
        }
        requireHistoryRoute();
        const projected = page.items.map(item => this.project(item, { cursor: request.cursor }, readStates)).filter(Boolean);
        if (target.isNotification && request.cursor === undefined) {
          const recent = new Map();
          for (const event of this.events) {
            if (!event.notificationRoute || event.item.targetId !== targetId) continue;
            for (const key of event.item.mergedKeys) recent.delete(key);
            recent.set(event.item.key, notificationEvent(event));
          }
          for (const item of projected) {
            recent.delete(item.key);
            for (const key of item.mergedKeys) recent.delete(key);
          }
          projected.push(...recent.values());
        }
        const items = op === 'routeHistory'
          ? projected.concat(this.events.flatMap(({ item }) => !isGroup && item && !item.isGroup && !item.isNotification
            && this.directPeerId(item.targetId) === historyTargetId ? [item] : []))
          : await this.nameGroupSenders(projected);
        requireHistoryRoute();
        console.info('im stage=%s source=emobile result=read items=%d native_items=%d empty_extra=%d omitted=%d target=%s',
          op, items.length, page.items.length, page.emptyExtras, page.omitted,
          target.isNotification ? 'notification' : isGroup ? 'group' : historyTargetId === targetId ? 'direct' : 'pair');
        result = {
          items,
          ...(target.isNotification && { targetType: target.targetType }),
          omitted: page.omitted,
          nextCursor: op === 'history' ? historyCursor(page.nextCursor, request.cursor) : advancing(page.nextCursor, request.cursor),
          emptyConfirmed: page.items.length === 0 && facts?.emptyConfirmed === true,
          coversFrom: facts?.coversFrom ?? null,
        };
      }
    } else throw new InteropError('EMOBILE_INPUT_INVALID');
    return { ...result, generation };
  }
}

function advancing(next, previous) {
  return (typeof next === 'number' && Number.isFinite(next) || typeof next === 'string' && /^\d+$/.test(next))
    && (previous === undefined || Number(next) < Number(previous)) ? next : null;
}

function cursorPosition(value) {
  if (typeof value === 'number' && Number.isFinite(value)) return value;
  return typeof value === 'string' && /^[0-9]+$/.test(value) ? BigInt(value) : null;
}

function historyCursor(next, previous) {
  const position = cursorPosition(next);
  const from = cursorPosition(previous);
  return position !== null && (previous === undefined || (from !== null && position < from)) ? next : null;
}

export function connector(config, site) {
  const connections = new Map();
  const idle = { phase: 'idle', connection: null, generation: null, sequence: 0, code: null };
  return createServer(async (request, response) => {
    const cancellation = new AbortController();
    response.once('close', () => {
      if (!response.writableFinished) cancellation.abort();
    });
    try {
      const binary = request.method === 'POST' && request.url === '/media';
      const attachment = request.method === 'POST' && request.url === '/attachment';
      let control = request.headers['x-emobile-request'];
      if (!binary) {
        const chunks = [];
        for await (const chunk of request) chunks.push(chunk);
        control = Buffer.concat(chunks);
      }
      const { scope, expiresAt, op, ...args } = JSON.parse(control);
      let session = connections.get(scope);
      if (args.connection && args.connection !== session?.connection) {
        throw new InteropError('EMOBILE_BINDING_CHANGED');
      }
      if (session && expiresAt && op !== 'status') session.extend(expiresAt);
      let result = idle;
      if (attachment) {
        if (!session) throw new InteropError('EMOBILE_ATTACHMENT_NOT_VISIBLE');
        await session.streamAttachment(args, response, cancellation.signal);
        return;
      } else if (binary) {
        if (!session) throw new InteropError('EMOBILE_MEDIA_PROGRESS_LOST');
        result = await session.uploadMediaPart(args, request, cancellation.signal);
      } else if (op === 'invalidate') {
        connections.delete(scope);
        session?.expire();
      } else if (op === 'start' || op === 'restart') {
        const restart = op === 'restart' && session && !session.busy
          && ['closed', 'failed', 'identity_unverified'].includes(session.phase);
        if ((!session || session.disposed || restart) && expiresAt > Date.now()) {
          session?.expire();
          const next = new Connection(config, site, expiresAt, () => {
            connections.delete(scope);
            next.expire();
          }, session?.connection);
          session = next;
          connections.set(scope, session);
          result = await session.start();
          if (result.phase === 'password') result = { ...result, loginRequested: true };
        } else if (session) result = session.state();
      } else if (op === 'status') result = session?.state() ?? idle;
      else if (!session) throw new InteropError('EMOBILE_NOT_CONNECTED');
      else if (op === 'attachmentStatus') {
        session.readableAttachment(args);
        result = { generation: session.generation };
      }
      else if (op === 'captcha') result = await session.captcha();
      else if (op === 'login') result = await session.login(args);
      else if (op === 'reconnect') result = await session.reconnect();
      else if (op === 'activate') result = session.activate(args.generation);
      else result = await session.read(op, args, cancellation.signal);
      if (!response.destroyed) response.end(JSON.stringify(result));
    } catch (error) {
      const code = error instanceof InteropError ? error.code : 'EMOBILE_CONNECTOR_FAILED';
      console.info('im stage=request source=emobile result=failed code=%s', code);
      if (!response.destroyed) {
        if (response.headersSent) {
          response.destroy();
          return;
        }
        response.removeHeader('Content-Type');
        response.removeHeader('Content-Length');
        response.removeHeader('X-EMobile-Filename');
        response.removeHeader('X-EMobile-Generation');
        response.statusCode = 409;
        response.end(JSON.stringify({ code }));
      }
    }
  });
}

async function main() {
  const config = JSON.parse(await readFile(process.env.EMOBILE_CONNECTOR_CONFIG, 'utf8'));
  const { sdk } = config;
  const baseProtocol = new URL(sdk.baseUrl).protocol;
  const messageProtocol = sdk.xmppUrl ? new URL(sdk.xmppUrl).protocol : null;
  const secure = baseProtocol === 'https:' && !sdk.allowInsecureHttp && !sdk.allowInsecureWs
    && (messageProtocol === null || messageProtocol === 'wss:');
  const httpWsPilot = baseProtocol === 'http:' && messageProtocol === 'ws:'
    && sdk.allowInsecureHttp === true && sdk.allowInsecureWs === true
    && sdk.passwordLoginMode === 'native';
  if (!config.socketPath || (!secure && !httpWsPilot)
    || !config.runtime?.appVersion || !config.runtime?.userAgent) {
    throw new InteropError('EMOBILE_CONFIGURATION_REQUIRED');
  }
  const site = await import(pathToFileURL(config.siteModule).href);
  process.umask(0o077);
  const server = connector(config, site);
  server.on('error', () => {
    console.error('im stage=startup source=emobile result=failed code=EMOBILE_SOCKET_FAILED');
    process.exitCode = 1;
  });
  server.listen(config.socketPath);
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(() => {
    console.error('im stage=startup source=emobile result=failed code=EMOBILE_CONFIGURATION_REQUIRED');
    process.exitCode = 1;
  });
}
